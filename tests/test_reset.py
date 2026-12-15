"""Destructive reset boundaries use disposable homes and fake native owners only."""

from contextlib import contextmanager
import hashlib
import io
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from types import ModuleType, SimpleNamespace

import pytest
import yaml

from setup import reset


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def snapshot(root):
    return {str(path.relative_to(root)): (path.readlink() if path.is_symlink() else path.read_bytes())
            for path in root.rglob("*") if path.is_symlink() or path.is_file()}


@pytest.fixture
def installation(tmp_path, monkeypatch):
    for key in list(reset.os.environ):
        if key.startswith("HFP_") or key in {"HERMES_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR"}:
            monkeypatch.delenv(key)
    user = tmp_path / "user"
    user.mkdir()
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setenv("XDG_STATE_HOME", str(user / "state"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(user / "run"))
    repo, home = tmp_path / "repo", user / ".hermes"
    write(repo / "src/hfp_mcp/upgrades.json", '{"format":1,"epoch":1,"steps":[]}')
    write(repo / "pyproject.toml", '[project]\nname = "hfp-mcp"\n')
    config = {
        "model": "unrelated-model", "provider": {"keep": "provider-setting"},
        "plugins": {"enabled": ["hfp-phone", "other-plugin"], "disabled": ["hfp-call-awareness"],
                    "entries": {"hfp-phone": {"private": "hfp-setting"}, "other-plugin": {"keep": True}}},
        "mcp_servers": {"hfp-mcp": {"command": "old-hfp"}, "other": {"command": "keep"}},
        "platform_toolsets": {"telegram": ["hfp_phone", "hfp_caller", "other_toolset"]},
        "known_plugin_toolsets": ["hfp_phone", "hfp_caller", "other_toolset"],
    }
    write(home / "config.yaml", yaml.safe_dump(config))
    write(home / ".env", "API_SERVER_KEY=shared-api-secret\nPROVIDER_KEY=keep-provider-secret\nHFP_HERMES_BRIDGE_KEY=discard-phone-secret\n")
    write(home / "state.db", "unrelated native history")
    write(home / "plugins/hfp-phone/plugin.yaml", "name: hfp-phone\n")
    write(home / "plugins/other-plugin/plugin.yaml", "name: other-plugin\n")
    write(home / "skills/unrelated/SKILL.md", "keep this skill\n")
    write(home / "profiles/unrelated/config.yaml", "model: unrelated-profile\n")
    write(home / "profiles/unrelated/.env", "HFP_NOT_OURS=leave-unrelated-profile\n")
    phone_config = write(user / ".config/hfp-mcp/routing.yaml", "phone:\n  version: 999\n  obsolete_key: old\n")
    write(user / ".config/hfp-mcp/.env", f'HFP_MCP_CONFIG="{phone_config}"\nHFP_MCP_BEARER_TOKEN=discard-control-secret\n')
    write(user / "state/hfp-mcp/calls.db", "discard calls")
    write(user / "state/hfp-mcp/control.token", "discard-control-secret")
    write(user / "run/hfp-mcp/state.json", '{"idle": true}')
    old = repo / ".venv"
    write(old / "pyvenv.cfg", "home = /usr/bin\n")
    write(old / "bin/hfp-mcp-server", "broken legacy launcher\n")
    unit = write(user / ".config/systemd/user/hfp-mcp.service", f"[Service]\nExecStart={old}/bin/hfp-mcp-server\n")
    caller_path = home / "hfp-phone/callers.sqlite3"
    caller_path.parent.mkdir(parents=True)
    with sqlite3.connect(caller_path) as db:
        db.executescript("""
            CREATE TABLE managed_sessions (root_id TEXT PRIMARY KEY);
            INSERT INTO managed_sessions VALUES ('managed-root');
            CREATE TABLE phone_task_sessions (root_id TEXT PRIMARY KEY);
            INSERT INTO phone_task_sessions VALUES ('task-root');
            CREATE TABLE phone_tasks (root_id TEXT, data TEXT);
        """)
        db.execute("INSERT INTO phone_tasks VALUES (?,?)", ("task-root", json.dumps({"status": "completed"})))
    write(home / "hfp-phone/callers.key", "discard-note-key")
    workflow = {"id": "workflow-one", "status": "scheduled", "authority": {"endpoint": "owner"},
                "cron_job_id": "call-job", "reminder_job_id": "call-job", "notification_job_id": "reminder-job",
                "attempts": [{"id": "attempt-one", "decision_session": "followup-root",
                              "job_id": "call-job", "report_job_id": "report-job"}]}
    with sqlite3.connect(home / "hfp-phone/workflows.sqlite3") as db:
        db.execute("CREATE TABLE phone_workflows (data TEXT)")
        db.execute("INSERT INTO phone_workflows VALUES (?)", (json.dumps(workflow),))
    digest = hashlib.sha256(b"workflow-one").hexdigest()
    attempt_digest = hashlib.sha256(b"attempt-one").hexdigest()
    scripts = {
        "call-job": (f"hfp-phone-{digest}-1.py", "from hfp_mcp.phone_workflow_runner import main\nmain('workflow-one', 'owner')\n"),
        "reminder-job": (f"hfp-reminder-{digest}.py", "from hfp_mcp.phone_workflow_runner import notification_main\nnotification_main('workflow-one', 'owner')\n"),
        "report-job": (f"hfp-phone-report-{attempt_digest}.py", "from hfp_mcp.phone_workflow_runner import report_main\nreport_main('workflow-one', 'owner', 'attempt-one')\n"),
    }
    jobs = [{"id": job_id, "script": marker, "no_agent": True, "state": "scheduled"}
            for job_id, (marker, content) in scripts.items()]
    jobs.append({"id": "unrelated-job", "script": "keep.py", "no_agent": True, "state": "scheduled"})
    for marker, content in scripts.values():
        write(home / "scripts" / marker, content)
    write(home / "scripts/keep.py", "print('unrelated')\n")
    write(home / "cron/jobs.json", json.dumps(jobs))
    return SimpleNamespace(repo=repo, home=home, user=user, old=old, unit=unit, scripts=scripts,
                           caller_path=caller_path, workflow=workflow)


def module(monkeypatch, name, **members):
    result = ModuleType(name)
    result.__dict__.update(members)
    monkeypatch.setitem(sys.modules, name, result)
    return result


@pytest.fixture
def current_installation(installation):
    site = installation
    environment = site.repo / ".venv-current"
    site.old.rename(environment)
    site.old.symlink_to(environment.name)
    write(environment / reset.runtime.RECORD, json.dumps({
        "format": 1, "installation_epoch": reset.runtime.INSTALLATION_EPOCH,
        "base_python": sys.executable, "python_version": "3.13.5", "extras": ["daemon"],
        "wheel_sha256": "a" * 64, "hermes_home": str(site.home), "hermes_launcher": "hermes",
    }))
    return site


@pytest.fixture
def native(installation, monkeypatch):
    site = installation
    events, records = [], {name: {} for name in ("managed-root", "task-root", "followup-root", "unrelated-root")}
    control = {"busy_gateway": False, "fence": True, "guarded_session": None, "active_home": None,
               "daemon_active": False, "daemon_stop_fails": False, "gateway_pid": None, "foreground_pending": {}}

    def read_jobs():
        return json.loads((site.home / "cron/jobs.json").read_text())

    @contextmanager
    def use_cron_store(home):
        assert Path(home) == site.home
        yield

    @contextmanager
    def fire_lock(job_id):
        events.append(("fence", job_id))
        yield control["fence"]

    def remove_job(job_id):
        events.append(("remove-job", job_id))
        jobs = read_jobs()
        (site.home / "cron/jobs.json").write_text(json.dumps([job for job in jobs if job["id"] != job_id]))
        return True

    def set_home(home):
        previous = control["active_home"]
        control["active_home"] = home
        return previous

    def restore_home(previous):
        control["active_home"] = previous

    def delete_session(root, **kwargs):
        assert kwargs == {"refuse_guarded": True, "include_compression_chain": True,
                          "media_root": str(site.home / "native-inputs")}
        assert control["active_home"] == site.home
        if root == control["guarded_session"]:
            raise RuntimeError("native session write guarded")
        events.append(("remove-session", root))
        del records[root]
        if control.get('orphan_on_delete'):
            for row in records.values():
                if row.get('parent_session_id') == root:
                    row['parent_session_id'] = None
        return [root]

    @contextmanager
    def open_persistence(scope):
        assert scope.profile_dir == site.home
        def search_sessions(*, window):
            return [SimpleNamespace(session=SimpleNamespace(session_id=key, parent_session_id=value.get('parent_session_id')))
                    for key, value in sorted(records.items())]
        def get_session(key):
            row = records.get(key)
            return None if row is None else SimpleNamespace(parent_session_id=row.get('parent_session_id'))
        yield SimpleNamespace(sessions=SimpleNamespace(get=get_session, delete=delete_session,
                                                      search_sessions=search_sessions), scope=scope,
                              admissions=SimpleNamespace(list=lambda *, session_id, pending_only:
                                  control['foreground_pending'].get(session_id, [])))

    @contextmanager
    def open_reader(home):
        with open_persistence(SimpleNamespace(profile_dir=home)) as db:
            yield db

    def remove_plugin(name):
        events.append(("remove-plugin", name))
        shutil.rmtree(site.home / "plugins" / name)
        return {"ok": True}

    module(monkeypatch, "cron", __path__=[])
    jobs_module = module(monkeypatch, "cron.jobs", use_cron_store=use_cron_store, _fire_job_lock=fire_lock,
                         get_job=lambda key: next((job for job in read_jobs() if job["id"] == key), None), remove_job=remove_job)
    sys.modules["cron"].jobs = jobs_module
    module(monkeypatch, "hermes_constants", set_hermes_home_override=set_home, reset_hermes_home_override=restore_home)
    module(monkeypatch, "persistence_assembly", profile_scope=lambda *, home: SimpleNamespace(profile_dir=home),
           store_exists=lambda scope: True, open_persistence=open_persistence, open_persistence_reader=open_reader)
    module(monkeypatch, "persistence.conversation.sessions", SessionWindow=lambda **kwargs: SimpleNamespace(**kwargs))
    module(monkeypatch, "gateway", __path__=[])
    module(monkeypatch, "gateway.session_ingress_media", native_inputs_root=lambda: site.home / "native-inputs")
    module(monkeypatch, "gateway.status", live_gateway_pid_for_home=lambda home: control["gateway_pid"])
    module(monkeypatch, "session_retention", after_sessions_removed=lambda db, home, removed, **kwargs:
           events.append(("retention", kwargs["primary"])))
    module(monkeypatch, "hermes_cli", __path__=[])
    module(monkeypatch, "hermes_cli.plugins_cmd_remove", dashboard_remove_user_plugin=remove_plugin)

    def managed(launcher, home, action, payload):
        events.append(("managed", action))
        payload = json.loads(json.dumps(payload))
        return {"inventory": reset.native_inventory, "cleanup": reset.native_cleanup,
                "remove-plugins": reset.native_remove_plugins}[action](payload)

    def run(command, **kwargs):
        command = [str(value) for value in command]
        events.append(("run", command))
        if command[-2:] == ["gateway", "stop"] and control["busy_gateway"]:
            raise subprocess.CalledProcessError(75, command)
        return subprocess.CompletedProcess(command, 0)

    def systemctl(action, unit):
        events.append(("service", action))
        if action == "stop" and not control["daemon_stop_fails"]:
            control["daemon_active"] = False

    monkeypatch.setattr(reset, "managed", managed)
    monkeypatch.setattr(reset.runtime, "run", run)
    monkeypatch.setattr(reset.runtime, "systemctl", systemctl)
    monkeypatch.setattr(reset.runtime, "service_state", lambda unit: control["daemon_active"])
    monkeypatch.setattr(reset, "daemon_idle", lambda _: events.append(("daemon-idle",)))
    monkeypatch.setattr(reset, "daemon_absent", lambda _: events.append(("daemon-absent",)))
    return SimpleNamespace(events=events, records=records, control=control, read_jobs=read_jobs)


def test_default_preview_reads_legacy_ledgers_without_mutating_installation(installation, native, capsys):
    before = snapshot(installation.user), snapshot(installation.repo)
    plan = reset.perform_reset(installation.repo, installation.home, "hermes")
    assert before == (snapshot(installation.user), snapshot(installation.repo))
    assert plan["profiles"][0]["sessions"] == ["followup-root", "managed-root", "task-root"]
    assert {job["id"] for job in plan["profiles"][0]["jobs"]} == {"call-job", "reminder-job", "report-job"}
    assert all(event == ("managed", "inventory") or event == ("daemon-absent",) for event in native.events)
    output = capsys.readouterr().out
    assert "PREVIEW" in output and "--apply" in output
    assert "secret" not in output


def add_foreground(site):
    root = 'hfp-fg-' + 'a' * 32
    child = 'native-delegate-child'
    with sqlite3.connect(site.caller_path) as db:
        db.execute('CREATE TABLE foreground_requests(root_id TEXT PRIMARY KEY,request_key TEXT,fingerprint TEXT,run_id TEXT)')
        db.execute('CREATE TABLE foreground_members(session_id TEXT PRIMARY KEY,root_id TEXT)')
        db.execute('INSERT INTO foreground_requests VALUES (?,?,?,?)', (root, 'request', 'fingerprint', 'run_native'))
        db.executemany('INSERT INTO foreground_members VALUES (?,?)', [(root, root), (child, root)])
    return root, child


def test_reset_discovers_and_removes_owned_foreground_sessions(installation, native):
    root, child = add_foreground(installation)
    native.records.update({root: {}, child: {}})
    before = snapshot(installation.user), snapshot(installation.repo)
    info = reset.perform_reset(installation.repo, installation.home, 'hermes')
    assert info['profiles'][0]['foreground_sessions'] == sorted([root, child])
    assert before == (snapshot(installation.user), snapshot(installation.repo))
    reset.perform_reset(installation.repo, installation.home, 'hermes', apply=True)
    assert set(native.records) == {'unrelated-root'}


@pytest.mark.parametrize('status', ['queued', 'started', 'unknown'])
@pytest.mark.parametrize('member', ['root', 'child'])
def test_unsettled_foreground_admission_blocks_reset_before_mutation(installation, native, status, member):
    root, child = add_foreground(installation)
    native.control['foreground_pending'][root if member == 'root' else child] = [SimpleNamespace(status=status)]
    before = snapshot(installation.user), snapshot(installation.repo)
    with pytest.raises(ValueError, match='foreground.*active or unresolved'):
        reset.perform_reset(installation.repo, installation.home, 'hermes', apply=True)
    assert before == (snapshot(installation.user), snapshot(installation.repo))
    assert not any(event[0] in {'remove-job', 'remove-session', 'service', 'run'} for event in native.events)


def test_foreground_inventory_refuses_unknown_member_ownership(installation, native):
    root, child = add_foreground(installation)
    with sqlite3.connect(installation.caller_path) as db:
        db.execute('UPDATE foreground_members SET root_id=? WHERE session_id=?', ('owner-session', child))
    with pytest.raises(ValueError, match='member ownership'):
        reset.profile_inventory(installation.home)


def test_foreground_cleanup_discovers_unobserved_native_forks(installation, native):
    root, child = add_foreground(installation)
    native.records.update({root: {}, child: {'parent_session_id': root},
                           'unobserved-fork': {'parent_session_id': root},
                           'nested-tool-child': {'parent_session_id': 'unobserved-fork'}})
    info = reset.perform_reset(installation.repo, installation.home, 'hermes')
    assert set(info['profiles'][0]['foreground_sessions']) == {
        root, child, 'unobserved-fork', 'nested-tool-child'}
    reset.perform_reset(installation.repo, installation.home, 'hermes', apply=True)
    assert set(native.records) == {'unrelated-root'}


@pytest.mark.parametrize('status', ['queued', 'started', 'unknown'])
def test_unobserved_foreground_fork_blocks_reset(installation, native, status):
    root, _ = add_foreground(installation)
    native.records.update({root: {}, 'unobserved-fork': {'parent_session_id': root}})
    native.control['foreground_pending']['unobserved-fork'] = [SimpleNamespace(status=status)]
    before = snapshot(installation.user), snapshot(installation.repo)
    with pytest.raises(ValueError, match='foreground.*active or unresolved'):
        reset.perform_reset(installation.repo, installation.home, 'hermes', apply=True)
    assert before == (snapshot(installation.user), snapshot(installation.repo))
    assert not any(event[0] in {'remove-job', 'remove-session', 'service', 'run'} for event in native.events)


def test_foreground_cleanup_retains_unobserved_child_ownership_after_failure(installation, native):
    root, _ = add_foreground(installation)
    native.records.update({root: {}, 'unobserved-fork': {'parent_session_id': root}})
    native.control.update(guarded_session='unobserved-fork', orphan_on_delete=True)
    with pytest.raises(RuntimeError, match='write guarded'):
        reset.perform_reset(installation.repo, installation.home, 'hermes', apply=True)
    assert root not in native.records
    assert native.records['unobserved-fork']['parent_session_id'] is None
    with sqlite3.connect(installation.caller_path) as db:
        assert db.execute('SELECT root_id FROM foreground_members WHERE session_id=?',
                          ('unobserved-fork',)).fetchone() == (root,)
    native.control['guarded_session'] = None
    reset.perform_reset(installation.repo, installation.home, 'hermes', apply=True)
    assert set(native.records) == {'unrelated-root'}


def test_apply_removes_exact_native_owners_before_plugin_and_preserves_shared_data(installation, native):
    site = installation
    unrelated = snapshot(site.home / "profiles/unrelated")
    shared_history = (site.home / "state.db").read_bytes()
    reset.perform_reset(site.repo, site.home, "hermes", apply=True)
    assert not site.old.exists() and not site.unit.exists()
    assert not (site.home / "hfp-phone").exists()
    assert not (site.user / ".config/hfp-mcp/.env").exists()
    assert not (site.user / "state/hfp-mcp").exists()
    assert set(native.records) == {"unrelated-root"}
    assert [job["id"] for job in native.read_jobs()] == ["unrelated-job"]
    assert (site.home / "scripts/keep.py").read_text() == "print('unrelated')\n"
    assert (site.home / "state.db").read_bytes() == shared_history
    assert snapshot(site.home / "profiles/unrelated") == unrelated
    assert (site.home / "plugins/other-plugin/plugin.yaml").exists()
    assert (site.home / ".env").read_text() == "API_SERVER_KEY=shared-api-secret\nPROVIDER_KEY=keep-provider-secret\n"
    config = yaml.safe_load((site.home / "config.yaml").read_text())
    assert config["provider"] == {"keep": "provider-setting"}
    assert config["plugins"] == {"enabled": ["other-plugin"], "disabled": [], "entries": {"other-plugin": {"keep": True}}}
    assert config["mcp_servers"] == {"other": {"command": "keep"}}
    assert config["platform_toolsets"] == {"telegram": ["other_toolset"]}
    events = [event[0] for event in native.events]
    assert events.index("remove-job") < events.index("remove-session") < events.index("remove-plugin")
    assert not any("--yes" in event[1] or "--interrupt" in event[1]
                   for event in native.events if event[0] == "run")


def second_reset_profile(site, native, monkeypatch):
    """A second empty HFP profile keeps the fake native owner profile-scoped."""
    second = site.home / 'profiles/second-hfp'
    write(second / 'config.yaml', 'model: second-profile\n')
    write(second / '.env', 'PROVIDER_KEY=keep-second-provider\n')
    (second / 'hfp-phone').mkdir()
    original = reset.managed
    def managed(launcher, home, action, payload):
        if Path(home) != second:
            return original(launcher, home, action, payload)
        native.events.append(('second-native', action))
        if action == 'inventory':
            return reset.native_inventory(payload)
        assert action in {'cleanup', 'remove-plugins'}
        return {'ok': True}
    monkeypatch.setattr(reset, 'managed', managed)
    return second


def test_reset_removes_all_profile_patches_after_all_stops_before_native_cleanup(installation, native, monkeypatch):
    from setup import hermes_patch
    second = second_reset_profile(installation, native, monkeypatch)
    def remove(repo, home, launcher):
        native.events.append(('patch-remove', str(home)))
        return True
    monkeypatch.setattr(hermes_patch, 'remove', remove)
    reset.perform_reset(installation.repo, installation.home, 'hermes', apply=True)
    stops = [i for i, event in enumerate(native.events)
             if event[0] == 'run' and event[1][-2:] == ['gateway', 'stop']]
    removals = [i for i, event in enumerate(native.events) if event[0] == 'patch-remove']
    cleanup = next(i for i, event in enumerate(native.events) if event[:2] == ('managed', 'cleanup'))
    plugin = next(i for i, event in enumerate(native.events) if event[0] == 'remove-plugin')
    assert len(stops) == len(removals) == 2
    assert [native.events[i][1] for i in removals] == [str(installation.home), str(second)]
    assert max(stops) < min(removals) <= max(removals) < cleanup < plugin


def test_second_profile_patch_refusal_preserves_all_reset_data(installation, native, monkeypatch):
    from setup import hermes_patch
    second = second_reset_profile(installation, native, monkeypatch)
    with reset.runtime.update_lock(installation.repo):
        pass
    before = snapshot(installation.user), snapshot(installation.repo), dict(native.records)
    def remove(repo, home, launcher):
        native.events.append(('patch-remove', str(home)))
        if Path(home) == second:
            raise ValueError('owned Hermes patch has overlapping user edits')
        return True
    monkeypatch.setattr(hermes_patch, 'remove', remove)
    with pytest.raises(ValueError, match='overlapping user edits'):
        reset.perform_reset(installation.repo, installation.home, 'hermes', apply=True)
    assert (snapshot(installation.user), snapshot(installation.repo), native.records) == before
    assert not any(event[0] in {'remove-job', 'remove-session', 'remove-plugin'} for event in native.events)


def test_reset_preview_never_removes_native_patch(installation, native, monkeypatch):
    from setup import hermes_patch
    monkeypatch.setattr(hermes_patch, 'remove', lambda *args: pytest.fail('preview removed native patch'))
    reset.perform_reset(installation.repo, installation.home, 'hermes')


def test_keep_config_reset_preserves_live_settings_and_credentials_but_clears_history(current_installation, native):
    site = current_installation
    settings = [site.user / ".config/hfp-mcp/.env", site.home / ".env",
                site.user / ".config/hfp-mcp/routing.yaml", site.user / "state/hfp-mcp/control.token"]
    credential = write(site.user / ".config/hfp-mcp/provider.key", "retained credential\n")
    credential.chmod(0o600)
    settings.append(credential)
    original = {path: (path.read_bytes(), reset.identity(path)) for path in settings}
    write(site.user / ".config/hfp-mcp/retained-profiles/old.json", "old retained environment backup")
    write(site.user / "state/hfp-mcp/media/old.wav", "old call audio")
    write(site.home / "hfp-phone-backups/old/private.txt", "old caller history")

    plan = reset.perform_reset(site.repo, site.home, "hermes", apply=True, keep_config=True)

    assert plan["keep_config"] is True
    assert {path: (path.read_bytes(), reset.identity(path)) for path in settings} == original
    assert sorted(path.name for path in (site.user / "state/hfp-mcp").iterdir()) == ["control.token"]
    assert not (site.user / ".config/hfp-mcp/retained-profiles").exists()
    assert not site.caller_path.exists() and not (site.home / "hfp-phone-backups").exists()
    assert not site.old.exists() and not site.unit.exists()
    assert not (site.home / "plugins/hfp-phone").exists()
    assert set(native.records) == {"unrelated-root"}
    assert [job["id"] for job in native.read_jobs()] == ["unrelated-job"]


def test_keep_config_preview_is_read_only_and_does_not_retain_state_backups(current_installation, native, capsys):
    site = current_installation
    write(site.user / "state/hfp-mcp/backups/old.db", "old call data")
    before = snapshot(site.user), snapshot(site.repo)
    plan = reset.perform_reset(site.repo, site.home, "hermes", keep_config=True)
    assert before == (snapshot(site.user), snapshot(site.repo))
    paths = {item["path"] for item in plan["paths"]}
    assert str(site.user / "state/hfp-mcp/backups") in paths
    assert str(site.user / "state/hfp-mcp/control.token") not in paths
    assert str(site.user / ".config/hfp-mcp") not in paths
    assert str(site.user / ".config/hfp-mcp/.env") not in paths
    assert "Keep existing environment, routing and credentials" in capsys.readouterr().out


def former_configuration(site):
    routing = site.user / ".config/hfp-mcp/config.yaml"
    (site.user / ".config/hfp-mcp/routing.yaml").rename(routing)
    daemon = site.user / ".config/hfp-mcp.env"
    (routing.parent / ".env").rename(daemon)
    daemon.write_text(f'HFP_MCP_CONFIG="{routing}"\nHFP_MCP_BEARER_TOKEN=discard-control-secret\n')
    with (site.home / ".env").open("a") as stream:
        stream.write(f'HFP_MCP_CONFIG="{routing}"\n')
    return daemon, routing


def test_full_reset_cleans_former_paths_and_native_work_without_touching_shared_data(installation, native):
    site = installation
    daemon, routing = former_configuration(site)
    unrelated = write(site.user / ".config/unrelated.env", "OTHER_KEY=retain\n")
    native_before = (site.home / "state.db").read_bytes()

    plan = reset.perform_reset(site.repo, site.home, "hermes", apply=True)

    assert plan["daemon_values"]["HFP_MCP_BEARER_TOKEN"] == "discard-control-secret"
    assert plan["profiles"][0]["routing_path"] == str(routing)
    assert not daemon.exists() and not routing.parent.exists()
    assert not (site.home / "hfp-phone").exists() and not site.old.exists()
    assert set(native.records) == {"unrelated-root"}
    assert [row["id"] for row in native.read_jobs()] == ["unrelated-job"]
    assert (site.home / "state.db").read_bytes() == native_before
    assert (site.home / "profiles/unrelated/.env").read_text() == "HFP_NOT_OURS=leave-unrelated-profile\n"
    assert unrelated.read_text() == "OTHER_KEY=retain\n"
    assert "API_SERVER_KEY=shared-api-secret" in (site.home / ".env").read_text()
    assert "PROVIDER_KEY=keep-provider-secret" in (site.home / ".env").read_text()


@pytest.mark.parametrize("apply", [False, True])
def test_old_installation_cannot_preserve_config_across_clean_boundary(installation, native, apply):
    site = installation
    former_configuration(site)
    before = snapshot(site.user), snapshot(site.repo)

    with pytest.raises(ValueError, match="full reset|clean.install"):
        reset.perform_reset(site.repo, site.home, "hermes", apply=apply, keep_config=True)

    assert (snapshot(site.user), snapshot(site.repo)) == before
    assert native.events == []


@pytest.mark.parametrize("current_receipt", [False, True])
def test_keep_config_retry_uses_only_current_epoch_reset_receipt_after_environment_removal(
    current_installation, native, current_receipt,
):
    from setup import management
    site = current_installation
    target = site.old.resolve()
    shutil.rmtree(target)
    assert site.old.is_symlink() and not site.old.exists()
    management.write_state({
        "format": 1, "installation_epoch": reset.runtime.INSTALLATION_EPOCH if current_receipt else 0,
        "repo": str(site.repo), "mode": "enabled", "admissions_closed": True,
        "operation": {"id": "pending-preserving-reset", "action": "reset", "keep_config": True},
    })
    before = snapshot(site.user), snapshot(site.repo)

    if current_receipt:
        plan = reset.perform_reset(site.repo, site.home, "hermes", keep_config=True)
        assert str(site.user / ".config/hfp-mcp") in plan["preserved"]
    else:
        with pytest.raises(ValueError, match="clean.install|full reset"):
            reset.perform_reset(site.repo, site.home, "hermes", keep_config=True)
        assert native.events == []

    assert (snapshot(site.user), snapshot(site.repo)) == before


@pytest.mark.parametrize("kind", ["environment", "routing"])
def test_conflicting_former_and_current_files_refuse_cleanup_before_native_changes(installation, native, kind):
    site = installation
    if kind == "environment":
        write(site.user / ".config/hfp-mcp.env", "HFP_MCP_BEARER_TOKEN=different\n")
    else:
        write(site.user / ".config/hfp-mcp/config.yaml", "phone: {version: 1}\n")
    before = snapshot(site.user), snapshot(site.repo)

    with pytest.raises(ValueError, match="Conflicting current and former"):
        reset.perform_reset(site.repo, site.home, "hermes", apply=True)

    assert (snapshot(site.user), snapshot(site.repo)) == before
    assert native.events == []


def test_unrecognized_former_environment_is_not_deleted(installation, native):
    path = write(installation.user / ".config/hfp-mcp.env", "OTHER_SECRET=unrelated\n")
    (installation.user / ".config/hfp-mcp/.env").unlink()
    before = snapshot(installation.user), snapshot(installation.repo)

    with pytest.raises(ValueError, match="ownership of the former"):
        reset.perform_reset(installation.repo, installation.home, "hermes", apply=True)

    assert (snapshot(installation.user), snapshot(installation.repo)) == before
    assert path.read_text() == "OTHER_SECRET=unrelated\n" and native.events == []


@pytest.mark.parametrize("keep_config", [False, True])
def test_reset_tracks_current_routing_path_and_preserves_only_when_requested(current_installation, native, keep_config):
    site = current_installation
    routing = site.user / ".config/hfp-mcp/routing.yaml"
    daemon = routing.parent / ".env"
    original = {p: (p.read_bytes(), reset.identity(p)) for p in (routing, daemon)}

    plan = reset.perform_reset(site.repo, site.home, "hermes", apply=True, keep_config=keep_config)

    assert plan["profiles"][0]["routing_path"] == str(routing)
    if keep_config:
        assert {p: (p.read_bytes(), reset.identity(p)) for p in (routing, daemon)} == original
    else:
        assert not routing.exists() and not daemon.exists()
    assert set(native.records) == {"unrelated-root"}


def test_keep_config_state_child_symlink_is_removed_without_following_target(current_installation, native, tmp_path):
    external = write(tmp_path / "unrelated-secret", "keep unrelated data")
    link = current_installation.user / "state/hfp-mcp/old-link"
    link.symlink_to(external)
    reset.perform_reset(current_installation.repo, current_installation.home, "hermes", apply=True, keep_config=True)
    assert not link.is_symlink() and external.read_text() == "keep unrelated data"


def test_keep_config_refuses_symlinked_credential_before_mutation(current_installation, native, tmp_path):
    token = current_installation.user / "state/hfp-mcp/control.token"
    token.unlink()
    external = write(tmp_path / "unrelated-secret", "keep unrelated data")
    token.symlink_to(external)
    before = snapshot(current_installation.user), snapshot(current_installation.repo)
    with pytest.raises(ValueError, match="symlink"):
        reset.perform_reset(current_installation.repo, current_installation.home, "hermes", apply=True, keep_config=True)
    assert before == (snapshot(current_installation.user), snapshot(current_installation.repo))
    assert native.events == [] and external.read_text() == "keep unrelated data"


def test_keep_config_allows_sqlite_checkpoint_during_guarded_daemon_shutdown(current_installation, native, monkeypatch):
    site = current_installation
    path = site.user / "state/hfp-mcp/calls.db"
    path.unlink()
    db = sqlite3.connect(path)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE example (private_data TEXT)")
    db.execute("INSERT INTO example VALUES ('discard call data')")
    db.commit()
    initial = reset.identity(path)
    service = reset.runtime.systemctl
    checkpoints = []
    def stop(action, unit):
        service(action, unit)
        if action == "stop":
            db.close()
            checkpoints.append(reset.identity(path) != initial)
    monkeypatch.setattr(reset.runtime, "systemctl", stop)
    native.control["daemon_active"] = True
    try:
        reset.perform_reset(site.repo, site.home, "hermes", apply=True, keep_config=True)
        assert checkpoints == [True]
        assert not path.exists() and not Path(str(path) + "-wal").exists()
        assert (site.user / "state/hfp-mcp/control.token").read_text() == "discard-control-secret"
    finally:
        db.close()


def test_keep_config_refuses_replaced_state_directory_after_shutdown(current_installation, native, monkeypatch):
    site = current_installation
    state = site.user / "state/hfp-mcp"
    service = reset.runtime.systemctl
    def replace(action, unit):
        service(action, unit)
        if action == "stop":
            state.rename(state.with_name("saved-state"))
            write(state / "unrelated.txt", "keep replacement data")
    monkeypatch.setattr(reset.runtime, "systemctl", replace)
    native.control["daemon_active"] = True
    with pytest.raises(ValueError, match="state directory changed"):
        reset.perform_reset(site.repo, site.home, "hermes", apply=True, keep_config=True)
    assert (state / "unrelated.txt").read_text() == "keep replacement data"
    assert not any(event[0] in {"remove-job", "remove-session", "remove-plugin"} for event in native.events)


def test_apply_can_repeat_after_partial_native_cleanup(installation, native):
    site = installation
    native.control["guarded_session"] = "managed-root"
    with pytest.raises(RuntimeError, match="guarded"):
        reset.perform_reset(site.repo, site.home, "hermes", apply=True)
    assert (site.home / "hfp-phone/callers.sqlite3").exists()
    assert (site.home / "plugins/hfp-phone").exists()
    assert not any(event[0] == "remove-plugin" for event in native.events)
    native.control["guarded_session"] = None
    reset.perform_reset(site.repo, site.home, "hermes", apply=True)
    reset.perform_reset(site.repo, site.home, "hermes", apply=True)
    assert set(native.records) == {"unrelated-root"}
    assert [job["id"] for job in native.read_jobs()] == ["unrelated-job"]


def test_busy_gateway_refuses_before_disabling_daemon_or_deleting_data(installation, native):
    before = snapshot(installation.user)
    native.control["busy_gateway"] = True
    with pytest.raises(subprocess.CalledProcessError):
        reset.perform_reset(installation.repo, installation.home, "hermes", apply=True)
    assert snapshot(installation.user) == before
    assert not any(event[0] in {"service", "remove-job", "remove-session", "remove-plugin"} for event in native.events)


def test_failure_to_stop_daemon_refuses_cleanup(installation, native):
    native.control.update(daemon_active=True, daemon_stop_fails=True)
    with pytest.raises(ValueError, match="stop|active|still running"):
        reset.perform_reset(installation.repo, installation.home, "hermes", apply=True)
    assert not any(event[0] in {"remove-job", "remove-session", "remove-plugin"} for event in native.events)


def test_unmanaged_daemon_listener_refuses_without_any_mutation(installation, native, monkeypatch):
    def still_listening(values):
        raise ValueError("Unmanaged daemon is listening")

    monkeypatch.setattr(reset, "daemon_absent", still_listening)
    before = snapshot(installation.user), snapshot(installation.repo)
    with pytest.raises(ValueError, match="Unmanaged daemon"):
        reset.perform_reset(installation.repo, installation.home, "hermes", apply=True)
    assert before == (snapshot(installation.user), snapshot(installation.repo))
    assert not any(event[0] in {"service", "run", "remove-job", "remove-session", "remove-plugin"} for event in native.events)


@pytest.mark.parametrize("url,expected", [
    ("http://127.0.0.1:8000/mcp/", "http://127.0.0.1:8000"),
    ("https://localhost/mcp/", "https://localhost"),
    ("https://[::1]:8443/mcp", "https://[::1]:8443"),
])
def test_lifecycle_accepts_supported_tls_and_trailing_slash_loopback_urls(url, expected):
    assert reset.daemon_base({"HFP_MCP_DAEMON_URL": url}) == expected


@pytest.mark.parametrize("url", [
    "https://remote.example/mcp", "ftp://localhost/mcp", "http://user:secret@localhost/mcp",
    "http://:secret@localhost/mcp", "http://localhost/mcp?query=secret",
    "http://localhost/mcp#fragment", "http://localhost/unrelated",
])
def test_lifecycle_refuses_nonlocal_or_ambiguous_daemon_urls(url):
    with pytest.raises(ValueError, match="supported loopback URL"):
        reset.daemon_base({"HFP_MCP_DAEMON_URL": url})


@pytest.mark.parametrize("url,port", [("https://localhost/mcp/", 443),
                                      ("https://[::1]:8443/mcp/", 8443),
                                      ("http://localhost/mcp/", 80)])
def test_daemon_absence_uses_the_url_protocol_default_port(monkeypatch, url, port):
    observed = []
    def refused(address, timeout):
        observed.append((address, timeout))
        raise ConnectionRefusedError
    monkeypatch.setattr(reset.socket, "create_connection", refused)
    reset.daemon_absent({"HFP_MCP_DAEMON_URL": url})
    assert observed == [((("::1" if "[::1]" in url else "localhost"), port), 3)]


def test_daemon_idle_uses_authenticated_tls_control_paths(monkeypatch):
    observed = []
    def response(request, timeout):
        observed.append((request.full_url, request.get_header("Authorization"), timeout))
        value = ({"call": {"state": "idle"}} if request.full_url.endswith("/v1/state")
                 else {"enabled": True, "state": "idle", "scheduled_callbacks": []})
        return io.StringIO(json.dumps(value))
    monkeypatch.setattr(reset, "urlopen", response)
    reset.daemon_idle({"HFP_MCP_DAEMON_URL": "https://localhost/mcp/",
                       "HFP_MCP_BEARER_TOKEN": "synthetic-token"})
    assert observed == [("https://localhost/v1/state", "Bearer synthetic-token", 5),
                        ("https://localhost/v1/phone", "Bearer synthetic-token", 5)]


def test_active_task_blocks_preview_without_mutation(installation, native):
    with sqlite3.connect(installation.caller_path) as db:
        db.execute("UPDATE phone_tasks SET data=?", (json.dumps({"status": "running"}),))
    before = snapshot(installation.user)
    with pytest.raises(ValueError, match="active"):
        reset.perform_reset(installation.repo, installation.home, "hermes")
    assert snapshot(installation.user) == before


def test_busy_native_fence_preserves_jobs_sessions_and_ledgers(installation, native):
    native.control["fence"] = False
    info = reset.native_inventory(reset.profile_inventory(installation.home))
    before = snapshot(installation.user)
    with pytest.raises(ValueError, match="fence"):
        reset.native_cleanup(info)
    assert snapshot(installation.user) == before
    assert set(native.records) == {"managed-root", "task-root", "followup-root", "unrelated-root"}


def test_gateway_that_remains_live_refuses_native_cleanup(installation, native):
    native.control["gateway_pid"] = 123
    info = reset.native_inventory(reset.profile_inventory(installation.home))
    before = snapshot(installation.user)
    with pytest.raises(ValueError, match="gateway.*running"):
        reset.native_cleanup(info)
    assert snapshot(installation.user) == before
    assert not any(event[0].startswith("remove-") for event in native.events)


def test_shutdown_admission_change_retains_ledgers_and_skips_native_removal(installation, native, monkeypatch):
    original = reset.runtime.run

    def admit_during_shutdown(command, **kwargs):
        result = original(command, **kwargs)
        if command[-2:] == ["gateway", "stop"]:
            with sqlite3.connect(installation.caller_path) as db:
                db.execute("UPDATE phone_tasks SET data=?", (json.dumps({"status": "running"}),))
        return result

    monkeypatch.setattr(reset.runtime, "run", admit_during_shutdown)
    with pytest.raises(ValueError, match="work changed"):
        reset.perform_reset(installation.repo, installation.home, "hermes", apply=True)
    assert installation.caller_path.exists()
    assert not any(event[0].startswith("remove-") for event in native.events)


@pytest.mark.parametrize("status", ["claimed", "running", "unknown"])
def test_native_unresolved_execution_blocks_only_linked_phone_jobs(installation, status):
    path = installation.home / "cron/executions.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE executions (job_id TEXT, status TEXT)")
        db.execute("INSERT INTO executions VALUES (?,?)", ("call-job", status))
    with pytest.raises(ValueError, match="active or unresolved"):
        reset.native_inventory(reset.profile_inventory(installation.home))
    with sqlite3.connect(path) as db:
        db.execute("UPDATE executions SET job_id='unrelated-job'")
    assert reset.native_inventory(reset.profile_inventory(installation.home))["jobs"]


