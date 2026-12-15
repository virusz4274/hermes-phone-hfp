"""Observe host and phone state within one bounded, read-only CLI operation."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time

sys.dont_write_bytecode = True
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from setup import runtime, upgrades


# Run only in the selected daemon interpreter. Emit observations as they finish,
# so a slow native task lookup cannot erase config/health/physical-phone results.
RUNTIME_PROBE = r'''
import json, sys, time
from importlib.metadata import version
from urllib.error import HTTPError
from urllib.request import Request, urlopen

deadline = time.monotonic() + float(sys.argv[1])
def emit(component, data):
    print(json.dumps({'component': component, 'data': data}), flush=True)
def label(value, allowed):
    return value if isinstance(value, str) and value in allowed else 'unknown'
try:
    from hfp_mcp.settings import RuntimeConfig, service_environment
    from hfp_mcp.routing import RoutingConfig
    config = RuntimeConfig.load()
    routing = RoutingConfig.load()
    env = service_environment()
    emit('configuration', {'state': 'valid', 'phone_configured': bool(config.device_address),
        'self_call_guard_configured': bool(config.self_number), 'routing_enabled': routing.enabled,
        'caller_routes': len(routing.numbers) + int(routing.default is not None),
        'gemini_credentials_configured': any(bool(env.get(key)) for key in ('HFP_GEMINI_API_KEY', 'GEMINI_API_KEY', 'GOOGLE_API_KEY')),
        'provider_access': 'unverified'})
    emit('package', {'version': version('hfp-mcp')})
except Exception:
    emit('configuration', {'state': 'unknown', 'reason': 'configuration_unavailable', 'provider_access': 'unverified'})
    sys.exit(1)
if sys.argv[2] == 'offline':
    sys.exit(0)
base = (config.daemon_url or f'http://127.0.0.1:{config.port}').rstrip('/').removesuffix('/mcp')
try:
    token = config.bearer_token or config.bearer_token_file.read_text().strip()
except (OSError, UnicodeError):
    token = None
for component, path, authenticated in (
    ('daemon', '/healthz', False), ('phone', '/v1/state', True), ('work', '/v1/phone', True)):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        break
    if authenticated and not token:
        emit(component, {'state': 'unknown', 'reason': 'credentials_unavailable'})
        continue
    headers = {'Accept': 'application/json'}
    if authenticated:
        headers['Authorization'] = 'Bearer ' + token
    try:
        with urlopen(Request(base + path, headers=headers), timeout=min(5, remaining)) as response:
            payload = json.load(response)
        if not isinstance(payload, dict):
            raise ValueError('invalid response shape')
        if component == 'daemon':
            health = payload.get('health')
            if not isinstance(health, dict) or type(payload.get('ok')) is not bool:
                raise ValueError('invalid health shape')
            value = {'state': 'live' if payload['ok'] else 'unavailable',
                     'bluez': label(health.get('bluez'), {'profile_ready', 'ok', 'released', 'stopped', 'starting', 'error'})}
        elif component == 'phone':
            connection, call = payload.get('connection'), payload.get('call')
            if not isinstance(connection, dict) or not isinstance(call, dict):
                raise ValueError('invalid physical phone shape')
            value = {'state': label(connection.get('state'), {'connected', 'disconnected', 'connecting', 'disconnecting'}),
                     'call': label(call.get('state'), {'idle', 'incoming', 'dialing', 'alerting', 'active', 'held', 'waiting'})}
        else:
            groups, scheduled = payload.get('native_phone_tasks'), payload.get('scheduled_callbacks')
            if (not isinstance(groups, list) or not isinstance(scheduled, list)
                    or any(not isinstance(group, dict) or not isinstance(group.get('tasks', []), list) for group in groups)):
                raise ValueError('invalid work shape')
            available = all(group.get('status') == 'ok' for group in groups)
            terminal = {'completed', 'failed', 'cancelled', 'interrupted', 'uncertain'}
            value = {'state': 'observed' if available else 'unknown', 'scheduled_requests': len(scheduled),
                     'active_tasks': sum(task.get('status') not in terminal for group in groups
                         for task in group.get('tasks', []) if isinstance(task, dict)) if available else None}
        emit(component, value)
    except HTTPError as exc:
        emit(component, {'state': 'unknown', 'reason': 'authentication_rejected' if exc.code in (401, 403) else 'http_failure'})
    except Exception:
        emit(component, {'state': 'unknown', 'reason': 'unavailable_or_invalid_response'})
'''


def _read_mode():
    from setup.management import read_state
    return read_state()


def _unknown_upgrade():
    return {"state": "unknown", "next_action": "Run hfp-mcp update --check to inspect upgrade compatibility."}


def _local_upgrade(repo, record, state):
    """Keep local migration progress visible even when the selected Python is broken."""
    result = upgrades.summary(repo, record, state)
    operation = (state or {}).get("operation") or {}
    if operation.get("action") == "update" and operation.get("cancel_backup"):
        result.pop("operation_id", None)
        result.update(state="interrupted", next_action="Finish cancelling with hfp-mcp update --cancel-backup.")
    elif (state or {}).get("upgrade") and result["state"] == "backup_required":
        result["state"] = "interrupted"
    elif operation.get("action") == "update" and result["state"] == "current":
        result.update(state="interrupted", next_action="Retry hfp-mcp update with the original options.")
    return result


def _upgrade_detail(upgrade):
    detail = upgrade["state"].replace("_", " ")
    if "from_level" in upgrade:
        detail += f" (generation {upgrade['epoch']}, migration level {upgrade['from_level']}"
        if upgrade["from_level"] != upgrade["target_level"]:
            detail += f" to {upgrade['target_level']}"
        detail += ")"
    if upgrade.get("hermes_patch"):
        detail += f", Hermes patch {upgrade['hermes_patch']}"
    if upgrade.get("message"):
        detail += ". " + upgrade["message"]
    return detail


def doctor(repo, argv):
    """Append the host's upgrade check to the selected wheel's existing diagnostic list."""
    upgrade = _unknown_upgrade()
    try:
        environment, record = runtime.read_installation(repo)
        try:
            upgrade = _local_upgrade(repo, record, _read_mode())
        except (OSError, ValueError, ImportError):
            pass  # A broken journal must not suppress the runtime's own checks.
        command = [str(environment / "bin/python"), "-I", "-B", "-m", "hfp_mcp.diagnostics", *argv]
        if "--json" not in argv:
            command.append("--json")
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        checks = json.loads(result.stdout)
        if (result.returncode not in (0, 1) or not isinstance(checks, list) or not checks
                or any(not isinstance(item, dict)
                       or any(not isinstance(item.get(k), str) for k in ("name", "status", "detail"))
                       for item in checks)):
            raise ValueError("Invalid diagnostic response")
        code = result.returncode
    except (OSError, ValueError, subprocess.SubprocessError):
        checks = [{"name": "runtime", "status": "error",
                   "detail": "Daemon diagnostics unavailable. Run hfp-mcp status to inspect the installation."}]
        code = 1
    severity = "ok" if upgrade["state"] == "current" else "warning"
    if upgrade["state"] in ("interrupted", "awaiting_backup"):
        severity, code = "error", 1
    detail = "Local upgrade " + _upgrade_detail(upgrade)
    if upgrade.get("next_action"):
        detail = detail.rstrip(".") + ". " + upgrade["next_action"]
    fields = {key: upgrade[key] for key in ("state", "next_action", "hermes_patch", "epoch", "from_level", "target_level")
              if key in upgrade}
    checks.append({"name": "upgrade", "status": severity, "detail": detail, **fields})
    if "--json" in argv:
        print(json.dumps(checks, indent=2))
    else:
        for check in checks:
            print(f"{check['status'].upper():7} {check['name']:18} {check['detail']}")
    return code


def _inspect_audio():
    from setup.host_lifecycle import inspect_host
    return inspect_host(uid=os.getuid())


def _service_status(remaining):
    if remaining <= 0:
        return {"state": "unknown", "enabled": None, "reason": "status_deadline"}
    try:
        result = subprocess.run(
            ["systemctl", "--user", "show", runtime.DAEMON_UNIT,
             "--property=LoadState,ActiveState,UnitFileState"],
            capture_output=True, text=True, timeout=min(2, remaining), check=False,
        )
        values = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
        if values.get("LoadState") == "not-found":
            return {"state": "not-installed", "enabled": False}
        active = values.get("ActiveState")
        unit = values.get("UnitFileState")
        if result.returncode or active not in {"active", "inactive", "failed", "activating", "deactivating", "reloading"}:
            raise ValueError("service inspection unavailable")
        return {"state": active, "enabled": True if unit in {"enabled", "enabled-runtime"}
                else False if unit in {"disabled", "masked", "static", "indirect"} else None}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {"state": "unknown", "enabled": None, "reason": "service_inspection_unavailable"}


def _runtime_observations(python, remaining, *, query_daemon=True):
    """A subprocess deadline also bounds import time and slowly streamed bodies."""
    if remaining <= 0:
        return {}, True
    try:
        process = subprocess.Popen(
            [str(python), "-I", "-B", "-u", "-c", RUNTIME_PROBE,
             str(max(0, remaining - 0.05)), "online" if query_daemon else "offline"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
    except OSError:
        return {}, False
    timed_out = False
    try:
        output, _ = process.communicate(timeout=max(0.001, remaining - 0.02))
    except subprocess.TimeoutExpired:
        timed_out = True
        process.kill()
        output, _ = process.communicate()
    observations = {}
    for line in output.splitlines():
        try:
            record = json.loads(line)
            if record.get("component") in {"configuration", "package", "daemon", "phone", "work"} and isinstance(record.get("data"), dict):
                observations[record["component"]] = record["data"]
        except (ValueError, TypeError, AttributeError):
            continue
    return observations, timed_out


def collect_status(repo, *, budget=5.0):
    """Return independently observed state and exit code, without creating state."""
    repo = Path(repo)
    deadline = time.monotonic() + min(5.0, max(0.0, budget))
    report = {"schema_version": 1,
              "installation": {"state": "unknown", "commit": None, "dirty": None},
              "upgrade": _unknown_upgrade(),
              "mode": {"state": "unknown", "admissions_closed": None},
              "service": {"state": "unknown", "enabled": None},
              "audio": {"state": "unknown"},
              "configuration": {"state": "unknown", "provider_access": "unverified"},
              "daemon": {"state": "unknown"}, "phone": {"state": "unknown"},
              "work": {"state": "unknown"}, "next_actions": []}
    problems = []
    state = None
    try:
        state = _read_mode()
        if state is not None:
            report["mode"] = {"state": state["mode"], "admissions_closed": state["admissions_closed"],
                              "operation_in_progress": bool(state.get("operation"))}
    except (OSError, ValueError, ImportError):
        problems.append("management_state_unavailable")
    python = None
    alias = repo / ".venv"
    if not alias.exists() and not alias.is_symlink():
        report["installation"]["state"] = "not-installed"
        report["upgrade"] = {"state": "not-installed", "next_action": None}
        if state is None and "management_state_unavailable" not in problems:
            report["mode"] = {"state": "not-installed", "admissions_closed": True}
    else:
        try:
            environment, record = runtime.read_installation(repo)
            from setup.cli import recorded_identity
            identity = recorded_identity(record)
            report["installation"].update(state="installed", python=record["python_version"],
                                          commit=identity["commit"], dirty=identity["dirty"])
            if identity["version"] is not None:
                report["installation"]["version"] = identity["version"]
            if "management_state_unavailable" not in problems and deadline - time.monotonic() > 0.3:
                report["upgrade"] = _local_upgrade(repo, record, state)
            selected_python = environment / "bin/python"
            if not selected_python.is_file():
                raise ValueError("daemon interpreter missing")
            python = selected_python
        except (OSError, ValueError):
            report["installation"]["state"] = "broken"
            problems.append("daemon_environment_unavailable")
    try:
        audio = _inspect_audio()
        report["audio"] = {"state": audio.get("state", "unknown"),
                           "ownership_record": audio.get("ownership_record", False),
                           "pending": bool(audio.get("pending"))}
        if report["audio"]["state"] not in {"owned", "released"}:
            report["audio"]["state"] = "unknown"
            problems.append("host_audio_ownership_unavailable")
    except (OSError, ValueError, ImportError, TypeError, AttributeError):
        problems.append("host_audio_ownership_unavailable")
    report["service"] = _service_status(deadline - time.monotonic())
    if report["service"]["state"] in {"unknown", "failed"}:
        problems.append("service_unavailable")
    if python is not None:
        active = report["service"]["state"] == "active"
        observations, expired = _runtime_observations(python, deadline - time.monotonic(), query_daemon=active)
        for key in ("configuration", "daemon", "phone", "work"):
            if key in observations:
                report[key] = observations[key]
        package = observations.get("package", {})
        if "version" not in report["installation"] and isinstance(package.get("version"), str):
            from setup.cli import recorded_identity
            observed = recorded_identity({"package_version": package["version"]})
            if observed["version"] is not None:
                report["installation"]["version"] = observed["version"]
        if expired:
            report["deadline_reached"] = True
        if report["configuration"]["state"] == "unknown":
            problems.append("configuration_unavailable")
        if active:
            for key in ("daemon", "phone", "work"):
                if report[key]["state"] in {"unknown", "unavailable"}:
                    problems.append(key + "_unavailable")
        elif report["service"]["state"] in {"inactive", "not-installed"}:
            report["daemon"] = {"state": "stopped"}
    upgrade = report["upgrade"]
    if upgrade.get("next_action"):
        report["next_actions"].append(upgrade["next_action"])
    interrupted = upgrade["state"] in ("awaiting_backup", "interrupted")
    if report["mode"]["state"] in {"not-installed", "uninstalled"}:
        report["next_actions"].append("Run hfp-mcp install to install phone integration.")
    elif report["mode"]["state"] == "disabled" and not interrupted:
        report["next_actions"].append("Run hfp-mcp enable when you want phone integration again.")
    elif report["installation"]["state"] == "broken" and not upgrade.get("next_action"):
        report["next_actions"].append("Run hfp-mcp update --check to inspect the broken environment.")
    if interrupted or report["mode"].get("operation_in_progress"):
        problems.append("management_operation_incomplete")
        if not interrupted:
            report["next_actions"].append("A management operation is unfinished. Inspect its --check output before retrying.")
    if report["mode"]["state"] in {"disabled", "uninstalled", "not-installed"} and report["service"]["state"] == "active":
        problems.append("service_running_while_disabled")
        report["next_actions"].append("The daemon service is running despite the saved off mode; inspect hfp-mcp disable --check.")
    if report["mode"]["state"] in {"disabled", "uninstalled"} and report["audio"]["state"] == "owned":
        problems.append("audio_not_released")
        report["next_actions"].append("The HFP audio override is still applied; inspect the unfinished disable/uninstall operation.")
    config = report["configuration"]
    if config.get("state") == "valid" and not interrupted:
        if not config.get("phone_configured"):
            report["next_actions"].append("Run hfp-mcp enroll or select the paired phone in HFP_PHONE_ADDRESS.")
        if not config.get("caller_routes"):
            report["next_actions"].append("Configure caller routes, then run hfp-mcp route validate.")
        if not config.get("gemini_credentials_configured"):
            report["next_actions"].append("Configure the Gemini key before using Gemini voice; provider access remains unverified.")
    if problems:
        report["problems"] = list(dict.fromkeys(problems))
        report["next_actions"].append("Run hfp-mcp doctor for component diagnostics.")
    return report, int(bool(problems))


def render_status(report, *, json_output=False):
    if json_output:
        print(json.dumps(report, indent=2))
        return
    for key, title in (("installation", "Installation"), ("mode", "Integration"), ("service", "Daemon service"),
                       ("audio", "HFP audio ownership"), ("daemon", "Daemon liveness"), ("phone", "Phone connection")):
        value = report[key]
        text = value["state"]
        if key == "installation" and value.get("version") and not value.get("commit"):
            text += " (" + value["version"] + ")"
        if key == "installation":
            if value.get("commit"):
                text += " [installed commit " + value["commit"][:12]
                text += ", dirty" if value.get("dirty") is True else ", dirty state unknown" if value.get("dirty") is None else ""
                text += "]"
            elif value["state"] in {"installed", "broken"}:
                text += " [installed commit unknown]"
        print(f"{title}: {text}")
    print("Local upgrade compatibility:", _upgrade_detail(report["upgrade"]))
    print("Provider access: unverified (status does not make model requests)")
    for action in report["next_actions"]:
        print("Next:", action)


def main(argv=None, *, repo=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Print the structured report")
    args = parser.parse_args(argv)
    report, code = collect_status(repo or Path(__file__).resolve().parents[1])
    render_status(report, json_output=args.json)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
