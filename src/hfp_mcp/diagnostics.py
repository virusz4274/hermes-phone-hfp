"""Deployment diagnostics and time-bounded Bluetooth enrollment."""

from __future__ import annotations

import asyncio
import json
import math
import os
import shutil
import stat
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Sequence

from .config import HFP_AG_UUID
from .config_paths import environment_path, routing_path
from .enrollment import (
    clear_phone_in_service_env,
    close_gate,
    enrollment_candidate,
    open_gate,
    phone_configuration_lock,
    set_phone_in_service_env,
)
from .contracts import validate_mac
from .management_gate import ManagementDisabled, exclusive_admission, require_enabled, storage_access
from .settings import RuntimeConfig, service_environment
from .cli_parser import ControlResponseError, build_parser


@dataclass(frozen=True)
class Check:
    name: str
    status: str
    detail: str


def _command_ok(*command: str, timeout: float = 10) -> tuple[bool, str]:
    try:
        result = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    detail = (result.stdout or result.stderr).strip()
    return result.returncode == 0, detail


def _permission_check(path: Path, *, required: bool) -> Check:
    if not path.exists():
        return Check(path.name, "error" if required else "warning", f"missing: {path}")
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        return Check(path.name, "error", f"{path} mode is {mode:o}; expected 600")
    return Check(path.name, "ok", f"{path} mode {mode:o}")


def _daemon_health_url(config: RuntimeConfig) -> str:
    if config.daemon_url:
        parsed = urlsplit(config.daemon_url)
        return urlunsplit((parsed.scheme, parsed.netloc, "/healthz", "", ""))
    scheme = "https" if config.tls_cert else "http"
    host = config.host
    if host in {"0.0.0.0", "::"}:
        host = config.public_host or "127.0.0.1"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"{scheme}://{host}:{config.port}/healthz"


def _fetch_daemon_health(config: RuntimeConfig, *, timeout: float = 3) -> tuple[bool, str]:
    url = _daemon_health_url(config)
    try:
        with urlopen(
            Request(url, headers={"Accept": "application/json"}),
            timeout=timeout,
        ) as response:
            payload = json.loads(response.read(64 * 1024))
    except (OSError, ValueError, HTTPError, URLError, json.JSONDecodeError):
        return False, "Daemon unreachable or invalid health response; check the service and its endpoint"
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        return False, f"{url}: invalid health response"
    health = payload.get("health") if isinstance(payload.get("health"), dict) else {}
    bluez = health.get("bluez")
    if not isinstance(bluez, str) or bluez not in {"profile_ready", "ok", "released", "stopped", "starting", "error"}:
        bluez = "unknown"
    return True, f"{url}: bluez={bluez}"