def test_changed_script_identity_refuses_without_removing_anything(installation):
    marker = installation.scripts["call-job"][0]
    write(installation.home / "scripts" / marker, "print('unrelated script now')\n")
    before = snapshot(installation.user)
    with pytest.raises(ValueError, match="identity changed"):
        reset.native_inventory(reset.profile_inventory(installation.home))
    assert snapshot(installation.user) == before


def test_linked_job_cannot_claim_unrelated_script(installation):
    path = installation.home / "cron/jobs.json"
    jobs = json.loads(path.read_text())
    jobs[0]["script"] = "keep.py"
    path.write_text(json.dumps(jobs))
    with pytest.raises(ValueError, match="not a generated HFP runner|ambiguous"):
        reset.native_inventory(reset.profile_inventory(installation.home))


def test_owned_directory_nested_symlink_does_not_delete_external_target(installation, native, tmp_path):
    outside = write(tmp_path / "outside/private", "unrelated outside data")
    (installation.home / "hfp-phone/external").symlink_to(outside.parent, target_is_directory=True)
    reset.perform_reset(installation.repo, installation.home, "hermes", apply=True)
    assert outside.read_text() == "unrelated outside data"


def test_symlink_owned_root_and_symlink_ancestor_are_rejected(installation, tmp_path):
    directory = installation.user / "state/hfp-mcp"
    outside = tmp_path / "outside"
    shutil.move(directory, outside)
    directory.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        reset.discover(installation.repo, installation.home)
    with pytest.raises(ValueError, match="symlink"):
        reset.safe_path(directory / "calls.db")


