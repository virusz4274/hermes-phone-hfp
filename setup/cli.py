#!/usr/bin/python3
"""Stable Hermes Phone host command; runtime recovery never imports daemon dependencies."""
from __future__ import annotations

from contextlib import redirect_stdout
import json
import os
from pathlib import Path
import pwd
import runpy
import shlex
import shutil
import sqlite3
import subprocess
import sys

MANAGEMENT_PROTOCOL = 1
RESUME_ENV = "HFP_MCP_UPDATE_RESUME"
HOST_PYTHON = "/usr/bin/python3"

sys.dont_write_bytecode = True
REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))


def parser():
    grammar = runpy.run_path(str(REPO / "src/hfp_mcp/cli_parser.py"))
    return grammar["build_parser"](managed=True, version_provider=lambda: version_text(REPO))


def _identity_helpers():
    return runpy.run_path(str(Path(__file__).resolve().parents[1] / "src/hfp_mcp/build_identity.py"))


def recorded_identity(record):
    """Read only recorded identity, including records made before frozen metadata."""
    normalize = _identity_helpers()["normalize_identity"]
    identity = record.get("build_identity")
    if identity is None:
        return normalize({"version": record.get("package_version"), "commit": record.get("git_commit"),
                          "dirty": record.get("git_dirty"), "source": "installed"})
    if not isinstance(identity, dict) or type(identity.get("format")) is not int or identity["format"] != 1:
        return normalize(None)
    # A present frozen identity is authoritative, including explicit unknowns.
    # Mixing in legacy fields could give a Gitless or corrupt record a false SHA.
    return normalize(identity)


def version_text(repo):
    """Report the selected installation without running its Python or loading config."""
    from setup import runtime
    repo = Path(repo)
    helpers = _identity_helpers()
    alias = repo / ".venv"
    if alias.exists() or alias.is_symlink():
        try:
            _, record = runtime.read_installation(repo)
            identity = recorded_identity(record)
        except (OSError, ValueError, RuntimeError):
            identity = helpers["normalize_identity"]({})
        origin = "installed"
    else:
        try:
            identity = helpers["source_identity"](repo)
        except (OSError, ValueError, TypeError, AttributeError, RuntimeError):
            # --version also serves as a recovery command for damaged source
            # trees. Never invent a SHA or expose an inspection traceback.
            identity = helpers["normalize_identity"]({})
        origin = "source checkout"
    return "hfp-mcp " + helpers["display_identity"](identity) + " [" + origin + "]"


def management_location(repo):
    """Read the installation pointer before consulting process-specific XDG state."""
    saved = None
    from setup import management, runtime
    try:
        _, value = runtime.read_installation(repo)
        saved = value.get("management_file")
    except (OSError, ValueError):
        pass  # Broken environment recovery can still use the saved launcher location.
    if saved is not None:
        if not isinstance(saved, str):
            raise ValueError("Invalid recorded HFP management state path")
        saved = str(management.gate._safe(saved))
        explicit = os.environ.get("HFP_MCP_MANAGEMENT_FILE")
        if explicit and str(management.gate._safe(explicit)) != saved:
            raise ValueError("Management state location differs from this installation's recorded path")
        os.environ["HFP_MCP_MANAGEMENT_FILE"] = saved
    else:
        os.environ["HFP_MCP_MANAGEMENT_FILE"] = str(management.gate._safe(management.state_path()))


def runtime_command(repo, argv):
    from setup import management, runtime
    if (management.read_state() or {}).get("upgrade", {}).get("phase") in ("backup", "migrating"):
        raise ValueError("Phone data is paused for migration. Inspect hfp-mcp status.")
    try:
        environment, _ = runtime.read_installation(repo)
    except (OSError, ValueError):
        raise ValueError("No usable daemon environment; use hfp-mcp install, or update --no-pull to repair a recorded installation") from None
    python = environment / "bin/python"
    if not python.is_file():
        raise ValueError("Daemon Python is missing; use hfp-mcp update --no-pull to repair it")
    os.execv(str(python), [str(python), "-I", "-B", "-m", "hfp_mcp.diagnostics", *argv])


