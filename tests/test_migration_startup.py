"""A service restart must never open a paused installation's writable stores."""
import sys

import pytest

from hfp_mcp import diagnostics, hermes_bridge, management_gate, phone_cli, server


def paused(phase, *, cancelling=False):
    management_gate.write_state({
        "format": 1, "mode": "enabled", "admissions_closed": True,
        "upgrade": {"phase": phase},
        "operation": {"action": "update", "cancel_backup": cancelling},
    })


@pytest.mark.parametrize("phase", ["backup", "migrating"])
@pytest.mark.parametrize("transport", ["stdio", "streamable-http"])
def test_server_stops_before_token_or_ledger_setup(phase, transport, monkeypatch, capsys):
    paused(phase)
    monkeypatch.setattr(sys, "argv", ["hfp-mcp-server", "--transport", transport])
    monkeypatch.setattr(server.RuntimeConfig, "load", lambda **kw: pytest.fail("started daemon setup"))
    with pytest.raises(SystemExit) as exc:
        server.main()
    assert exc.value.code == 1
    assert "hfp-mcp status" in capsys.readouterr().err


@pytest.mark.parametrize("phase", ["backup", "migrating"])
def test_gateway_and_standalone_commands_do_not_open_paused_data(phase, tmp_path, monkeypatch, capsys):
    paused(phase)

    def unexpected(*args, **kwargs):
        pytest.fail("opened a paused store")

    monkeypatch.setattr(hermes_bridge, "CallerStore", unexpected)
    monkeypatch.setattr(phone_cli, "CallerStore", unexpected)
    monkeypatch.setattr(diagnostics, "_enroll_locked", unexpected)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    with pytest.raises(management_gate.ManagementDisabled, match="hfp-mcp status"):
        hermes_bridge.register(None)
    path = tmp_path / "callers.sqlite3"
    path.touch()
    for action in ("inspect", "forget"):
        assert diagnostics.main(["caller", action, "--store", str(path), "--profile", "default",
                                 "--number", "+12025550123"]) == 1
        assert "hfp-mcp status" in capsys.readouterr().err
    assert diagnostics.main(["enroll"]) == 1
    assert "hfp-mcp status" in capsys.readouterr().err


@pytest.mark.parametrize(("phase", "cancelling"), [
    ("preparing", False), ("publishing", False), ("backup", True),
])
def test_restart_does_not_reopen_admission(phase, cancelling):
    paused(phase, cancelling=cancelling)
    management_gate.require_storage_available()
    with pytest.raises(management_gate.ManagementDisabled):
        management_gate.require_enabled()


def test_cancellation_cannot_bypass_a_started_migration():
    paused("migrating", cancelling=True)
    with pytest.raises(management_gate.ManagementDisabled):
        management_gate.require_storage_available()


def test_legacy_and_disabled_startup_remain_usable():
    assert management_gate.require_storage_available() is None
    management_gate.write_state({"format": 1, "mode": "disabled", "admissions_closed": True})
    assert management_gate.require_storage_available()["mode"] == "disabled"


def test_standalone_writer_prevents_cutover_until_finished():
    management_gate.write_state({"format": 1, "mode": "enabled", "admissions_closed": False})
    with management_gate.storage_access():
        with pytest.raises(management_gate.ManagementBusy), management_gate.exclusive_admission():
            pytest.fail("cutover raced a standalone writer")
    with management_gate.exclusive_admission():
        paused("preparing")
    with pytest.raises(management_gate.ManagementDisabled), management_gate.storage_access():
        pytest.fail("standalone writer opened data after cutover began")