def test_parent_traversal_is_rejected_before_symlink_normalization(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / "alias").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="traversal|symlink"):
        reset.safe_path(tmp_path / "alias/../target")


def test_venv_link_outside_checkout_is_rejected(installation, tmp_path):
    shutil.rmtree(installation.old)
    outside = tmp_path / "outside-venv"
    outside.mkdir()
    installation.old.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="outside"):
        reset.discover(installation.repo, installation.home)


def test_selected_versioned_venv_requires_owned_record(installation):
    shutil.rmtree(installation.old)
    target = installation.repo / ".venv-unknown"
    target.mkdir()
    installation.old.symlink_to(target.name, target_is_directory=True)
    with pytest.raises(ValueError, match="record|environment|ownership"):
        reset.discover(installation.repo, installation.home)


def test_valid_selected_versioned_environment_is_included(installation):
    shutil.rmtree(installation.old)
    target = installation.repo / ".venv-recorded"
    target.mkdir()
    write(target / reset.runtime.RECORD, json.dumps({"format": 1, "extras": ["daemon"]}))
    installation.old.symlink_to(target.name, target_is_directory=True)
    paths = {item["path"] for item in reset.discover(installation.repo, installation.home)["paths"]}
    assert str(target) in paths and str(installation.old) in paths


