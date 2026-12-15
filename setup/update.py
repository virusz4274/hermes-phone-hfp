#!/usr/bin/env python3
"""Update a fresh-layout installation without changing host packages or Hermes Python."""

from __future__ import annotations

import hashlib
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
from setup.install_hermes import managed_script_command


def hermes_env(record):
    return {**os.environ, "HERMES_HOME": record["hermes_home"]}


def hermes_running(record):
    """Ask native process-identity checks; do not guess from PID/argv substrings."""
    command = managed_script_command(
        record["hermes_launcher"], Path(__file__).resolve(), ["--managed-probe"],
        env=hermes_env(record),
    )
    return runtime.json_command(command, env=hermes_env(record))["running"]


def preflight(repo, requested_python=None, *, check_runtime=False):
    previous, record = runtime.read_installation(repo)
    runtime.require_current_installation(record)
    if check_runtime and not (previous / "bin/python").is_file():
        raise ValueError("Broken daemon venv: Python is missing; follow the clean-reinstall instructions")
    info = runtime.probe_python(requested_python or record["base_python"], native=True)
    old_minor = record["python_version"].split(".")[:2]
    if not requested_python and info["python_version"].split(".")[:2] != old_minor:
        raise ValueError("Host Python minor version changed; explicitly select a supported interpreter with --python")
    if info["python_version"] != record["python_version"]:
        print(f"Python drift: {record['python_version']} -> {info['python_version']}")
    home, launcher = runtime.validate_home(record["hermes_home"], record["hermes_launcher"])
    record = {**record, "hermes_home": home, "hermes_launcher": launcher}
    # Configuration parsing runs in a subprocess. The updater itself has no
    # application, native-binding or third-party imports.
    if check_runtime:
        runtime.check_dependencies(previous / "bin/python", record["extras"])
        runtime.app_probe(previous / "bin/python", "config", home=home)
        if home:
            runtime.app_probe(previous / "bin/python", "bridge-config", home=home)
    return previous, record, info


def require_idle(python, *, home=None, check_tasks=True):
    status = runtime.app_probe(python, "idle", home=home)
    if not status["idle"] or (check_tasks and status["tasks_unavailable"]):
        raise ValueError("Calls or phone workers are active/unavailable; finish them before updating")


def wait_ready(python, record, *, daemon, gateway, timeout=90):
    deadline = time.monotonic() + timeout
    while True:
        try:
            if daemon:
                if not runtime.service_state(runtime.DAEMON_UNIT):
                    raise ValueError("Daemon service did not start")
                runtime.app_probe(python, "daemon-live", home=record["hermes_home"])
            if gateway:
                if not runtime.service_state(runtime.GATEWAY_UNIT):
                    raise ValueError("Hermes gateway did not start")
                runtime.app_probe(python, "bridge", home=record["hermes_home"])
            return
        except (ValueError, subprocess.SubprocessError):
            if time.monotonic() >= deadline:
                raise ValueError("Post-update readiness failed; inspect daemon/gateway logs") from None
            time.sleep(2)


def validate_preservation(record, keep_config):
    """Validate existing selections before journals, environments or services change."""
    from setup import management
    pending = ((management.read_state() or {}).get("operation") or {})
    if (pending.get("action") == "update" and "keep_config" in pending
            and pending["keep_config"] != keep_config):
        raise ValueError("Retry the unfinished update with the same --keep-config choice")
    if not keep_config:
        return
    from setup.install_hermes import validate_preserved_config
    from setup.reset import env_values
    selected = str(management.gate._safe(management.state_path()))
    recorded = record.get("management_file")
    if recorded is not None and str(management.gate._safe(recorded)) != selected:
        raise ValueError("Preserved environments must select the recorded management file")
    from setup.config_paths import environment_path
    service_env = environment_path()
    home = record.get("hermes_home")
    homes = [Path(home)] if home is not None else []
    if home is not None:
        profiles = management.gate._safe(Path(home) / "profiles")
        if profiles.exists():
            for profile in profiles.iterdir():
                if not profile.name.startswith(".") and ((profile / "hfp-phone").exists()
                        or (profile / "plugins/hfp-phone").exists() or (profile / "plugins/hfp-call-awareness").exists()):
                    homes.append(management.gate._safe(profile))
    for profile in homes or [None]:
        validate_preserved_config(profile, service_env=service_env)
    environments = [service_env, *(profile / ".env" for profile in homes)]
    for path in environments:
        if env_values(path).get("HFP_MCP_MANAGEMENT_FILE") != selected:
            raise ValueError("Preserved environments must already select this installation's management file")


