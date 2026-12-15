from hfp_mcp import diagnostics
from hfp_mcp.settings import RuntimeConfig
from contextlib import nullcontext
import pytest


def test_enrollment_uses_daemon_agent_and_configures_exact_phone(monkeypatch, tmp_path):
    calls = []
    gate_events = []
    env_path = tmp_path / "hfp-mcp.env"
    env_path.write_text(
        "HFP_MCP_HOST=127.0.0.1\n"
        "HFP_PHONE_DEFAULT_ADDRESS=11:22:33:44:55:66\n",
        encoding="utf-8",
    )
    env_path.chmod(0o600)

    monkeypatch.setenv("HFP_MCP_ENV_FILE", str(env_path))
    monkeypatch.setattr(diagnostics.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(
        diagnostics,
        "_command_ok",
        lambda *command: (calls.append(command) or (True, "")),
    )
    monkeypatch.setattr(diagnostics, "open_gate", lambda timeout: gate_events.append(("open", timeout)))
    monkeypatch.setattr(diagnostics, "close_gate", lambda: gate_events.append(("close", None)))
    monkeypatch.setattr(
        diagnostics, "_find_enrolled_hfp_phone", lambda: "AA:BB:CC:DD:EE:FF"
    )
    monotonic_values = iter((0.0, 1.0))
    monkeypatch.setattr(diagnostics.time, "monotonic", lambda: next(monotonic_values))

    assert diagnostics.enroll_main(["--timeout", "30"]) == 0
    assert ("bluetoothctl", "pairable", "on") in calls
    assert ("bluetoothctl", "discoverable", "on") in calls
    assert ("bluetoothctl", "agent", "on") not in calls
    assert gate_events == [("open", 30), ("close", None)]
    close_index = calls.index(("bluetoothctl", "scan", "off"))
    assert calls[close_index : close_index + 3] == [
        ("bluetoothctl", "scan", "off"),
        ("bluetoothctl", "discoverable", "off"),
        ("bluetoothctl", "pairable", "off"),
    ]
    assert ("bluetoothctl", "trust", "AA:BB:CC:DD:EE:FF") in calls
    assert (
        "systemctl",
        "--user",
        "restart",
        "hfp-mcp.service",
    ) in calls
    content = env_path.read_text(encoding="utf-8")
    assert "HFP_PHONE_ADDRESS=AA:BB:CC:DD:EE:FF" in content
    assert "HFP_PHONE_DEFAULT_ADDRESS" not in content


def test_replacement_enrollment_ignores_preexisting_sole_pairing(monkeypatch):
    monkeypatch.setattr(diagnostics, "enrollment_candidate", lambda: None)
    monkeypatch.setattr(
        diagnostics,
        "_paired_hfp_addresses",
        lambda: ["AA:BB:CC:DD:EE:FF"],
    )

    assert diagnostics._find_enrolled_hfp_phone() is None


def test_enrollment_selects_only_the_gate_candidate(monkeypatch):
    monkeypatch.setattr(
        diagnostics,
        "enrollment_candidate",
        lambda: "11:22:33:44:55:66",
    )
    monkeypatch.setattr(
        diagnostics,
        "_paired_hfp_addresses",
        lambda: ["AA:BB:CC:DD:EE:FF", "11:22:33:44:55:66"],
    )

    assert diagnostics._find_enrolled_hfp_phone() == "11:22:33:44:55:66"


def test_wait_live_requires_service_and_http_health(monkeypatch):
    monkeypatch.setattr(
        diagnostics.RuntimeConfig,
        "load",
        lambda: RuntimeConfig(daemon_url="http://127.0.0.1:8000/mcp"),
    )
    monkeypatch.setattr(
        diagnostics,
        "_command_ok",
        lambda *command, **kwargs: (True, "active"),
    )
    monkeypatch.setattr(
        diagnostics,
        "_fetch_daemon_health",
        lambda _config, **kwargs: (True, "http://127.0.0.1:8000/healthz: bluez=profile_ready"),
    )

    assert diagnostics.wait_live_main(["--timeout", "1"]) == 0


def test_health_url_preserves_secure_daemon_origin():
    config = RuntimeConfig(daemon_url="https://phone.example.lan/mcp")

    assert diagnostics._daemon_health_url(config) == (
        "https://phone.example.lan/healthz"
    )


@pytest.fixture
def unenroll_setup(monkeypatch, tmp_path):
    from hfp_mcp import phone_cli
    import hfp_mcp.settings as settings
    env = tmp_path / '.env'
    env.write_text('HFP_PHONE_ADDRESS=AA:BB:CC:DD:EE:FF\nHFP_PHONE_SELF_NUMBER=+14155552671\n')
    env.chmod(0o600)
    routing = tmp_path / 'routing.yaml'
    routing.write_text('bluetooth:\n  device_address: "11:22:33:44:55:66"\n')
    for name in ('HFP_PHONE_ADDRESS', 'HFP_ADAPTER_ADDRESS', 'HFP_MCP_CONFIG', 'HFP_MCP_ENV_FILE', 'HFP_MCP_DAEMON_URL',
                 'HFP_MCP_HOST', 'HFP_MCP_PORT', 'HFP_PHONE_MCP_URL'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('XDG_RUNTIME_DIR', str(tmp_path))
    monkeypatch.setenv('HFP_MCP_MANAGEMENT_FILE', str(tmp_path / 'management' / 'state.json'))
    monkeypatch.setattr(settings, 'environment_path', lambda *_: env)
    monkeypatch.setattr(settings, 'routing_path', lambda *_: routing)
    monkeypatch.setattr(diagnostics, 'environment_path', lambda: env)
    monkeypatch.setattr(diagnostics, 'routing_path', lambda *_: routing)
    monkeypatch.setattr(diagnostics, 'service_environment', lambda: {})
    monkeypatch.setattr(diagnostics, '_verify_local_service', lambda *_: None)
    monkeypatch.setattr(diagnostics, '_verify_bluetooth_adapter', lambda *_: None)
    monkeypatch.setattr(diagnostics.shutil, 'which', lambda _: '/usr/bin/bluetoothctl')
    calls = []
    paired = {'AA:BB:CC:DD:EE:FF', '11:11:11:11:11:11'}
    state = {'server_instance_id': 'server-1', 'call': {'state': 'idle', 'id': None, 'generation': 3},
             'connection': {'state': 'connected', 'device_address': 'AA:BB:CC:DD:EE:FF',
                            'configured_device_address': 'AA:BB:CC:DD:EE:FF', 'configured_adapter_address': None,
                            'generation': 2}}
    monkeypatch.setattr(phone_cli, 'control', lambda *_a, **_kw: state)
    def command(*args, **kwargs):
        calls.append(args)
        if args == ('bluetoothctl', 'devices', 'Paired'):
            return True, '\n'.join('Device ' + address + ' phone' for address in sorted(paired))
        if args[:2] == ('bluetoothctl', 'remove'):
            paired.discard(args[2])
        return True, ''
    monkeypatch.setattr(diagnostics, '_command_ok', command)
    return env, calls, paired, state


def test_unenroll_only_selected_phone_and_preserves_other_settings(unenroll_setup):
    env, calls, paired, _ = unenroll_setup
    assert diagnostics.unenroll_main([]) == 0
    assert ('bluetoothctl', 'remove', 'AA:BB:CC:DD:EE:FF') in calls
    assert paired == {'11:11:11:11:11:11'}
    assert env.read_text() == 'HFP_PHONE_SELF_NUMBER=+14155552671\nHFP_PHONE_ADDRESS=\n'
    assert diagnostics.RuntimeConfig.load().device_address == ''
    assert ('systemctl', '--user', 'restart', 'hfp-mcp.service') in calls


@pytest.mark.parametrize('call_state', ['active', 'incoming', 'dialing', 'ending'])
def test_unenroll_refuses_call_and_never_changes_pairing(unenroll_setup, call_state):
    env, calls, paired, state = unenroll_setup
    state['call']['state'] = call_state
    assert diagnostics.unenroll_main([]) == 1
    assert not any(c[:2] == ('bluetoothctl', 'remove') for c in calls)
    assert 'HFP_PHONE_ADDRESS=AA:BB:CC:DD:EE:FF' in env.read_text()
    assert len(paired) == 2


def test_unenroll_detects_bluetoothctl_false_success(monkeypatch, unenroll_setup):
    env, calls, paired, _ = unenroll_setup
    previous = diagnostics._command_ok
    def command(*args, **kwargs):
        if args[:2] == ('bluetoothctl', 'remove'):
            calls.append(args)
            return True, 'Failed to remove device'
        return previous(*args, **kwargs)
    monkeypatch.setattr(diagnostics, '_command_ok', command)
    assert diagnostics.unenroll_main([]) == 1
    assert len(paired) == 2
    assert 'HFP_PHONE_ADDRESS=AA:BB:CC:DD:EE:FF' in env.read_text()


def test_unenroll_rejects_stale_daemon_selection(unenroll_setup):
    env, calls, _, state = unenroll_setup
    state['connection']['configured_device_address'] = '11:22:33:44:55:66'
    assert diagnostics.unenroll_main([]) == 1
    assert not any(c[:2] == ('bluetoothctl', 'remove') for c in calls)
    assert 'HFP_PHONE_ADDRESS=AA:BB:CC:DD:EE:FF' in env.read_text()


def test_unenroll_rejects_stale_daemon_adapter_selection(unenroll_setup):
    env, calls, _, state = unenroll_setup
    state['connection']['configured_adapter_address'] = '11:22:33:44:55:66'
    assert diagnostics.unenroll_main([]) == 1
    assert not any(c[:2] == ('bluetoothctl', 'remove') for c in calls)
    assert 'HFP_PHONE_ADDRESS=AA:BB:CC:DD:EE:FF' in env.read_text()


def test_unenroll_rejects_explicit_empty_shell_address(monkeypatch, unenroll_setup):
    env, calls, _, _ = unenroll_setup
    monkeypatch.setenv('HFP_PHONE_ADDRESS', '')
    assert diagnostics.unenroll_main([]) == 1
    assert not calls
    assert 'HFP_PHONE_ADDRESS=AA:BB:CC:DD:EE:FF' in env.read_text()


def test_unenroll_rejects_shell_adapter_override(monkeypatch, unenroll_setup):
    env, calls, _, _ = unenroll_setup
    monkeypatch.setenv('HFP_ADAPTER_ADDRESS', '11:22:33:44:55:66')
    assert diagnostics.unenroll_main([]) == 1
    assert not calls
    assert 'HFP_PHONE_ADDRESS=AA:BB:CC:DD:EE:FF' in env.read_text()


def test_unenroll_rejects_remote_daemon(tmp_path):
    with pytest.raises(RuntimeError, match='local'):
        diagnostics._verify_local_service(RuntimeConfig(daemon_url='https://elsewhere.example/mcp'), tmp_path / '.env')


def test_unenroll_verifies_unit_environment_file_and_overrides(monkeypatch, tmp_path):
    path = tmp_path / '.env'
    direct = ['PYTHONUNBUFFERED=1']
    def command(*args, **kwargs):
        if '--property=EnvironmentFiles' in args:
            return True, str(path) + ' (ignore_errors=yes)'
        return True, direct[0]
    monkeypatch.setattr(diagnostics, '_command_ok', command)
    diagnostics._verify_local_service(RuntimeConfig(), path)
    direct[0] = 'HFP_PHONE_ADDRESS=11:22:33:44:55:66'
    with pytest.raises(RuntimeError, match='overrides'):
        diagnostics._verify_local_service(RuntimeConfig(), path)
    direct[0] = 'PYTHONUNBUFFERED=1'
    with pytest.raises(RuntimeError, match='environment file'):
        diagnostics._verify_local_service(RuntimeConfig(), tmp_path / 'different.env')


def test_unenroll_already_unpaired_still_clears_selection(unenroll_setup):
    env, calls, paired, _ = unenroll_setup
    paired.discard('AA:BB:CC:DD:EE:FF')
    assert diagnostics.unenroll_main([]) == 0
    assert not any(c[:2] == ('bluetoothctl', 'remove') for c in calls)
    assert 'HFP_PHONE_ADDRESS=\n' in env.read_text()


def test_unenroll_daemon_unavailable_never_changes_pairing(monkeypatch, unenroll_setup):
    from hfp_mcp import phone_cli
    env, calls, paired, _ = unenroll_setup
    def unavailable(*_a, **_kw):
        raise TimeoutError()
    monkeypatch.setattr(phone_cli, 'control', unavailable)
    assert diagnostics.unenroll_main([]) == 1
    assert not any(c[:2] == ('bluetoothctl', 'remove') for c in calls)
    assert len(paired) == 2
    assert 'HFP_PHONE_ADDRESS=AA:BB:CC:DD:EE:FF' in env.read_text()


@pytest.mark.parametrize('change', ['unknown_state', 'missing_address', 'connection_generation', 'call_generation'])
def test_unenroll_rejects_unverifiable_or_changed_daemon_state(monkeypatch, unenroll_setup, change):
    from hfp_mcp import phone_cli
    from copy import deepcopy
    env, calls, paired, state = unenroll_setup
    if change == 'unknown_state':
        state['call']['state'] = 'unknown'
    if change == 'missing_address':
        state['connection']['device_address'] = None
    snapshots = [deepcopy(state), deepcopy(state)]
    if change == 'connection_generation':
        snapshots[1]['connection']['generation'] += 1
    if change == 'call_generation':
        snapshots[1]['call']['generation'] += 1
    monkeypatch.setattr(phone_cli, 'control', lambda *_a, **_kw: snapshots.pop(0))
    assert diagnostics.unenroll_main([]) == 1
    assert not any(c[:2] == ('bluetoothctl', 'remove') for c in calls)
    assert len(paired) == 2
    assert 'HFP_PHONE_ADDRESS=AA:BB:CC:DD:EE:FF' in env.read_text()


def test_unenroll_rejects_adapter_mismatch(monkeypatch):
    monkeypatch.setattr(diagnostics, '_command_ok', lambda *_a, **_kw: (True, 'Controller 11:22:33:44:55:66 (public)'))
    with pytest.raises(RuntimeError, match='adapter'):
        diagnostics._verify_bluetooth_adapter(RuntimeConfig(adapter_address='AA:BB:CC:DD:EE:FF'), {'connection': {}})


def test_unenroll_reports_config_conflict_after_removal(monkeypatch, unenroll_setup, capsys):
    env, calls, paired, _ = unenroll_setup
    previous = diagnostics._command_ok
    def command(*args, **kwargs):
        result = previous(*args, **kwargs)
        if args[:2] == ('bluetoothctl', 'remove'):
            env.write_text('HFP_PHONE_ADDRESS=11:22:33:44:55:66\n')
        return result
    monkeypatch.setattr(diagnostics, '_command_ok', command)
    assert diagnostics.unenroll_main([]) == 1
    assert paired == {'11:11:11:11:11:11'}
    assert env.read_text() == 'HFP_PHONE_ADDRESS=11:22:33:44:55:66\n'
    assert 'pairing for AA:BB:CC:DD:EE:FF was removed' in capsys.readouterr().err
    assert ('systemctl', '--user', 'restart', 'hfp-mcp.service') not in calls


def test_unenroll_reports_restart_failure_after_removal(monkeypatch, unenroll_setup, capsys):
    env, _, paired, _ = unenroll_setup
    previous = diagnostics._command_ok
    def command(*args, **kwargs):
        if args == ('systemctl', '--user', 'restart', 'hfp-mcp.service'):
            return False, 'failure'
        return previous(*args, **kwargs)
    monkeypatch.setattr(diagnostics, '_command_ok', command)
    assert diagnostics.unenroll_main([]) == 1
    assert paired == {'11:11:11:11:11:11'}
    assert 'HFP_PHONE_ADDRESS=\n' in env.read_text()
    assert 'selection were removed' in capsys.readouterr().err


def test_unenroll_no_selection_checks_live_daemon_for_stale_configuration(unenroll_setup, capsys):
    env, calls, _, _ = unenroll_setup
    env.write_text('HFP_PHONE_ADDRESS=\n')
    assert diagnostics.unenroll_main([]) == 1
    assert not any(c[:2] == ('bluetoothctl', 'remove') for c in calls)
    assert 'differs from the configuration' in capsys.readouterr().err


def test_unenroll_no_selection_is_idempotent(unenroll_setup):
    env, calls, _, state = unenroll_setup
    env.write_text('HFP_PHONE_ADDRESS=\n')
    state['connection'].update(state='disconnected', device_address=None, configured_device_address=None)
    assert diagnostics.unenroll_main([]) == 0
    assert not any(c[:2] == ('bluetoothctl', 'remove') for c in calls)
    assert ('systemctl', '--user', 'restart', 'hfp-mcp.service') not in calls


def test_unenroll_readback_failure_keeps_configuration(monkeypatch, unenroll_setup, capsys):
    env, _, paired, _ = unenroll_setup
    previous = diagnostics._command_ok
    removed = False
    def command(*args, **kwargs):
        nonlocal removed
        if args == ('bluetoothctl', 'devices', 'Paired') and removed:
            return False, 'unavailable'
        result = previous(*args, **kwargs)
        if args[:2] == ('bluetoothctl', 'remove'):
            removed = True
        return result
    monkeypatch.setattr(diagnostics, '_command_ok', command)
    assert diagnostics.unenroll_main([]) == 1
    assert 'could not be verified' in capsys.readouterr().err
    assert paired == {'11:11:11:11:11:11'}
    assert 'HFP_PHONE_ADDRESS=AA:BB:CC:DD:EE:FF' in env.read_text()


def test_unenroll_command_parsed_by_managed_and_runtime_launchers():
    from hfp_mcp.cli_parser import RUNTIME_COMMANDS, build_parser
    assert 'unenroll' in RUNTIME_COMMANDS
    for managed in (False, True):
        assert build_parser(managed=managed).parse_args(['unenroll']).command == 'unenroll'