def run_doctor(
    config: RuntimeConfig, *, hermes_home: Path | None = None, offline: bool = False
) -> list[Check]:
    checks: list[Check] = []
    checks.append(Check("config", "ok", "typed configuration is valid"))
    checks.append(
        Check(
            "configured-phone",
            "ok" if config.device_address else "error",
            config.device_address or "HFP_PHONE_ADDRESS is not set",
        )
    )
    checks.append(
        Check(
            "self-call-guard",
            "ok" if config.self_number else "warning",
            (
                "paired-handset cellular number is configured"
                if config.self_number
                else "HFP_PHONE_SELF_NUMBER is not set; the daemon cannot identify self-calls"
            ),
        )
    )
    if config.admin_approval_mode == "bypass":
        checks.append(
            Check(
                "admin-approval",
                "warning",
                "bypass is enabled; caller-ID spoofing can unlock privileged Hermes tools",
            )
        )
    checks.append(
        Check(
            "network",
            "ok",
            f"control bind {config.host}:{config.port}; TLS={'direct' if config.tls_cert else 'proxy' if config.trusted_tls_proxy else 'loopback'}",
        )
    )
    checks.append(_permission_check(config.bearer_token_file, required=False))
    env_file = environment_path()
    if env_file.exists():
        checks.append(_permission_check(env_file, required=True))

    for executable in ("bluetoothctl", "ffmpeg"):
        path = shutil.which(executable)
        checks.append(
            Check(executable, "ok" if path else "error", path or "not installed")
        )

    bluez_ok, bluez_detail = _command_ok("systemctl", "is-active", "bluetooth.service")
    checks.append(
        Check("bluez", "ok" if bluez_ok else "error", bluez_detail or "inactive")
    )
    service_ok, service_detail = _command_ok(
        "systemctl", "--user", "is-active", "hfp-mcp.service"
    )
    checks.append(
        Check(
            "hfp-service",
            "ok" if service_ok else "error",
            service_detail or "inactive",
        )
    )
    if offline:
        checks.append(
            Check("daemon-health", "warning", "HTTP check skipped (--offline)")
        )
    else:
        health_ok, health_detail = _fetch_daemon_health(config)
        checks.append(
            Check("daemon-health", "ok" if health_ok else "error", health_detail)
        )
    if shutil.which("bluetoothctl"):
        ok, detail = _command_ok("bluetoothctl", "show")
        checks.append(Check("adapter", "ok" if ok else "error", detail or "no adapter"))
        if config.device_address:
            ok, detail = _command_ok("bluetoothctl", "info", config.device_address)
            paired = ok and "Paired: yes" in detail
            trusted = ok and "Trusted: yes" in detail
            hfp_ag = ok and HFP_AG_UUID.lower() in detail.lower()
            checks.append(
                Check(
                    "phone",
                    "ok" if paired and trusted and hfp_ag else "error",
                    (
                        f"{config.device_address}: paired={paired}, "
                        f"trusted={trusted}, hfp_ag={hfp_ag}"
                    ),
                )
            )

    wireplumber = shutil.which("wpctl") or shutil.which("wireplumber")
    wireplumber_overrides = (
        Path("/etc/wireplumber/wireplumber.conf.d/90-hfp-mcp.conf"),
        Path("/etc/wireplumber/bluetooth.lua.d/90-hfp-mcp.lua"),
        Path.home() / ".config/wireplumber/wireplumber.conf.d/90-hfp-mcp.conf",
        Path.home() / ".config/wireplumber/bluetooth.lua.d/90-hfp-mcp.lua",
    )
    wireplumber_override = next(
        (path for path in wireplumber_overrides if path.exists()), None
    )
    checks.append(
        Check(
            "wireplumber",
            "ok" if not wireplumber or wireplumber_override is not None else "warning",
            str(wireplumber_override)
            if wireplumber_override is not None
            else "installed without hfp-mcp role override"
            if wireplumber
            else "not detected",
        )
    )

    home = Path(hermes_home or os.getenv("HERMES_HOME", "~/.hermes")).expanduser()
    plugin = home / "plugins" / "hfp-phone"
    plugin_yaml = plugin / "plugin.yaml"
    checks.append(
        Check(
            "hermes-plugin",
            "ok" if plugin_yaml.exists() else "warning",
            str(plugin_yaml)
            if plugin_yaml.exists()
            else "hfp-phone is not installed for this user",
        )
    )
    from .preflight import routing_checks

    checks.extend(asyncio.run(routing_checks(offline=offline)))
    return checks


def doctor_main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(["doctor", *(sys.argv[1:] if argv is None else argv)])
    return _doctor(args)


def _doctor(args) -> int:
    try:
        config = RuntimeConfig.load()
        checks = run_doctor(config, hermes_home=args.hermes_home, offline=args.offline)
    except Exception as exc:
        checks = [
            Check(
                "config",
                "error",
                f"Configuration could not be loaded ({type(exc).__name__}); check YAML and private environment permissions",
            )
        ]
    if args.json:
        print(json.dumps([asdict(check) for check in checks], indent=2))
    else:
        for check in checks:
            print(f"{check.status.upper():7} {check.name:18} {check.detail}")
    return 1 if any(check.status == "error" for check in checks) else 0


def wait_live_main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(["wait-live", *(sys.argv[1:] if argv is None else argv)])
    return _wait_live(args, parser=parser)


