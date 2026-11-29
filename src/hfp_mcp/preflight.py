"""Read-only routing and provider prerequisite checks used by doctor."""

from __future__ import annotations

import asyncio

import httpx

from .hermes_api import HermesAPI
from .routing import RoutingConfig
from .settings import service_environment


async def endpoint_checks(name, endpoint, routes):
    from .diagnostics import Check

    key = f"hermes:{name}"
    api = None
    try:
        endpoint.secret()
        endpoint.secret(True)
        api = HermesAPI(endpoint)
        capabilities = await asyncio.wait_for(api.check(), timeout=10)
        checks = [
            Check(key, "ok", "API and bridge authenticated; profile and Runs API match")
        ]
        if any(route.continuity for route in routes):
            ready = capabilities.get("conversation_sessions")
            checks.append(
                Check(
                    key + ":continuity",
                    "ok" if ready else "error",
                    "Native conversation sessions available"
                    if ready
                    else "Continuity requires compatible native sessions; see docs/compatibility.md",
                )
            )
        readiness = capabilities.get("readiness", {})
        identity_available = readiness.get("run_identity", {}).get("available") is True
        foreground_available = capabilities.get("foreground_phone_requests") is True
        tasks_available = identity_available and capabilities.get("parallel_phone_tasks") is True
        if not identity_available:
            classic_primary = any(route.voice == "classic" for route in routes)
            checks.append(
                Check(
                    key + ":run-identity",
                    "error" if classic_primary else "warning",
                    ("Exact run identity unavailable; foreground Hermes requests can run while the caller waits, "
                     "but classic voice, parallel/background tasks and agent follow-up decisions are disabled"
                     if foreground_available else
                     "Exact run identity unavailable; classic voice, in-call Hermes delegation, parallel tasks, and agent follow-up decisions are disabled"),
                )
            )
            if foreground_available:
                checks.append(Check(
                    key + ":foreground", "ok",
                    "Foreground Hermes requests available: one isolated request at a time, within the active call",
                ))
        elif any(route.continuity for route in routes) and not tasks_available:
            classic_continuity = any(route.voice == "classic" and route.continuity for route in routes)
            checks.append(
                Check(
                    key + ":tasks",
                    "error" if classic_continuity else "warning",
                    "Native phone tasks unavailable; delegation and classic voice with continuity are disabled",
                )
            )
        if any(route.continuity for route in routes) and not readiness.get(
            "native", {}
        ).get("compaction"):
            checks.append(
                Check(
                    key + ":compaction",
                    "warning",
                    "Optional native compaction unavailable",
                )
            )
        if identity_available and any(
            "classic" in (route.voice, route.fallback)
            and (not route.continuity or tasks_available)
            for route in routes
        ):
            speech = readiness.get("speech", {})
            local_ok = all(speech.get(k) for k in ("ffmpeg", "transcription", "tts"))
            checks.append(
                Check(
                    key + ":speech",
                    "warning" if local_ok else "error",
                    "Local speech shims and ffmpeg available; provider credentials/audio not exercised"
                    if local_ok
                    else "Classic speech prerequisites missing or unreported; check ffmpeg and Hermes speech installation",
                )
            )
        return checks
    except ValueError:
        return [
            Check(
                key,
                "error",
                "Missing/short credentials or invalid capability response; check this endpoint configuration",
            )
        ]
    except httpx.HTTPStatusError as exc:
        detail = (
            "Authentication rejected; check API key and bridge secret"
            if exc.response.status_code in (401, 403)
            else f"Gateway returned HTTP {exc.response.status_code}; check API/plugin installation"
        )
        return [Check(key, "error", detail)]
    except (httpx.RequestError, TimeoutError):
        return [
            Check(
                key,
                "error",
                "Gateway unreachable or timed out; check endpoint URL and gateway service",
            )
        ]
    except Exception:
        # Neither response bodies nor exceptions from remote services belong in reports.
        return [
            Check(
                key,
                "error",
                "Incompatible gateway capabilities/profile; see docs/compatibility.md",
            )
        ]
    finally:
        if api is not None:
            await api.close()


async def routing_checks(*, offline=False):
    from .diagnostics import Check

    try:
        routing = RoutingConfig.load()
    except Exception:
        return [
            Check(
                "routing",
                "error",
                "Routing configuration invalid; run hfp-mcp route validate",
            )
        ]
    if not routing.enabled:
        return [Check("routing", "ok", "Automatic phone routing disabled")]
    routes = list(routing.numbers.values()) + (
        [routing.default] if routing.default else []
    )
    checks = [
        Check(
            "routing",
            "ok" if routes else "warning",
            f"{len(routes)} route(s); number region {routing.region}",
        )
    ]
    if any("gemini_live" in (route.voice, route.fallback) for route in routes):
        from .gemini_live import availability

        try:
            env = service_environment()
            result = availability(configured=True, environ=env)
            checks.append(
                Check(
                    "gemini",
                    "ok" if result["available"] else "error",
                    "Local Gemini prerequisites available; provider access/audio not exercised"
                    if result["available"]
                    else f"Gemini prerequisite missing: {result['reason']}",
                )
            )
            if any(r.continuity and r.voice == "gemini_live" for r in routes):
                from .settings import _bool

                enabled = all(
                    _bool(env.get(k), True)
                    for k in (
                        "HFP_GEMINI_INPUT_TRANSCRIPTION",
                        "HFP_GEMINI_OUTPUT_TRANSCRIPTION",
                    )
                )
                if not enabled:
                    checks.append(
                        Check(
                            "gemini:continuity",
                            "error",
                            "Continuity requires input and output transcription",
                        )
                    )
        except Exception:
            checks.append(
                Check(
                    "gemini", "error", "Invalid Gemini configuration or unavailable SDK"
                )
            )
    if offline:
        for name, endpoint in routing.endpoints.items():
            try:
                endpoint.secret()
                endpoint.secret(True)
                checks.append(
                    Check(
                        f"hermes:{name}",
                        "warning",
                        "Credentials present; gateway checks skipped (--offline)",
                    )
                )
            except ValueError:
                checks.append(
                    Check(
                        f"hermes:{name}",
                        "error",
                        "Missing or short endpoint credentials",
                    )
                )
        return checks
    results = await asyncio.gather(
        *(
            endpoint_checks(name, endpoint, [r for r in routes if r.endpoint == name])
            for name, endpoint in routing.endpoints.items()
        )
    )
    return checks + [check for result in results for check in result]