@pytest.mark.parametrize("source", ["process", "profile", "daemon", "yaml"])
def test_custom_external_state_path_is_rejected(installation, monkeypatch, source):
    custom = installation.user / "unrelated.db"
    write(custom, "keep outside state")
    if source == "process":
        monkeypatch.setenv("HFP_MCP_DATABASE", str(custom))
    elif source == "profile":
        with (installation.home / ".env").open("a") as stream:
            stream.write(f"HFP_MCP_DATABASE={custom}\n")
    elif source == "daemon":
        with (installation.user / ".config/hfp-mcp/.env").open("a") as stream:
            stream.write(f"HFP_MCP_DATABASE={custom}\n")
    else:
        write(installation.user / ".config/hfp-mcp/routing.yaml", f"privacy:\n  database_file: {custom}\n")
    with pytest.raises(ValueError, match="Custom|custom|state path"):
        plan = reset.discover(installation.repo, installation.home)
        reset.native_inventory(plan["profiles"][0])
    assert custom.read_text() == "keep outside state"


def test_custom_shared_yaml_is_refused_and_not_overwritten(installation):
    shared = write(installation.user / "shared.yaml", "other_plugin: keep\nphone: invalid-old-config\n")
    write(installation.user / ".config/hfp-mcp/.env", f"HFP_MCP_CONFIG={shared}\n")
    with pytest.raises(ValueError, match="Custom/shared"):
        reset.discover(installation.repo, installation.home)
    assert shared.read_text() == "other_plugin: keep\nphone: invalid-old-config\n"


