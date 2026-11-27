"""Public command grammar. Keep imports here in the Python standard library.

The source management launcher loads this file without importing the application
or its dependencies. The portable package exposes only its runtime commands.
"""
from __future__ import annotations

import argparse
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
import tomllib


RUNTIME_COMMANDS = frozenset({"doctor", "enroll", "wait-live", "route", "caller", "phone", "transcript"})
MANAGEMENT_COMMANDS = frozenset({"install", "status", "enable", "disable", "restart", "update", "reset", "uninstall"})


class ControlResponseError(RuntimeError):
    """Unavailable/malformed control output without retaining a remote body."""


def package_version():
    """Read metadata only; --version must never load user configuration."""
    source = Path(__file__).resolve().parents[2] / "pyproject.toml"
    if source.is_file():
        try:
            return tomllib.loads(source.read_text())["project"]["version"]
        except (OSError, ValueError, KeyError, TypeError):
            pass
    try:
        return version("hfp-mcp")
    except PackageNotFoundError:
        return "unknown"


def _destructive(parser):
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--check", action="store_true", help="Preview only (the default); change no data or services")
    action.add_argument("--apply", action="store_true", help="Apply the explicitly requested destructive cleanup")
    parser.add_argument("--hermes-home", type=Path, help="Select an existing local Hermes home")
    parser.add_argument("--hermes", help="Select the managed Hermes launcher")


def build_parser(*, managed=False, prog="hfp-mcp"):
    description = "Manage Hermes Phone and its Bluetooth HFP integration" if managed else "Hermes Phone runtime diagnostics and caller tools"
    parser = argparse.ArgumentParser(prog=prog, description=description)
    parser.add_argument("--version", action="version", version=f"hfp-mcp {package_version()}")
    commands = parser.add_subparsers(dest="command", required=True)
    if managed:
        install = commands.add_parser("install", help="Install the host integration and optional Hermes plugin")
        install.add_argument("--with-gemini", action="store_true", help="Include Gemini Live dependencies")
        install.add_argument("--python", default="/usr/bin/python3", help="Existing host daemon interpreter (default: /usr/bin/python3)")
        install.add_argument("--hermes-home", type=Path, help="Also install the plugin in this existing Hermes home")
        install.add_argument("--hermes", default="hermes", help="Managed Hermes launcher (default: hermes on PATH)")
        install.add_argument("--check", action="store_true", help="Check prerequisites without installing")
        status = commands.add_parser("status", help="Show observed installation, service, audio and phone state")
        status.add_argument("--json", action="store_true", help="Print the structured status report")
        for action, help_text in (
            ("enable", "Enable phone integration and its HFP audio ownership"),
            ("disable", "Release HFP/audio ownership while retaining configuration and data"),
            ("restart", "Restart the enabled integration after active work has settled"),
        ):
            child = commands.add_parser(action, help=help_text)
            child.add_argument("--check", action="store_true", help="Preview the guarded operation without changes")
        update = commands.add_parser("update", help="Update a matched daemon and Hermes plugin")
        update.add_argument("--check", action="store_true", help="Check the installed layout and prerequisites without changes")
        update.add_argument("--no-pull", action="store_true", help="Install the current checkout without fetching source changes")
        update.add_argument("--python", help="Explicitly choose an existing host daemon interpreter")
        reset = commands.add_parser("reset", help="Discard HFP installation/data to prepare a clean reinstall")
        _destructive(reset)
        uninstall = commands.add_parser("uninstall", help="Remove phone integration and restore owned host settings")
        _destructive(uninstall)
        uninstall.add_argument("--purge", action="store_true", help="Also permanently remove saved HFP data and credentials")
    doctor = commands.add_parser("doctor", help="Diagnose configuration, Bluetooth and endpoint prerequisites")
    doctor.add_argument("--json", action="store_true", help="Print the existing list of diagnostic checks as JSON")
    doctor.add_argument("--offline", action="store_true", help="Check local prerequisites without HTTP requests")
    doctor.add_argument("--hermes-home", type=Path, help="Existing local Hermes profile (default: HERMES_HOME or ~/.hermes)")
    enroll = commands.add_parser("enroll", help="Open a bounded phone pairing/configuration window")
    enroll.add_argument("--timeout", type=int, default=180, help="Pairing window in seconds, 30–600 (default: 180)")
    wait_live = commands.add_parser("wait-live", help="Wait for service and daemon liveness")
    wait_live.add_argument("--timeout", type=float, default=30.0, help="Maximum wait in seconds, up to 300 (default: 30)")
    route = commands.add_parser("route", help="Validate or explain caller routing")
    route.add_argument("action", choices=["validate", "explain"])
    route.add_argument("number", nargs="?")
    route.add_argument("--config", type=Path, help="Explicit routing YAML; a missing selected file is an error")
    route.add_argument("--outgoing", action="store_true", help="Explain an owner-requested outgoing destination")
    caller = commands.add_parser("caller", help="Inspect or forget saved caller notes")
    caller.add_argument("action", choices=["inspect", "forget"])
    caller.add_argument("--profile", required=True)
    caller.add_argument("--number", required=True)
    caller.add_argument("--store", type=Path)
    phone = commands.add_parser("phone", help="Legacy phone status and exact-request approval controls")
    phone.add_argument("action", choices=["status", "approve", "deny"])
    phone.add_argument("--request-id", help="Required for approve/deny")
    output = phone.add_mutually_exclusive_group()
    output.add_argument("--human", action="store_true", help="Human phone status (legacy default is JSON)")
    output.add_argument("--json", action="store_true", help="Explicitly request the existing JSON output")
    transcript = commands.add_parser("transcript", help="List or export retained call transcripts")
    transcript.add_argument("action", choices=["list", "show"])
    transcript.add_argument("--call-id")
    transcript.add_argument("--output", type=Path, help="Write private JSON; never overwrite an existing file")
    if not managed:
        parser.epilog = "Host install/update/reset and Bluetooth ownership controls use the installed management launcher."
    return parser