def _wait_live(args, *, parser) -> int:
    if not math.isfinite(args.timeout) or args.timeout <= 0 or args.timeout > 300:
        parser.error("--timeout must be greater than 0 and at most 300 seconds")
    try:
        config = RuntimeConfig.load()
    except Exception:
        print("hfp-mcp wait-live: invalid configuration; run hfp-mcp doctor and route validate", file=sys.stderr)
        return 2
    deadline = time.monotonic() + args.timeout
    last_detail = "service has not started"
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        service_ok, service_detail = _command_ok(
            "systemctl", "--user", "is-active", "hfp-mcp.service", timeout=min(10, remaining),
        )
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        health_ok, health_detail = _fetch_daemon_health(config, timeout=min(3, remaining))
        last_detail = "daemon health endpoint is unavailable" if service_ok else "service is not running"
        if service_ok and health_ok:
            print(f"hfp-mcp is live: {health_detail}")
            return 0
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(0.5, remaining))
    print(
        f"hfp-mcp did not become live within {args.timeout:g}s: {last_detail}",
        file=sys.stderr,
    )
    return 1


def _paired_hfp_addresses() -> list[str]:
    ok, devices = _command_ok("bluetoothctl", "devices", "Paired")
    if not ok:
        return []
    addresses: list[str] = []
    for line in devices.splitlines():
        parts = line.split(maxsplit=2)
        if len(parts) < 2 or parts[0] != "Device":
            continue
        address = parts[1].upper()
        info_ok, info = _command_ok("bluetoothctl", "info", address)
        if info_ok and "Paired: yes" in info and HFP_AG_UUID.lower() in info.lower():
            addresses.append(address)
    return sorted(set(addresses))


def _find_enrolled_hfp_phone() -> str | None:
    candidate = enrollment_candidate()
    addresses = _paired_hfp_addresses()
    if candidate and candidate in addresses:
        return candidate
    # A pre-existing sole pairing must not instantly consume a replacement
    # enrollment window. The restricted daemon agent records the address that
    # actually claimed this gate; installer adoption is the separate path for
    # intentionally selecting an already-paired sole phone.
    return None


def enroll_main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(["enroll", *(sys.argv[1:] if argv is None else argv)])
    return _enroll(args, parser=parser)


def _enroll(args, *, parser) -> int:
    if args.timeout < 30 or args.timeout > 600:
        parser.error("--timeout must be between 30 and 600 seconds")
    try:
        with storage_access(), phone_configuration_lock():
            return _enroll_locked(args)
    except ManagementDisabled as exc:
        print(f"hfp-mcp enroll: {exc}", file=sys.stderr)
        return 1
    except (OSError, RuntimeError):
        print("Another phone enrollment operation is in progress or its lock is unavailable.", file=sys.stderr)
        return 1


def _enroll_locked(args) -> int:
    env_path = environment_path()
    if not shutil.which("bluetoothctl"):
        print("bluetoothctl is not installed", file=sys.stderr)
        return 1
    service_ok, _ = _command_ok("systemctl", "--user", "is-active", "hfp-mcp.service")
    if not service_ok:
        print(
            "hfp-mcp.service must be running so its restricted pairing agent owns the HFP profile",
            file=sys.stderr,
        )
        return 1
    commands = (
        ("power", "on"),
        ("pairable", "on"),
        ("discoverable", "on"),
    )
    selected_phone: str | None = None
    try:
        open_gate(args.timeout)
        for command in commands:
            ok, detail = _command_ok("bluetoothctl", *command)
            if not ok:
                raise RuntimeError(detail or f"bluetoothctl {' '.join(command)} failed")
        print(
            f"Bluetooth enrollment enabled for {args.timeout} seconds. "
            "The running hfp-mcp daemon owns the pairing agent; confirm the code on both devices."
        )
        deadline = time.monotonic() + args.timeout
        while time.monotonic() < deadline:
            selected_phone = _find_enrolled_hfp_phone()
            if selected_phone:
                break
            time.sleep(min(1.0, deadline - time.monotonic()))
    except KeyboardInterrupt:
        pass
    except Exception:
        print("Phone enrollment could not complete; check Bluetooth and the service, then retry", file=sys.stderr)
        return 1
    finally:
        close_gate()
        _command_ok("bluetoothctl", "scan", "off")
        _command_ok("bluetoothctl", "discoverable", "off")
        _command_ok("bluetoothctl", "pairable", "off")
    print("Bluetooth enrollment closed; the adapter is no longer pairable.")
    if not selected_phone:
        print(
            "No unique paired HFP phone was enrolled before the timeout.",
            file=sys.stderr,
        )
        return 1
    trust_ok, trust_detail = _command_ok("bluetoothctl", "trust", selected_phone)
    if not trust_ok:
        print(trust_detail or f"could not trust {selected_phone}", file=sys.stderr)
        return 1
    set_phone_in_service_env(env_path, selected_phone)
    restart_ok, restart_detail = _command_ok(
        "systemctl", "--user", "restart", "hfp-mcp.service"
    )
    if not restart_ok:
        print(restart_detail or "could not restart hfp-mcp.service", file=sys.stderr)
        return 1
    print(f"Enrolled, trusted, and configured HFP phone {selected_phone}.")
    return 0