def test_duplicate_shared_yaml_is_refused_before_rewrite(installation):
    write(installation.home / "config.yaml", "model: first\nmodel: second\n")
    before = snapshot(installation.user)
    with pytest.raises(ValueError, match="duplicate|Duplicate"):
        reset.native_inventory(reset.profile_inventory(installation.home))
    assert snapshot(installation.user) == before


def test_environment_stripping_preserves_provider_and_shell_literal_values(tmp_path):
    path = write(tmp_path / ".env", "# keep comment\nAPI_SERVER_KEY=shared\nPROVIDER_KEY='$(do-not-run)'\nexport HFP_HERMES_BRIDGE_KEY=discard\n HFP_MCP_CONFIG=discard\n")
    reset.strip_env(path)
    assert path.read_text() == "# keep comment\nAPI_SERVER_KEY=shared\nPROVIDER_KEY='$(do-not-run)'\n"
    assert path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("operation", [reset.env_values, reset.strip_env])
def test_multiline_provider_value_cannot_be_misclassified_as_hfp_assignment(tmp_path, operation):
    content = "PROVIDER_KEY='provider-first-line\nHFP_INTERIOR=provider-second-line\n'\nHFP_MCP_CONFIG=actual-phone-path\n"
    path = write(tmp_path / ".env", content)
    with pytest.raises(ValueError, match="environment|assignment|multiline"):
        operation(path)
    assert path.read_text() == content


