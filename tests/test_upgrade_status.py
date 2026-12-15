"""Host diagnostics report migration progress even with a pre-registry wheel."""
import json
import subprocess
import sys

import pytest

from setup import git_update, hermes_patch, status, upgrades


STEP = {"id": 1, "kind": "automatic", "summary": "Add a column", "scope": "daemon", "handler": "add_column"}
CHECK = {"name": "config", "status": "ok", "detail": "valid"}


@pytest.fixture
def installation(tmp_path, monkeypatch):
    env = tmp_path / ".venv-selected"
    (env / "bin").mkdir(parents=True)
    (env / "bin/python").symlink_to(sys.executable)
    (tmp_path / ".venv").symlink_to(env.name)
    record = {"format": 1, "base_python": sys.executable, "python_version": "3.13", "extras": ["daemon"],
              "installation_epoch": 1, "wheel_sha256": "a" * 64, "hermes_home": None, "hermes_launcher": None}
    (env / "hfp-install.json").write_text(json.dumps(record))
    manifest = tmp_path / upgrades.MANIFEST
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"format": 1, "epoch": 1, "steps": []}))
    state = {"format": 1, "mode": "disabled", "admissions_closed": True}
    monkeypatch.setattr(status, "_read_mode", lambda: state)
    monkeypatch.setattr(status, "_inspect_audio", lambda: {"state": "released"})
    monkeypatch.setattr(status, "_service_status", lambda remaining: {"state": "inactive", "enabled": False})
    monkeypatch.setattr(status, "_runtime_observations",
                        lambda *a, **kw: ({"configuration": {"state": "valid"}}, False))
    monkeypatch.setattr(git_update, "inspect_target", lambda *a, **kw: pytest.fail("unexpected remote inspection"))
    monkeypatch.setattr(hermes_patch, "selected_checkout", lambda *a: pytest.fail("unexpected Hermes launch"))
    return tmp_path, state


def test_status_reports_pending_levels_and_preview_without_running_a_handler(installation, capsys):
    repo, state = installation
    report, code = status.collect_status(repo)
    assert code == 0 and report["upgrade"]["state"] == "current"
    assert report["upgrade"]["from_level"] == 0
    (repo / upgrades.MANIFEST).write_text(json.dumps({"format": 1, "epoch": 1, "steps": [STEP]}))
    report, code = status.collect_status(repo)
    assert code == 0 and report["upgrade"]["state"] == "backup_required"
    assert report["upgrade"]["target_level"] == 1 and "handler" not in report["upgrade"]["steps"][0]
    status.render_status(report)
    text = capsys.readouterr().out
    assert "migration level 0 to 1" in text and "hfp-mcp update --prepare-backup" in text
    state["operation"] = {"action": "update", "phase": "awaiting-backup"}
    state["upgrade"] = {"phase": "backup", "target": upgrades.receipt(upgrades.local_manifest(repo)),
                        "from_level": 0, "window": "a" * 32, "backup_paths": ["/SECRET"]}
    report, code = status.collect_status(repo)
    assert code == 1 and report["upgrade"]["state"] == "awaiting_backup"
    assert "hfp-mcp update --check" in report["next_actions"][0]
    assert not any("enroll" in action or "Configure" in action for action in report["next_actions"])
    assert "SECRET" not in json.dumps(report) and "hfp-mcp enable" not in json.dumps(report)
    (repo / ".venv/bin/python").unlink()
    assert status.doctor(repo, ["doctor", "--json"]) == 1
    text = capsys.readouterr().out
    assert "SECRET" not in text
    runtime, upgrade = json.loads(text)
    assert runtime["status"] == upgrade["status"] == "error"
    assert upgrade["state"] == "awaiting_backup" and "update --check" in upgrade["next_action"]
    assert "awaiting backup" in upgrade["detail"] and "update --check" in upgrade["detail"]
    state["operation"]["cancel_backup"] = True
    report, code = status.collect_status(repo)
    assert code == 1 and report["upgrade"]["state"] == "interrupted"
    assert "update --cancel-backup" in report["next_actions"][0]
    state["upgrade"]["phase"] = "migrating"
    state.pop("operation")  # A later disable cannot disguise unfinished migrations.
    report, code = status.collect_status(repo)
    assert code == 1 and report["upgrade"]["state"] == "interrupted"
    assert "Retry hfp-mcp update" in report["next_actions"][0]


def test_local_patch_drift_reaches_status_and_doctor_without_hermes(installation, monkeypatch, capsys):
    repo, _ = installation
    path = repo / ".venv/hfp-install.json"
    record = json.loads(path.read_text())
    path.write_text(json.dumps({**record, "hermes_home": "/SECRET", "hermes_launcher": "/unused"}))
    monkeypatch.setattr(hermes_patch, "patch_status", lambda home: {
        "state": "drifted", "next_action": "Check hfp-mcp update --check."})
    report, code = status.collect_status(repo)
    assert code == 0 and report["upgrade"]["state"] == "hermes_attention"
    assert report["upgrade"]["hermes_patch"] == "drifted"
    assert "SECRET" not in json.dumps(report)

    def run(command, **options):
        assert command[1:5] == ["-I", "-B", "-m", "hfp_mcp.diagnostics"]
        assert command[5:] == ["doctor", "--offline", "--hermes-home", "/test", "--json"]
        return subprocess.CompletedProcess(command, 0, json.dumps([CHECK]), "SECRET")

    monkeypatch.setattr(subprocess, "run", run)
    argv = ["doctor", "--offline", "--hermes-home", "/test"]
    assert status.doctor(repo, argv) == 0
    text = capsys.readouterr().out
    assert "Hermes patch drifted" in text and "hfp-mcp update --check" in text and "SECRET" not in text
    assert status.doctor(repo, [*argv, "--json"]) == 0
    original, upgrade = json.loads(capsys.readouterr().out)
    assert original == CHECK
    assert upgrade["name"] == "upgrade" and upgrade["status"] == "warning"
    assert upgrade["state"] == "hermes_attention" and upgrade["hermes_patch"] == "drifted"


@pytest.mark.parametrize("output", ["SECRET", "[]", json.dumps([{**CHECK, "status": "error"}])])
def test_doctor_retains_runtime_failure_and_discards_invalid_output(installation, monkeypatch, capsys, output):
    repo, _ = installation
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess([], 1, output, "SECRET"))
    assert status.doctor(repo, ["doctor", "--json"]) == 1
    text = capsys.readouterr().out
    assert "SECRET" not in text
    runtime, upgrade = json.loads(text)
    assert runtime["status"] == "error" and upgrade["status"] == "ok"
