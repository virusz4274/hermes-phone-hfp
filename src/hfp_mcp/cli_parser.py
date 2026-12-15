"""Public command grammar. Keep imports here in the Python standard library.

The source management launcher loads this file without importing the application
or its dependencies. The portable package exposes only its runtime commands.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import runpy
import sys


RUNTIME_COMMANDS = frozenset({"doctor", "enroll", "unenroll", "wait-live", "route", "caller", "phone", "transcript"})
MANAGEMENT_COMMANDS = frozenset({"install", "status", "enable", "disable", "restart", "update", "reset", "uninstall"})


class ControlResponseError(RuntimeError):
    """Unavailable/malformed control output without retaining a remote body."""


def package_version():
    """Return installed metadata only; never infer an installed version from HEAD."""
    return _identity_helpers()["package_version"]()


def _identity_helpers():
    # The host launcher source-loads this grammar with application imports
    # blocked, so identity helpers must remain usable as a stdlib-only file.
    return runpy.run_path(str(Path(__file__).with_name("build_identity.py")))


def runtime_version():
    identity = _identity_helpers()
    return "hfp-mcp " + identity["display_identity"](identity["installed_identity"]()) + " [installed package]"


class _VersionAction(argparse.Action):
    def __init__(self, option_strings, dest, *, version_provider, **kwargs):
        super().__init__(option_strings, dest, nargs=0, **kwargs)
        self.version_provider = version_provider

    def __call__(self, parser, namespace, values, option_string=None):
        parser._print_message(self.version_provider() + "\n", sys.stdout)
        parser.exit()


def _destructive(parser):
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--check", action="store_true", help="Preview only (the default); change no data or services")
    action.add_argument("--apply", action="store_true", help="Apply the explicitly requested destructive cleanup")
    parser.add_argument("--hermes-home", type=Path, help="Select an existing local Hermes home")
    parser.add_argument("--hermes", help="Select the managed Hermes launcher")


def build_parser(*, managed=False, prog="hfp-mcp", version_provider=None):
    description = "Manage Hermes Phone and its Bluetooth HFP integration" if managed else "Hermes Phone runtime diagnostics and caller tools"
    parser = argparse.ArgumentParser(prog=prog, description=description)
    parser.add_argument("--version", action=_VersionAction, version_provider=version_provider or runtime_version,
                        help="Show package version and recorded commit")
    commands = parser.add_subparsers(dest="command", required=True)
    if managed:
        install = commands.add_parser("install", help="Install the host integration and optional Hermes plugin")
        install.add_argument("--with-gemini", action="store_true", help="Include Gemini Live dependencies")
        install.add_argument("--python", default="/usr/bin/python3", help="Existing host daemon interpreter (default: /usr/bin/python3)")
        install.add_argument("--hermes-home", type=Path, help="Also install the plugin in this existing Hermes home")
        install.add_argument("--hermes", default="hermes", help="Managed Hermes launcher (default: hermes on PATH)")
        install.add_argument("--check", action="store_true", help="Check prerequisites without installing")
        install.add_argument("--keep-config", action="store_true", help="Reuse existing environment, routing and credentials without rewriting them")
        install.add_argument("--patch-hermes", action="store_true", help="Opt in to the tested Hermes run-identity patch and native verification")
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
        update.add_argument("--json", action="store_true", help="Print one structured upgrade result")
        intent = update.add_mutually_exclusive_group()
        intent.add_argument("--check", action="store_true", help="Preview the target and pending migrations without changing the installation")
        intent.add_argument("--prepare-backup", action="store_true", help="Pause affected services for an operator backup")
        intent.add_argument("--backup-confirmed", metavar="OPERATION_ID", help="Confirm your backup for this exact upgrade")
        intent.add_argument("--cancel-backup", action="store_true", help="Cancel before migration and resume the previous services")
        update.add_argument("--no-pull", action="store_true", help="Install the current checkout without fetching source changes")
        update.add_argument("--python", help="Explicitly choose an existing host daemon interpreter")
        update.add_argument("--keep-config", action="store_true", help="Require and preserve existing environment and routing files without rewriting them")
        update.add_argument("--patch-hermes", action="store_true", help="Opt in to the tested Hermes run-identity patch; later updates maintain this choice")
        reset = commands.add_parser("reset", help="Discard HFP installation/data to prepare a clean reinstall")
        _destructive(reset)
        reset.add_argument("--keep-config", action="store_true", help="Keep environment, routing and credentials while clearing HFP history and state")
        uninstall = commands.add_parser("uninstall", help="Remove phone integration and restore owned host settings")
        _destructive(uninstall)
        uninstall.add_argument("--purge", action="store_true", help="Also permanently remove saved HFP data and credentials")
    doctor = commands.add_parser("doctor", help="Diagnose configuration, Bluetooth and endpoint prerequisites")
    doctor.add_argument("--json", action="store_true", help="Print the existing list of diagnostic checks as JSON")
    doctor.add_argument("--offline", action="store_true", help="Check local prerequisites without HTTP requests")
    doctor.add_argument("--hermes-home", type=Path, help="Existing local Hermes profile (default: HERMES_HOME or ~/.hermes)")
    enroll = commands.add_parser("enroll", help="Open a bounded phone pairing/configuration window")
    enroll.add_argument("--timeout", type=int, default=180, help="Pairing window in seconds, 30–600 (default: 180)")
    commands.add_parser("unenroll", help="Remove the selected phone's Bluetooth pairing and clear its selection")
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
