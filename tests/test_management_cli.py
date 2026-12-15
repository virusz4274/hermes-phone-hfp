"""Host CLI recovery and admission use disposable homes and environments."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

from setup import cli, git_update, management, runtime, update


@pytest.fixture(autouse=True)
def private_home(tmp_path, monkeypatch):
    home = tmp_path / "user"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(home / ".local/state"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(home / "run"))
    monkeypatch.delenv(cli.RESUME_ENV, raising=False)
    monkeypatch.setenv("HFP_MCP_MANAGEMENT_FILE", str(home / ".local/state/hfp-mcp-management/state.json"))
    return home


@pytest.fixture
def checkout(tmp_path):
    root = Path(__file__).resolve().parents[1]
    repo = tmp_path / "checkout with spaces"
    (repo / "setup").mkdir(parents=True)
    (repo / "src/hfp_mcp").mkdir(parents=True)
    for name in ("setup/cli.py", "src/hfp_mcp/cli_parser.py", "pyproject.toml"):
        shutil.copy2(root / name, repo / name)
    return repo


@pytest.fixture
def current_installation(checkout, monkeypatch):
    monkeypatch.setattr(runtime, "read_installation", lambda repo: (
        checkout / ".venv-current", {"installation_epoch": runtime.INSTALLATION_EPOCH},
    ))


def state(mode="enabled", closed=False):
    return {"format": 1, "mode": mode, "admissions_closed": closed, "operation": None,
            "paused_profiles": [{"jobs": [{"id": "saved-job", "opaque": {"retain": True}}]}]}


def test_legacy_admission_creates_no_files_and_preserves_application_errors():
    gate = management.gate
    with gate.admission() as observed:
        assert observed is None
    with pytest.raises(ValueError, match="application input"):
        with gate.admission():
            raise ValueError("application input")
    assert not gate.state_path().parent.exists()
    with pytest.raises(gate.ManagementDisabled, match="retired"):
        gate.require_enabled({"lifecycle_retired": True})


@pytest.mark.parametrize("mode,closed", [("disabled", True), ("not-installed", True),
                                        ("uninstalled", True), ("enabled", True)])
def test_managed_gate_denies_closed_modes(mode, closed):
    gate = management.gate
    gate.write_state(state(mode, closed))
    with pytest.raises(gate.ManagementDisabled):
        with gate.admission():
            pytest.fail("closed admission was granted")


def test_gate_is_private_durable_and_serializes_readers_and_writer():
    gate = management.gate
    original = state()
    gate.write_state(original)
    assert gate.read_state() == original
    assert gate.state_path().stat().st_mode & 0o777 == 0o600
    assert (gate.state_path().parent / "admission.lock").stat().st_mode & 0o777 == 0o600
    with gate.admission():
        with gate.admission():
            with pytest.raises(gate.ManagementBusy):
                with gate.exclusive_admission():
                    pytest.fail("writer admitted with live readers")
    with gate.exclusive_admission():
        with pytest.raises(gate.ManagementBusy):
            with gate.admission():
                pytest.fail("reader admitted during lifecycle change")


def test_managed_shared_gate_never_opens_lock_for_writing(monkeypatch):
    gate = management.gate
    gate.write_state(state())
    original_open, flags = gate.os.open, []
    def readonly_open(path, mode, *args, **kwargs):
        flags.append(mode)
        assert not mode & (os.O_RDWR | os.O_WRONLY | os.O_CREAT)
        return original_open(path, mode, *args, **kwargs)
    monkeypatch.setattr(gate.os, "open", readonly_open)
    with gate.admission():
        pass
    assert flags


@pytest.mark.parametrize("failure", ["corrupt", "missing-lock", "symlink-state"])
def test_invalid_gate_fails_closed_without_echoing_state_values(tmp_path, failure):
    gate = management.gate
    gate.write_state(state())
    if failure == "corrupt":
        gate.state_path().write_text('{"SECRET-CREDENTIAL":')
    elif failure == "missing-lock":
        (gate.state_path().parent / "admission.lock").unlink()
    else:
        target = tmp_path / "other-state"
        target.write_text(json.dumps(state()))
        target.chmod(0o600)
        gate.state_path().unlink()
        gate.state_path().symlink_to(target)
    with pytest.raises(gate.ManagementDisabled) as result:
        with gate.admission():
            pytest.fail("invalid state admitted")
    assert "SECRET-CREDENTIAL" not in str(result.value)


def test_global_help_from_unrelated_directory_without_runtime(checkout, tmp_path):
    launcher = management.publish_launcher(checkout)
    elsewhere = tmp_path / "unrelated"
    elsewhere.mkdir()
    env = {**os.environ, "PATH": str(launcher.parent) + os.pathsep + os.defpath}
    result = subprocess.run(["hfp-mcp", "--help"], cwd=elsewhere, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert all(name in result.stdout for name in ("disable", "enable", "uninstall", "update", "doctor"))
    assert not (checkout / ".venv").exists() and not management.state_path().parent.exists()
    assert management.publish_launcher(checkout) == launcher


def test_unrelated_launcher_and_symlink_are_preserved(checkout, tmp_path):
    path = management.launcher_path()
    path.parent.mkdir(parents=True)
    path.write_text("#!/bin/sh\necho unrelated\n")
    with pytest.raises(ValueError, match="unrelated"):
        management.publish_launcher(checkout)
    assert "unrelated" in path.read_text()
    path.unlink()
    outside = tmp_path / "outside"
    outside.write_text("preserve")
    path.symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        management.publish_launcher(checkout)
    assert outside.read_text() == "preserve"


def test_owned_launcher_refresh_is_not_an_implicit_rebind(checkout, tmp_path):
    path = management.publish_launcher(checkout)
    path.write_text(path.read_text() + "# older generated revision\n")
    management.publish_launcher(checkout)
    assert "older generated revision" not in path.read_text()
    other = tmp_path / "different checkout"
    shutil.copytree(checkout, other)
    with pytest.raises(ValueError, match="unrelated"):
        management.publish_launcher(other)
    management.remove_launcher(checkout)
    assert not path.exists() and checkout.is_dir()


def test_update_preparation_preserves_enabled_admission_until_cutover(checkout):
    previous = {**state(), "repo": str(checkout), "extra": {"retained": True}}
    management.write_state(previous)
    prepared = management.prepare_installation(checkout, {"hermes_home": "/profile", "hermes_launcher": "/hermes"})
    assert prepared["mode"] == "enabled" and prepared["admissions_closed"] is False
    assert prepared["paused_profiles"] == previous["paused_profiles"] and prepared["extra"] == previous["extra"]
    assert management.close_installation(checkout)["admissions_closed"] is True
    assert management.finish_installation(checkout)["admissions_closed"] is False


def test_update_preserves_disabled_state_and_install_is_explicit(checkout):
    previous = {**state("disabled", True), "repo": str(checkout)}
    management.write_state(previous)
    assert management.prepare_installation(checkout, {})["mode"] == "disabled"
    assert management.finish_installation(checkout)["admissions_closed"] is True
    management.write_state({**management.read_state(), "mode": "uninstalled"})
    with pytest.raises(ValueError, match="not installed"):
        management.prepare_installation(checkout, {})
    assert management.prepare_installation(checkout, {}, fresh=True)["admissions_closed"] is True
    finished = management.finish_installation(checkout)
    assert finished["mode"] == "enabled" and not finished["admissions_closed"]
    assert finished["paused_profiles"] == previous["paused_profiles"]


def test_update_check_never_bootstraps_management(checkout, monkeypatch, current_installation):
    calls = []
    monkeypatch.setattr(git_update, "inspect_target", lambda repo, **kw: calls.append(("source", kw)) or {"source_sync": "current"})
    monkeypatch.setattr(update, "perform_update", lambda repo, **kw: calls.append(("backend", kw)))
    cli.update_command(checkout, SimpleNamespace(check=True, no_pull=False, python=None), ["update", "--check"])
    assert calls == [("source", {"no_pull": False}), ("backend", {"python": None, "check": True, "preview_source": {"source_sync": "current"}})]
    assert not management.state_path().parent.exists() and not management.launcher_path().exists()


def test_update_keep_config_check_reaches_backend_without_state_writes(checkout, monkeypatch, current_installation):
    calls = []
    monkeypatch.setattr(git_update, "inspect_target", lambda *a, **kw: {"source_sync": "skipped"})
    monkeypatch.setattr(update, "perform_update", lambda repo, **kw: calls.append(kw))
    cli.update_command(checkout, SimpleNamespace(check=True, no_pull=True, python=None, keep_config=True),
                       ["update", "--check", "--no-pull", "--keep-config"])
    assert calls == [{"python": None, "check": True, "keep_config": True, "preview_source": {"source_sync": "skipped"}}]
    assert not management.state_path().parent.exists()


def test_update_keep_config_survives_validated_dispatcher_restart(checkout, monkeypatch, current_installation):
    with runtime.update_lock(checkout) as lock:
        descriptor = os.dup(lock.fileno())
        monkeypatch.setenv(cli.RESUME_ENV, json.dumps({"fd": descriptor, "repo": str(checkout), "source": {}}))
        monkeypatch.setattr(git_update, "validate_prepared", lambda *a, **kw: None)
        calls = []
        def backend(repo, **kw):
            calls.append(kw)
            os.close(kw["inherited_lock_fd"])
        monkeypatch.setattr(update, "perform_update", backend)
        cli.update_command(checkout, SimpleNamespace(check=False, no_pull=True, python=None, keep_config=True),
                           ["update", "--no-pull", "--keep-config"])
        assert calls == [{"python": None, "inherited_lock_fd": descriptor, "keep_config": True}]


@pytest.mark.parametrize("preview", [False, True])
def test_update_patch_choice_reaches_backend_after_dispatch(checkout, monkeypatch, preview, current_installation):
    calls = []
    monkeypatch.setattr(git_update, "inspect_target", lambda *a, **kw: {"source_sync": "skipped"})
    def backend(repo, **kw):
        calls.append(kw)
        if "inherited_lock_fd" in kw:
            os.close(kw["inherited_lock_fd"])
    monkeypatch.setattr(update, "perform_update", backend)
    args = SimpleNamespace(check=preview, no_pull=True, python=None, patch_hermes=True)
    if preview:
        cli.update_command(checkout, args, ["update", "--check", "--no-pull", "--patch-hermes"])
        assert calls == [{"python": None, "check": True, "patch_hermes": True, "preview_source": {"source_sync": "skipped"}}]
    else:
        with runtime.update_lock(checkout) as lock:
            descriptor = os.dup(lock.fileno())
            monkeypatch.setenv(cli.RESUME_ENV, json.dumps({"fd": descriptor, "repo": str(checkout), "source": {}}))
            monkeypatch.setattr(git_update, "validate_prepared", lambda *a, **kw: None)
            cli.update_command(checkout, args, ["update", "--no-pull", "--patch-hermes"])
            assert calls == [{"python": None, "inherited_lock_fd": descriptor, "patch_hermes": True}]


def test_public_install_forwards_patch_opt_in_to_user_scoped_installer(checkout, monkeypatch):
    home = Path.home() / "hermes"
    args = SimpleNamespace(python="/usr/bin/python3", with_gemini=False, hermes_home=home,
                           hermes="hermes", check=True, patch_hermes=True)
    seen = []
    monkeypatch.setattr(cli.shutil, "which", lambda _: "/user/bin/hermes")
    monkeypatch.setattr(cli.subprocess, "run", lambda command, **kw: seen.append(command))
    cli.install(checkout, args)
    assert len(seen) == 1 and seen[0][0] == "bash"
    assert "--patch-hermes" in seen[0] and str(home) in seen[0]
    assert not management.state_path().exists()


def test_public_install_rejects_patch_without_hermes_before_changes(checkout, monkeypatch):
    args = SimpleNamespace(python="/usr/bin/python3", with_gemini=False, hermes_home=None,
                           hermes="hermes", check=False, patch_hermes=True)
    monkeypatch.setattr(cli.subprocess, "run", lambda *a, **kw: pytest.fail("invalid request reached installer"))
    with pytest.raises(ValueError, match="requires --hermes-home"):
        cli.install(checkout, args)
    assert not management.state_path().exists() and not (checkout / ".hfp-update.lock").exists()


def test_update_reexec_transfers_only_validated_lock(checkout, monkeypatch, current_installation):
    class Reexec(BaseException):
        pass
    captured = {}
    monkeypatch.setattr(git_update, "synchronize", lambda repo, **kw: {"head": "fixed-head", "source_sync": "skipped"})
    def execute(program, argv, env):
        phase = json.loads(env[cli.RESUME_ENV])
        assert os.get_inheritable(phase["fd"])
        captured.update(program=program, argv=argv, phase=phase)
        raise Reexec()
    monkeypatch.setattr(cli.os, "execve", execute)
    with pytest.raises(Reexec):
        cli.update_command(checkout, SimpleNamespace(check=False, no_pull=True, python=None), ["update", "--no-pull"])
    assert captured["program"] == "/usr/bin/python3"
    assert captured["argv"][1:4] == ["-I", "-B", str(checkout / "setup/cli.py")]
    assert captured["phase"]["repo"] == str(checkout) and captured["phase"]["source"]["head"] == "fixed-head"
    with runtime.update_lock(checkout):
        pass


@pytest.mark.parametrize("preview", [False, True])
@pytest.mark.parametrize("keep_config", [False, True])
def test_old_public_update_refuses_before_source_inspection_or_lock(checkout, monkeypatch, preview, keep_config):
    monkeypatch.setattr(runtime, "read_installation", lambda repo: (repo / ".venv-old", {"format": 1}))
    def forbidden(*args, **kwargs):
        pytest.fail("old installation reached source synchronization or update")
    monkeypatch.setattr(git_update, "inspect_target", forbidden)
    monkeypatch.setattr(git_update, "synchronize", forbidden)
    monkeypatch.setattr(update, "perform_update", forbidden)
    args = SimpleNamespace(check=preview, no_pull=False, python=None, keep_config=keep_config, patch_hermes=True)

    with pytest.raises(ValueError, match="full HFP reset and clean installation"):
        cli.update_command(checkout, args, ["update"])

    assert not (checkout / ".hfp-update.lock").exists()
    assert not management.state_path().exists()


@pytest.mark.parametrize("arguments,expected", [(["reset"], ("reset", True, False)),
                                                (["reset", "--apply"], ("reset", False, False)),
                                                (["uninstall", "--apply", "--purge"], ("uninstall", False, True))])
def test_destructive_commands_default_to_preview(checkout, monkeypatch, arguments, expected):
    import setup
    calls = []
    module = SimpleNamespace(perform=lambda repo, action, **kw: calls.append((action, kw["check"], kw["purge"])))
    monkeypatch.setitem(sys.modules, "setup.lifecycle", module)
    monkeypatch.setattr(setup, "lifecycle", module, raising=False)
    monkeypatch.setattr(cli, "REPO", checkout)
    monkeypatch.setattr(cli.os, "geteuid", lambda: 1000)
    assert cli.main(arguments) == 0
    assert calls == [expected]


def test_real_exec_preserves_update_lock_until_fresh_dispatcher_exits(tmp_path):
    repo = tmp_path / "locked checkout"
    repo.mkdir()
    source_root = Path(__file__).resolve().parents[1]
    child = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "from pathlib import Path; from setup import runtime; "
        "context=runtime.update_lock(Path(sys.argv[2]), inherited_fd=int(sys.argv[3])); "
        "lock=context.__enter__(); print('fresh dispatcher locked', flush=True); "
        "sys.stdin.readline(); context.__exit__(None,None,None)"
    )
    first = (
        "import os,sys; sys.path.insert(0,sys.argv[1]); "
        "from pathlib import Path; from setup import runtime; "
        "context=runtime.update_lock(Path(sys.argv[2])); lock=context.__enter__(); "
        "os.set_inheritable(lock.fileno(),True); "
        "os.execv(sys.executable,[sys.executable,'-I','-B','-c',sys.argv[3],sys.argv[1],sys.argv[2],str(lock.fileno())])"
    )
    process = subprocess.Popen([sys.executable, "-I", "-B", "-c", first, str(source_root), str(repo), child],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert process.stdout.readline().strip() == "fresh dispatcher locked"
        with pytest.raises(ValueError, match="Another installation"):
            with runtime.update_lock(repo):
                pytest.fail("source re-exec released the update lock")
        stdout, stderr = process.communicate("\n", timeout=10)
        assert process.returncode == 0, stderr
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
    with runtime.update_lock(repo):
        pass


def test_inherited_update_fd_must_match_owned_lock_inode(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    unrelated = tmp_path / "unrelated"
    unrelated.write_text("keep")
    with unrelated.open("a") as descriptor:
        (repo / ".hfp-update.lock").touch()
        with pytest.raises(ValueError, match="Invalid inherited"):
            runtime.validate_update_lock(repo, descriptor.fileno())
    assert unrelated.read_text() == "keep"


def test_invalid_native_exception_never_exposes_command_values(checkout, monkeypatch, capsys):
    import setup
    def fail(*args, **kwargs):
        raise subprocess.CalledProcessError(42, ["native-tool", "SECRET-CREDENTIAL"])
    module = SimpleNamespace(perform=fail)
    monkeypatch.setitem(sys.modules, "setup.lifecycle", module)
    monkeypatch.setattr(setup, "lifecycle", module, raising=False)
    monkeypatch.setattr(cli, "REPO", checkout)
    monkeypatch.setattr(cli.os, "geteuid", lambda: 1000)
    assert cli.main(["disable"]) == 1
    output = capsys.readouterr()
    assert "42" in output.err and "SECRET-CREDENTIAL" not in output.err


def test_gate_location_is_pinned_in_launcher_despite_other_process_xdg(checkout, tmp_path):
    selected = str(management.state_path())
    (checkout / "setup/cli.py").write_text("import os\nprint(os.environ['HFP_MCP_MANAGEMENT_FILE'])\n")
    launcher = management.publish_launcher(checkout)
    env = {**os.environ, "XDG_STATE_HOME": str(tmp_path / "other-state"),
           "HFP_MCP_MANAGEMENT_FILE": str(tmp_path / "wrong-management.json")}
    result = subprocess.run([str(launcher)], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == 0 and result.stdout.strip() == selected


def test_sync_pins_same_private_gate_without_changing_provider_settings(checkout, private_home, tmp_path):
    daemon = private_home / ".config/hfp-mcp/.env"
    daemon.parent.mkdir(parents=True)
    daemon.write_text("HFP_MCP_BEARER_TOKEN=keep-control\nOTHER_SETTING=keep\n")
    hermes = private_home / "hermes"
    hermes.mkdir()
    (hermes / "config.yaml").write_text("model: preserve\n")
    (hermes / ".env").write_text("PROVIDER_KEY='keep provider value'\n")
    environment = checkout / ".venv-current"
    environment.mkdir()
    record = {"format": 1, "installation_epoch": runtime.INSTALLATION_EPOCH,
              "base_python": "/usr/bin/python3.13", "python_version": "3.13.5",
              "extras": ["daemon"], "hermes_home": str(hermes), "hermes_launcher": "/hermes",
              "wheel_sha256": "a" * 64}
    (environment / runtime.RECORD).write_text(json.dumps(record))
    (checkout / ".venv").symlink_to(environment.name)
    management.prepare_installation(checkout, fresh=True)
    assert management.read_state()["installation_epoch"] == runtime.INSTALLATION_EPOCH
    selected = management.sync_management_environment(checkout)
    saved = json.loads((environment / runtime.RECORD).read_text())
    assert saved["management_file"] == selected
    from setup.reset import env_values
    assert env_values(daemon)["HFP_MCP_MANAGEMENT_FILE"] == selected
    assert env_values(hermes / ".env")["HFP_MCP_MANAGEMENT_FILE"] == selected
    assert "OTHER_SETTING=keep\n" in daemon.read_text()
    assert "PROVIDER_KEY='keep provider value'\n" in (hermes / ".env").read_text()
    assert daemon.stat().st_mode & 0o777 == (hermes / ".env").stat().st_mode & 0o777 == 0o600
    before = (daemon.read_bytes(), (hermes / ".env").read_bytes())
    management.sync_management_environment(checkout)
    assert before == (daemon.read_bytes(), (hermes / ".env").read_bytes())


def test_source_dispatcher_recovers_recorded_gate_across_xdg_contexts(checkout, monkeypatch, tmp_path):
    saved = tmp_path / "selected-state/hfp-mcp-management/state.json"
    monkeypatch.setattr(runtime, "read_installation", lambda repo: (repo / ".venv-current", {"management_file": str(saved)}))
    monkeypatch.delenv("HFP_MCP_MANAGEMENT_FILE")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "different-state"))
    cli.management_location(checkout)
    assert management.state_path() == saved
    assert not saved.exists()


def test_update_retry_keeps_exact_native_pause_receipts(checkout):
    receipt = {"id": "native-operation", "action": "update", "phase": "failed",
               "pause_prepared": [{"jobs": ["job-one"]}], "pause_results": [{"verified": True}],
               "previous_services": {"daemon": True, "gateway": True}}
    management.write_state({**state(), "repo": str(checkout), "operation": receipt})
    prepared = management.prepare_installation(checkout, {})
    assert prepared["operation"] == {**receipt, "phase": "preparing"}


@pytest.mark.parametrize("failed", [False, True])
@pytest.mark.parametrize("keep_config", [False, True])
def test_public_install_holds_user_lock_for_entire_privileged_child(checkout, monkeypatch, failed, keep_config):
    args = SimpleNamespace(python="/usr/bin/python3", with_gemini=False, hermes_home=None,
                           hermes="hermes", check=False, keep_config=keep_config)
    seen = []
    actual_run = subprocess.run
    def privileged_child(command, *, check, stdin):
        seen.append(command)
        assert command[0:3] == ["sudo", "--", "env"]
        assert ("--keep-config" in command) is keep_config
        assert "HFP_MCP_INSTALL_LOCK_STDIN=1" in command
        runtime.validate_update_lock(checkout, stdin.fileno())
        with pytest.raises(ValueError, match="Another installation"):
            with runtime.update_lock(checkout):
                pytest.fail("second writer admitted while installer runs")
        # Exercise the actual prepare entrypoint and fd handoff rather than
        # mocking away the nested lock that caused live installation to fail.
        program = '''
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from setup import runtime
repo=Path(sys.argv[2])
runtime.probe_python=lambda *a, **k: {}
runtime.validate_home=lambda *a: (None, None)
runtime.build_environment=lambda *a: repo/'.venv-prepared'
sys.argv=['runtime.py','prepare','--repo',str(repo),'--lock-stdin']
runtime.main()
'''
        child = actual_run([sys.executable, "-B", "-c", program,
                            str(Path(runtime.__file__).parents[1]), str(checkout)],
                           stdin=stdin, capture_output=True, text=True, timeout=10,
                           env={**os.environ, "HFP_MCP_INSTALL_LOCK_STDIN": "1"})
        assert child.returncode == 0, child.stderr
        with pytest.raises(ValueError, match="Another installation"):
            with runtime.update_lock(checkout):
                pytest.fail("preparation released the outer install lock")
        if failed:
            raise subprocess.CalledProcessError(1, command)
        return subprocess.CompletedProcess(command, 0)
    monkeypatch.setattr(cli.subprocess, "run", privileged_child)
    if failed:
        with pytest.raises(subprocess.CalledProcessError):
            cli.install(checkout, args)
    else:
        cli.install(checkout, args)
    assert len(seen) == 1
    with runtime.update_lock(checkout):
        pass


def test_public_install_check_does_not_create_lock_or_escalate(checkout, monkeypatch):
    args = SimpleNamespace(python="/usr/bin/python3", with_gemini=False, hermes_home=None,
                           hermes="hermes", check=True)
    seen = []
    def check_child(command, *, check):
        seen.append(command)
        assert command[0] == "bash" and command[-1] == "--check"
        assert not (checkout / ".hfp-update.lock").exists()
        return subprocess.CompletedProcess(command, 0)
    monkeypatch.setattr(cli.subprocess, "run", check_child)
    cli.install(checkout, args)
    assert len(seen) == 1 and not (checkout / ".hfp-update.lock").exists()
