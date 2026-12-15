"""User lifecycle cutover tests: real temporary ledgers and fake external owners."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from types import ModuleType, SimpleNamespace

import pytest
import yaml

from setup import host_lifecycle, lifecycle, management, reset, runtime, update


SOURCE = Path(__file__).resolve().parents[1]


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    path.chmod(0o644)
    return path


def snapshot(root):
    return {str(path.relative_to(root)): (path.readlink() if path.is_symlink() else path.read_bytes())
            for path in root.rglob("*") if path.is_symlink() or path.is_file()}


@pytest.fixture
def deployment(tmp_path, monkeypatch):
    user, repo, host_root = tmp_path / "user", tmp_path / "repo", tmp_path / "host"
    user.mkdir()
    for key in list(os.environ):
        if key.startswith("HFP_") or key in {"HERMES_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR"}:
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setenv("XDG_STATE_HOME", str(user / "state"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(user / "run"))
    home = user / ".hermes"
    write(repo / "src/hfp_mcp/upgrades.json", '{"format":1,"epoch":1,"steps":[]}')
    write(repo / "pyproject.toml", '[project]\nname = "hfp-mcp"\nversion = "test"\n')
    write(repo / "setup/cli.py", "# retained source management command\n")
    write(repo / "setup/bluetooth-policy.conf", (SOURCE / "setup/bluetooth-policy.conf").read_bytes())
    monkeypatch.setattr(host_lifecycle.pwd, "getpwuid", lambda uid: SimpleNamespace(
        pw_name="hfp-lifecycle-test", pw_dir=str(user)))
    config = {"model": "keep model", "provider": {"keep": "provider setting"},
              "plugins": {"enabled": ["hfp-phone", "unrelated"], "entries": {"hfp-phone": {}, "unrelated": {"keep": True}}},
              "platform_toolsets": {"telegram": ["hfp_phone", "unrelated_tools"]}}
    write(home / "config.yaml", yaml.safe_dump(config))
    write(home / ".env", "API_SERVER_KEY=keep-shared-api\nPROVIDER_KEY=keep-provider\nHFP_HERMES_BRIDGE_KEY=retain-bridge\n")
    write(home / "plugins/hfp-phone/plugin.yaml", "name: hfp-phone\n")
    write(home / "plugins/unrelated/plugin.yaml", "name: unrelated\n")
    cfg = write(user / ".config/hfp-mcp/routing.yaml", "phone: {version: 1}\n")
    write(user / ".config/hfp-mcp/.env", f'HFP_MCP_CONFIG="{cfg}"\nHFP_MCP_BEARER_TOKEN=retain-control\n')
    write(user / "state/hfp-mcp/control.token", "retain-control\n")
    calls = user / "state/hfp-mcp/calls.db"
    with sqlite3.connect(calls) as db:
        db.execute("CREATE TABLE call_summary (id TEXT PRIMARY KEY, summary TEXT)")
        db.execute("INSERT INTO call_summary VALUES ('historic-call','retain history')")
    caller = home / "hfp-phone/callers.sqlite3"
    caller.parent.mkdir(parents=True)
    with sqlite3.connect(caller) as db:
        db.executescript("""
            CREATE TABLE notes (profile TEXT, caller_id TEXT, note TEXT);
            INSERT INTO notes VALUES ('default','caller','retain saved notes');
            CREATE TABLE managed_sessions (root_id TEXT PRIMARY KEY);
            INSERT INTO managed_sessions VALUES ('owned-root');
            CREATE TABLE phone_tasks (root_id TEXT, data TEXT);
            INSERT INTO phone_tasks VALUES ('owned-root','{"status":"completed"}');
        """)
    write(home / "hfp-phone/callers.key", "retain-note-key\n")
    with sqlite3.connect(home / "state.db") as db:
        db.executescript("CREATE TABLE sessions (id TEXT PRIMARY KEY, text TEXT);"
                         "INSERT INTO sessions VALUES ('owned-root','retain historic phone task');"
                         "INSERT INTO sessions VALUES ('unrelated-root','retain unrelated history');")
    workflow = {"id": "future-phone-work", "status": "scheduled", "authority": {"endpoint": "personal"},
                "cron_job_id": "owned-job", "reminder_job_id": "owned-job", "attempts": []}
    with sqlite3.connect(home / "hfp-phone/workflows.sqlite3") as db:
        db.execute("CREATE TABLE phone_workflows (data TEXT)")
        db.execute("INSERT INTO phone_workflows VALUES (?)", (json.dumps(workflow),))
    marker = "hfp-phone-" + hashlib.sha256(workflow["id"].encode()).hexdigest() + "-1.py"
    write(home / "scripts" / marker, "from hfp_mcp.phone_workflow_runner import main\nmain('future-phone-work', 'personal')\n")
    write(home / "scripts/unrelated.py", "print('keep unrelated script')\n")
    jobs_path = write(home / "cron/jobs.json", json.dumps({"jobs": [
        {"id": "owned-job", "script": marker, "no_agent": True, "state": "scheduled"},
        {"id": "unrelated-job", "script": "unrelated.py", "no_agent": True, "state": "scheduled"}]}))
    environment = repo / ".venv-current"
    (environment / "bin").mkdir(parents=True)
    (environment / "bin/python").symlink_to(sys.executable)
    record = {"format": 1, "installation_epoch": runtime.INSTALLATION_EPOCH,
              "base_python": sys.executable, "python_version": "3.13.5", "extras": ["daemon"],
              "wheel_sha256": "a" * 64, "hermes_home": str(home), "hermes_launcher": "hermes"}
    write(environment / runtime.RECORD, json.dumps(record))
    (repo / ".venv").symlink_to(environment.name)
    unit = write(user / ".config/systemd/user/hfp-mcp.service",
                 f"[Service]\nExecStart={repo}/.venv/bin/hfp-mcp-server\n")
    state = {"format": 1, "installation_epoch": runtime.INSTALLATION_EPOCH,
             "mode": "enabled", "admissions_closed": False, "repo": str(repo),
             "hermes_home": str(home), "hermes_launcher": "hermes", "operation": None, "paused_profiles": []}
    management.write_state(state)
    management.publish_launcher(repo)
    write(host_root / "etc/bluetooth/main.conf", "[Policy]\nAutoEnable=false\n# preserve unrelated comment\n")
    host_lifecycle.apply_host(repo, os.getuid(), "install", root=host_root, version="0.5", reload_bus=False)
    events = []
    services = {runtime.DAEMON_UNIT: True, runtime.GATEWAY_UNIT: True, "wireplumber.service": True}
    failure = {"host": None, "start": False, "pause_held": False, "resume_lost": False,
               "gateway_busy": False, "active_call": False}
    def jobs():
        return json.loads(jobs_path.read_text())["jobs"]
    def save_jobs(rows):
        jobs_path.write_text(json.dumps({"jobs": rows}))
    def native(repo_arg, selected_home, launcher, action, payload):
        assert Path(selected_home) == home
        events.append(("native", action))
        if action == "inventory":
            observed = reset.native_inventory(payload)
            observed["pause_candidates"] = [row for row in jobs() if row["id"] == "owned-job" and row["state"] == "scheduled"]
            return observed
        if action == "pause":
            if failure["pause_held"]:
                return {"home": str(home), "operation_id": payload["operation_id"], "jobs": [], "held": ["owned-job"]}
            rows = jobs()
            for row in rows:
                if row["id"] == "owned-job":
                    row["state"] = "paused"
            save_jobs(rows)
            return {"home": str(home), "operation_id": payload["operation_id"], "jobs": payload["jobs"], "held": []}
        if action == "resume_batch":
            rows = jobs()
            for row in rows:
                if row["id"] == "owned-job":
                    row["state"] = "scheduled"
            save_jobs(rows)
            management.write_state({**payload["commit_state"], "paused_profiles": []})
            if failure["resume_lost"]:
                raise TimeoutError("response lost after atomic native commit")
            return {"committed": True, "profiles": [{"resumed": ["owned-job"], "held": []}]}
        if action == "retire":
            with sqlite3.connect(home / "hfp-phone/workflows.sqlite3") as db:
                row = json.loads(db.execute("SELECT data FROM phone_workflows").fetchone()[0])
                row.update(status="cancelled", lifecycle_retired=True)
                db.execute("UPDATE phone_workflows SET data=?", (json.dumps(row),))
            with sqlite3.connect(caller) as db:
                row = json.loads(db.execute("SELECT data FROM phone_tasks").fetchone()[0])
                row.update(lifecycle_retired=True, continue_after_call=False, delivery="cancelled")
                db.execute("UPDATE phone_tasks SET data=?", (json.dumps(row),))
            save_jobs([row for row in jobs() if row["id"] != "owned-job"])
            for item in reset.native_inventory(payload)["script_paths"]:
                reset.remove_path(item)
            return {"ok": True}
        raise AssertionError(action)
    def managed(launcher, selected_home, action, payload):
        events.append(("reset-native", action))
        if action == "inventory":
            return reset.native_inventory(payload)
        if action == "cleanup":
            save_jobs([row for row in jobs() if row["id"] != "owned-job"])
            for item in payload["script_paths"]:
                reset.remove_path(item)
            with sqlite3.connect(home / "state.db") as db:
                for root in payload["sessions"]:
                    db.execute("DELETE FROM sessions WHERE id=?", (root,))
            return {"ok": True}
        if action == "remove-plugins":
            return reset.native_remove_plugins(payload)
        raise AssertionError(action)
    def remove_plugin(name):
        assert name == "hfp-phone"
        shutil.rmtree(home / "plugins" / name)
        return {"ok": True}
    module = ModuleType("hermes_cli.plugins_cmd_remove")
    module.dashboard_remove_user_plugin = remove_plugin
    parent_module = ModuleType("hermes_cli")
    parent_module.__path__ = []
    monkeypatch.setitem(sys.modules, "hermes_cli", parent_module)
    monkeypatch.setitem(sys.modules, "hermes_cli.plugins_cmd_remove", module)
    def host_operation(repo_arg, action):
        events.append(("host", action))
        if failure["host"] == action:
            raise ValueError("injected host ownership failure")
        return host_lifecycle.apply_host(repo, os.getuid(), action, root=host_root, version="0.5", reload_bus=False)
    def service(action, name):
        events.append(("service", action, name))
        if action == "start" and name == runtime.DAEMON_UNIT and failure["start"]:
            raise subprocess.CalledProcessError(1, ["systemctl", action, name])
        if action in {"stop", "start", "restart"}:
            services[name] = action != "stop"
    def command(command, **kwargs):
        command = [str(value) for value in command]
        events.append(("command", command))
        if command[-2:] == ["gateway", "stop"]:
            if failure["gateway_busy"]:
                raise ValueError("native gateway has active work")
            services[runtime.GATEWAY_UNIT] = False
        elif command[-2:] == ["gateway", "start"]:
            services[runtime.GATEWAY_UNIT] = True
        return subprocess.CompletedProcess(command, 0)
    def idle(_):
        if failure["active_call"]:
            raise ValueError("active call")
    def absent(_):
        if services[runtime.DAEMON_UNIT]:
            raise ValueError("daemon is still running")
    monkeypatch.setattr(lifecycle, "native_call", native)
    monkeypatch.setattr(reset, "managed", managed)
    monkeypatch.setattr(lifecycle, "host_operation", host_operation)
    monkeypatch.setattr(host_lifecycle, "inspect_host", lambda uid=None: (
        # Bypass the patched name to avoid recursion.
        original_inspect(os.getuid(), root=host_root)))
    original_inspect = __import__("runpy").run_path(str(SOURCE / "setup/host_lifecycle.py"))["inspect_host"]
    monkeypatch.setattr(runtime, "service_state", lambda unit: services.get(unit, False))
    monkeypatch.setattr(runtime, "systemctl", service)
    monkeypatch.setattr(runtime, "run", command)
    monkeypatch.setattr(runtime, "app_probe", lambda *a, **kw: {"ok": True})
    monkeypatch.setattr(update, "wait_ready", lambda *a, **kw: events.append(("ready",)))
    monkeypatch.setattr(lifecycle, "gateway_running", lambda *a: services[runtime.GATEWAY_UNIT])
    monkeypatch.setattr(reset, "daemon_idle", idle)
    monkeypatch.setattr(reset, "daemon_absent", absent)
    return SimpleNamespace(repo=repo, user=user, home=home, host=host_root, caller=caller, calls=calls,
                           jobs=jobs, services=services, failure=failure, events=events, unit=unit,
                           marker=home / "scripts" / marker)


def test_disable_and_enable_preserve_data_and_return_audio_ownership(deployment):
    site = deployment
    notes, calls = site.caller.read_bytes(), site.calls.read_bytes()
    assert lifecycle.perform(site.repo, "disable")["mode"] == "disabled"
    state = management.read_state()
    assert state["mode"] == "disabled" and state["admissions_closed"] is True
    assert state["paused_profiles"] and not site.services[runtime.DAEMON_UNIT]
    assert not (site.host / host_lifecycle.FILES["wireplumber05"]).exists()
    assert (site.host / host_lifecycle.FILES["dbus"]).exists()
    assert site.caller.read_bytes() == notes and site.calls.read_bytes() == calls
    assert {job["id"]: job["state"] for job in site.jobs()} == {"owned-job": "paused", "unrelated-job": "scheduled"}
    assert site.events.index(("native", "pause")) < site.events.index(("service", "stop", runtime.DAEMON_UNIT)) < site.events.index(("host", "release"))
    lifecycle.perform(site.repo, "enable")
    assert management.read_state()["mode"] == "enabled" and not management.read_state()["admissions_closed"]
    assert site.services[runtime.DAEMON_UNIT] and (site.host / host_lifecycle.FILES["wireplumber05"]).exists()
    assert {job["id"]: job["state"] for job in site.jobs()} == {"owned-job": "scheduled", "unrelated-job": "scheduled"}
    assert site.caller.read_bytes() == notes and site.calls.read_bytes() == calls


def test_repeated_disable_retains_original_pause_snapshots(deployment):
    lifecycle.perform(deployment.repo, "disable")
    original = management.read_state()["paused_profiles"]
    lifecycle.perform(deployment.repo, "disable")
    assert management.read_state()["paused_profiles"] == original


def test_failed_audio_release_stays_closed_and_retry_recovers(deployment):
    site = deployment
    site.failure["host"] = "release"
    with pytest.raises(ValueError, match="host ownership"):
        lifecycle.perform(site.repo, "disable")
    state = management.read_state()
    operation = state["operation"]["id"]
    assert state["admissions_closed"] and state["operation"]["failed"]
    assert not site.services[runtime.DAEMON_UNIT] and site.caller.exists()
    site.failure["host"] = None
    lifecycle.perform(site.repo, "disable")
    assert management.read_state()["mode"] == "disabled"
    assert management.read_state()["last_operation"]["id"] == operation


def test_pause_refusal_does_not_stop_daemon_or_switch_audio(deployment):
    deployment.failure["pause_held"] = True
    with pytest.raises(ValueError, match="job changed"):
        lifecycle.perform(deployment.repo, "disable")
    assert deployment.services[runtime.DAEMON_UNIT]
    assert not any(event[0] == "host" for event in deployment.events)
    assert management.read_state()["admissions_closed"] is True


def test_failed_enable_stops_daemon_and_preserves_retry_evidence(deployment):
    lifecycle.perform(deployment.repo, "disable")
    deployment.failure["start"] = True
    with pytest.raises(subprocess.CalledProcessError):
        lifecycle.perform(deployment.repo, "enable")
    assert not deployment.services[runtime.DAEMON_UNIT]
    assert management.read_state()["admissions_closed"] and management.read_state()["operation"]["action"] == "enable"
    deployment.failure["start"] = False
    lifecycle.perform(deployment.repo, "enable")
    assert management.read_state()["mode"] == "enabled"


def test_lost_enable_reply_after_native_commit_does_not_force_stop_admitted_work(deployment):
    lifecycle.perform(deployment.repo, "disable")
    deployment.failure["resume_lost"] = True
    result = lifecycle.perform(deployment.repo, "enable")
    assert result == {"mode": "enabled", "recovered": True}
    assert deployment.services[runtime.DAEMON_UNIT] and not management.read_state()["admissions_closed"]


def test_reset_restores_audio_before_native_or_data_cleanup(deployment):
    site = deployment
    lifecycle.perform(site.repo, "reset")
    assert site.events.index(("host", "release")) < site.events.index(("reset-native", "cleanup"))
    assert management.read_state()["mode"] == "not-installed"
    assert management.launcher_path().exists()
    assert not site.caller.exists() and not site.calls.exists() and not (site.repo / ".venv").exists()
    assert not (site.host / host_lifecycle.FILES["wireplumber05"]).exists()
    assert site.services[runtime.GATEWAY_UNIT]
    with sqlite3.connect(site.home / "state.db") as db:
        assert db.execute("SELECT id FROM sessions").fetchall() == [("unrelated-root",)]


def test_reset_keep_config_wipes_owned_data_and_keeps_settings_exactly(deployment):
    site = deployment
    daemon, routing = site.user / ".config/hfp-mcp/.env", site.user / ".config/hfp-mcp/routing.yaml"
    protected = [daemon, routing,
                 site.home / ".env", site.user / "state/hfp-mcp/control.token"]
    original = {path: (path.read_bytes(), reset.identity(path)) for path in protected}
    result = lifecycle.perform(site.repo, "reset", keep_config=True)
    assert result["keep_config"] is True and result["mode"] == "not-installed"
    assert {path: (path.read_bytes(), reset.identity(path)) for path in protected} == original
    assert not site.caller.exists() and not site.calls.exists() and not (site.repo / ".venv").exists()
    assert site.jobs() == [{"id": "unrelated-job", "script": "unrelated.py", "no_agent": True, "state": "scheduled"}]
    assert not (site.home / "plugins/hfp-phone").exists()
    assert not (site.host / host_lifecycle.FILES["wireplumber05"]).exists()
    assert management.read_state()["mode"] == "not-installed"


@pytest.mark.parametrize("check", [False, True])
def test_old_epoch_keep_config_reset_refuses_before_any_lifecycle_change(deployment, check):
    site = deployment
    environment, record = runtime.read_installation(site.repo)
    record.pop("installation_epoch")
    (environment / runtime.RECORD).write_text(json.dumps(record))
    state = management.read_state()
    state.pop("installation_epoch")
    management.write_state(state)
    before = snapshot(site.user), snapshot(site.repo), management.state_path().read_bytes(), list(site.events)

    with pytest.raises(ValueError, match="clean.install|full reset"):
        lifecycle.perform(site.repo, "reset", check=check, keep_config=True)

    assert (snapshot(site.user), snapshot(site.repo), management.state_path().read_bytes(), site.events) == before


@pytest.mark.parametrize("purge", [False, True])
def test_old_layout_uninstall_keeps_data_only_without_explicit_purge(deployment, purge):
    site = deployment
    environment, record = runtime.read_installation(site.repo)
    record.pop("installation_epoch")
    (environment / runtime.RECORD).write_text(json.dumps(record))
    state = management.read_state()
    state.pop("installation_epoch")
    management.write_state(state)
    routing = site.user / ".config/hfp-mcp/config.yaml"
    (site.user / ".config/hfp-mcp/routing.yaml").rename(routing)
    daemon = site.user / ".config/hfp-mcp.env"
    (routing.parent / ".env").rename(daemon)
    daemon.write_text(f'HFP_MCP_CONFIG="{routing}"\nHFP_MCP_BEARER_TOKEN=retain-control\n')
    with (site.home / ".env").open("a") as stream:
        stream.write(f'HFP_MCP_CONFIG="{routing}"\n')
    settings = {p: p.read_bytes() for p in (daemon, routing)}

    lifecycle.perform(site.repo, "uninstall", purge=purge)

    assert not (site.repo / ".venv").exists()
    assert site.jobs() == [{"id": "unrelated-job", "script": "unrelated.py", "no_agent": True, "state": "scheduled"}]
    if purge:
        assert not daemon.exists() and not routing.exists() and not site.calls.exists()
    else:
        assert {p: p.read_bytes() for p in (daemon, routing)} == settings
        assert site.calls.exists()
    assert (site.home / "plugins/unrelated/plugin.yaml").exists()
    assert "PROVIDER_KEY=keep-provider" in (site.home / ".env").read_text()


@pytest.mark.parametrize("original_keep", [False, True])
def test_reset_retry_requires_original_keep_config_choice_before_preview_or_apply(deployment, original_keep):
    site = deployment
    site.failure["host"] = "release"
    with pytest.raises(ValueError, match="host ownership"):
        lifecycle.perform(site.repo, "reset", keep_config=original_keep)
    state = management.read_state()
    assert state["operation"]["keep_config"] is original_keep
    original = management.state_path().read_bytes()
    events = list(site.events)
    for preview in (False, True):
        with pytest.raises(ValueError, match="same --keep-config"):
            lifecycle.perform(site.repo, "reset", check=preview, keep_config=not original_keep)
    assert management.state_path().read_bytes() == original and site.events == events
    site.failure["host"] = None
    lifecycle.perform(site.repo, "reset", keep_config=original_keep)
    assert management.read_state()["mode"] == "not-installed"


def test_keep_config_cannot_be_applied_to_other_lifecycle_operations(deployment):
    with pytest.raises(ValueError, match="only for reset"):
        lifecycle.perform(deployment.repo, "uninstall", purge=True, keep_config=True)
    assert deployment.events == []


def test_failed_host_reset_does_not_delete_ledgers_or_plugin(deployment):
    deployment.failure["host"] = "release"
    with pytest.raises(ValueError, match="host ownership"):
        lifecycle.perform(deployment.repo, "reset")
    assert deployment.caller.exists() and deployment.calls.exists()
    assert (deployment.home / "plugins/hfp-phone").exists()
    assert ("reset-native", "cleanup") not in deployment.events
    assert management.read_state()["admissions_closed"]


def test_retained_uninstall_preserves_notes_history_settings_and_retires_future_work(deployment):
    site = deployment
    daemon, routing = site.user / ".config/hfp-mcp/.env", site.user / ".config/hfp-mcp/routing.yaml"
    settings = {path: (path.read_bytes(), reset.identity(path)) for path in (daemon, routing)}
    calls = site.calls.read_bytes()
    with sqlite3.connect(site.caller) as db:
        notes = db.execute("SELECT * FROM notes").fetchall()
    before_core = (site.home / "state.db").read_bytes()
    lifecycle.perform(site.repo, "uninstall")
    assert management.read_state()["mode"] == "uninstalled"
    with sqlite3.connect(site.caller) as db:
        assert db.execute("SELECT * FROM notes").fetchall() == notes
        assert json.loads(db.execute("SELECT data FROM phone_tasks").fetchone()[0])["lifecycle_retired"]
    assert site.calls.read_bytes() == calls
    assert (site.home / "state.db").read_bytes() == before_core
    assert {path: (path.read_bytes(), reset.identity(path)) for path in (daemon, routing)} == settings
    assert not management.launcher_path().exists()
    assert not (site.repo / ".venv").exists() and not site.unit.exists()
    assert not (site.home / "plugins/hfp-phone").exists() and (site.home / "plugins/unrelated").exists()
    assert not site.marker.exists()
    assert (site.home / ".env").read_text() == "API_SERVER_KEY=keep-shared-api\nPROVIDER_KEY=keep-provider\n"
    assert [job["id"] for job in site.jobs()] == ["unrelated-job"]
    with sqlite3.connect(site.home / "hfp-phone/workflows.sqlite3") as db:
        row = json.loads(db.execute("SELECT data FROM phone_workflows").fetchone()[0])
        assert row["status"] == "cancelled" and row["lifecycle_retired"]
    assert not any((site.host / path).exists() for path in host_lifecycle.FILES.values())
    assert b"AutoEnable=false" in (site.host / "etc/bluetooth/main.conf").read_bytes()
    assert site.services[runtime.GATEWAY_UNIT]
    lifecycle.restore_retained_env(site.home)
    assert "HFP_HERMES_BRIDGE_KEY=retain-bridge" in (site.home / ".env").read_text()


@pytest.mark.parametrize('action,purge', [('reset', False), ('uninstall', False), ('uninstall', True)])
def test_cleanup_entry_removes_native_patch_after_stop_before_plugin_removal(deployment, monkeypatch, action, purge):
    from setup import hermes_patch
    site = deployment
    def remove(repo, home, launcher):
        assert not site.services[runtime.GATEWAY_UNIT]
        site.events.append(('patch-remove', str(home)))
        return True
    monkeypatch.setattr(hermes_patch, 'remove', remove)
    lifecycle.perform(site.repo, action, purge=purge)
    stopped = next(i for i, event in enumerate(site.events)
                   if event[0] == 'command' and event[1][-2:] == ['gateway', 'stop'])
    removed = site.events.index(('patch-remove', str(site.home)))
    plugin = site.events.index(('reset-native', 'remove-plugins'))
    work = site.events.index(('native', 'retire') if action == 'uninstall' and not purge
                             else ('reset-native', 'cleanup'))
    assert stopped < removed < work < plugin


@pytest.mark.parametrize('action,purge', [('reset', False), ('uninstall', False), ('uninstall', True)])
def test_patch_removal_refusal_keeps_lifecycle_data_and_plugins(deployment, monkeypatch, action, purge):
    from setup import hermes_patch
    site = deployment
    paths = [site.caller, site.calls, site.home / 'hfp-phone/workflows.sqlite3',
             site.home / 'state.db', site.home / 'config.yaml', site.home / '.env',
             site.user / '.config/hfp-mcp/.env', site.user / '.config/hfp-mcp/routing.yaml',
             site.user / 'state/hfp-mcp/control.token']
    protected = {path: (path.read_bytes(), reset.identity(path)) for path in paths}
    def refuse(*args):
        raise ValueError('owned Hermes patch has overlapping user edits')
    monkeypatch.setattr(hermes_patch, 'remove', refuse)
    with pytest.raises(ValueError, match='overlapping user edits'):
        lifecycle.perform(site.repo, action, purge=purge)
    assert {path: (path.read_bytes(), reset.identity(path)) for path in paths} == protected
    assert (site.home / 'plugins/hfp-phone').is_dir()
    assert (site.home / 'plugins/unrelated').is_dir() and site.marker.exists()
    assert ('native', 'retire') not in site.events
    assert ('reset-native', 'cleanup') not in site.events
    assert ('reset-native', 'remove-plugins') not in site.events
    assert management.read_state()['admissions_closed']


def test_purge_uninstall_deletes_only_hfp_data_and_preserves_shared_settings(deployment):
    site = deployment
    lifecycle.perform(site.repo, "uninstall", purge=True)
    assert not site.caller.exists() and not site.calls.exists()
    assert not management.state_path().exists() and not management.launcher_path().exists()
    assert not (site.home / "plugins/hfp-phone").exists()
    assert (site.home / "plugins/unrelated").exists()
    assert "PROVIDER_KEY=keep-provider" in (site.home / ".env").read_text()
    with sqlite3.connect(site.home / "state.db") as db:
        assert db.execute("SELECT id FROM sessions").fetchall() == [("unrelated-root",)]


@pytest.mark.parametrize("original_purge", [False, True])
def test_uninstall_retry_requires_original_purge_choice_in_preview_and_apply(deployment, original_purge):
    site = deployment
    site.failure["host"] = "remove"
    with pytest.raises(ValueError):
        lifecycle.perform(site.repo, "uninstall", purge=original_purge)
    before = management.state_path().read_bytes()
    events = list(site.events)
    for preview in (True, False):
        with pytest.raises(ValueError, match="same --purge"):
            lifecycle.perform(site.repo, "uninstall", check=preview, purge=not original_purge)
    assert management.state_path().read_bytes() == before and site.events == events
    assert site.caller.exists() and site.calls.exists()


def test_cleanup_recovery_may_choose_purge_after_nondestructive_operation(deployment):
    site = deployment
    site.failure["pause_held"] = True
    with pytest.raises(ValueError, match="job changed"):
        lifecycle.perform(site.repo, "disable")
    before = management.state_path().read_bytes()
    result = lifecycle.perform(site.repo, "uninstall", check=True, purge=True)
    assert result["preview"] and management.state_path().read_bytes() == before


def test_preview_does_not_change_data_services_or_gate(deployment):
    site = deployment
    state = management.state_path().read_bytes()
    services = dict(site.services)
    calls = site.calls.read_bytes()
    before = (site.host / host_lifecycle.MANIFEST).read_bytes()
    result = lifecycle.perform(site.repo, "uninstall", check=True, purge=True)
    assert result["preview"] is True
    assert management.state_path().read_bytes() == state and site.services == services
    assert site.calls.read_bytes() == calls and (site.host / host_lifecycle.MANIFEST).read_bytes() == before
    assert not any(event[0] in {"host", "service"} for event in site.events)


def test_active_call_refuses_before_closing_admission_or_stopping_service(deployment):
    deployment.failure["active_call"] = True
    before = management.state_path().read_bytes()
    with pytest.raises(ValueError, match="active call"):
        lifecycle.perform(deployment.repo, "disable")
    assert management.state_path().read_bytes() == before and deployment.services[runtime.DAEMON_UNIT]


@pytest.mark.parametrize("operation", [
    {"action": "disable"}, {"id": "", "action": "disable"},
    {"id": 42, "action": "disable"}, {"id": "x" * 201, "action": "disable"},
    {"id": "bad\noperation", "action": "disable"},
    {"id": "operation", "action": "unsupported"}, {"id": "operation", "action": []},
])
@pytest.mark.parametrize("preview", [False, True])
def test_malformed_pending_operation_is_refused_before_inventory_or_gate_changes(deployment, operation, preview):
    state = management.read_state()
    state["operation"] = operation
    management.write_state(state)
    before = management.state_path().read_bytes()
    services = dict(deployment.services)
    with pytest.raises(ValueError, match="invalid metadata"):
        lifecycle.perform(deployment.repo, "disable", check=preview)
    assert management.state_path().read_bytes() == before and deployment.services == services
    assert deployment.events == []


def test_disabled_restart_is_not_an_implicit_enable(deployment):
    lifecycle.perform(deployment.repo, "disable")
    before = list(deployment.events)
    with pytest.raises(ValueError, match="use hfp-mcp enable"):
        lifecycle.perform(deployment.repo, "restart")
    assert deployment.events == before


@pytest.mark.parametrize("interrupted", ["install", "update", "enable", "restart"])
@pytest.mark.parametrize("keep_config", [False, True])
def test_disable_recovers_failed_candidate_using_original_pause_fingerprints(deployment, monkeypatch, interrupted, keep_config):
    site = deployment
    state = management.read_state()
    plan = lifecycle.inventory(site.repo, state)
    original = {**plan["profiles"][0], "operation_id": "original-operation",
                "jobs": [{**plan["profiles"][0]["pause_candidates"][0], "fingerprint": "original"}]}
    state.update(admissions_closed=True, operation={"id": "original-operation", "action": interrupted,
        "phase": "candidate-failed", "failed": True, "keep_config": keep_config, "patch_hermes": True,
        "pause_prepared": [original], "pause_results": []})
    management.write_state(state)
    # Stopping a failed update must work even when the candidate interpreter is gone.
    (site.repo / ".venv-current/bin/python").unlink()
    actual = lifecycle.native_call
    observed = []
    def native(repo, home, launcher, action, payload):
        result = actual(repo, home, launcher, action, payload)
        if action == "inventory":
            result["pause_candidates"] = [{**item, "fingerprint": "later-observation"}
                                           for item in result["pause_candidates"]]
        elif action == "pause":
            observed.append(payload)
        return result
    monkeypatch.setattr(lifecycle, "native_call", native)
    lifecycle.perform(site.repo, "disable")
    saved = management.read_state()
    assert saved["mode"] == "disabled" and not site.services[runtime.DAEMON_UNIT]
    assert saved["last_operation"]["id"] == "original-operation"
    assert observed[0]["operation_id"] == "original-operation"
    assert observed[0]["jobs"][0]["fingerprint"] == "original"
    assert saved["paused_profiles"][0]["jobs"][0]["fingerprint"] == "original"


@pytest.mark.parametrize("interrupted", ["reset", "uninstall"])
def test_disable_cannot_supersede_unfinished_cleanup(deployment, interrupted):
    state = management.read_state()
    state.update(admissions_closed=True, operation={"id": "cleanup-operation", "action": interrupted,
                                                  "phase": "failed", "failed": True})
    management.write_state(state)
    before = management.state_path().read_bytes()
    with pytest.raises(ValueError, match="Another HFP operation"):
        lifecycle.perform(deployment.repo, "disable")
    assert management.state_path().read_bytes() == before
    assert deployment.services[runtime.DAEMON_UNIT]


def test_report_only_pause_group_is_retained_after_failed_disable_retry(deployment, monkeypatch):
    site = deployment
    actual = lifecycle.native_call
    def native(repo, home, launcher, action, payload):
        if action == "pause":
            return {"home": str(home), "operation_id": payload["operation_id"], "jobs": [], "held": [],
                    "held_task_reports": 1, "held_report_attempts": 2, "held_workflows": 1}
        result = actual(repo, home, launcher, action, payload)
        if action == "inventory":
            result["pause_candidates"] = []
        return result
    monkeypatch.setattr(lifecycle, "native_call", native)
    site.failure["host"] = "release"
    with pytest.raises(ValueError, match="host ownership"):
        lifecycle.perform(site.repo, "disable")
    operation_id = management.read_state()["operation"]["id"]
    site.failure["host"] = None
    lifecycle.perform(site.repo, "disable")
    retained = management.read_state()["paused_profiles"]
    assert len(retained) == 1 and retained[0]["operation_id"] == operation_id
    assert not retained[0]["jobs"] and retained[0]["held_workflows"] == 1
    assert retained[0]["held_task_reports"] == 1 and retained[0]["held_report_attempts"] == 2


def test_restart_rechecks_mode_after_waiting_for_lifecycle_lock(deployment, monkeypatch):
    site = deployment
    @contextmanager
    def competing_disable(repo):
        state = management.read_state()
        state.update(mode="disabled", admissions_closed=True)
        management.write_state(state)
        site.services[runtime.DAEMON_UNIT] = False
        yield
    monkeypatch.setattr(runtime, "update_lock", competing_disable)
    with pytest.raises(ValueError, match="use hfp-mcp enable"):
        lifecycle.perform(site.repo, "restart")
    assert management.read_state()["mode"] == "disabled"
    assert not site.services[runtime.DAEMON_UNIT]
    assert not any(event[:2] == ("service", "restart") for event in site.events)


@pytest.mark.parametrize("cleanup", ["reset", "uninstall"])
def test_explicit_cleanup_recovers_held_job_operation_and_preserves_retry_journal(deployment, cleanup):
    site = deployment
    site.failure["pause_held"] = True
    with pytest.raises(ValueError, match="job changed"):
        lifecycle.perform(site.repo, "disable")
    interrupted = management.read_state()["operation"]
    before_preview = management.state_path().read_bytes()
    assert lifecycle.perform(site.repo, cleanup, check=True)["preview"]
    assert management.state_path().read_bytes() == before_preview
    site.failure["host"] = "release" if cleanup == "reset" else "remove"
    with pytest.raises(ValueError, match="host ownership"):
        lifecycle.perform(site.repo, cleanup)
    operation = management.read_state()["operation"]
    assert operation["action"] == cleanup and operation["interrupted_operation"] == interrupted
    assert site.caller.exists() and (site.home / "plugins/hfp-phone").exists()
    site.failure["host"] = None
    lifecycle.perform(site.repo, cleanup)
    assert management.read_state()["mode"] == ("not-installed" if cleanup == "reset" else "uninstalled")
    assert site.caller.exists() == (cleanup == "uninstall")