def _paired_addresses_for_unenroll() -> set[str]:
    ok, detail = _command_ok("bluetoothctl", "devices", "Paired")
    if not ok:
        raise RuntimeError("Cannot inspect Bluetooth pairings")
    result = set()
    for line in detail.splitlines():
        parts = line.split(maxsplit=2)
        if len(parts) < 2 or parts[0] != "Device":
            raise RuntimeError("Cannot verify Bluetooth pairings")
        try:
            result.add(validate_mac(parts[1]))
        except ValueError:
            raise RuntimeError("Cannot verify Bluetooth pairings") from None
    return result


def _idle_phone_snapshot(expected_address: str | None, expected_adapter: str | None = None) -> dict:
    from .phone_cli import control
    try:
        state = control("/v1/state", timeout=5)
        call = state["call"]
        connection = state["connection"]
        if not isinstance(call, dict) or not isinstance(connection, dict):
            raise ValueError
        if call.get("state") != "idle" or call.get("id"):
            raise RuntimeError("The phone has an active or incoming call; finish it before unenrolling")
        connection_state = connection.get("state")
        if connection_state not in {"connected", "disconnected"}:
            raise RuntimeError("Phone connection state is changing; retry when it is idle")
        if "configured_device_address" not in connection:
            raise RuntimeError("The running daemon cannot verify its configured handset; update the daemon before unenrolling")
        if "configured_adapter_address" not in connection:
            raise RuntimeError("The running daemon cannot verify its configured Bluetooth adapter; update it before unenrolling")
        adapter = connection["configured_adapter_address"]
        if (validate_mac(str(adapter)) if adapter else None) != (validate_mac(expected_adapter) if expected_adapter else None):
            raise RuntimeError("The running daemon's adapter selection differs from the configuration; restart it before unenrolling")
        configured = connection["configured_device_address"]
        if (validate_mac(str(configured)) if configured else None) != expected_address:
            raise RuntimeError("The running daemon's handset selection differs from the configuration; restart it before unenrolling")
        actual = connection.get("device_address")
        if connection_state == "connected" and not actual:
            raise RuntimeError("Cannot verify the connected phone's identity")
        if actual and validate_mac(str(actual)) != expected_address:
            raise RuntimeError("The connected phone does not match the configured handset")
        if (not isinstance(state.get("server_instance_id"), str) or type(call.get("generation")) is not int
                or type(connection.get("generation")) is not int):
            raise ValueError
        return state
    except RuntimeError:
        raise
    except Exception:
        raise RuntimeError("Cannot verify the daemon's call state; ensure the service is running and retry") from None


def unenroll_main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    parser.parse_args(["unenroll", *(sys.argv[1:] if argv is None else argv)])
    return _unenroll()