def test_readonly_legacy_database_does_not_create_or_change_source_sidecars(tmp_path):
    source = tmp_path / "original"
    source.mkdir()
    path = source / "ledger.sqlite3"
    writer = sqlite3.connect(path)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("CREATE TABLE records (value TEXT)")
        writer.execute("INSERT INTO records VALUES ('committed-in-WAL')")
        writer.commit()
        # Exercise the missing-SHM case without opening the original as another SQLite reader.
        Path(str(path) + "-shm").unlink()
        before = snapshot(source)
        with reset.readonly_db(path) as reader:
            assert reader.execute("SELECT value FROM records").fetchone()[0] == "committed-in-WAL"
            with pytest.raises(sqlite3.OperationalError):
                reader.execute("INSERT INTO records VALUES ('forbidden')")
        assert snapshot(source) == before
    finally:
        writer.close()


def test_legacy_task_reminder_receipt_job_id_is_discovered_and_resettable(installation, native):
    site = installation
    marker = "hfp-message-" + "a" * 64 + ".py"
    write(site.home / "scripts" / marker, "print('Reminder: Phone-originated reminder.')\n")
    jobs = native.read_jobs()
    jobs.append({"id": "legacy-reminder", "script": marker, "no_agent": True, "state": "scheduled"})
    (site.home / "cron/jobs.json").write_text(json.dumps(jobs))
    with sqlite3.connect(site.caller_path) as db:
        db.execute("UPDATE phone_tasks SET data=?", (json.dumps({"status": "completed", "schedule_receipts": [{"job_id": "legacy-reminder"}]}),))
    assert "legacy-reminder" in reset.profile_inventory(site.home)["job_ids"]
    reset.perform_reset(site.repo, site.home, "hermes", apply=True)
    assert not (site.home / "scripts" / marker).exists()
    assert [job["id"] for job in native.read_jobs()] == ["unrelated-job"]