def patch_plan(record, enabled):
    """Resolve remembered opt-in before any update journals or builds change."""
    from setup import hermes_patch, management
    if enabled and not record.get("hermes_home"):
        raise ValueError("--patch-hermes requires a local Hermes installation")
    try:
        selected = (hermes_patch.plan(record["hermes_home"], record["hermes_launcher"], enable=enabled)
                    if record.get("hermes_home") else None)
    except ValueError as exc:
        raise upgrades.Blocked("hermes_attention", str(exc), "Resolve the Hermes compatibility issue "
                               "and rerun hfp-mcp update --check.") from exc
    pending = ((management.read_state() or {}).get("operation") or {})
    if (pending.get("action") == "update" and "patch_hermes" in pending
            and pending["patch_hermes"] != bool(selected)):
        raise ValueError("Retry the unfinished update with the same --patch-hermes choice")
    return selected


def _cancel_backup(repo, environment, record, state):
    """Only the pre-migration pause is reversible. Reopen through the usual job fences."""
    from setup import lifecycle, management
    pending = state.get("upgrade") or {}
    operation = state.get("operation") or {}
    disabled = state.get("mode") == "disabled" and not operation
    if (pending.get("phase") != "backup" or not state["admissions_closed"]
            or (not disabled and operation.get("action") != "update") or state.get("repo") != str(repo)
            or pending.get("previous_environment") != environment.name):
        raise ValueError("There is no cancellable backup window. Inspect hfp-mcp status.")
    if disabled:
        state.pop("upgrade")
        management.write_state(state)
        return {"state": "cancelled", "message": "Backup window cancelled. Phone service remains disabled."}
    services = operation["previous_services"]
    operation["cancel_backup"] = True
    management.write_state(state)
    if services["gateway"] and not hermes_running(record):
        runtime.run([record["hermes_launcher"], "gateway", "start"], env=hermes_env(record), timeout=120)
    if services["daemon"] and not runtime.service_state(runtime.DAEMON_UNIT):
        runtime.systemctl("start", runtime.DAEMON_UNIT)
    wait_ready(environment / "bin/python", record, daemon=services["daemon"], gateway=services["gateway"])
    if record["hermes_home"]:
        lifecycle.finish_update(repo, record)
    else:
        management.finish_installation(repo)
    return {"state": "cancelled", "message": "Backup window cancelled. Previous service selection restored."}


def _inspect(repo, record, saved, manifest, *, keep_config, remote=False):
    from setup import migration_runner as runner
    from setup.install_hermes import require_current_plugin
    report = upgrades.plan(record, saved, manifest, keep_config=keep_config)
    if saved.get("repo", str(repo)) != str(repo) or saved.get("mode") in {"uninstalled", "not-installed"}:
        raise ValueError("This checkout does not own an active installation.")
    operation = saved.get("operation") or {}
    if operation and operation.get("action") != "update":
        raise ValueError("Finish the current lifecycle operation before updating.")
    if operation.get("cancel_backup"):
        raise ValueError("Finish cancelling the backup window with hfp-mcp update --cancel-backup.")
    pending = saved.get("upgrade")
    if pending and pending["phase"] != "preparing" and not saved["admissions_closed"]:
        raise ValueError("An unfinished migration requires closed admission. Inspect management state.")
    if pending:
        runner.check_pin(pending, {"source": runner.source_identity(repo)})
        if pending["phase"] != "publishing":
            runner.check_pin(pending, {"previous_environment": runtime.read_installation(repo)[0].name})
    if remote:
        # Remote metadata is data only. Never import unselected migration code.
        manual = [step for step in report["steps"] if step["kind"] == "manual"]
        if manual:
            report.update(state="manual", next_action=" ".join(step["instructions"] for step in manual)
                          + " Then run hfp-mcp update to select the checkout and verify before migrating.")
        return report, None, []
    context, handlers = runner.prepare(repo, record, manifest, report, pending)
    if context and (not pending or pending["phase"] in ("preparing", "backup")):
        environment, _ = runtime.read_installation(repo)
        paths = runtime.app_probe(environment / "bin/python", "migration-paths", home=record["hermes_home"])
        if paths.get("standard") is not True:
            raise ValueError("Custom HFP storage paths require manual review before migration.")
    homes = context.profiles if context else ([Path(record["hermes_home"])] if record["hermes_home"] else [])
    for home in homes:
        plugin = require_current_plugin(home, prepared_daemon=True)
        if plugin is not None:
            levels = {report["from_level"]}
            if pending and pending["phase"] == "publishing":
                levels.add(report["target_level"])
            if upgrades.level_of(plugin, manifest) not in levels:
                raise ValueError("Daemon and plugin migration receipts disagree. Restore matching records.")
    return report, context, handlers