def _verify_local_service(config: RuntimeConfig, env_path: Path) -> None:
    """Do not use a remote or differently configured daemon to unpair local hardware."""
    base = config.daemon_url or f"http://127.0.0.1:{config.port}"
    parsed = urlsplit(base)
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise RuntimeError("Unenrollment requires a local daemon endpoint")
    ok, files = _command_ok("systemctl", "--user", "show", "hfp-mcp.service", "--property=EnvironmentFiles", "--value")
    expected = str(env_path.absolute())
    if not ok or files not in {f"{expected} (ignore_errors=yes)", f"{expected} (ignore_errors=no)"}:
        raise RuntimeError("Cannot verify the running service's environment file; inspect hfp-mcp.service")
    ok, direct = _command_ok("systemctl", "--user", "show", "hfp-mcp.service", "--property=Environment", "--value")
    if not ok:
        raise RuntimeError("Cannot verify the running service's environment")
    import shlex
    try:
        assignments = shlex.split(direct)
    except ValueError:
        raise RuntimeError("Cannot verify the running service's environment") from None
    relevant = {"HFP_PHONE_ADDRESS", "HFP_ADAPTER_ADDRESS", "HFP_MCP_CONFIG", "HFP_MCP_ENV_FILE", "HFP_MCP_DAEMON_URL", "HFP_MCP_HOST", "HFP_MCP_PORT", "HFP_PHONE_MCP_URL"}
    if any(item.partition("=")[0] in relevant for item in assignments):
        raise RuntimeError("The service has direct HFP configuration overrides; remove the handset manually after checking its configuration")


def _verify_bluetooth_adapter(config: RuntimeConfig, state: dict) -> None:
    ok, info = _command_ok("bluetoothctl", "show")
    line = next((line for line in info.splitlines() if line.startswith("Controller ")), "")
    try:
        current = validate_mac(line.split()[1]) if ok else ""
        configured = validate_mac(config.adapter_address) if config.adapter_address else ""
        observed = state["connection"].get("adapter_address")
        observed = validate_mac(observed) if observed else ""
    except (IndexError, ValueError, KeyError, TypeError):
        raise RuntimeError("Cannot verify the Bluetooth adapter") from None
    if not current or (configured and current != configured) or (observed and current != observed):
        raise RuntimeError("The default Bluetooth adapter does not match the HFP adapter")
    if not configured and not observed:
        ok, devices = _command_ok("bluetoothctl", "list")
        controllers = [line for line in devices.splitlines() if line.startswith("Controller ")]
        if not ok or len(controllers) != 1:
            raise RuntimeError("Cannot identify the HFP adapter; configure HFP_ADAPTER_ADDRESS and retry")


