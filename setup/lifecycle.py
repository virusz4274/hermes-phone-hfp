"""User-owned HFP lifecycle coordination over native Hermes and fixed host operations."""
from __future__ import annotations

import argparse
from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import uuid

sys.dont_write_bytecode = True
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from setup import host_lifecycle, management, reset, runtime
from setup.install_hermes import managed_script_command


def native_call(repo, home, launcher, action, payload):
    """Only native services need Hermes Python; the host needs stdlib alone."""
    env = {**os.environ, "HERMES_HOME": str(home), "HERMES_DISABLE_LAZY_INSTALLS": "1",
           "PYTHONDONTWRITEBYTECODE": "1", "HFP_MCP_MANAGEMENT_FILE": str(management.state_path())}
    with tempfile.TemporaryDirectory(prefix="hfp-lifecycle-") as directory:
        path = Path(directory) / "request.json"
        path.write_text(json.dumps(payload))
        path.chmod(0o600)
        command = managed_script_command(launcher, Path(repo) / "setup/native_lifecycle.py",
                                         ["--action", action, "--payload", str(path)], env=env)
        response = subprocess.run(command, env=env, capture_output=True, text=True, timeout=300)
        if response.returncode:
            raise ValueError(f"Native phone {action} refused (exit {response.returncode}); "
                             "finish active work or inspect ownership before retrying")
        try:
            return json.loads(response.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise ValueError(f"Native phone {action} result could not be verified") from None


def host_operation(repo, action):
    command = ["/usr/bin/python3", "-I", "-B", str(Path(repo) / "setup/host_lifecycle.py"),
               "--repo", str(repo), "--uid", str(os.getuid()), "--action", action]
    if os.geteuid() != 0:
        command = ["sudo", *([] if sys.stdin.isatty() else ["-n"]), "--", *command]
    result = subprocess.run(command, capture_output=True, text=True, timeout=90)
    if result.returncode:
        # Only the helper's deliberate safe refusal is relayed, never arbitrary sudo/native output.
        safe = next((line for line in result.stderr.splitlines()
                     if line.startswith("Host ownership operation refused:")), None)
        raise ValueError(safe or "Host audio change needs administrator access or ownership review; "
                         "run this command in a terminal and retry")
    try:
        return json.loads(result.stdout)
    except ValueError:
        raise ValueError("Host ownership result could not be verified") from None


def user_audio_paths():
    base = Path.home() / ".config/wireplumber"
    return [base / "wireplumber.conf.d/90-hfp-mcp.conf", base / "bluetooth.lua.d/90-hfp-mcp.lua"]


def check_user_audio():
    result = []
    for path in user_audio_paths():
        reset.safe_path(path)
        if path.exists():
            if path.read_bytes() not in host_lifecycle.KNOWN_WP:
                raise ValueError("An edited user HFP audio override needs manual review before changing ownership")
            result.append({"path": str(path), "identity": reset.identity(path)})
    return result


def prepare_user_audio():
    for item in check_user_audio():
        reset.remove_path(item)


def restart_audio():
    if runtime.service_state("wireplumber.service"):
        runtime.systemctl("restart", "wireplumber.service")


def release_audio(repo, action="release"):
    check_user_audio()
    result = host_operation(repo, action)
    prepare_user_audio()
    restart_audio()
    return result


def _record(repo):
    try:
        return runtime.read_installation(repo)[1]
    except ValueError:
        return {}


def installation_state(repo, home=None, launcher=None):
    repo = reset.safe_path(repo)
    state = management.read_state()
    record = _record(repo)
    if state and state.get("repo") and Path(state["repo"]).absolute() != repo:
        raise ValueError("Another checkout owns HFP management; restore it or reinstall explicitly")
    selected_home = home or (state or {}).get("hermes_home") or record.get("hermes_home")
    if selected_home is None and state is None and not record:
        candidate = Path(os.environ.get("HERMES_HOME", "~/.hermes")).expanduser()
        if (candidate / "config.yaml").is_file():
            selected_home = candidate
    selected_launcher = launcher or (state or {}).get("hermes_launcher") or record.get("hermes_launcher") or "hermes"
    if state is None:
        active = runtime.service_state(runtime.DAEMON_UNIT)
        enabled = subprocess.run(["systemctl", "--user", "is-enabled", "--quiet", runtime.DAEMON_UNIT],
                                 capture_output=True, timeout=5).returncode == 0
        state = {"format": 1, "mode": "enabled" if active or enabled else "disabled",
                 "admissions_closed": False if active or enabled else True, "repo": str(repo),
                 "operation": None, "paused_profiles": []}
    if type(record.get("installation_epoch")) is int and record["installation_epoch"] == runtime.INSTALLATION_EPOCH:
        state = {**state, "installation_epoch": runtime.INSTALLATION_EPOCH}
    return repo, {**state, "hermes_home": str(Path(selected_home).expanduser()) if selected_home is not None else None,
                  "hermes_launcher": str(selected_launcher)}


def inventory(repo, state, *, keep_config=False):
    plan = reset.discover(repo, Path(state["hermes_home"]) if state["hermes_home"] is not None else None,
                          keep_config=keep_config)
    for index, info in enumerate(plan["profiles"]):
        plan["profiles"][index] = native_call(repo, info["home"], state["hermes_launcher"], "inventory", info)
    if any(info.get("active") for info in plan["profiles"]):
        raise ValueError("Phone calls, tasks or workers remain active; finish them before changing HFP")
    if runtime.service_state(runtime.DAEMON_UNIT):
        reset.daemon_idle(plan["daemon_values"])
    else:
        reset.daemon_absent(plan["daemon_values"])
    check_user_audio()
    host = host_lifecycle.inspect_host()
    if host.get("state") == "unknown" or (host.get("owner_uid") is not None and host["owner_uid"] != os.getuid()):
        raise ValueError("Host audio ownership is unknown or belongs to another service user")
    return plan


def gateway_running(home, launcher):
    from setup.update import hermes_running
    return hermes_running({"hermes_home": str(home), "hermes_launcher": launcher})


def gateway_action(home, launcher, action):
    env = {**os.environ, "HERMES_HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1"}
    runtime.run([launcher, "gateway", action], env=env, timeout=120)
    if action == "stop" and gateway_running(home, launcher):
        raise ValueError("Hermes gateway did not stop; cleanup refused")


def _phase(state, phase, **fields):
    state["operation"].update(phase=phase, **fields)
    management.write_state(state)


def _snapshot_env(plan):
    base = Path.home() / ".config/hfp-mcp/retained-profiles"
    for info in plan["profiles"]:
        path = Path(info["home"]) / ".env"
        values = reset.env_values(path)
        if not values:
            continue
        reset.safe_path(base)
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = base / (hashlib.sha256(info["home"].encode()).hexdigest() + ".json")
        reset.safe_path(target)
        reset.atomic_text(target, json.dumps({"home": info["home"], "values": values}) + "\n")


def restore_retained_env(home):
    home = reset.safe_path(Path(home).expanduser().absolute())
    base = Path.home() / ".config/hfp-mcp/retained-profiles"
    target = base / (hashlib.sha256(str(home).encode()).hexdigest() + ".json")
    if not target.exists():
        return
    data = json.loads(reset.safe_path(target).read_text())
    if data.get("home") != str(home) or not isinstance(data.get("values"), dict):
        raise ValueError("Retained HFP profile settings are invalid")
    path = reset.safe_path(home / ".env")
    current = reset.env_values(path)
    content = path.read_text() if path.exists() else ""
    additions = []
    for key, value in data["values"].items():
        if not re_env_key(key) or not isinstance(value, str):
            raise ValueError("Retained HFP settings contain an unsupported assignment")
        if key in current and current[key] != value:
            raise ValueError("Current and retained HFP settings conflict; review them before installation")
        if key not in current:
            additions.append(key + "=" + shlex.quote(value) + "\n")
    if additions:
        if content and not content.endswith("\n"):
            content += "\n"
        reset.atomic_text(path, content + "".join(additions))
    target.unlink()


def re_env_key(key):
    import re
    return isinstance(key, str) and re.fullmatch(r"HFP_[A-Za-z_0-9]+", key) is not None


def _keep_data(path, plan):
    path = Path(path)
    config = Path.home() / ".config"
    state_root = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state")))
    kept = {config / "hfp-mcp", config / "hfp-mcp.env", state_root / "hfp-mcp"}
    kept.update(Path(info["home"]) / name for info in plan["profiles"] for name in ("hfp-phone", "hfp-phone-backups"))
    return path in kept


def remove_retained_installation(repo, state, plan):
    launcher = state["hermes_launcher"]
    _snapshot_env(plan)
    for info in plan["profiles"]:
        gateway_action(info["home"], launcher, "stop")
    from setup import hermes_patch
    for info in plan["profiles"]:
        hermes_patch.remove(repo, info["home"], launcher)
    _phase(state, "retiring")
    for info in plan["profiles"]:
        native_call(repo, info["home"], launcher, "retire", {**info, "operation_id": state["operation"]["id"]})
    _phase(state, "removing-plugin")
    for info in plan["profiles"]:
        fresh = reset.profile_inventory(Path(info["home"]))
        observed = reset.managed(launcher, info["home"], "inventory", fresh)
        reset.managed(launcher, info["home"], "remove-plugins", observed)
    _phase(state, "removing-installation")
    for item in plan["env_files"]:
        reset.strip_env(Path(item["path"]))
    for item in plan["paths"]:
        if not _keep_data(item["path"], plan):
            reset.remove_path(item)
    runtime.run(["systemctl", "--user", "daemon-reload"], timeout=30)


def _finish(state, mode, **fields):
    completed = state.get("operation") or {}
    state.update(mode=mode, admissions_closed=mode != "enabled", operation=None,
                 last_operation={"id": completed.get("id"), "action": completed.get("action"), "complete": True}, **fields)
    management.write_state(state)
    return state


def _operation_allowed(state, action):
    existing = state.get("operation") or {}
    if existing and existing.get("action") != action:
        if action in {"disable", "reset", "uninstall"} and existing.get("action") in {
                "install", "update", "enable", "disable", "restart"}:
            return
        raise ValueError("Another HFP operation is unfinished; finish that operation before continuing")


def _disable_recovery(state, plan):
    """Keep original pause markers when stopping an unfinished operation."""
    old = state.get("operation") or {}
    if old.get("action") not in {"install", "update", "enable", "restart"}:
        return
    operation_id = old.get("id") or uuid.uuid4().hex
    groups = {p["home"]: p for p in old.get("pause_prepared", [])}
    for result in old.get("pause_results", []):
        if result["home"] not in groups:
            groups[result["home"]] = result
    prepared = []
    for info in plan["profiles"]:
        previous = groups.get(info["home"], {})
        # Original snapshots win: an intervening edit must be held for review.
        jobs = {job["id"]: job for job in info["pause_candidates"]}
        jobs.update({job["id"]: job for job in previous.get("jobs", [])})
        prepared.append({**info, "operation_id": operation_id, "jobs": list(jobs.values())})
    state["operation"] = {**old, "id": operation_id, "interrupted_action": old["action"],
                          "action": "disable", "phase": "closing", "purge": False, "keep_config": False,
                          "patch_hermes": False,
                          "pause_prepared": prepared}


def _validate_action(repo, state, action, *, purge=False, keep_config=False):
    if state.get("upgrade") and (action in {"enable", "restart"} or keep_config):
        raise ValueError("Finish the pending upgrade before enabling, restarting or keeping configuration.")
    if keep_config and action != "reset":
        raise ValueError("--keep-config is supported only for reset")
    existing = state.get("operation") or {}
    if existing:
        operation_id = existing.get("id") if isinstance(existing, dict) else None
        pending_action = existing.get("action") if isinstance(existing, dict) else None
        if (not isinstance(operation_id, str) or not operation_id or len(operation_id) > 200
                or any(character.isspace() for character in operation_id)
                or not isinstance(pending_action, str)
                or pending_action not in {"install", "update", "enable", "disable", "restart", "reset", "uninstall"}):
            raise ValueError("The unfinished HFP operation has invalid metadata; inspect its management state before retrying")
    _operation_allowed(state, action)
    if existing.get("action") == action and existing.get("purge", False) != purge:
        raise ValueError("Retry the unfinished operation with the same --purge choice")
    if existing.get("action") == action and existing.get("keep_config", False) != keep_config:
        raise ValueError("Retry the unfinished operation with the same --keep-config choice")
    if action in {"enable", "restart"}:
        if state["mode"] in {"not-installed", "uninstalled"}:
            raise ValueError("HFP is not installed; run hfp-mcp install first")
        runtime.read_installation(repo)
    if action == "restart" and state["mode"] != "enabled":
        raise ValueError("HFP is disabled; use hfp-mcp enable instead of restart")


def perform(repo, action, *, check=False, purge=False, keep_config=False, home=None, launcher=None):
    if action not in {"enable", "disable", "restart", "reset", "uninstall"}:
        raise ValueError("Unsupported lifecycle command")
    if os.geteuid() == 0:
        raise ValueError("Run hfp-mcp as the service user; only fixed host changes use sudo")
    repo, state = installation_state(repo, home, launcher)
    _validate_action(repo, state, action, purge=purge, keep_config=keep_config)
    plan = inventory(repo, state, keep_config=keep_config)
    if check:
        print(f"HFP {action} preview: {len(plan['profiles'])} local profile(s), "
              f"{sum(len(info['jobs']) for info in plan['profiles'])} owned native job(s).")
        if action == "uninstall":
            print("Cancel future phone work; " + ("delete saved HFP data." if purge else "keep saved HFP configuration, credentials and history."))
        if action in {"reset", "uninstall", "disable"}:
            print("Restore normal Bluetooth audio; preserve pairing and shared packages.")
        if keep_config:
            print("Keep existing environment, routing and credentials; delete HFP history/state and owned native work.")
        return {"action": action, "preview": True, "profiles": len(plan["profiles"]), "keep_config": keep_config}
    with runtime.update_lock(repo):
        # An update may have completed while this command waited for its lock.
        repo, state = installation_state(repo, home, launcher)
        _validate_action(repo, state, action, purge=purge, keep_config=keep_config)
        # Freeze admission only for the short state transition; durable closed
        # state then protects the long native/host operations without lock inheritance.
        with management.gate.exclusive_admission():
            plan = inventory(repo, state, keep_config=keep_config)
            if action == "disable":
                _disable_recovery(state, plan)
            existing = state.get("operation") or {}
            interrupted = None
            if existing and action in {"reset", "uninstall"} and existing.get("action") != action:
                # Fresh ownership/idle checks above allow explicit removal to
                # recover even when a changed old job can no longer be paused.
                interrupted, existing = existing, {}
            if not existing:
                state["operation"] = {"id": uuid.uuid4().hex, "action": action, "phase": "closing",
                                      "purge": purge, "keep_config": keep_config, "previous_mode": state["mode"],
                                      "previous_gateways": [], "pause_prepared": []}
                if interrupted:
                    state["operation"]["interrupted_operation"] = interrupted
            elif existing.get("purge", False) != purge:
                raise ValueError("Retry the unfinished operation with the same --purge choice")
            elif existing.get("keep_config", False) != keep_config:
                raise ValueError("Retry the unfinished operation with the same --keep-config choice")
            state["admissions_closed"] = True
            management.write_state(state)
        op = state["operation"]
        try:
            if action == "enable":
                _phase(state, "validating")
                _, record = runtime.read_installation(repo)
                runtime.app_probe(repo / ".venv/bin/python", "config", home=state["hermes_home"])
                _phase(state, "claiming-audio")
                host_operation(repo, "enable")
                prepare_user_audio()
                restart_audio()
                _phase(state, "starting")
                runtime.systemctl("enable", runtime.DAEMON_UNIT)
                runtime.systemctl("start", runtime.DAEMON_UNIT)
                from setup.update import wait_ready
                wait_ready(repo / ".venv/bin/python", record, daemon=True, gateway=False)
                _phase(state, "resuming")
                final = {**state, "mode": "enabled", "admissions_closed": False, "operation": None,
                         "last_operation": {"id": op["id"], "action": action, "complete": True}}
                profiles = []
                for paused in state.get("paused_profiles", []):
                    info = next((p for p in plan["profiles"] if p["home"] == paused["home"]), None)
                    if info is not None:
                        profiles.append({**info, **paused, "inventory": info})
                if state["hermes_home"] is not None:
                    result = native_call(repo, state["hermes_home"], state["hermes_launcher"], "resume_batch",
                                         {"profiles": profiles, "commit_state": final})
                else:
                    management.write_state(final)
                    result = {"profiles": [], "committed": True}
                state = management.read_state()
                print(f"HFP enabled; {sum(len(p.get('resumed', [])) for p in result.get('profiles', []))} native job(s) resumed. "
                      "Held jobs require explicit review; liveness does not establish call readiness.")
                return result
            if action == "restart":
                _phase(state, "restarting")
                runtime.systemctl("restart", runtime.DAEMON_UNIT)
                from setup.update import wait_ready
                wait_ready(repo / ".venv/bin/python", _record(repo), daemon=True, gateway=False)
                return _finish(state, "enabled")
            if action == "disable":
                _phase(state, "pausing")
                if not op.get("pause_prepared"):
                    op["pause_prepared"] = [{**info, "operation_id": op["id"], "jobs": info["pause_candidates"]}
                                            for info in plan["profiles"]]
                    management.write_state(state)
                paused_profiles = []
                for prepared in op["pause_prepared"]:
                    paused = native_call(repo, prepared["home"], state["hermes_launcher"], "pause", prepared)
                    paused_profiles.append(paused)
                    op["pause_results"] = paused_profiles
                    management.write_state(state)
                    if paused.get("held"):
                        raise ValueError("A phone job changed during disable; inspect the pending operation before retrying")
                _phase(state, "stopping")
                if Path(plan["unit"]).exists() or runtime.service_state(runtime.DAEMON_UNIT):
                    runtime.systemctl("disable", runtime.DAEMON_UNIT)
                    runtime.systemctl("stop", runtime.DAEMON_UNIT)
                reset.daemon_absent(plan["daemon_values"])
                _phase(state, "restoring-audio")
                release_audio(repo)
                # A repeated disable must retain the snapshots of its first successful pause.
                retained = state.get("paused_profiles", [])
                by_home = {(p["home"], p["operation_id"]): p for p in retained}
                for paused in paused_profiles:
                    if paused.get("jobs") or any(paused.get(key) for key in (
                            "held_task_reports", "held_report_attempts", "held_workflows")):
                        by_home[(paused["home"], paused["operation_id"])] = paused
                _finish(state, "disabled", paused_profiles=list(by_home.values()))
                print("HFP disabled. Normal audio configuration restored; saved data is retained.")
                return {"mode": "disabled", "paused_profiles": list(by_home.values())}
            # Cleanup must restore audio before deleting any plugin or ownership ledger.
            if not op.get("previous_gateways"):
                op["previous_gateways"] = [info["home"] for info in plan["profiles"]
                                           if gateway_running(info["home"], state["hermes_launcher"])]
                management.write_state(state)
            if action == "reset" or purge:
                def before_cleanup():
                    _phase(state, "restoring-audio")
                    release_audio(repo, "remove" if action == "uninstall" else "release")
                    _phase(state, "native-cleanup")
                reset.perform_reset(repo, Path(state["hermes_home"]) if state["hermes_home"] is not None else None,
                                    state["hermes_launcher"], apply=True, keep_config=keep_config,
                                    _lock_held=True, _before_cleanup=before_cleanup)
            else:
                _phase(state, "stopping")
                if Path(plan["unit"]).exists() or runtime.service_state(runtime.DAEMON_UNIT):
                    runtime.systemctl("disable", runtime.DAEMON_UNIT)
                    runtime.systemctl("stop", runtime.DAEMON_UNIT)
                reset.daemon_absent(plan["daemon_values"])
                _phase(state, "restoring-audio")
                release_audio(repo, "remove")
                remove_retained_installation(repo, state, plan)
            _phase(state, "restoring-gateways")
            for profile in op["previous_gateways"]:
                gateway_action(profile, state["hermes_launcher"], "start")
            state.pop("upgrade", None)
            _finish(state, "not-installed" if action == "reset" else "uninstalled", paused_profiles=[])
            if action == "uninstall":
                management.remove_launcher(repo)
                if purge:
                    path = management.state_path()
                    path.unlink(missing_ok=True)
                    (path.parent / "admission.lock").unlink(missing_ok=True)
                    try:
                        path.parent.rmdir()
                    except OSError:
                        pass
            print("HFP reset complete; use hfp-mcp install to reinstall." if action == "reset" else
                  "HFP uninstalled; normal audio restored. " + ("Saved HFP data was purged." if purge else "Saved HFP data was retained."))
            return {"mode": "not-installed" if action == "reset" else "uninstalled",
                    "purged": action == "reset" or purge, "keep_config": keep_config}
        except BaseException:
            # If a resume response was lost after its atomic commit, never undo
            # already-enabled work or force-stop a potentially admitted call.
            observed = management.read_state()
            last = (observed or {}).get("last_operation") or {}
            if action == "enable" and last.get("id") == op["id"] and last.get("complete"):
                print("HFP enable completion was confirmed from its durable journal.")
                return {"mode": "enabled", "recovered": True}
            state["admissions_closed"] = True
            state["operation"] = {**op, "failed": True}
            management.write_state(state)
            # Enabling/restarting failed before admission reopened: release the
            # daemon's live profile, retaining evidence and host ownership for retry.
            if action in {"enable", "restart"}:
                try:
                    runtime.systemctl("stop", runtime.DAEMON_UNIT)
                except (OSError, subprocess.SubprocessError):
                    pass
            raise


def pause_for_update(repo, record):
    """Called under the updater's lock immediately before its guarded cutover."""
    repo, state = installation_state(repo, record.get("hermes_home"), record.get("hermes_launcher"))
    with management.gate.exclusive_admission():
        # Drain standalone writers even if call admission was already disabled.
        if state["mode"] != "enabled":
            return state
        plan = inventory(repo, state)
        operation = state.get("operation") or {"action": "update"}
        operation.setdefault("id", uuid.uuid4().hex)
        operation["phase"] = "pausing"
        operation.setdefault("pause_prepared", [{**info, "operation_id": operation["id"], "jobs": info["pause_candidates"]}
                                                for info in plan["profiles"]])
        state.update(operation=operation, admissions_closed=True)
        management.write_state(state)
    results = []
    for prepared in operation["pause_prepared"]:
        observed = native_call(repo, prepared["home"], state["hermes_launcher"], "pause", prepared)
        results.append(observed)
        operation["pause_results"] = results
        management.write_state(state)
        if observed.get("held"):
            raise ValueError("A phone job changed while preparing update; inspect it before retrying")
    return state


def verify_update_quiescent(repo, record):
    repo, state = installation_state(repo, record.get("hermes_home"), record.get("hermes_launcher"))
    plan = inventory(repo, state)
    for info in plan["profiles"]:
        if info.get("pause_candidates"):
            raise ValueError("New phone work appeared during update shutdown; inspect it before retrying")
    return state


def finish_update(repo, record):
    """Open admission and resumed schedules in one native fenced commit."""
    repo, state = installation_state(repo, record.get("hermes_home"), record.get("hermes_launcher"))
    if state["mode"] != "enabled":
        return management.finish_installation(repo)
    op = state.get("operation") or {}
    profiles = []
    for paused in op.get("pause_results", []):
        info = reset.profile_inventory(Path(paused["home"]))
        profiles.append({**info, **paused, "inventory": info})
    final = {**management.commit_upgrade(state), "admissions_closed": False, "operation": None,
             "last_operation": {"id": op.get("id"), "action": "update", "complete": True}}
    if state.get("hermes_home"):
        return native_call(repo, state["hermes_home"], state["hermes_launcher"], "resume_batch",
                           {"profiles": profiles, "commit_state": final})
    # Daemon-only installations have no native scheduler to resume.
    management.write_state(final)
    return final


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare-user-audio", action="store_true")
    parser.add_argument("--restore-retained-env", type=Path)
    args = parser.parse_args(argv)
    if args.prepare_user_audio:
        prepare_user_audio()
    if args.restore_retained_env:
        restore_retained_env(args.restore_retained_env)


if __name__ == "__main__":
    main()
