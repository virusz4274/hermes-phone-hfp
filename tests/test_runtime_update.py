"""Deployment boundaries use virtual wheels and fake services; never build artifacts."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from types import ModuleType, SimpleNamespace

import pytest

from setup import runtime, update, management, lifecycle


def record(home=None):
    return {
        "format": 1, "installation_epoch": runtime.INSTALLATION_EPOCH,
        "base_python": "/usr/bin/python3.13", "python_version": "3.13.5",
        "extras": ["daemon", "gemini-live"], "hermes_home": str(home) if home else None,
        "hermes_launcher": "/bin/true" if home else None,
        "git_commit": "old", "git_dirty": False, "wheel_sha256": "a" * 64,
    }


def old_environment(repo, metadata):
    old = repo / ".venv-old"
    (old / "bin").mkdir(parents=True)
    (old / "bin/python").symlink_to(sys.executable)
    (old / runtime.RECORD).write_text(json.dumps(metadata))
    (repo / ".venv").symlink_to(old.name)
    return old


def contents(root):
    return {str(p.relative_to(root)): (p.readlink().as_posix() if p.is_symlink() else p.read_bytes())
            for p in root.rglob("*") if p.is_symlink() or p.is_file()}


@pytest.fixture
def deployment(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    registry = repo / "src/hfp_mcp/upgrades.json"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text('{"format":1,"epoch":1,"steps":[]}')
    (repo / "setup").mkdir()
    (repo / "setup/cli.py").write_text("# disposable host dispatcher\n")
    (repo / "pyproject.toml").write_text('[project]\nname = "hfp-mcp"\n')
    service_home = tmp_path / "service-user"
    service_home.mkdir()
    monkeypatch.setenv("HOME", str(service_home))
    monkeypatch.setenv("XDG_STATE_HOME", str(service_home / ".local/state"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(service_home / "run"))
    monkeypatch.setenv("HERMES_HOME", str(service_home / ".hermes"))
    monkeypatch.setenv("HFP_MCP_MANAGEMENT_FILE", str(service_home / ".local/state/hfp-mcp-management/state.json"))
    home = tmp_path / "hermes"
    home.mkdir()
    (home / "config.yaml").write_text("model: keep\n")
    (home / ".env").write_text("TEST_SECRET=preserve\n")
    (home / "plugins").mkdir()
    (home / "plugins/.install-metadata.json").write_text(json.dumps({
        "hfp-phone": {"installer": "hfp-mcp", "installation_epoch": 1}}))
    scripts = home / "scripts"
    scripts.mkdir()
    (scripts / "hfp-phone-job.py").write_text("# preserved scheduled job\n")
    (home / "workflows.sqlite3").write_bytes(b"preserved caller/workflow data")
    old = old_environment(repo, record(home))
    states = {runtime.DAEMON_UNIT: True, runtime.GATEWAY_UNIT: True}
    commands = []
    failure = {"step": None}

    class VirtualWheel:
        def __init__(self, path):
            self.path = path

        def __str__(self):
            return str(self.path)

        def as_uri(self):
            return self.path.as_uri()

        def read_bytes(self):
            return b"application wheel"

    original_glob = Path.glob

    def virtual_artifacts(path, pattern, *args, **kwargs):
        if (pattern == "hfp_mcp-*.whl" and path.name == "wheels"
                and path.parent.parent == repo):
            return iter([VirtualWheel(path / "hfp_mcp-fixture-py3-none-any.whl")])
        return original_glob(path, pattern, *args, **kwargs)

    monkeypatch.setattr(Path, "glob", virtual_artifacts)

    def run(command, **kwargs):
        command = [str(part) for part in command]
        commands.append(command)
        normalized = [part for part in command if part != "-I"]
        if normalized[1:3] == ["-m", "venv"]:
            environment = Path(command[-1])
            (environment / "bin").mkdir()
            (environment / "bin/python").symlink_to(sys.executable)
        elif normalized[1:4] == ["-m", "pip", "wheel"]:
            wheels = Path(command[command.index("--wheel-dir") + 1])
            wheels.mkdir()
        elif normalized[1:4] == ["-m", "pip", "install"] and failure["step"] == "dependencies":
            raise subprocess.CalledProcessError(1, command)
        elif command[-2:] == ["gateway", "stop"]:
            if failure["step"] == "busy":
                raise subprocess.CalledProcessError(75, command)
            states[runtime.GATEWAY_UNIT] = False
        elif command[-2:] == ["gateway", "start"]:
            if failure["step"] == "start":
                raise subprocess.CalledProcessError(1, command)
            states[runtime.GATEWAY_UNIT] = True
        elif str(repo / "setup/install_hermes.py") in command and failure["step"] == "plugin":
            raise subprocess.CalledProcessError(1, command)
        elif str(repo / "scripts/check_hermes.py") in command and failure["step"] == "compatibility":
            raise subprocess.CalledProcessError(1, command)
        return subprocess.CompletedProcess(command, 0)

    def service(action, unit):
        commands.append(["service", action, unit])
        states[unit] = action == "start"

    def cleanup(command, **kwargs):
        if command[:4] == ["systemctl", "--user", "is-enabled", "--quiet"]:
            return subprocess.CompletedProcess(command, 0 if states[runtime.DAEMON_UNIT] else 1)
        assert command[:3] == ["systemctl", "--user", "stop"]
        service("stop", command[3])
        return subprocess.CompletedProcess(command, 0)

    def probe(python, mode, **kwargs):
        if mode == "migration-paths":
            return {"standard": True}
        if mode == "idle":
            return {"idle": failure["step"] != "call", "tasks_unavailable": False}
        return {"ok": True}

    monkeypatch.setattr(runtime, "run", run)
    monkeypatch.setattr(runtime, "probe_python", lambda *a, **kw: {
        "base_python": "/usr/bin/python3.13", "python_version": "3.13.5",
    })
    monkeypatch.setattr(runtime, "smoke_environment", lambda *a, **kw: None)
    monkeypatch.setattr(runtime, "check_dependencies", lambda *a, **kw: None)
    monkeypatch.setattr(runtime, "wheel_identity", lambda _: {
        "format": 1, "version": "0.1.2.dev1+g" + "b" * 40,
        "commit": "b" * 40, "dirty": False, "source": "git", "content_digest": runtime.identity_helpers()["content_digest"](repo),
    })
    monkeypatch.setattr(runtime, "app_probe", probe)
    monkeypatch.setattr(runtime, "service_state", lambda unit: states[unit])
    monkeypatch.setattr(runtime, "systemctl", service)
    monkeypatch.setattr(update, "hermes_running", lambda _: states[runtime.GATEWAY_UNIT])
    monkeypatch.setattr(update.subprocess, "run", cleanup)
    def pause(repo, record):
        commands.append(["lifecycle", "pause"])
        return management.close_installation(repo)
    def finish(repo, record):
        commands.append(["lifecycle", "resume"])
        return management.finish_installation(repo)
    monkeypatch.setattr(lifecycle, "pause_for_update", pause)
    monkeypatch.setattr(lifecycle, "verify_update_quiescent", lambda *args: commands.append(["lifecycle", "verify"]))
    monkeypatch.setattr(lifecycle, "finish_update", finish)
    monkeypatch.setattr(management, "sync_management_environment", lambda repo: None)
    return repo, home, old, states, commands, failure


def test_fresh_build_records_wheel_and_activates_without_renaming(deployment):
    repo, home, old, states, commands, failure = deployment
    (repo / ".venv").unlink()
    runtime.validate_fresh(repo)
    info = {"base_python": "/usr/bin/python3.13", "python_version": "3.13.5"}
    candidate = runtime.build_environment(repo, info, ["daemon"], str(home), "/bin/true")
    before = (candidate / "bin/python").readlink()
    runtime.activate(repo, candidate)
    target, installed = runtime.read_installation(repo)
    assert target == candidate and candidate.exists() and old.exists()
    assert installed["extras"] == ["daemon"]
    assert installed["installation_epoch"] == runtime.INSTALLATION_EPOCH
    assert installed["wheel_sha256"] == hashlib.sha256(b"application wheel").hexdigest()
    assert installed["git_commit"] == "b" * 40
    assert installed["package_version"] == installed["build_identity"]["version"]
    assert (candidate / "bin/python").readlink() == before
    assert "--system-site-packages" in commands[0]
    assert not any("-e" in command for command in commands)
    assert all(command[1] == "-I" for command in commands if "pip" in command)


@pytest.mark.parametrize("epoch", [None, False, True, 0, 2, "1"])
@pytest.mark.parametrize("check", [False, True])
@pytest.mark.parametrize("keep_config", [False, True])
def test_old_installation_cannot_update_or_preserve_data_across_boundary(
    deployment, monkeypatch, epoch, check, keep_config,
):
    repo, home, old, states, commands, _ = deployment
    path = old / runtime.RECORD
    value = json.loads(path.read_text())
    if epoch is None:
        value.pop("installation_epoch")
    else:
        value["installation_epoch"] = epoch
    path.write_text(json.dumps(value))
    before = contents(repo), contents(home), contents(Path.home())
    monkeypatch.setattr(runtime, "probe_python", lambda *a, **kw: pytest.fail("old installation was probed"))

    expected = "clean installation" if epoch is None or type(epoch) is int and epoch == 0 else "Do not reset"
    with pytest.raises(ValueError, match=expected):
        update.perform_update(repo, check=check, keep_config=keep_config)

    assert (contents(repo), contents(home), contents(Path.home())) == before
    assert all(states.values()) and commands == []
    assert runtime.read_installation(repo)[1].get("installation_epoch") == epoch


def test_repeat_update_retains_python_gemini_data_and_previous_venvs(deployment):
    repo, home, old, states, commands, failure = deployment
    saved = contents(home)
    update.perform_update(repo)
    first, first_record = runtime.read_installation(repo)
    assert first != old and old.exists()
    assert first_record["extras"] == ["daemon", "gemini-live"]
    assert first_record["base_python"] == "/usr/bin/python3.13"
    assert all(states.values())
    assert contents(home) == saved
    assert commands.index(["service", "stop", runtime.DAEMON_UNIT]) > next(
        i for i, c in enumerate(commands) if "pip" in c and "install" in c)
    update.perform_update(repo)
    second, _ = runtime.read_installation(repo)
    assert second != first and first.exists() and old.exists()
    assert contents(home) == saved


def test_update_publishes_dependencies_before_check_and_fenced_resume(deployment):
    repo, home, old, states, commands, failure = deployment
    update.perform_update(repo)
    publish = next(i for i, command in enumerate(commands) if str(repo / "setup/install_hermes.py") in command)
    check = next(i for i, command in enumerate(commands) if str(repo / "scripts/check_hermes.py") in command)
    restart = next(i for i, command in enumerate(commands) if command[-2:] == ["gateway", "start"])
    assert commands.index(["lifecycle", "pause"]) < publish < check < restart < commands.index(["lifecycle", "resume"])
    assert management.read_state()["admissions_closed"] is False
    assert management.launcher_path().is_file()


@pytest.fixture
def patch_manager(monkeypatch, deployment):
    import setup
    repo, home, old, states, commands, failure = deployment
    module = ModuleType('setup.hermes_patch')
    options = {'remembered': False, 'invalid': False}
    observed = []
    def plan(selected_home, launcher, *, enable=False):
        observed.append(('plan', enable))
        assert selected_home == str(home) and launcher == '/bin/true'
        if options['invalid']:
            raise ValueError('Unsupported Hermes patch target')
        return {'root': 'hermes-checkout', 'verified': False} if enable or options['remembered'] else None
    def apply_and_verify(source, selected):
        assert source == repo and selected['verified'] is False
        assert not any(states.values())
        assert any(str(repo / 'setup/install_hermes.py') in command for command in commands)
        assert management.read_state()['operation']['patch_hermes'] is True
        commands.append(['patch', 'apply-and-verify'])
        if failure['step'] == 'patch':
            raise ValueError('Native patch verification failed')
        options['remembered'] = True
        return {**selected, 'verified': True}
    def verify_current(selected):
        assert selected['verified'] is True
        assert not states[runtime.GATEWAY_UNIT]
        commands.append(['patch', 'verify-current'])
        if failure['step'] == 'patch-drift':
            raise ValueError('Hermes changed after patch verification')
    module.plan, module.apply_and_verify, module.verify_current = plan, apply_and_verify, verify_current
    monkeypatch.setitem(sys.modules, 'setup.hermes_patch', module)
    monkeypatch.setattr(setup, 'hermes_patch', module, raising=False)
    return options, observed


def test_patch_update_applies_after_publication_and_verifies_before_restart(deployment, patch_manager):
    repo, home, _, states, commands, _ = deployment
    saved = contents(home)
    update.perform_update(repo, patch_hermes=True)
    publish = next(i for i, command in enumerate(commands) if str(repo / 'setup/install_hermes.py') in command)
    apply = commands.index(['patch', 'apply-and-verify'])
    verify = commands.index(['patch', 'verify-current'])
    restart = next(i for i, command in enumerate(commands) if command[-2:] == ['gateway', 'start'])
    assert publish < apply < verify < restart
    assert not any(str(repo / 'scripts/check_hermes.py') in command for command in commands)
    assert all(states.values()) and contents(home) == saved
    assert management.read_state()['last_operation']['complete'] is True
    # Remembered opt-in maintains the patch on subsequent ordinary HFP updates.
    commands.clear()
    update.perform_update(repo)
    assert ['patch', 'apply-and-verify'] in commands
    assert patch_manager[1][-1] == ('plan', False)


def test_patch_update_preview_checks_plan_without_build_or_state_changes(deployment, patch_manager):
    repo, home, old, states, commands, _ = deployment
    before = contents(repo), contents(home), contents(Path.home())
    update.perform_update(repo, check=True, patch_hermes=True)
    assert before == (contents(repo), contents(home), contents(Path.home()))
    assert commands == [] and all(states.values())
    assert patch_manager[1] == [('plan', True)]


def test_patch_target_refusal_precedes_update_mutations(deployment, patch_manager):
    repo, home, old, states, commands, _ = deployment
    patch_manager[0]['invalid'] = True
    before = contents(repo), contents(home), contents(Path.home())
    with pytest.raises(ValueError, match='Unsupported Hermes'):
        update.perform_update(repo, patch_hermes=True)
    after = contents(repo)
    after.pop('.hfp-update.lock', None)  # Serializing a write attempt may create only its lock.
    assert before == (after, contents(home), contents(Path.home()))
    assert commands == [] and all(states.values())


@pytest.mark.parametrize('step', ['patch', 'patch-drift'])
def test_patch_proof_failure_keeps_services_stopped_and_admission_closed(deployment, patch_manager, step):
    repo, home, _, states, commands, failure = deployment
    failure['step'] = step
    with pytest.raises(ValueError, match='verification failed|changed after'):
        update.perform_update(repo, patch_hermes=True)
    assert not any(states.values())
    assert management.read_state()['admissions_closed'] is True
    assert ['lifecycle', 'resume'] not in commands
    assert not any(command[-2:] == ['gateway', 'start'] for command in commands)


def test_patch_choice_cannot_change_during_failed_update_retry(deployment, patch_manager):
    repo, home, _, states, commands, failure = deployment
    failure['step'] = 'dependencies'
    with pytest.raises(subprocess.CalledProcessError):
        update.perform_update(repo, patch_hermes=True)
    original = management.state_path().read_bytes(), list(commands)
    for preview in (False, True):
        with pytest.raises(ValueError, match='same --patch-hermes'):
            update.perform_update(repo, check=preview)
        assert original == (management.state_path().read_bytes(), commands)
    assert all(states.values())


def preserved_update_files(deployment, monkeypatch):
    repo, home, old, _, _, _ = deployment
    monkeypatch.delenv("HFP_MCP_CONFIG", raising=False)
    monkeypatch.delenv("HFP_MCP_ENV_FILE", raising=False)
    routing = Path.home() / ".config/hfp-mcp/routing.yaml"
    routing.parent.mkdir(parents=True)
    routing.write_text("# Preserve routing formatting\nphone: {version: 1}\n")
    daemon = Path.home() / ".config/hfp-mcp/.env"
    pin = str(management.state_path())
    content = f"HFP_MCP_CONFIG='{routing}'\nHFP_MCP_MANAGEMENT_FILE='{pin}'\n"
    daemon.write_text("# Existing service settings\n" + content)
    (home / ".env").write_text("TEST_SECRET=preserve\n" + content)
    for path in (daemon, home / ".env"):
        path.chmod(0o600)
    return [daemon, home / ".env", routing]


def test_keep_config_update_validates_and_preserves_settings_without_sync(deployment, monkeypatch):
    files = preserved_update_files(deployment, monkeypatch)
    original = {path: (path.read_bytes(), path.stat().st_ino, path.stat().st_mtime_ns) for path in files}
    repo, home, old, states, commands, _ = deployment
    monkeypatch.setattr(management, "sync_management_environment", lambda *a: pytest.fail("kept configuration was synchronized"))
    update.perform_update(repo, keep_config=True)
    assert {path: (path.read_bytes(), path.stat().st_ino, path.stat().st_mtime_ns) for path in files} == original
    plugin = next(command for command in commands if str(repo / "setup/install_hermes.py") in command)
    assert "--keep-config" in plugin
    assert runtime.read_installation(repo)[0] != old and all(states.values())


def test_keep_config_update_preview_is_read_only(deployment, monkeypatch):
    preserved_update_files(deployment, monkeypatch)
    repo, home, _, states, commands, _ = deployment
    original = contents(Path.home()), contents(home), contents(repo)
    update.perform_update(repo, check=True, keep_config=True)
    assert (contents(Path.home()), contents(home), contents(repo)) == original
    assert all(states.values()) and commands == []


@pytest.mark.parametrize("invalid", ["pin", "routing"])
def test_keep_config_update_refuses_inconsistent_settings_before_mutations(deployment, monkeypatch, invalid):
    files = preserved_update_files(deployment, monkeypatch)
    repo, home, old, states, commands, _ = deployment
    if invalid == "pin":
        (home / ".env").write_text((home / ".env").read_text().replace("state.json", "other-state.json"))
    else:
        (home / ".env").write_text((home / ".env").read_text().replace("routing.yaml", "different.yaml"))
    original = {path: path.read_bytes() for path in files}
    with pytest.raises(ValueError, match="management file|routing paths"):
        update.perform_update(repo, keep_config=True)
    assert {path: path.read_bytes() for path in files} == original
    assert not management.state_path().exists() and commands == []
    assert runtime.read_installation(repo)[0] == old and all(states.values())


@pytest.mark.parametrize("keep_config", [False, True])
def test_update_retry_preserves_its_configuration_choice(deployment, monkeypatch, keep_config):
    preserved_update_files(deployment, monkeypatch)
    repo, home, old, states, commands, failure = deployment
    failure["step"] = "dependencies"
    with pytest.raises(subprocess.CalledProcessError):
        update.perform_update(repo, keep_config=keep_config)
    saved = management.state_path().read_bytes()
    assert management.read_state()["operation"]["keep_config"] is keep_config
    before = list(commands)
    for check in (False, True):
        with pytest.raises(ValueError, match="same --keep-config"):
            update.perform_update(repo, check=check, keep_config=not keep_config)
    assert management.state_path().read_bytes() == saved and commands == before
    assert runtime.read_installation(repo)[0] == old and all(states.values())


def test_dependency_sensitive_compatibility_failure_keeps_closed_and_stopped(deployment):
    repo, home, old, states, commands, failure = deployment
    failure["step"] = "compatibility"
    with pytest.raises(subprocess.CalledProcessError):
        update.perform_update(repo)
    assert not any(states.values())
    assert management.read_state()["admissions_closed"] is True
    assert ["lifecycle", "resume"] not in commands


def test_preparation_failure_preserves_live_admission_and_publishes_no_launcher(deployment):
    repo, home, old, states, commands, failure = deployment
    failure["step"] = "dependencies"
    with pytest.raises(subprocess.CalledProcessError):
        update.perform_update(repo)
    assert all(states.values())
    assert management.read_state()["admissions_closed"] is False
    assert ["lifecycle", "pause"] not in commands
    assert not management.launcher_path().exists()


def test_check_is_read_only_and_never_bootstraps_hermes_or_builds(deployment):
    repo, home, old, states, commands, failure = deployment
    before = contents(repo)
    saved = contents(home)
    update.perform_update(repo, check=True)
    assert contents(repo) == before
    assert contents(home) == saved
    assert not commands
    assert all(states.values())
    assert not (repo / ".hfp-update.lock").exists()


def test_python_minor_change_requires_explicit_choice(deployment, monkeypatch):
    repo, home, old, states, commands, failure = deployment
    monkeypatch.setattr(runtime, "probe_python", lambda *a, **kw: {
        "base_python": "/host/python3.12", "python_version": "3.12.9",
    })
    with pytest.raises(ValueError, match="minor version changed"):
        update.perform_update(repo)
    assert not commands and (repo / ".venv").resolve() == old
    update.perform_update(repo, python="/host/python3.12")
    _, installed = runtime.read_installation(repo)
    assert installed["base_python"] == "/host/python3.12"
    assert installed["python_version"] == "3.12.9"


@pytest.mark.parametrize("step", ["dependencies", "busy", "call"])
def test_preparation_or_activity_refusal_leaves_services_and_selection(deployment, step):
    repo, home, old, states, commands, failure = deployment
    failure["step"] = step
    with pytest.raises((ValueError, subprocess.CalledProcessError)):
        update.perform_update(repo)
    assert (repo / ".venv").resolve() == old and all(states.values())
    assert not any(c[:2] == ["service", "stop"] for c in commands)
    if step == "dependencies":
        assert list(repo.glob(".venv-*")) == [old]


@pytest.mark.parametrize("step", ["plugin", "start"])
def test_cutover_failure_stops_services_and_retains_recovery_env(deployment, step, capsys):
    repo, home, old, states, commands, failure = deployment
    saved = contents(home)
    failure["step"] = step
    with pytest.raises(subprocess.CalledProcessError):
        update.perform_update(repo)
    assert not any(states.values())
    assert old.exists() and contents(home) == saved
    assert "Previous environment:" in capsys.readouterr().err
    selected = (repo / ".venv").resolve()
    assert (selected == old) == (step == "plugin")


def test_previously_stopped_services_stay_stopped(deployment):
    repo, home, old, states, commands, failure = deployment
    states.update({unit: False for unit in states})
    update.perform_update(repo)
    assert not any(states.values())
    assert not any(c[:2] == ["service", "start"] or c[-2:] == ["gateway", "start"] for c in commands)


def test_foreground_gateway_is_refused_before_preparing(deployment, monkeypatch):
    repo, home, old, states, commands, failure = deployment
    states[runtime.GATEWAY_UNIT] = False
    monkeypatch.setattr(update, "hermes_running", lambda _: True)
    with pytest.raises(ValueError, match="foreground/custom"):
        update.perform_update(repo)
    assert not commands and (repo / ".venv").resolve() == old


def test_invalid_bridge_configuration_leaves_running_services_untouched(deployment, monkeypatch):
    repo, home, old, states, commands, failure = deployment
    original = runtime.app_probe
    def probe(python, mode, **kwargs):
        if mode == "bridge-config":
            raise ValueError("missing bridge credential")
        return original(python, mode, **kwargs)
    monkeypatch.setattr(runtime, "app_probe", probe)
    with pytest.raises(ValueError, match="bridge credential"):
        update.perform_update(repo)
    assert all(states.values()) and (repo / ".venv").resolve() == old
    assert not any(c[-2:] == ["gateway", "stop"] for c in commands)


def test_daemon_start_failure_stops_both_services(deployment, monkeypatch):
    repo, home, old, states, commands, failure = deployment
    original = runtime.systemctl
    def service(action, unit):
        if action == "start" and unit == runtime.DAEMON_UNIT:
            raise subprocess.CalledProcessError(1, ["systemctl", action, unit])
        original(action, unit)
    monkeypatch.setattr(runtime, "systemctl", service)
    with pytest.raises(subprocess.CalledProcessError):
        update.perform_update(repo)
    assert not any(states.values()) and old.exists()


def test_broken_venv_can_be_diagnosed_without_app_imports(deployment):
    repo, home, old, states, commands, failure = deployment
    (old / "bin/python").unlink()
    with pytest.raises(ValueError, match="Broken daemon venv"):
        update.perform_update(repo, check=True)
    assert not commands and all(states.values())


def test_stopped_broken_venv_can_be_rebuilt_from_its_record(deployment):
    repo, home, old, states, commands, failure = deployment
    states.update({unit: False for unit in states})
    (old / "bin/python").unlink()
    update.perform_update(repo)
    candidate, _ = runtime.read_installation(repo)
    assert candidate != old and (candidate / "bin/python").is_file()
    assert not any(states.values())


def test_legacy_layout_is_not_migrated(tmp_path):
    (tmp_path / ".venv").mkdir()
    for operation in (runtime.validate_fresh, runtime.read_installation):
        with pytest.raises(ValueError, match="fresh|Legacy"):
            operation(tmp_path)
    assert (tmp_path / ".venv").is_dir()


def test_nested_update_lock_refuses_second_writer(tmp_path):
    with runtime.update_lock(tmp_path):
        with pytest.raises(ValueError, match="Another installation"):
            with runtime.update_lock(tmp_path):
                pytest.fail("second writer admitted")


@pytest.mark.parametrize("fail", [False, True])
def test_borrowed_lock_never_unlocks_or_closes_outer_installer_lock(tmp_path, fail):
    with runtime.update_lock(tmp_path) as outer:
        original = outer.fileno()
        try:
            with runtime.update_lock(tmp_path, borrowed_fd=original) as borrowed:
                assert borrowed.fileno() != original
                with pytest.raises(ValueError, match="Another installation"):
                    with runtime.update_lock(tmp_path):
                        pytest.fail("a concurrent installer acquired the borrowed lock")
                if fail:
                    raise RuntimeError("fixture preparation failure")
        except RuntimeError:
            assert fail
        assert not outer.closed and outer.fileno() == original
        with pytest.raises(ValueError, match="Another installation"):
            with runtime.update_lock(tmp_path):
                pytest.fail("borrowed cleanup unlocked the parent installer")
    with runtime.update_lock(tmp_path):
        pass


def test_borrowed_lock_rejects_unrelated_stdin_without_touching_parent_lock(tmp_path):
    unrelated = tmp_path / "unrelated"
    unrelated.write_text("preserve unrelated file")
    with runtime.update_lock(tmp_path) as outer, unrelated.open("r") as wrong:
        with pytest.raises(ValueError, match="Invalid inherited"):
            with runtime.update_lock(tmp_path, borrowed_fd=wrong.fileno()):
                pytest.fail("unrelated descriptor admitted")
        assert not wrong.closed and not outer.closed
        with pytest.raises(ValueError, match="Another installation"):
            with runtime.update_lock(tmp_path):
                pytest.fail("failed validation released the parent lock")
    assert unrelated.read_text() == "preserve unrelated file"


def test_borrowed_lock_rejects_matching_but_unlocked_descriptor(tmp_path):
    path = tmp_path / ".hfp-update.lock"
    path.touch(mode=0o600)
    with path.open("a") as unlocked:
        with pytest.raises(ValueError, match="parent installation lock is not held"):
            with runtime.update_lock(tmp_path, borrowed_fd=unlocked.fileno()):
                pytest.fail("an unheld installation lock was accepted")
        assert not unlocked.closed
    with runtime.update_lock(tmp_path):
        pass


def test_borrowed_lock_rejects_competing_open_description(tmp_path):
    with runtime.update_lock(tmp_path) as owner, (tmp_path / ".hfp-update.lock").open("a") as competing:
        with pytest.raises(ValueError, match="Another installation"):
            with runtime.update_lock(tmp_path, borrowed_fd=competing.fileno()):
                pytest.fail("a competing description was mistaken for the parent's lock")
        assert not owner.closed and not competing.closed
        with pytest.raises(ValueError, match="Another installation"):
            with runtime.update_lock(tmp_path):
                pytest.fail("competing adoption released the real owner")


def test_prepare_borrows_parent_stdin_lock_across_real_process_without_building(tmp_path):
    root = Path(__file__).resolve().parents[1]
    child = '''
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from setup import runtime
repo = Path(sys.argv[2])
runtime.probe_python = lambda *a, **kw: {"base_python": "/synthetic/python", "python_version": "3.13.5"}
runtime.build_environment = lambda *a, **kw: repo / ".venv-not-created"
sys.argv = ["runtime.py", "prepare", "--repo", str(repo), "--lock-stdin"]
runtime.main()
'''
    with runtime.update_lock(tmp_path) as outer:
        result = subprocess.run([sys.executable, "-I", "-B", "-c", child, str(root), str(tmp_path)],
                                stdin=outer, capture_output=True, text=True, timeout=15,
                                env={**os.environ, "HFP_MCP_INSTALL_LOCK_STDIN": "1", "HOME": str(tmp_path),
                                     "XDG_STATE_HOME": str(tmp_path / "state"),
                                     "XDG_RUNTIME_DIR": str(tmp_path / "run"),
                                     "HERMES_HOME": str(tmp_path / "hermes")})
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == str(tmp_path / ".venv-not-created")
        assert not (tmp_path / ".venv-not-created").exists()
        with pytest.raises(ValueError, match="Another installation"):
            with runtime.update_lock(tmp_path):
                pytest.fail("the preparation subprocess released the outer install lock")
    with runtime.update_lock(tmp_path):
        pass


@pytest.mark.parametrize("interrupted", [False, True])
def test_handed_off_lock_survives_parent_exit_until_child_descriptor_closes(tmp_path, interrupted):
    release = tmp_path / "release-child"
    code = '''
import sys,time
from pathlib import Path
print("child holds stdin", flush=True)
while not Path(sys.argv[1]).exists():
    time.sleep(0.01)
'''
    child = None
    try:
        try:
            with runtime.update_lock(tmp_path, handoff=True) as outer:
                child = subprocess.Popen([sys.executable, "-I", "-B", "-c", code, str(release)],
                                         stdin=outer, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                assert child.stdout.readline().strip() == "child holds stdin"
                if interrupted:
                    raise RuntimeError("fixture parent interrupted")
        except RuntimeError:
            assert interrupted
        assert outer.closed
        with pytest.raises(ValueError, match="Another installation"):
            with runtime.update_lock(tmp_path):
                pytest.fail("parent exit released its still-running child's lock")
        release.touch()
        _, error = child.communicate(timeout=10)
        assert child.returncode == 0, error
        with runtime.update_lock(tmp_path):
            pass
    finally:
        if child is not None and child.poll() is None:
            child.terminate()
            child.communicate(timeout=10)


@pytest.mark.parametrize("action,marker", [("prepare", None), ("activate", "1")])
def test_stdin_lock_flag_requires_managed_preparation(tmp_path, monkeypatch, action, marker, capsys):
    monkeypatch.setattr(sys, "argv", ["runtime.py", action, "--repo", str(tmp_path), "--lock-stdin"])
    if marker is None:
        monkeypatch.delenv("HFP_MCP_INSTALL_LOCK_STDIN", raising=False)
    else:
        monkeypatch.setenv("HFP_MCP_INSTALL_LOCK_STDIN", marker)
    with pytest.raises(SystemExit) as stopped:
        runtime.main()
    assert stopped.value.code == 2
    assert "stdin lock handoff" in capsys.readouterr().err
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("run_name", ["_isolated_runtime_probe", "__main__"])
def test_source_script_bootstraps_sibling_setup_imports_in_isolated_execution(tmp_path, run_name):
    root = Path(__file__).resolve().parents[1]
    elsewhere = tmp_path / "unrelated working directory"
    elsewhere.mkdir()
    state = tmp_path / "untouched-user-state/management.json"
    code = '''
import json,runpy,sys
from pathlib import Path
script, run_name = sys.argv[1:3]
root = Path(script).resolve().parents[1]
assert str(root) not in sys.path
sys.argv = [script, "--help"]
try:
    runpy.run_path(script, run_name=run_name)
except SystemExit as stopped:
    assert run_name == "__main__" and stopped.code == 0
# This is the late sibling import used when build_environment records its gate.
# Exercise it without invoking pip, venv creation or a package builder.
from setup import management
assert Path(management.__file__).resolve() == root / "setup/management.py"
print(json.dumps({"management_file": str(management.state_path())}))
'''
    result = subprocess.run([sys.executable, "-I", "-B", "-c", code,
                             str(root / "setup/runtime.py"), run_name],
                            cwd=elsewhere, env={"HOME": str(tmp_path), "HFP_MCP_MANAGEMENT_FILE": str(state)},
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.splitlines()[-1]) == {"management_file": str(state)}
    assert not state.parent.exists()


def test_missing_native_bindings_fail_before_build(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime.shutil, "which", lambda _: "/host/python")
    def probe(command, **kwargs):
        if "sys._base_executable" in command[-1]:
            return {"base_python": "/host/python", "python_version": "3.13.5"}
        raise ValueError("missing gi")
    monkeypatch.setattr(runtime, "json_command", probe)
    with pytest.raises(ValueError, match="D-Bus/GLib"):
        runtime.probe_python("/host/python", native=True)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("version", [(3, 10), (3, 14)])
def test_daemon_python_range_is_distinct_from_portable_plugin(version):
    with pytest.raises(ValueError, match="daemon runtime"):
        runtime.validate_version(version)


def test_candidate_readiness_failure_is_reported(deployment, monkeypatch):
    repo, home, old, states, commands, failure = deployment
    original = update.wait_ready
    def fail_health(python, mode, **kwargs):
        if mode == "daemon-live":
            raise ValueError("not ready")
        return {"idle": True, "tasks_unavailable": False}
    monkeypatch.setattr(runtime, "app_probe", fail_health)
    monkeypatch.setattr(update, "wait_ready", lambda *a, **kw: original(*a, **kw, timeout=0))
    with pytest.raises(ValueError, match="readiness failed"):
        update.perform_update(repo)
    assert not any(states.values()) and old.exists()


def test_dependency_validation_ignores_unrelated_distro_packages():
    packages = {
        "hfp-mcp": SimpleNamespace(version="0.1", requires=['binding>=1,<2; extra == "daemon"']),
        "binding": SimpleNamespace(version="1.5", requires=None),
        "unrelated-distro-tool": SimpleNamespace(version="1", requires=["missing-package"]),
    }
    assert runtime.dependency_errors(["daemon"], packages.__getitem__) == []


def test_dependency_validation_checks_extras_transitive_versions_and_missing_packages():
    from importlib.metadata import PackageNotFoundError
    packages = {
        "hfp-mcp": SimpleNamespace(version="0.1", requires=['binding[audio]>=1,<2; extra == "daemon"']),
        "binding": SimpleNamespace(version="3", requires=['missing>=1; extra == "audio"']),
    }
    def lookup(name):
        if name not in packages:
            raise PackageNotFoundError(name)
        return packages[name]
    assert runtime.dependency_errors([], lookup) == []
    errors = runtime.dependency_errors(["daemon"], lookup)
    assert any("found 3" in error for error in errors)
    assert any("missing" in error for error in errors)


@pytest.mark.parametrize("call_state,expected", [("idle", True), ("incoming", False), ("active", False)])
def test_idle_probe_checks_raw_calls_even_with_phone_controller_disabled(monkeypatch, capsys, call_state, expected):
    from hfp_mcp import phone_cli
    from hfp_mcp.settings import RuntimeConfig
    from hfp_mcp.routing import RoutingConfig
    monkeypatch.setattr(RuntimeConfig, "load", lambda: SimpleNamespace())
    monkeypatch.setattr(RoutingConfig, "load", lambda: SimpleNamespace())
    responses = {
        "/v1/phone": {"enabled": False, "native_phone_tasks": [], "scheduled_callbacks": []},
        "/v1/state": {"call": {"state": call_state}},
    }
    monkeypatch.setattr(phone_cli, "control", responses.__getitem__)
    monkeypatch.setattr(sys, "argv", ["probe", "idle", "default"])
    exec(runtime.APP_PROBE, {})
    assert json.loads(capsys.readouterr().out)["idle"] is expected


@pytest.mark.parametrize("suffix", ["/mcp", "/mcp/", "/mcp//"])
def test_daemon_liveness_probe_uses_origin_for_valid_trailing_slash_urls(monkeypatch, capsys, suffix):
    import io
    from urllib import request
    from hfp_mcp.settings import RuntimeConfig
    from hfp_mcp.routing import RoutingConfig
    monkeypatch.setattr(RuntimeConfig, "load", lambda: SimpleNamespace(
        daemon_url="https://localhost:8443" + suffix, port=8000, device_address=None))
    monkeypatch.setattr(RoutingConfig, "load", lambda: SimpleNamespace())
    calls = []
    def response(req, timeout):
        calls.append((req.full_url, timeout))
        return io.StringIO('{"ok":true}')
    monkeypatch.setattr(request, "urlopen", response)
    monkeypatch.setattr(sys, "argv", ["probe", "daemon-live", "default"])
    exec(runtime.APP_PROBE, {})
    assert json.loads(capsys.readouterr().out) == {"ok": True}
    assert calls == [("https://localhost:8443/healthz", 5)]


def test_malformed_record_is_diagnosed(tmp_path):
    old = old_environment(tmp_path, [])
    with pytest.raises(ValueError, match="Invalid installation record"):
        runtime.read_installation(tmp_path)
    assert old.exists()


def test_update_retry_restores_original_service_activity(deployment):
    repo, home, old, states, commands, failure = deployment
    failure["step"] = "plugin"
    with pytest.raises(subprocess.CalledProcessError):
        update.perform_update(repo)
    assert not any(states.values())
    operation = management.read_state()["operation"]
    assert operation["previous_services"] == {"daemon": True, "gateway": True}
    failure["step"] = None
    update.perform_update(repo)
    assert all(states.values())
    assert management.read_state()["admissions_closed"] is False


def test_lost_response_after_fenced_update_commit_does_not_stop_new_calls(deployment, monkeypatch):
    repo, home, old, states, commands, failure = deployment
    def completed_but_response_lost(repo, record):
        management.finish_installation(repo)
        raise TimeoutError("completion response unavailable")
    monkeypatch.setattr(lifecycle, "finish_update", completed_but_response_lost)
    update.perform_update(repo)
    assert all(states.values())
    state = management.read_state()
    assert state["last_operation"]["action"] == "update" and state["last_operation"]["complete"]
    assert state["admissions_closed"] is False and state["operation"] is None