def _unenroll() -> int:
    """Forget only the selected handset after verifying the daemon is idle."""
    try:
        overrides = {"HFP_PHONE_ADDRESS", "HFP_ADAPTER_ADDRESS", "HFP_MCP_CONFIG", "HFP_MCP_ENV_FILE", "HFP_MCP_DAEMON_URL", "HFP_MCP_HOST", "HFP_MCP_PORT", "HFP_PHONE_MCP_URL"}
        if any(name in os.environ for name in overrides):
            raise RuntimeError("HFP configuration is overridden in this shell; unset the HFP overrides before unenrolling")
        if not shutil.which("bluetoothctl"):
            raise RuntimeError("bluetoothctl is not installed")
        with phone_configuration_lock(), exclusive_admission():
            require_enabled()
            config = RuntimeConfig.load()
            selected = validate_mac(config.device_address) if config.device_address else None
            env_path = environment_path()
            original_env = env_path.read_bytes() if env_path.exists() else None
            route_path = routing_path(service_environment())
            original_route = route_path.read_bytes() if route_path.exists() else None
            service_ok, _ = _command_ok("systemctl", "--user", "is-active", "hfp-mcp.service")
            if not service_ok:
                if selected is None:
                    print("No phone is currently enrolled.")
                    return 0
                raise RuntimeError("hfp-mcp.service must be running to verify that the phone is idle")
            _verify_local_service(config, env_path)
            first = _idle_phone_snapshot(selected, config.adapter_address)
            if selected is None:
                print("No phone is currently enrolled.")
                return 0
            _verify_bluetooth_adapter(config, first)
            paired = _paired_addresses_for_unenroll()
            # Enrollment and managed call admission are locked, but external
            # configuration edits and incoming calls can occur independently.
            if (env_path.read_bytes() if env_path.exists() else None) != original_env:
                raise RuntimeError("Phone configuration changed; retry unenrollment")
            if (route_path.read_bytes() if route_path.exists() else None) != original_route:
                raise RuntimeError("Phone routing configuration changed; retry unenrollment")
            if validate_mac(RuntimeConfig.load().device_address or "") != selected:
                raise RuntimeError("The selected handset changed; retry unenrollment")
            last = _idle_phone_snapshot(selected, config.adapter_address)
            if (first["server_instance_id"] != last["server_instance_id"]
                    or first["call"]["generation"] != last["call"]["generation"]
                    or first["connection"]["generation"] != last["connection"]["generation"]):
                raise RuntimeError("Phone state changed during unenrollment; retry")
            _verify_bluetooth_adapter(config, last)
            removed = selected not in paired
            if not removed:
                _command_ok("bluetoothctl", "remove", selected)
                try:
                    _verify_bluetooth_adapter(config, last)
                    removed = selected not in _paired_addresses_for_unenroll()
                except RuntimeError:
                    raise RuntimeError("Bluetooth removal could not be verified; phone configuration was not changed") from None
                if not removed:
                    raise RuntimeError("Bluetooth did not remove the selected phone; phone configuration was not changed")
            try:
                if (route_path.read_bytes() if route_path.exists() else None) != original_route:
                    raise RuntimeError("Phone routing configuration changed")
                clear_phone_in_service_env(env_path, expected=original_env)
            except (OSError, UnicodeError, RuntimeError):
                raise RuntimeError(f"Bluetooth pairing for {selected} was removed, but phone configuration could not be cleared; inspect the selection before retrying") from None
            restarted, _ = _command_ok("systemctl", "--user", "restart", "hfp-mcp.service")
            if not restarted:
                raise RuntimeError("Bluetooth pairing and phone selection were removed, but the daemon could not restart; restart hfp-mcp.service manually")
        print(f"Removed the enrolled phone {selected} and cleared its selection. Other paired devices are unchanged.")
        print("The handset SIM self-number remains configured; update it before enrolling a different handset.")
        return 0
    except (RuntimeError, ManagementDisabled, OSError, ValueError) as exc:
        print(f"hfp-mcp unenroll: {exc}", file=sys.stderr)
        return 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    try:
        if args.command == "doctor":
            return _doctor(args)
        if args.command == "wait-live":
            return _wait_live(args, parser=parser)
        if args.command == "enroll":
            return _enroll(args, parser=parser)
        if args.command == "unenroll":
            return _unenroll()
        from .phone_cli import execute
        return execute(args, parser=parser)
    except KeyboardInterrupt:
        print("hfp-mcp: interrupted", file=sys.stderr)
        return 130
    except HTTPError as exc:
        detail = "authentication rejected; check daemon credentials" if exc.code in (401, 403) else f"daemon returned HTTP {exc.code}; run hfp-mcp doctor"
    except (URLError, TimeoutError):
        detail = "daemon unreachable or timed out; check the service and endpoint"
    except json.JSONDecodeError:
        detail = "daemon returned invalid JSON; run hfp-mcp doctor"
    except FileExistsError:
        detail = "output already exists; choose a new --output path"
    except ManagementDisabled as exc:
        detail = str(exc)
    except PermissionError:
        detail = "access denied; check private file ownership and permissions"
    except ControlResponseError:
        detail = "daemon returned an invalid response; run hfp-mcp doctor"
    except (OSError, RuntimeError):
        detail = "required configuration, credentials or service unavailable; run hfp-mcp doctor"
    except ValueError:
        print("hfp-mcp: invalid configuration or value; run hfp-mcp route validate", file=sys.stderr)
        return 2
    except (KeyError, TypeError, AttributeError):
        detail = "daemon returned an invalid response; run hfp-mcp doctor"
    print(f"hfp-mcp: {detail}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