def test_operation_receipts_recover_plain_and_nested_native_job_ids(installation):
    with sqlite3.connect(installation.home / "hfp-phone/workflows.sqlite3") as db:
        db.execute("CREATE TABLE phone_workflow_operations (data TEXT)")
        db.execute("INSERT INTO phone_workflow_operations VALUES (?)", (json.dumps({
            "job_id": "operation-job", "reminder": {"job_id": "operation-reminder"},
            "callback": {"cron_job_id": "operation-callback"},
        }),))
    assert {"operation-job", "operation-reminder", "operation-callback"} <= set(reset.profile_inventory(installation.home)["job_ids"])


def test_unresolved_operation_refuses_before_ownership_ledger_deletion(installation, native):
    with sqlite3.connect(installation.home / "hfp-phone/workflows.sqlite3") as db:
        db.execute("CREATE TABLE phone_workflow_operations (data TEXT)")
        db.execute("INSERT INTO phone_workflow_operations VALUES (NULL)")
    before = snapshot(installation.user)
    with pytest.raises(ValueError, match="Unresolved phone operation"):
        reset.perform_reset(installation.repo, installation.home, "hermes", apply=True)
    assert snapshot(installation.user) == before
    assert not native.events


@pytest.mark.parametrize("plugin", ["hfp-call-awareness", "hfp-phone.backup-old"])
def test_named_profile_with_only_legacy_plugin_is_discovered(installation, plugin):
    profile = installation.home / "profiles/old-phone"
    write(profile / "config.yaml", "model: preserve-profile\n")
    write(profile / "plugins" / plugin / "plugin.yaml", "name: hfp-call-awareness\n")
    plan = reset.discover(installation.repo, installation.home)
    assert {item["home"] for item in plan["profiles"]} == {str(installation.home), str(profile)}
    info = next(item for item in plan["profiles"] if item["home"] == str(profile))
    assert reset.native_inventory(info)["plugins"] == [plugin]