def install(repo, args):
    from setup import management, runtime
    management.validate_launcher(repo)
    command = ["bash", str(repo / "setup/install.sh"), "--python", args.python]
    if args.with_gemini:
        command.append("--with-gemini")
    if getattr(args, "keep_config", False):
        command.append("--keep-config")
    if getattr(args, "patch_hermes", False):
        if args.hermes_home is None:
            raise ValueError("--patch-hermes requires --hermes-home")
        command.append("--patch-hermes")
    if args.hermes_home is not None:
        launcher = shutil.which(str(Path(args.hermes).expanduser()))
        if not launcher:
            raise ValueError("Managed Hermes launcher not found; select it with --hermes")
        command += ["--hermes-home", str(args.hermes_home.expanduser().absolute()), "--hermes", launcher]
    if args.check:
        command.append("--check")
    else:
        # Keep the host CLI and all Hermes/user state outside sudo. The explicit
        # installer is the privileged host operation, with the caller pinned.
        command = ["sudo", "--", "env", "SERVICE_USER=" + pwd.getpwuid(os.getuid()).pw_name,
                   "HFP_MCP_MANAGEMENT_FILE=" + str(management.state_path()),
                   "HFP_MCP_INSTALL_LOCK_STDIN=1", *command]
    if args.check:
        subprocess.run(command, check=True)
    else:
        # Keep the user-owned lock in this process across the entire sudo host
        # installer; never open a user-controlled lock as root.
        with runtime.update_lock(repo, handoff=True) as held_lock:
            management.validate_launcher(repo)
            # Standard descriptors survive sudo/runuser. The preparation child
            # validates and borrows this exact locked open-file description;
            # only this parent releases it after the entire installer exits.
            subprocess.run(command, check=True, stdin=held_lock)
    if not args.check and str(management.launcher_path().parent) not in os.environ.get("PATH", "").split(os.pathsep):
        print('Installed ~/.local/bin/hfp-mcp. Add it to PATH: export PATH="$HOME/.local/bin:$PATH"')


def _target_blocker(error, revision, *, remote):
    report = error.report
    report["target_commit"] = revision
    if remote and report["state"] in ("reset_required", "reset_keep_config"):
        report["next_action"] = (
            "Before any reset, fast-forward the HFP checkout to the reviewed revision "
            f"{revision} and run hfp-mcp update --check --no-pull for local instructions."
        )


def update_command(repo, args, argv):
    from setup import git_update, management, runtime, update, upgrades
    record = runtime.read_installation(repo)[1]
    runtime.require_current_installation(record)
    preservation = {"keep_config": True} if getattr(args, "keep_config", False) else {}
    if getattr(args, "patch_hermes", False):
        preservation["patch_hermes"] = True
    for name in ("prepare_backup", "backup_confirmed", "cancel_backup"):
        option = getattr(args, name, None)
        if option is not None and option is not False:
            preservation[name] = option
    resume = os.environ.pop(RESUME_ENV, None)
    if resume is not None:
        try:
            phase = json.loads(resume)
            descriptor = phase["fd"]
            if (not isinstance(phase, dict) or type(descriptor) is not int or descriptor < 3
                    or phase.get("repo") != str(repo) or args.check):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise ValueError("Invalid internal source-update continuation") from None
        runtime.validate_update_lock(repo, descriptor)
        try:
            git_update.validate_prepared(repo, phase.get("source") or {}, no_pull=args.no_pull)
        except BaseException:
            os.close(descriptor)
            raise
        return update.perform_update(repo, python=args.python, inherited_lock_fd=descriptor, **preservation)
    saved = management.read_state() or {}
    if args.check:
        source = git_update.inspect_target(repo, no_pull=args.no_pull or bool(saved.get("upgrade")))
        print("Source:", source["source_sync"])
        try:
            report = update.perform_update(repo, python=args.python, check=True, preview_source=source, **preservation)
        except upgrades.Blocked as exc:
            _target_blocker(exc, source["target"], remote=source["head"] != source["target"])
            raise
        if source["source_sync"] == "skipped" and source.get("target"):
            report["target_dirty"] = _identity_helpers()["source_identity"](repo)["dirty"]
        return report
    if saved.get("upgrade") or "backup_confirmed" in preservation or "cancel_backup" in preservation:
        # Never fetch a newer branch tip while completing a pinned transaction.
        return update.perform_update(repo, python=args.python, **preservation)
    with runtime.update_lock(repo) as lock:
        management.validate_launcher(repo)
        saved = management.read_state() or {}
        record = runtime.read_installation(repo)[1]
        if saved.get("upgrade") or saved.get("operation") and saved["operation"].get("action") != "update":
            raise ValueError("A lifecycle operation is pending. Inspect hfp-mcp status and retry.")

        def check_target(revision, text):
            try:
                upgrades.plan(record, saved, upgrades.parse_manifest(text), keep_config=getattr(args, "keep_config", False))
            except upgrades.Blocked as exc:
                _target_blocker(exc, revision, remote=revision != git_update.head(repo))
                raise

        source = git_update.synchronize(repo, no_pull=args.no_pull, check_target=check_target)
        print("Source:", source["source_sync"], flush=True)
        environment = {**os.environ, RESUME_ENV: json.dumps({"fd": lock.fileno(), "repo": str(repo), "source": source})}
        os.set_inheritable(lock.fileno(), True)
        try:
            os.execve(HOST_PYTHON, [HOST_PYTHON, "-I", "-B", str(repo / "setup/cli.py"), *argv], environment)
        finally:
            os.set_inheritable(lock.fileno(), False)


