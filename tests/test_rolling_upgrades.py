"""Exercise complete guarded updates on synthetic generation-1 data, never live hosts."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import subprocess

import pytest

from setup import cli, git_update, install_hermes, lifecycle, management, reset, runtime, update, upgrades
from tests.test_runtime_update import deployment, contents


DATABASE = """
from setup.reset import readonly_db

def verify(context):
    with readonly_db(context.state_dir / "calls.db") as db:
        return "revision" in [row[1] for row in db.execute("PRAGMA table_info(ledger)")]

def apply(context):
    context.transaction(context.state_dir / "calls.db",
                        lambda db: db.execute("ALTER TABLE ledger ADD COLUMN revision INTEGER DEFAULT 0"))
"""
PROFILE = """
def verify(context):
    return (context.profile / "hfp-phone/migrated").exists()

def apply(context):
    marker = context.profile / "hfp-phone/migrated"
    context.atomic_text(marker, "ready")
"""
MANUAL = """
def verify(context):
    return (context.state_dir / "operator-ready").is_file()
"""
SETTINGS = """
def verify(context):
    return 'new_setting' in context.routing.read_text()

def apply(context):
    context.atomic_text(context.routing, context.routing.read_text() + "new_setting: true\\n")
"""


def registry(repo, *steps, **options):
    manifest = {"format": 1, "epoch": 1, "steps": [], **options}
    for number, (scope, code) in enumerate(steps, 1):
        step = {"id": number, "kind": "automatic", "scope": scope,
                "handler": f"change_{number}", "summary": f"Change {number}"}
        if code == MANUAL:
            step.update(kind="manual", instructions="Create the operator-ready file.")
        manifest["steps"].append(step)
        path = repo / "setup/migrations" / (step["handler"] + ".py")
        path.parent.mkdir(exist_ok=True)
        path.write_text(code)
    (repo / upgrades.MANIFEST).write_text(json.dumps(manifest))
    return manifest


@pytest.fixture
def site(deployment, monkeypatch):
    repo, home, old, states, commands, failure = deployment
    directory = Path(os.environ["XDG_STATE_HOME"]) / "hfp-mcp"
    directory.mkdir(parents=True)
    with sqlite3.connect(directory / "calls.db") as db:
        db.execute("CREATE TABLE ledger(data TEXT)")
        db.execute("INSERT INTO ledger VALUES ('saved call')")
    settings = Path.home() / ".config/hfp-mcp"
    settings.mkdir(parents=True)
    (settings / "routing.yaml").write_text("original: true\n")
    (home / "hfp-phone").mkdir()
    (home / "hfp-phone/callers.key").write_bytes(b"private test material")
    monkeypatch.setattr(lifecycle, "gateway_running", lambda *a: False)
    monkeypatch.setattr(reset, "daemon_absent", lambda *a: None)
    original_run = runtime.run
    def run(command, **kwargs):
        if repo / "setup/install_hermes.py" in command:
            profile = Path(command[command.index("--home") + 1])
            manifest = upgrades.local_manifest(repo)
            install_hermes.check_plugin_level(repo, profile, manifest, prepared_daemon=True)
            result = original_run(command, **kwargs)
            metadata = profile / "plugins/.install-metadata.json"
            data = json.loads(metadata.read_text())
            data["hfp-phone"].update(upgrades.receipt(manifest))
            metadata.write_text(json.dumps(data))
            return result
        return original_run(command, **kwargs)
    monkeypatch.setattr(runtime, "run", run)
    monkeypatch.delenv("HFP_MCP_ENV_FILE", raising=False)
    monkeypatch.delenv("HFP_MCP_CONFIG", raising=False)
    return repo, home, directory, states, commands, failure


def rows(directory):
    with sqlite3.connect(directory / "calls.db") as db:
        return db.execute("SELECT * FROM ledger").fetchall()


def test_initial_adoption_is_zero_even_with_installed_dirty_identity(site):
    repo, home, directory, states, commands, _ = site
    path = repo / ".venv" / runtime.RECORD
    record = json.loads(path.read_text())
    record.update(git_dirty=True, git_commit=None)
    path.write_text(json.dumps(record))
    observed = update.perform_update(repo, check=True)
    assert observed["state"] == "ready" and observed["steps"] == []
    assert not management.state_path().exists()
    assert update.perform_update(repo)["state"] == "complete"
    saved = management.read_state()
    assert saved["migration_level"] == runtime.read_installation(repo)[1]["migration_level"] == 0
    assert "upgrade" not in saved and rows(directory) == [("saved call",)]


def test_skipped_commits_manual_blocker_precedes_backup_and_all_writes(site):
    repo, home, directory, states, commands, _ = site
    registry(repo, ("daemon", DATABASE), ("config", MANUAL), ("profile", PROFILE))
    before = contents(home), contents(directory)
    for options in ({"check": True}, {}, {"prepare_backup": True}):
        with pytest.raises(upgrades.Blocked, match="operator-ready") as exc:
            update.perform_update(repo, **options)
        assert exc.value.report["state"] == "manual"
    assert all(states.values()) and not commands and not management.state_path().exists()
    assert before == (contents(home), contents(directory))
    (directory / "operator-ready").touch()
    assert update.perform_update(repo)["state"] == "backup_required"
    assert not commands and not management.state_path().exists()


def test_multi_profile_migration_and_atomic_settings_after_operator_backup(site):
    repo, home, directory, states, commands, _ = site
    other = home / "profiles/secondary"
    (other / "hfp-phone").mkdir(parents=True)
    (other / "plugins").mkdir()
    (other / "config.yaml").write_text("model: preserved\n")
    (other / "plugins/.install-metadata.json").write_bytes((home / "plugins/.install-metadata.json").read_bytes())
    registry(repo, ("daemon", DATABASE), ("config", SETTINGS), ("profile", PROFILE))
    original = runtime.read_installation(repo)[0]
    result = update.perform_update(repo, prepare_backup=True)
    assert result["state"] == "awaiting_backup" and not any(states.values())
    assert management.read_state()["admissions_closed"]
    assert {str(directory), str(home / "hfp-phone"), str(other / "hfp-phone")} <= set(result["backup_paths"])
    assert "private test material" not in json.dumps(result)
    assert not any(str(repo / "setup/install_hermes.py") in cmd for cmd in commands)
    assert update.perform_update(repo, check=True) == result
    assert update.perform_update(repo) == result
    assert runtime.read_installation(repo)[0] == original and rows(directory) == [("saved call",)]
    with pytest.raises(ValueError, match="matching backup"):
        update.perform_update(repo, backup_confirmed="old-confirmation")
    assert rows(directory) == [("saved call",)]
    done = update.perform_update(repo, backup_confirmed=result["operation_id"])
    assert done["state"] == "complete" and all(states.values())
    assert not {"operation_id", "backup_paths"} & done.keys()
    assert rows(directory) == [("saved call", 0)]
    assert (home / "hfp-phone/callers.key").read_bytes() == b"private test material"
    for profile in (home, other):
        assert (profile / "hfp-phone/migrated").read_text() == "ready"
        assert any(str(repo / "setup/install_hermes.py") in cmd and str(profile) in cmd for cmd in commands)
    assert (Path.home() / ".config/hfp-mcp/routing.yaml").read_text() == "original: true\nnew_setting: true\n"
    assert management.read_state()["migration_level"] == runtime.read_installation(repo)[1]["migration_level"] == 3
    assert commands.count(["lifecycle", "pause"]) == commands.count(["lifecycle", "resume"]) == 1
    assert sum("venv" in cmd for cmd in commands) == 1
    with pytest.raises(ValueError, match="matching backup"):
        update.perform_update(repo, backup_confirmed=result["operation_id"])


def test_stale_backup_requires_new_confirmation_and_cancel_restores_old_mode(site):
    repo, home, directory, states, commands, _ = site
    registry(repo, ("daemon", DATABASE))
    previous = runtime.read_installation(repo)[0]
    window = update.perform_update(repo, prepare_backup=True)
    (home / "hfp-phone/callers.key").write_bytes(b"changed")
    with pytest.raises(upgrades.Blocked, match="changed during backup"):
        update.perform_update(repo, backup_confirmed=window["operation_id"])
    assert not any(states.values()) and rows(directory) == [("saved call",)]
    other = update.perform_update(repo, prepare_backup=True)
    assert other["operation_id"] != window["operation_id"]
    with pytest.raises(ValueError, match="matching backup"):
        update.perform_update(repo, backup_confirmed=window["operation_id"])
    assert update.perform_update(repo, cancel_backup=True)["state"] == "cancelled"
    assert runtime.read_installation(repo)[0] == previous and all(states.values())
    assert not management.read_state()["admissions_closed"] and "upgrade" not in management.read_state()
    assert update.perform_update(repo, check=True)["state"] == "backup_required"


def test_mid_step_crash_retries_postcondition_without_reapplying_or_fetching(site, monkeypatch):
    repo, home, directory, states, commands, failure = site
    registry(repo, ("daemon", DATABASE), ("profile", PROFILE + '    raise RuntimeError("lost reply")\n'))
    window = update.perform_update(repo, prepare_backup=True)
    with pytest.raises(ValueError, match="Migration 2 failed"):
        update.perform_update(repo, backup_confirmed=window["operation_id"])
    saved = management.read_state()
    assert saved["upgrade"]["completed"] == ["1"] and saved["admissions_closed"] and not any(states.values())
    with pytest.raises(ValueError, match="cancellable"):
        update.perform_update(repo, cancel_backup=True)
    with pytest.raises(ValueError, match="pending upgrade"):
        lifecycle._validate_action(repo, saved, "enable")
    monkeypatch.setattr(git_update, "synchronize", lambda *args, **kw: pytest.fail("retry fetched new source"))
    assert cli.update_command(repo, cli.parser().parse_args(["update"]), ["update"])["state"] == "complete"
    assert all(states.values()) and management.read_state()["migration_level"] == 2
    assert rows(directory) == [("saved call", 0)]


def test_after_activation_old_journal_remains_authoritative_and_retry_is_pinned(site):
    repo, home, directory, states, commands, failure = site
    registry(repo, ("daemon", DATABASE))
    window = update.perform_update(repo, prepare_backup=True)
    failure["step"] = "start"
    with pytest.raises(subprocess.CalledProcessError):
        update.perform_update(repo, backup_confirmed=window["operation_id"])
    assert runtime.read_installation(repo)[1]["migration_level"] == 1
    assert management.read_state().get("migration_level", 0) == 0
    assert update.perform_update(repo, check=True)["state"] == "interrupted"
    handler = repo / "setup/migrations/change_1.py"
    original = handler.read_bytes()
    handler.write_bytes(original + b"# different target\n")
    with pytest.raises(upgrades.Blocked, match="original checkout"):
        update.perform_update(repo)
    handler.write_bytes(original)
    failure["step"] = None
    update.perform_update(repo)
    assert management.read_state()["migration_level"] == 1 and all(states.values())


def test_standalone_plugin_cannot_skip_migration(site):
    repo, home, directory, states, commands, failure = site
    manifest = registry(repo, ("profile", PROFILE))
    with pytest.raises(ValueError, match="guarded hfp-mcp update"):
        install_hermes.check_plugin_level(repo, home, manifest)
    assert not commands and not (home / "hfp-phone-backups").exists()


def test_daemon_only_disabled_migration_never_starts_services(site):
    repo, home, directory, states, commands, failure = site
    path = repo / ".venv" / runtime.RECORD
    record = json.loads(path.read_text())
    record.update(hermes_home=None, hermes_launcher=None)
    path.write_text(json.dumps(record))
    management.write_state({"format": 1, "mode": "disabled", "admissions_closed": True})
    states.update({key: False for key in states})
    registry(repo, ("daemon", DATABASE))
    window = update.perform_update(repo, prepare_backup=True)
    update.perform_update(repo, backup_confirmed=window["operation_id"])
    saved = management.read_state()
    assert saved["migration_level"] == 1 and saved["admissions_closed"] and saved["mode"] == "disabled"
    assert not any(states.values()) and rows(directory) == [("saved call", 0)]
    assert update.perform_update(repo, check=True)["steps"] == []


@pytest.mark.parametrize("mode", ["keep-config", "downgrade", "fork", "epoch", "reset", "newer"])
def test_registry_refusals_do_not_recommend_erasing_newer_data(site, mode):
    repo, *_ = site
    manifest = registry(repo, ("config" if mode == "keep-config" else "daemon", DATABASE))
    record = {"installation_epoch": 1}
    if mode in {"downgrade", "fork"}:
        record.update(upgrades.receipt(manifest))
        if mode == "downgrade":
            manifest["steps"].clear()
        else:
            manifest["steps"][0]["summary"] = "Different history"
    elif mode == "epoch":
        manifest["epoch"] = 2
    elif mode == "newer":
        record["installation_epoch"] = 2
    elif mode == "reset":
        manifest["reset_config_before"] = 1
    with pytest.raises(upgrades.Blocked) as exc:
        upgrades.plan(record, record, manifest, keep_config=mode == "keep-config")
    assert exc.value.report["state"] == {"downgrade": "downgrade", "newer": "downgrade", "fork": "incompatible",
        "epoch": "reset_required", "keep-config": "manual", "reset": "reset_keep_config"}[mode]
    if mode in {"downgrade", "fork", "newer"}:
        assert "reset --" not in str(exc.value)


def test_machine_preview_and_unselected_remote_handlers(site, monkeypatch, capsys):
    repo, home, directory, states, commands, failure = site
    parser = cli.parser()
    monkeypatch.setattr(cli, "parser", lambda: parser)
    monkeypatch.setattr(cli, "REPO", repo)
    manifest = registry(repo, ("config", MANUAL))
    (repo / "setup/migrations/change_1.py").write_text("raise AssertionError('must not import remote code')")
    monkeypatch.setattr(git_update, "inspect_target", lambda *a, **kw: {
        "target": "b" * 40, "head": "a" * 40, "manifest": json.dumps(manifest), "source_sync": "remote-differs"})
    assert cli.main(["update", "--json", "--check"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["state"] == "manual" and "operator-ready" in report["next_action"]
    assert not commands and not management.state_path().exists()


def test_fresh_install_commits_latest_without_replaying_steps(site):
    repo, home, directory, states, commands, failure = site
    manifest = registry(repo, ("daemon", DATABASE))
    info = {"base_python": "/usr/bin/python3.13", "python_version": "3.13.5"}
    candidate = runtime.build_environment(repo, info, ["daemon"])
    runtime.activate(repo, candidate)
    management.prepare_installation(repo, fresh=True)
    assert management.read_state().get("migration_level") is None
    saved = management.finish_installation(repo)
    assert saved["migration_digest"] == upgrades.receipt(manifest)["migration_digest"]
    assert saved["migration_level"] == 1 and rows(directory) == [("saved call",)]


def test_preview_retains_operator_options_and_does_not_import_automatic_steps(site, capsys):
    repo, home, directory, states, commands, _ = site
    registry(repo, ("daemon", "raise AssertionError('do not import')\n" + DATABASE))
    argv = ["update", "--json", "--check", "--no-pull", "--python", "/custom host/python"]
    assert cli.update_result(repo, cli.parser().parse_args(argv), argv) == 1
    result = json.loads(capsys.readouterr().out)
    assert not result["ok"] and result["state"] == "backup_required"
    assert "hfp-mcp update --no-pull --python '/custom host/python' --prepare-backup" in result["next_action"]
    assert not commands and not management.state_path().exists()


def test_remote_reset_advice_requires_reviewing_target_before_deletion(site, monkeypatch, capsys):
    repo, home, directory, states, commands, _ = site
    revision = "c" * 40
    monkeypatch.setattr(git_update, "inspect_target", lambda *a, **kw: {
        "target": revision, "head": "a" * 40, "source_sync": "remote-differs",
        "manifest": json.dumps({"format": 1, "epoch": 2, "steps": []})})
    argv = ["update", "--json", "--check"]
    assert cli.update_result(repo, cli.parser().parse_args(argv), argv) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["state"] == "reset_required" and result["target_commit"] == revision
    assert "fast-forward" in result["next_action"] and "reset --apply" not in result["next_action"]
    assert not commands and not management.state_path().exists()


def test_custom_runtime_paths_block_migration_before_backup(site, monkeypatch):
    repo, home, directory, states, commands, _ = site
    registry(repo, ("daemon", DATABASE))
    monkeypatch.setattr(runtime, "app_probe", lambda *a, **kw: {"standard": False})
    with pytest.raises(ValueError, match="Custom HFP storage paths"):
        update.perform_update(repo, prepare_backup=True)
    assert not commands and not management.state_path().exists()


def test_gateway_restarted_after_build_blocks_migration_and_allows_cancel(site, monkeypatch):
    repo, home, directory, states, commands, _ = site
    registry(repo, ("daemon", DATABASE))
    token = update.perform_update(repo, prepare_backup=True)["operation_id"]
    monkeypatch.setattr(lifecycle, "gateway_running", lambda *a: True)
    with pytest.raises(ValueError, match="gateway restarted"):
        update.perform_update(repo, backup_confirmed=token)
    assert rows(directory) == [("saved call",)]
    assert update.perform_update(repo, cancel_backup=True)["state"] == "cancelled"


def test_failed_backup_inventory_is_still_cancellable(site, monkeypatch):
    from setup import migration_runner
    repo, home, directory, states, commands, _ = site
    registry(repo, ("daemon", DATABASE))
    def fail(context):
        raise ValueError("incomplete inventory")
    monkeypatch.setattr(migration_runner, "snapshot", fail)
    with pytest.raises(ValueError, match="incomplete inventory"):
        update.perform_update(repo, prepare_backup=True)
    assert "cancel-backup" in update.perform_update(repo, check=True)["next_action"]
    assert update.perform_update(repo, cancel_backup=True)["state"] == "cancelled"
    assert all(states.values()) and rows(directory) == [("saved call",)]


def test_cancel_after_explicit_disable_does_not_restart_services(site):
    repo, home, directory, states, commands, _ = site
    registry(repo, ("daemon", DATABASE))
    update.perform_update(repo, prepare_backup=True)
    state = management.read_state()
    state.update(mode="disabled", operation=None)
    management.write_state(state)
    assert update.perform_update(repo, cancel_backup=True)["state"] == "cancelled"
    state = management.read_state()
    assert "upgrade" not in state and state["admissions_closed"] and state["mode"] == "disabled"
    assert not any(states.values()) and rows(directory) == [("saved call",)]


def test_inconsistent_progress_cannot_skip_automatic_steps(site):
    repo, home, directory, states, commands, _ = site
    registry(repo, ("daemon", DATABASE), ("profile", PROFILE))
    token = update.perform_update(repo, prepare_backup=True)["operation_id"]
    state = management.read_state()
    state["upgrade"]["completed"] = ["2:0"]
    management.write_state(state)
    with pytest.raises(ValueError, match="Inconsistent migration progress"):
        update.perform_update(repo, backup_confirmed=token)
    assert not any(states.values()) and rows(directory) == [("saved call",)]


def test_pending_settings_migration_blocks_keep_config_reset(site):
    repo, *_ = site
    registry(repo, ("config", SETTINGS))
    with pytest.raises(ValueError, match="migrate settings"):
        reset._require_current_preservation(repo)
    assert not management.state_path().exists()


def test_unreadable_database_has_a_redacted_json_remedy(site, capsys):
    repo, home, directory, states, commands, _ = site
    registry(repo, ("profile", PROFILE))
    (home / "hfp-phone/callers.sqlite3").write_bytes(b"private damaged database contents")
    argv = ["update", "--json", "--check", "--no-pull"]
    assert cli.update_result(repo, cli.parser().parse_args(argv), argv) == 1
    output = capsys.readouterr().out
    report = json.loads(output)
    assert report["state"] == "blocked" and "Do not reset" in report["next_action"]
    assert "private" not in output and not commands and not management.state_path().exists()


def test_changed_candidate_receipt_forces_rebuild_before_confirming_backup(site):
    repo, home, directory, states, commands, _ = site
    registry(repo, ("daemon", DATABASE))
    token = update.perform_update(repo, prepare_backup=True)["operation_id"]
    prepared = repo / management.read_state()["upgrade"]["candidate"]
    (prepared / runtime.RECORD).write_text("{}")
    assert update.perform_update(repo, backup_confirmed=token)["state"] == "complete"
    assert runtime.read_installation(repo)[0] != prepared
    assert sum("venv" in cmd for cmd in commands) == 2
    assert rows(directory) == [("saved call", 0)]
