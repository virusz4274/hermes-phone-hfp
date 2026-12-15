"""The breaking install boundary refuses old data without clearing it implicitly."""

import json
from pathlib import Path

import pytest

from setup import management, runtime


def write(path, text="retained data\n"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o600)
    return path


def files(root):
    return {str(p.relative_to(root)): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    user = tmp_path / "user"
    user.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    registry = repo / "src/hfp_mcp/upgrades.json"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text('{"format":1,"epoch":1,"steps":[]}')
    home = user / ".hermes"
    write(home / "config.yaml", "model: preserve\n")
    write(home / ".env", "PROVIDER_KEY=preserve\nAPI_SERVER_KEY=shared\n")
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(user / ".local/state"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(user / "run"))
    monkeypatch.setenv("HFP_MCP_MANAGEMENT_FILE", str(user / ".local/state/hfp-mcp-management/state.json"))
    return repo, user, home


def test_clean_fresh_preflight_preserves_shared_hermes_and_operator_backups(fresh):
    repo, user, _ = fresh
    write(repo / ".local-backups/private.env", "old operator snapshot\n")
    before = files(user), files(repo)
    runtime.validate_fresh(repo)
    assert (files(user), files(repo)) == before


@pytest.mark.parametrize("relative", [
    ".config/hfp-mcp.env", ".config/hfp-mcp/.env", ".config/hfp-mcp/routing.yaml",
    ".local/state/hfp-mcp/calls.db", "run/hfp-mcp/state.json",
    ".hermes/hfp-phone/callers.sqlite3", ".hermes/plugins/hfp-phone/plugin.yaml",
    ".hermes/profiles/phone/plugins/hfp-call-awareness/plugin.yaml",
    ".hermes/plugins/hfp-phone.backup-old/plugin.yaml",
    ".hermes/scripts/hfp-phone-job.py",
    ".hermes/scripts/hfp-reminder-private.py",
])
def test_fresh_install_refuses_remaining_hfp_data_before_writes(fresh, relative):
    repo, user, _ = fresh
    write(user / relative)
    before = files(user), files(repo)
    with pytest.raises(ValueError, match="full reset|clean installation"):
        runtime.validate_fresh(repo)
    assert (files(user), files(repo)) == before


def test_profile_hfp_assignments_cannot_reintroduce_old_setup(fresh):
    repo, user, home = fresh
    write(home / ".env", "PROVIDER_KEY=preserve\nHFP_MCP_CONFIG=/old/phone.yaml\n")
    before = files(user)
    with pytest.raises(ValueError, match="profile configuration remains"):
        runtime.validate_fresh(repo)
    assert files(user) == before


@pytest.mark.parametrize("key", [
    "HFP_MCP_CONFIG", "HFP_HERMES_API_KEY", "HFP_GEMINI_API_KEY", "HFP_PHONE_SELF_NUMBER",
    "HFP_GUEST_API_KEY", "HFP_FULL_TRANSCRIPTS", "HFP_RETENTION_DAYS", "HFP_DEFAULT_REGION",
    "HFP_AT_DIAL_TIMEOUT_SECONDS", "HFP_ADAPTER_ADDRESS", "HFP_PAIRING_TIMEOUT_SECONDS",
    "HFP_ADMIN_APPROVAL_MODE", "HFP_PLAYBACK_ROOTS",
])
def test_known_hfp_settings_block_fresh_profile_reuse(fresh, key):
    repo, user, home = fresh
    path = write(home / ".env", "PROVIDER_KEY=preserve\nexport " + key + "=retained\n")
    before = files(user)
    assert runtime.has_hfp_settings(path)
    with pytest.raises(ValueError, match="profile configuration remains"):
        runtime.validate_fresh(repo)
    assert files(user) == before


def test_unrelated_and_commented_hfp_settings_do_not_claim_profile(fresh):
    repo, user, home = fresh
    path = write(home / ".env", "PROVIDER_KEY=preserve\nHFP_NOT_OURS=keep\n# HFP_GEMINI_API_KEY=comment\n")
    before = files(user)
    assert not runtime.has_hfp_settings(path)
    assert not runtime.has_hfp_settings(home / "absent.env")
    runtime.validate_fresh(repo)
    assert files(user) == before


@pytest.mark.parametrize("epoch", [None, False, True, 0, 2, "1"])
def test_old_receipt_cannot_use_keep_config_to_cross_boundary(fresh, epoch):
    repo, user, _ = fresh
    write(user / ".config/hfp-mcp/.env", "HFP_GEMINI_API_KEY=retain\n")
    receipt = {"format": 1, "mode": "not-installed", "admissions_closed": True,
               "operation": None, "installation_epoch": epoch}
    write(management.state_path(), json.dumps(receipt))
    before = files(user)
    with pytest.raises(ValueError, match="cannot cross the clean-install boundary"):
        runtime.validate_fresh(repo, keep_config=True)
    assert files(user) == before


def current_reset_receipt(repo, home=None):
    write(management.state_path(), json.dumps({
        "format": 1, "mode": "not-installed", "admissions_closed": True,
        "operation": None, "installation_epoch": runtime.INSTALLATION_EPOCH,
        "repo": str(repo), "last_operation": {"action": "reset", "complete": True},
        "hermes_home": str(home) if home is not None else None,
    }))


def test_current_epoch_reset_may_retain_config_and_control_token(fresh):
    repo, user, home = fresh
    write(user / ".config/hfp-mcp/.env", "HFP_GEMINI_API_KEY=retain\n")
    write(user / ".config/hfp-mcp/routing.yaml", "phone: {version: 1}\n")
    write(user / ".local/state/hfp-mcp/control.token", "retain-control\n")
    write(home / ".env", "PROVIDER_KEY=preserve\nHFP_MCP_CONFIG=/new/routing.yaml\n")
    current_reset_receipt(repo)
    before = files(user)
    runtime.validate_fresh(repo, keep_config=True)
    assert files(user) == before


@pytest.mark.parametrize("previous,selected,accepted", [
    (None, None, True), ("a", "a", True), ("a", "b", False),
    ("a", None, False), (None, "a", False),
])
def test_keep_config_receipt_is_bound_to_selected_hermes_home(fresh, previous, selected, accepted):
    repo, user, _ = fresh
    previous_home = user / previous if previous is not None else None
    selected_home = user / selected if selected is not None else None
    current_reset_receipt(repo, previous_home)
    before = files(user)
    if accepted:
        runtime.validate_fresh(repo, hermes_home=selected_home, keep_config=True)
    else:
        with pytest.raises(ValueError, match="cannot cross the clean-install boundary"):
            runtime.validate_fresh(repo, hermes_home=selected_home, keep_config=True)
    assert files(user) == before


@pytest.mark.parametrize("relative", [".local/state/hfp-mcp/calls.db", ".hermes/hfp-phone/workflows.sqlite3"])
def test_current_epoch_keep_config_still_refuses_runtime_history(fresh, relative):
    repo, user, _ = fresh
    current_reset_receipt(repo)
    write(user / relative)
    before = files(user)
    with pytest.raises(ValueError, match="full reset|clean installation"):
        runtime.validate_fresh(repo, keep_config=True)
    assert files(user) == before


def test_root_preflight_checks_selected_service_home_not_root_home(fresh, tmp_path, monkeypatch):
    repo, user, home = fresh
    root_home = tmp_path / "root"
    root_home.mkdir()
    monkeypatch.setenv("HOME", str(root_home))
    monkeypatch.setenv("XDG_STATE_HOME", str(root_home / "state"))
    write(user / ".local/state/hfp-mcp/calls.db")
    with pytest.raises(ValueError, match="full reset"):
        runtime.validate_fresh(repo, user_home=user, hermes_home=home, runtime_dir=user / "run")
    assert not (root_home / "state").exists()