def _candidate(repo, info, record, pending):
    """Reuse the tested build across the operator pause to avoid a second offline install."""
    from setup import management
    if pending and pending["phase"] == "backup":
        name = pending.get("candidate", "")
        if isinstance(name, str) and name.startswith(".venv-") and Path(name).name == name:
            candidate = repo / name
            receipt = management.gate._safe(candidate / runtime.RECORD)
            if receipt.is_file():
                raw = receipt.read_bytes()
                if hashlib.sha256(raw).hexdigest() == pending.get("candidate_digest"):
                    saved = json.loads(raw)
                    wheels = list((candidate / "wheels").glob("hfp_mcp-*.whl"))
                    if (all(saved.get(key) == value for key, value in info.items()) and len(wheels) == 1
                            and hashlib.sha256(wheels[0].read_bytes()).hexdigest() == saved["wheel_sha256"]):
                        python = candidate / "bin/python"
                        runtime.check_dependencies(python, record["extras"])
                        runtime.smoke_environment(python, gemini="gemini-live" in record["extras"])
                        return candidate
    return runtime.build_environment(repo, info, record["extras"], record["hermes_home"], record["hermes_launcher"])


def perform_update(repo, *, python=None, check=False, inherited_lock_fd=None, keep_config=False,
                   patch_hermes=False, prepare_backup=False, backup_confirmed=None,
                   cancel_backup=False, preview_source=None):
    from setup import management, lifecycle, migration_runner as runner
    # Refuse the boundary before even creating an update lock. Re-read under custody.
    runtime.require_current_installation(runtime.read_installation(repo)[1])
    if check:
        previous, record, info = preflight(repo, python, check_runtime=True)
        validate_preservation(record, keep_config)
        saved = management.read_state() or {}
        remote = bool(preview_source and preview_source["target"] != preview_source["head"])
        manifest = (upgrades.parse_manifest(preview_source["manifest"]) if preview_source
                    else upgrades.local_manifest(repo))
        report, _, _ = _inspect(repo, record, saved, manifest, keep_config=keep_config, remote=remote)
        try:
            selected_patch = patch_plan(record, patch_hermes)
        except ValueError as exc:
            if remote:
                raise upgrades.Blocked("hermes_attention", "Local Hermes verification needs the target checkout.",
                                       "Fast-forward the checkout and repeat hfp-mcp update --check.") from exc
            raise
        if selected_patch:
            report["hermes_patch"] = "verification_pending"
            action = selected_patch.get("action")
            if action:
                report["hermes_action"] = action
            if action == "verify-upstream":
                print("Hermes supplies a native identity interface. The update will verify it without patching.")
            elif action in ("apply", "resume"):
                print("The Hermes patch fits this checkout. The update will test it before writing and before restart.")
            else:
                print("The update will verify the selected Hermes identity interface before restart.")
        if preview_source:
            report["target_commit"] = preview_source["target"]
        return report
    with runtime.update_lock(repo, inherited_fd=inherited_lock_fd):
        saved_mode = management.read_state() or {}
        if cancel_backup:
            return _cancel_backup(repo, *runtime.read_installation(repo), saved_mode)
        previous, record, info = preflight(repo, python)
        validate_preservation(record, keep_config)
        selected_patch = patch_plan(record, patch_hermes)
        manifest = upgrades.local_manifest(repo)
        report, context, handlers = _inspect(repo, record, saved_mode, manifest, keep_config=keep_config)
        pending = saved_mode.get("upgrade")
        pin = runner.pin(repo, record, manifest, report, context, keep_config=keep_config,
                         patch_hermes=bool(selected_patch), python=info["base_python"])
        runner.check_pin(pending, pin)
        if prepare_backup and report["state"] not in ("backup_required", "awaiting_backup"):
            raise ValueError("No backup is required. Run hfp-mcp update --check.")
        if backup_confirmed is not None:
            runner.confirm(context, pending or {}, backup_confirmed)
            report.pop("operation_id", None)
            report.pop("backup_paths", None)
        elif report["state"] in ("backup_required", "awaiting_backup") and not prepare_backup:
            return report
        daemon_active = runtime.service_state(runtime.DAEMON_UNIT)
        gateway_active = bool(record["hermes_home"]) and runtime.service_state(runtime.GATEWAY_UNIT)
        management.validate_launcher(repo)
        if saved_mode and saved_mode["mode"] == "disabled" and daemon_active:
            raise ValueError("Disabled HFP still has a running daemon; complete disable before updating")
        prior_services = ((saved_mode or {}).get("operation") or {}).get("previous_services") or {}
        if not isinstance(prior_services, dict) or any(type(value) is not bool for value in prior_services.values()):
            raise ValueError("Saved update service activity is invalid; inspect management state before retrying")
        restart_daemon = prior_services.get("daemon", daemon_active) and (saved_mode or {}).get("mode", "enabled") == "enabled"
        restart_gateway = bool(record["hermes_home"]) and prior_services.get("gateway", gateway_active)
        if record["hermes_home"]:
            running = hermes_running(record)
            if running and not gateway_active:
                raise ValueError("A foreground/custom gateway is running; stop it manually before updating")
        if context:
            for home in context.profiles[1:]:
                if lifecycle.gateway_running(home, record["hermes_launcher"]):
                    raise ValueError("Stop secondary Hermes profile gateways before migration.")
        if daemon_active:
            require_idle(previous / "bin/python", home=record["hermes_home"], check_tasks=gateway_active)
        if backup_confirmed and (daemon_active or gateway_active):
            raise ValueError("A writer restarted. Prepare a new backup window when idle.")
        prepared = management.prepare_installation(repo, record)
        prepared["operation"].setdefault("previous_services", {"daemon": daemon_active, "gateway": gateway_active})
        prepared["operation"]["keep_config"] = keep_config
        prepared["operation"]["patch_hermes"] = bool(selected_patch)
        if not pending:
            prepared["upgrade"] = dict(pin, phase="preparing", previous_environment=previous.name, completed=[])
        management.write_state(prepared)
        operation_id = prepared["operation"]["id"]
        print("Preparing replacement environment; current services remain selected.", flush=True)
        try:
            candidate = _candidate(repo, info, record, pending)
            candidate_record = json.loads((candidate / runtime.RECORD).read_text())
            if (candidate_record["build_identity"]["content_digest"] != pin["source"]["digest"]
                    or any(candidate_record.get(k) != v for k, v in pin["target"].items())):
                raise ValueError("The candidate differs from the inspected source. Restore the original checkout.")
            changes_config = any(step["scope"] == "config" for step in report["steps"])
            if not changes_config:
                runtime.app_probe(candidate / "bin/python", "config", home=record["hermes_home"])
                if gateway_active:
                    runtime.app_probe(candidate / "bin/python", "bridge-config", home=record["hermes_home"])
        except BaseException:
            state = management.read_state()
            if not pending:
                # No writer ran. Keep option/restart intent but allow a corrected target.
                state.pop("upgrade", None)
            state["operation"] = {**state["operation"], "phase": "preparation-failed"}
            management.write_state(state)  # Keep the pre-cutover admission state unchanged.
            raise
        gateway_stopped = False
        cutover = False
        try:
            if daemon_active:
                require_idle(previous / "bin/python", home=record["hermes_home"], check_tasks=gateway_active)
            if not pending or pending["phase"] == "preparing":
                if record["hermes_home"]:
                    lifecycle.pause_for_update(repo, record)
                else:
                    with management.gate.exclusive_admission():
                        if daemon_active:
                            require_idle(previous / "bin/python", check_tasks=False)
                        management.close_installation(repo)
            if gateway_active:
                # No --yes/--interrupt: native Hermes refuses active work.
                runtime.run([record["hermes_launcher"], "gateway", "stop"], env=hermes_env(record), timeout=120)
                gateway_stopped = True
                if hermes_running(record) or runtime.service_state(runtime.GATEWAY_UNIT):
                    raise ValueError("Hermes gateway is still running; stop it before updating")
            if daemon_active:
                require_idle(previous / "bin/python", home=record["hermes_home"], check_tasks=False)
            cutover = True
            if daemon_active:
                runtime.systemctl("stop", runtime.DAEMON_UNIT)
            if record["hermes_home"]:
                lifecycle.verify_update_quiescent(repo, record)
            runner.check_pin(pin, {"source": runner.source_identity(repo)})
            if context:
                if runner.inventory(repo, record) != context:
                    raise ValueError("The set of migration profiles changed during shutdown.")
                if prepare_backup:
                    return runner.start_window(context, record, report, candidate)
                runner.require_quiet(context, record)
            runner.execute(context, handlers, backup_confirmed=backup_confirmed)
            if not keep_config:
                management.sync_management_environment(repo)
            if changes_config:
                runtime.app_probe(candidate / "bin/python", "config", home=record["hermes_home"])
                if restart_gateway:
                    runtime.app_probe(candidate / "bin/python", "bridge-config", home=record["hermes_home"])
            if record["hermes_home"]:
                profiles = context.profiles if context else [Path(record["hermes_home"])]
                for profile in profiles:
                    runtime.run([
                        info["base_python"], "-B", repo / "setup/install_hermes.py",
                        "--home", str(profile), "--hermes", record["hermes_launcher"],
                        "--daemon-record", candidate / runtime.RECORD,
                        *(["--keep-config"] if keep_config else []),
                    ], env={**hermes_env(record), "HERMES_HOME": str(profile)}, timeout=1800)
                # New source can add portable dependencies. PM must publish
                # those before source compatibility checks import the package.
                if selected_patch:
                    from setup import hermes_patch as patch_manager
                    selected_patch = patch_manager.apply_and_verify(repo, selected_patch)
                else:
                    runtime.run([
                        info["base_python"], "-B", repo / "scripts/check_hermes.py",
                        "--hermes", record["hermes_launcher"],
                    ], env=hermes_env(record), timeout=150)
            runtime.activate(repo, candidate)
            if selected_patch:
                patch_manager.verify_current(selected_patch)
            if restart_gateway:
                runtime.run([record["hermes_launcher"], "gateway", "start"], env=hermes_env(record), timeout=120)
            if restart_daemon:
                runtime.systemctl("start", runtime.DAEMON_UNIT)
            wait_ready(candidate / "bin/python", record, daemon=restart_daemon, gateway=restart_gateway)
            management.publish_launcher(repo)
            if record["hermes_home"]:
                lifecycle.finish_update(repo, record)
            else:
                management.finish_installation(repo)
        except BaseException:
            observed = management.read_state() or {}
            completion = observed.get("last_operation") or {}
            if operation_id and completion.get("id") == operation_id and completion.get("action") == "update" and completion.get("complete"):
                print("Update completion was confirmed from its durable journal; services remain running.")
                return dict(report, state="complete", next_action=None)
            # Paused jobs and closed admission survive failure for an explicit
            # retry; never resume uncertain schedules from an old generation.
            management.finish_installation(repo, success=False)
            if cutover:
                # PM owns its own publication recovery. We do not attempt to roll
                # back a gateway/plugin/daemon/database combination automatically.
                for unit, affected in ((runtime.DAEMON_UNIT, restart_daemon),
                                       (runtime.GATEWAY_UNIT, restart_gateway)):
                    if affected:
                        try:
                            result = subprocess.run(["systemctl", "--user", "stop", unit], check=False, timeout=120)
                            if result.returncode:
                                print(f"Could not stop {unit}; stop it manually before recovery.", file=sys.stderr)
                        except (OSError, subprocess.SubprocessError):
                            print(f"Could not stop {unit}; stop it manually before recovery.", file=sys.stderr)
                print(f"Cutover failed; affected services are stopped. Previous environment: {previous}. "
                      f"Candidate: {candidate}. See docs/maintenance.md for recovery.", file=sys.stderr)
            elif gateway_stopped:
                try:
                    runtime.run([record["hermes_launcher"], "gateway", "start"], env=hermes_env(record), timeout=120)
                except (OSError, subprocess.SubprocessError):
                    print("Could not restart the unchanged Hermes gateway; start it manually.", file=sys.stderr)
            raise
        print(f"Update complete: {candidate.name}. Previous environment retained: {previous.name}.")
        if not restart_daemon or (record["hermes_home"] and not restart_gateway):
            print("Previously stopped services remain stopped; live checks cover only restarted services.")
        return dict(report, state="complete", next_action=None, target_commit=candidate_record.get("git_commit"),
                    target_dirty=candidate_record.get("git_dirty"))


def main():
    if sys.argv[1:] == ["--managed-probe"]:
        from gateway.status import live_gateway_pid_for_home
        home = Path(os.environ["HERMES_HOME"])
        print(json.dumps({"running": live_gateway_pid_for_home(home) is not None}))
        return
    from setup.cli import main as host_main
    raise SystemExit(host_main(["update", *sys.argv[1:]]))


if __name__ == "__main__":
    main()