def update_result(repo, args, argv):
    """Reserve stdout for a single JSON document through the Git re-exec."""
    from setup import runtime, upgrades
    installed = None
    try:
        management_location(repo)
        installed = recorded_identity(runtime.read_installation(repo)[1])["commit"]
        with redirect_stdout(sys.stderr if args.json else sys.stdout):
            result = update_command(repo, args, argv)
        ok = result["state"] in ("ready", "complete", "cancelled") or (
            args.prepare_backup and result["state"] == "awaiting_backup")
    except upgrades.Blocked as exc:
        result, ok = exc.report, False
    except sqlite3.Error:
        result = {"state": "blocked", "message": "Could not read the saved phone databases.",
                  "next_action": "Check database access and integrity before retrying. Do not reset."}
        ok = False
    except (ValueError, OSError, ImportError, KeyError, TypeError, AttributeError, RuntimeError,
            subprocess.SubprocessError) as exc:
        message = (str(exc) if isinstance(exc, ValueError) else
                   "Upgrade could not finish. Inspect local installation and service diagnostics.")
        result = {"state": "blocked", "message": message, "next_action": "Run hfp-mcp status for recovery steps."}
        ok = False
    if result.get("next_action") and result["state"] in (
            "ready", "backup_required", "awaiting_backup", "backup_changed", "interrupted"):
        options = [flag for active, flag in ((args.no_pull, "--no-pull"), (args.keep_config, "--keep-config"),
                                             (args.patch_hermes, "--patch-hermes")) if active]
        if args.python:
            options.extend(["--python", args.python])
        if options:
            result["next_action"] = result["next_action"].replace(
                "hfp-mcp update", shlex.join(["hfp-mcp", "update", *options]))
    if args.json:
        print(json.dumps({"schema_version": 1, "installed_commit": installed, "ok": ok, **result}, indent=2))
    else:
        print("Upgrade:", result["state"].replace("_", " "))
        if installed:
            print("Installed commit before update:", installed[:12])
        if result.get("target_commit"):
            print("Target commit:", result["target_commit"][:12] + (" (local changes)" if result.get("target_dirty") else ""))
        if "target_level" in result:
            print(f"Migration level: {result['from_level']} -> {result['target_level']}")
        if result.get("message"):
            print(result["message"])
        for step in result.get("steps", []):
            print(f"  {step['id']}. {step['summary']} ({step['kind']})")
        if result.get("backup_paths"):
            print("Back up these paths together while the services are stopped:")
            for path in result["backup_paths"]:
                print(" ", path)
        if result.get("next_action"):
            print("Next:", result["next_action"])
    return 0 if ok else 1


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    grammar = parser()
    args = grammar.parse_args(argv)
    if os.geteuid() == 0:
        grammar.error("Run hfp-mcp as the service user; it requests privilege only for host changes")
    if args.command == "update":
        return update_result(REPO, args, argv)
    try:
        management_location(REPO)
        if args.command == "install":
            install(REPO, args)
        elif args.command == "doctor":
            from setup import status
            return status.doctor(REPO, argv)
        elif args.command == "status":
            from setup import status
            return status.main(["--json"] if args.json else [], repo=REPO)
        elif args.command in {"enable", "disable", "restart", "reset", "uninstall"}:
            from setup import lifecycle
            destructive = args.command in {"reset", "uninstall"}
            lifecycle.perform(REPO, args.command,
                              check=(not args.apply if destructive else args.check),
                              purge=getattr(args, "purge", False),
                              keep_config=getattr(args, "keep_config", False),
                              home=getattr(args, "hermes_home", None),
                              launcher=getattr(args, "hermes", None))
        else:
            runtime_command(REPO, argv)
        return 0
    except subprocess.CalledProcessError as exc:
        print(f"hfp-mcp: command failed (exit {exc.returncode}); inspect the reported operation before retrying", file=sys.stderr)
    except (KeyError, TypeError, AttributeError):
        print("hfp-mcp: invalid installation or management metadata; inspect hfp-mcp status", file=sys.stderr)
    except (OSError, ValueError, ImportError, subprocess.SubprocessError) as exc:
        # Our host modules produce safe errors; never render captured native output.
        message = str(exc) if isinstance(exc, ValueError) else "operation unavailable; check installation, permissions and service state"
        print("hfp-mcp: " + message, file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