def test_stale_plugin_registration_is_removed_after_tree_is_already_gone(installation, native):
    shutil.rmtree(installation.home / "plugins/hfp-phone")
    reset.perform_reset(installation.repo, installation.home, "hermes", apply=True)
    config = yaml.safe_load((installation.home / "config.yaml").read_text())
    assert config["plugins"]["enabled"] == ["other-plugin"]
    assert config["plugins"]["disabled"] == []
    assert set(config["plugins"]["entries"]) == {"other-plugin"}


def test_reset_target_replacement_is_not_deleted(installation, tmp_path):
    path = write(tmp_path / "owned.txt", "original")
    item = {"path": str(path), "identity": reset.identity(path), "link": False}
    path.unlink()
    write(path, "different file at same name")
    with pytest.raises(ValueError, match="changed"):
        reset.remove_path(item)
    assert path.read_text() == "different file at same name"


def test_managed_child_preserves_launcher_boundary_and_private_payload(installation, monkeypatch):
    captured = {}

    def command(launcher, script, arguments, *, env):
        assert launcher == "selected-hermes"
        assert script == Path(reset.__file__).resolve()
        captured.update(arguments=arguments, env=env)
        return ["managed-runtime", "--bootstrap-and-lease"]

    def run(argv, **kwargs):
        assert argv == ["managed-runtime", "--bootstrap-and-lease"]
        assert kwargs["capture_output"] and kwargs["text"] and kwargs["timeout"] == 300
        path = Path(captured["arguments"][-1])
        assert path.stat().st_mode & 0o777 == 0o600
        assert json.loads(path.read_text()) == {"only": "owned identities"}
        return subprocess.CompletedProcess(argv, 0, stdout='native informational output\n{"ok": true}\n', stderr="")

    monkeypatch.setattr(reset, "managed_script_command", command)
    monkeypatch.setattr(reset.subprocess, "run", run)
    assert reset.managed("selected-hermes", installation.home, "inventory", {"only": "owned identities"}) == {"ok": True}
    assert captured["env"]["HERMES_HOME"] == str(installation.home)
    assert captured["env"]["HERMES_DISABLE_LAZY_INSTALLS"] == "1"
    assert captured["env"]["PYTHONDONTWRITEBYTECODE"] == "1"
    assert not Path(captured["arguments"][-1]).exists()


def test_managed_failure_identifies_phase_without_echoing_native_secrets(installation, monkeypatch):
    monkeypatch.setattr(reset, "managed_script_command", lambda *a, **kw: ["managed-runtime"])
    monkeypatch.setattr(reset.subprocess, "run", lambda argv, **kw:
                        subprocess.CompletedProcess(argv, 75, stdout="", stderr="Traceback: private-native-secret"))
    with pytest.raises(ValueError, match="cleanup") as error:
        reset.managed("hermes", installation.home, "cleanup", {})
    assert "75" in str(error.value)
    assert "private-native-secret" not in str(error.value)
    assert "Traceback" not in str(error.value)
