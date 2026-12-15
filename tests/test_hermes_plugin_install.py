import importlib.util
import json
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

spec = importlib.util.spec_from_file_location(
    "install_hermes", Path(__file__).resolve().parents[1] / "setup/install_hermes.py"
)
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)
REAL_PUBLISH_PLUGIN = installer.publish_plugin


def mark_current(home):
    path = home / "plugins/.install-metadata.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"hfp-phone": {
        "installer": "hfp-mcp", "installation_epoch": installer.INSTALLATION_EPOCH,
    }}))


@pytest.fixture(autouse=True)
def isolated_config_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HFP_MCP_ENV_FILE", str(tmp_path / ".config/hfp-mcp/.env"))
    monkeypatch.delenv("HFP_MCP_CONFIG", raising=False)


@pytest.fixture
def source(tmp_path):
    root = Path(__file__).resolve().parents[1]
    for name in ("pyproject.toml", "README.md", "LICENSE"):
        shutil.copy2(root / name, tmp_path / name)
    package = tmp_path / "src/hfp_mcp"
    package.mkdir(parents=True)
    registry = tmp_path / "src/hfp_mcp/upgrades.json"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text('{"format":1,"epoch":1,"steps":[]}')
    (package / "__init__.py").write_text("# bundled package\n")
    (package / "hermes_bridge.py").write_text("def register(ctx): pass\n")
    (package / "phone_workflow_runner.py").write_text("def main(*args): pass\n")
    shutil.copy2(root / "src/hfp_mcp/build_identity.py", package / "build_identity.py")
    source = tmp_path / "hermes_phone_plugin"
    source.mkdir()
    (source / "plugin.yaml").write_text("name: hfp-phone")
    (source / "__init__.py").write_text("# current plugin")
    return source


@pytest.fixture(autouse=True)
def isolated_pm(monkeypatch):
    # The real PM integration is exercised against a disposable Hermes home.
    # Unit tests model its publication/selection boundaries without touching it.
    def publish(home, staged):
        destination = home / "plugins/hfp-phone"
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            shutil.rmtree(destination)
        shutil.move(str(staged), str(destination))
        mark_current(home)

    def select(home, plugins):
        path = home / "config.yaml"
        config = yaml.safe_load(path.read_text()) or {}
        section = config.setdefault("plugins", {})
        section["enabled"] = plugins["enabled"]
        if "disabled" in plugins:
            section["disabled"] = plugins["disabled"]
        path.write_text(yaml.safe_dump(config))

    monkeypatch.setattr(installer, "publish_plugin", publish)
    monkeypatch.setattr(installer, "select_plugin", select)


def test_staged_plugin_declares_and_bundles_the_portable_package(tmp_path, source):
    staged = tmp_path / "staged"
    installer.stage_plugin(source, staged)
    project = tomllib.loads((staged / "pyproject.toml").read_text())
    assert project["project"]["name"] == "hfp-mcp"
    assert project["project"]["requires-python"] == ">=3.11,<3.15"
    assert "build-system" in project
    assert "optional-dependencies" not in project["project"]
    assert "scripts" not in project["project"]
    assert not any("dbus" in req or "PyGObject" in req or "google-genai" in req
                   for req in project["project"]["dependencies"])
    assert (staged / "src/hfp_mcp/hermes_bridge.py").is_file()
    assert (staged / "src/hfp_mcp/phone_workflow_runner.py").is_file()
    assert (staged / "LICENSE").is_file()


def test_install_requires_existing_profile_and_preserves_settings_and_backup(
    tmp_path, source
):
    home = tmp_path / "profile"
    with pytest.raises(ValueError):
        installer.install_plugin(home, source)
    assert not home.exists()
    home.mkdir()
    previous = {
        "model": {"default": "existing"},
        "plugins": {
            "enabled": ["hfp-call-awareness", "other"],
            "disabled": ["hfp-phone", "unrelated"],
            "entries": {
                "hfp-phone": {"config": {"old_adapter": True}},
                "other": {"keep": True},
            },
        },
    }
    (home / "config.yaml").write_text(yaml.safe_dump(previous))
    for name in ("hfp-phone", "hfp-call-awareness", "hfp-phone.backup-123"):
        old = home / "plugins" / name
        old.mkdir(parents=True)
        (old / "plugin.yaml").write_text("name: " + name)
    mark_current(home)
    installer.install_plugin(home, source)
    current = yaml.safe_load((home / "config.yaml").read_text())
    assert current["model"] == previous["model"]
    assert current["plugins"]["enabled"] == ["other", "hfp-phone"]
    assert current["plugins"]["disabled"] == ["unrelated"]
    assert current["plugins"]["entries"] == {
        "other": {"keep": True},
        "hfp-phone": {"allow_tool_override": False},
    }
    backups = list((home / "hfp-phone-backups").iterdir())
    assert len(backups) == 1
    assert yaml.safe_load((backups[0] / "config.yaml").read_text()) == previous
    assert (backups[0] / "hfp-call-awareness/plugin.yaml").is_file()
    assert (backups[0] / "hfp-phone.backup-123/plugin.yaml").is_file()
    assert [p.name for p in (home / "plugins").iterdir() if p.is_dir()] == ["hfp-phone"]


def test_current_epoch_reinstall_has_one_plugin_and_keeps_caller_data(
    tmp_path, source
):
    home = tmp_path / "profile"
    home.mkdir()
    (home / "config.yaml").write_text("model: existing\n")
    notes = home / "hfp-phone" / "callers.sqlite3"
    notes.parent.mkdir()
    notes.write_bytes(b"caller data")
    mark_current(home)
    for _ in range(2):
        installer.install_plugin(home, source)
        config = yaml.safe_load((home / "config.yaml").read_text())
        assert config["plugins"]["enabled"] == ["hfp-phone"]
        assert "hfp-call-awareness" not in str(config)
        assert [p.name for p in (home / "plugins").iterdir() if p.is_dir()] == ["hfp-phone"]
        assert notes.read_bytes() == b"caller data"
        assert (home / "config.yaml").stat().st_mode & 0o077 == 0


def test_dependency_failure_preserves_original_plugin_and_configuration(
    tmp_path, source, monkeypatch
):
    home = tmp_path / "profile"
    old = home / "plugins" / "hfp-phone"
    old.mkdir(parents=True)
    (old / "__init__.py").write_text("original")
    config = home / "config.yaml"
    config.write_text("model: existing\n")
    mark_current(home)

    def fail_publish(*args):
        raise RuntimeError("simulated dependency conflict")

    monkeypatch.setattr(installer, "publish_plugin", fail_publish)
    with pytest.raises(RuntimeError, match="dependency conflict"):
        installer.install_plugin(home, source)
    assert (old / "__init__.py").read_text() == "original"
    assert config.read_text() == "model: existing\n"


@pytest.mark.parametrize("epoch", [None, 0, 2, True, "1"])
@pytest.mark.parametrize("owned", ["hfp-phone/callers.sqlite3", "plugins/hfp-phone/__init__.py",
                                   "hfp-phone-backups/old/config.yaml", "scripts/hfp-reminder-old.py"])
def test_old_plugin_epoch_refuses_before_changing_data_or_publishing(tmp_path, source, monkeypatch, epoch, owned):
    home = tmp_path / "profile"
    path = home / owned
    path.parent.mkdir(parents=True)
    path.write_bytes(b"existing caller data or plugin")
    (home / "config.yaml").write_text("model: preserve\n")
    if epoch is not None:
        metadata = home / "plugins/.install-metadata.json"
        metadata.parent.mkdir(parents=True, exist_ok=True)
        metadata.write_text(json.dumps({"hfp-phone": {"installer": "hfp-mcp", "installation_epoch": epoch}}))
    before = {p: p.read_bytes() for p in home.rglob("*") if p.is_file()}
    before_paths = set(home.rglob("*"))
    monkeypatch.setattr(installer, "stage_plugin", lambda *a, **kw: pytest.fail("old data must be refused before staging"))

    expected = "clean installation" if epoch is None or type(epoch) is int and epoch == 0 else "Do not reset"
    with pytest.raises(ValueError, match=expected):
        installer.install_plugin(home, source)

    assert {p: p.read_bytes() for p in home.rglob("*") if p.is_file()} == before
    assert set(home.rglob("*")) == before_paths


def test_plugin_only_preserved_profile_settings_cannot_cross_boundary(tmp_path, source):
    home = tmp_path / "profile"
    home.mkdir()
    (home / "config.yaml").write_text("model: preserve\n")
    env = home / ".env"
    env.write_text("API_SERVER_KEY=shared\nHFP_GEMINI_API_KEY=retained\n")
    before = {p: p.read_bytes() for p in home.rglob("*") if p.is_file()}

    with pytest.raises(ValueError, match="clean installation"):
        installer.install_plugin(home, source)

    assert {p: p.read_bytes() for p in home.rglob("*") if p.is_file()} == before
    assert not (home / "plugins").exists()


def test_prepared_current_daemon_can_publish_after_pinning_management_settings(tmp_path, source):
    home = tmp_path / "profile"
    home.mkdir()
    (home / "config.yaml").write_text("model: preserve\n")
    env = home / ".env"
    env.write_text("API_SERVER_KEY=shared\nHFP_MCP_MANAGEMENT_FILE=/private/management.json\n")
    expected = installer.validate_source(source.parent, None)
    record = tmp_path / "daemon-record.json"
    record.write_text(json.dumps({"installation_epoch": installer.INSTALLATION_EPOCH,
                                  "hermes_home": str(home), "build_identity": expected}))

    installer.install_plugin(home, source, daemon_record=record)

    assert (home / "plugins/hfp-phone/plugin.yaml").is_file()
    assert env.read_text() == "API_SERVER_KEY=shared\nHFP_MCP_MANAGEMENT_FILE=/private/management.json\n"


def test_old_prepared_daemon_cannot_authorize_plugin_publication(tmp_path, source):
    home = tmp_path / "profile"
    home.mkdir()
    (home / "config.yaml").write_text("model: preserve\n")
    record = tmp_path / "old-daemon-record.json"
    record.write_text(json.dumps({"build_identity": installer.validate_source(source.parent, None)}))

    with pytest.raises(ValueError, match="clean installation"):
        installer.install_plugin(home, source, daemon_record=record)

    assert not (home / "hfp-phone-backups").exists()
    assert not (home / "plugins").exists()


def test_prepared_daemon_cannot_authorize_another_homes_preserved_settings(tmp_path, source):
    home = tmp_path / "profile"
    home.mkdir()
    (home / "config.yaml").write_text("model: preserve\n")
    (home / ".env").write_text("HFP_GEMINI_API_KEY=old\n")
    record = tmp_path / "other-daemon-record.json"
    record.write_text(json.dumps({"installation_epoch": installer.INSTALLATION_EPOCH,
                                  "hermes_home": str(tmp_path / "other-profile"),
                                  "build_identity": installer.validate_source(source.parent, None)}))
    before = {p: p.read_bytes() for p in home.iterdir() if p.is_file()}

    with pytest.raises(ValueError, match="different Hermes home"):
        installer.install_plugin(home, source, daemon_record=record)

    assert {p: p.read_bytes() for p in home.iterdir() if p.is_file()} == before
    assert not (home / "plugins").exists()


def test_pm_publication_includes_clean_install_receipt(tmp_path, monkeypatch):
    observed = []
    monkeypatch.setitem(sys.modules, "pm", SimpleNamespace(sync_venv=lambda **kwargs: observed.append(kwargs)))
    monkeypatch.setitem(sys.modules, "pm.plugin_inputs", SimpleNamespace(StagedUpdate=lambda data: data))
    monkeypatch.setitem(sys.modules, "pm.store", SimpleNamespace(tree_digest=lambda path: "digest"))
    staged = tmp_path / "staged"
    staged.mkdir()

    registry = staged / "src/hfp_mcp/upgrades.json"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text('{"format":1,"epoch":1,"steps":[]}')
    REAL_PUBLISH_PLUGIN(tmp_path / "home", staged)

    receipt = observed[0]["plugins"]["new_metadata"]["hfp-phone"]
    assert receipt["installer"] == "hfp-mcp"
    assert receipt["installation_epoch"] == installer.INSTALLATION_EPOCH


def test_launcher_uses_the_published_managed_bootstrap(tmp_path, monkeypatch):
    home = tmp_path / "profile with spaces"
    home.mkdir()
    (home / "config.yaml").write_text("model: existing\n")
    monkeypatch.setattr(
        sys,
        "argv",
        ["install_hermes.py", "--home", str(home), "--hermes", "hermes"],
    )
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        assert kwargs["env"]["HERMES_HOME"] == str(home)
        if command[0] == "hermes":
            assert command[1:5] == ["--print-runtime-command", "--module", "stat", "--"]
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps([
                "/managed/python", "-I", "-c", "import sys, runpy; import hermes_bootstrap",
                *command[5:],
            ]))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(installer.subprocess, "run", run)
    installer.main()
    assert len(commands) == 2
    assert commands[1][0:3] == ["/managed/python", "-I", "-c"]
    assert "import hermes_bootstrap" in commands[1][3]
    assert "runpy.run_path" in commands[1][3]
    assert commands[1][4:] == [str(installer.__file__), "--managed-child", "--home", str(home)]
    assert not (home / "plugins").exists()


def test_managed_command_executes_file_arguments_with_spaces(tmp_path):
    script = tmp_path / "script with spaces.py"
    script.write_text("import sys; print(repr(sys.argv))\n")
    # Exercise the complete adapter rather than shell-quoting a Python fragment.
    native = [sys.executable, "-I", "-c", "import sys, runpy; runpy.run_module('stat', run_name='__main__', alter_sys=True)",
              str(script), "argument with spaces"]
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(installer.subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(a, 0, stdout=json.dumps(native)))
        command = installer.managed_script_command("hermes", script, ["argument with spaces"], env={})
    finally:
        monkeypatch.undo()
    completed = subprocess.run(command, check=True, capture_output=True, text=True)
    assert repr([str(script), "argument with spaces"]) in completed.stdout


def test_path_setup_creates_no_caller_grants_and_preserves_credentials(tmp_path):
    home = tmp_path / "hermes"
    home.mkdir()
    (home / "config.yaml").write_text("model: existing\n")
    (home / ".env").write_text("API_SERVER_KEY=keep-api-secret\n")
    service_env = tmp_path / "daemon.env"
    service_env.write_text("HFP_GEMINI_API_KEY=keep-gemini-secret\n")
    example = Path(__file__).resolve().parents[1] / "setup/phone.example.yaml"
    selected = installer.configure_phone(home, example, service_env=service_env)
    config = yaml.safe_load(selected.read_text())
    assert config["phone"]["numbers"] == {}
    assert "default" not in config["phone"]
    assert "# numbers:" in selected.read_text()
    assert f'HFP_MCP_CONFIG="{selected}"' in service_env.read_text()
    assert f'HFP_MCP_CONFIG="{selected}"' in (home / ".env").read_text()
    assert "keep-api-secret" in (home / ".env").read_text()
    assert "keep-gemini-secret" in service_env.read_text()
    before = {p: p.read_bytes() for p in [selected, service_env, home / ".env"]}
    installer.configure_phone(home, example, service_env=service_env)
    assert all(p.read_bytes() == content for p, content in before.items())
    assert all(p.stat().st_mode & 0o077 == 0 for p in before)


def test_fresh_path_setup_uses_one_hfp_configuration_directory(tmp_path, monkeypatch):
    monkeypatch.delenv("HFP_MCP_ENV_FILE")
    home = tmp_path / "hermes"
    home.mkdir()
    (home / "config.yaml").write_text("model: existing\n")
    example = Path(__file__).resolve().parents[1] / "setup/phone.example.yaml"

    selected = installer.configure_phone(home, example)

    assert selected == tmp_path / ".config/hfp-mcp/routing.yaml"
    daemon = tmp_path / ".config/hfp-mcp/.env"
    assert daemon.is_file()
    assert f'HFP_MCP_CONFIG="{selected}"' in daemon.read_text()
    assert yaml.safe_load(selected.read_text())["phone"]["numbers"] == {}


def test_path_setup_preserves_existing_routing_without_grant_or_content_changes(tmp_path, monkeypatch):
    monkeypatch.delenv("HFP_MCP_ENV_FILE")
    home = tmp_path / "hermes"
    home.mkdir()
    (home / "config.yaml").write_text("model: existing\n")
    routing = tmp_path / ".config/hfp-mcp/routing.yaml"
    routing.parent.mkdir(parents=True)
    routing.write_text("# Preserve operator formatting\nphone: {version: 1, numbers: {}}\n")
    original = routing.read_bytes(), routing.stat().st_ino, routing.stat().st_mtime_ns
    example = Path(__file__).resolve().parents[1] / "setup/phone.example.yaml"

    assert installer.configure_phone(home, example) == routing

    assert (routing.read_bytes(), routing.stat().st_ino, routing.stat().st_mtime_ns) == original


def test_path_setup_respects_custom_yaml_and_rejects_conflicting_paths(tmp_path):
    home = tmp_path / "hermes"
    home.mkdir()
    (home / "config.yaml").write_text("{}\n")
    custom = tmp_path / "custom path" / "calls.yaml"
    custom.parent.mkdir()
    custom.write_text("phone:\n  version: 1\n  numbers: {}\n")
    service_env = tmp_path / "daemon.env"
    service_env.write_text(f'HFP_MCP_CONFIG="{custom}"\n')
    example = Path(__file__).resolve().parents[1] / "setup/phone.example.yaml"
    original = custom.read_bytes()
    assert installer.configure_phone(home, example, service_env=service_env) == custom
    assert custom.read_bytes() == original
    (home / ".env").write_text(f'HFP_MCP_CONFIG="{tmp_path / "other.yaml"}"\n')
    before = service_env.read_bytes()
    with pytest.raises(ValueError, match="different routing paths"):
        installer.configure_phone(home, example, service_env=service_env)
    assert service_env.read_bytes() == before
    installer.configure_phone(
        home, example, phone_config=custom, service_env=service_env
    )
    assert f'HFP_MCP_CONFIG="{custom}"' in (home / ".env").read_text()
    assert custom.read_bytes() == original


@pytest.fixture
def preserved_config(tmp_path):
    home = tmp_path / "hermes"
    home.mkdir()
    (home / "config.yaml").write_text("model: existing\n")
    routing = tmp_path / "routing with spaces.yaml"
    routing.write_text("# operator routing\nphone:\n  version: 1\n  numbers: {}\n")
    service = tmp_path / ".config/hfp-mcp/.env"
    service.parent.mkdir(parents=True)
    service.write_bytes((
        '# operator comment\r\nHFP_MCP_CONFIG="' + str(routing) + '" # keep\r\n'
        'HFP_MCP_BEARER_TOKEN="' + 'c' * 40 + '"\r\n'
    ).encode())
    (home / ".env").write_text(
        'API_SERVER_KEY="existing-secret"\n'
        'export HFP_MCP_CONFIG="' + str(routing) + '"\n'
        'HFP_PHONE_SELF_NUMBER=""\n'
    )
    service.chmod(0o600)
    (home / ".env").chmod(0o600)
    return home, routing, service


def test_keep_config_validation_preserves_existing_files_exactly(preserved_config):
    home, routing, service = preserved_config
    before = {p: (p.read_bytes(), p.stat().st_mode, p.stat().st_mtime_ns)
              for p in (service, home / ".env", routing)}
    assert installer.validate_preserved_config(home, phone_config=routing) == routing
    assert installer.validate_preserved_config(service_env=service) == routing
    assert all((p.read_bytes(), p.stat().st_mode, p.stat().st_mtime_ns) == saved
               for p, saved in before.items())


@pytest.mark.parametrize("failure", [
    "missing_service", "missing_hermes_env", "missing_routing", "missing_assignment",
    "routing_conflict", "argument_conflict", "process_conflict", "duplicate_conflict",
    "multiline", "relative_path", "insecure_env", "symlink_env",
])
def test_keep_config_refuses_ambiguous_or_missing_inputs_without_writes(
    preserved_config, monkeypatch, tmp_path, failure,
):
    home, routing, service = preserved_config
    options = {}
    if failure == "missing_service":
        service.unlink()
    elif failure == "missing_hermes_env":
        (home / ".env").unlink()
    elif failure == "missing_routing":
        routing.unlink()
    elif failure == "missing_assignment":
        service.write_text("HFP_MCP_PORT=8000\n")
    elif failure == "routing_conflict":
        (home / ".env").write_text(f'HFP_MCP_CONFIG="{tmp_path / "other.yaml"}"\n')
    elif failure == "argument_conflict":
        options["phone_config"] = tmp_path / "other.yaml"
    elif failure == "process_conflict":
        monkeypatch.setenv("HFP_MCP_CONFIG", str(tmp_path / "other.yaml"))
    elif failure == "duplicate_conflict":
        service.write_text(service.read_text() + f'HFP_MCP_CONFIG="{tmp_path / "other.yaml"}"\n')
    elif failure == "multiline":
        service.write_text(service.read_text() + 'HFP_GEMINI_API_KEY="unterminated\n')
    elif failure == "relative_path":
        service.write_text('HFP_MCP_CONFIG="relative.yaml"\n')
    elif failure == "insecure_env":
        service.chmod(0o644)
    else:
        original = tmp_path / "saved.env"
        service.rename(original)
        service.symlink_to(original)
    before = {p: p.read_bytes() for p in (service, home / ".env", routing) if p.exists()}
    with pytest.raises(ValueError, match="--keep-config"):
        installer.validate_preserved_config(home, **options)
    assert all(p.read_bytes() == content for p, content in before.items())
    assert all(p.exists() == (p in before) for p in (service, home / ".env", routing))


def test_keep_config_is_propagated_through_managed_launcher(preserved_config, monkeypatch):
    home, routing, service = preserved_config
    monkeypatch.setattr(sys, "argv", ["install_hermes.py", "--home", str(home), "--keep-config"])
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if command[0] == "hermes":
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps([
                "/managed/python", "-I", "-c", "import sys, runpy", *command[5:],
            ]))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(installer.subprocess, "run", run)
    before = {p: p.read_bytes() for p in (service, home / ".env", routing)}
    installer.main()
    assert len(calls) == 2
    assert "--keep-config" in calls[0] and "--keep-config" in calls[1]
    assert all(p.read_bytes() == content for p, content in before.items())


@pytest.mark.parametrize("publish_fails", [False, True])
def test_managed_keep_config_never_rewrites_or_seeds_protected_inputs(
    preserved_config, monkeypatch, publish_fails,
):
    home, routing, service = preserved_config
    monkeypatch.setattr(sys, "argv", [
        "install_hermes.py", "--home", str(home), "--managed-child", "--keep-config",
    ])
    monkeypatch.setitem(sys.modules, "pm", SimpleNamespace(sync_venv=lambda **_: None))
    monkeypatch.setitem(sys.modules, "pm.plugin_inputs", SimpleNamespace(Selection=object, StagedUpdate=object))
    calls = []

    def publish(*args, **kwargs):
        calls.append(args[0])
        if publish_fails:
            raise RuntimeError("dependency admission failed")
        return home / "plugins/hfp-phone"

    def forbidden(*args, **kwargs):
        pytest.fail("--keep-config must never call configure_phone")

    monkeypatch.setattr(installer, "install_plugin", publish)
    monkeypatch.setattr(installer, "configure_phone", forbidden)
    before = {p: (p.read_bytes(), p.stat().st_mode, p.stat().st_mtime_ns)
              for p in (service, home / ".env", routing)}
    if publish_fails:
        with pytest.raises(RuntimeError, match="dependency admission failed"):
            installer.main()
    else:
        installer.main()
    assert calls == [home]
    assert all((p.read_bytes(), p.stat().st_mode, p.stat().st_mtime_ns) == saved
               for p, saved in before.items())


def test_keep_config_invalid_inputs_refuse_before_managed_bootstrap(preserved_config, monkeypatch):
    home, _, service = preserved_config
    service.unlink()
    monkeypatch.setattr(sys, "argv", ["install_hermes.py", "--home", str(home), "--keep-config"])
    monkeypatch.setattr(installer, "managed_script_command", lambda *args, **kwargs:
        pytest.fail("invalid preserved configuration must fail before managed bootstrap"))
    with pytest.raises(SystemExit) as error:
        installer.main()
    assert error.value.code == 2


def test_portable_snapshot_freezes_matching_versions_without_building(tmp_path, source):
    staged = tmp_path / "portable"
    expected = installer.validate_source(source.parent, None)
    returned = installer.stage_plugin(source, staged, expected_identity=expected)
    project = tomllib.loads((staged / "pyproject.toml").read_text())
    frozen = json.loads((staged / "src/hfp_mcp/_build_identity.json").read_text())
    manifest = yaml.safe_load((staged / "plugin.yaml").read_text())
    assert returned == expected
    assert project["project"]["version"] == manifest["version"] == frozen["version"] == expected["version"]
    assert "dynamic" not in project["project"]
    assert "hooks" not in project["tool"]["hatch"]["build"]
    assert project["tool"]["hatch"]["build"]["ignore-vcs"] is True
    assert project["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"] == {
        "src/hfp_mcp/_build_identity.json": "hfp_mcp/_build_identity.json"}
    archived = installer.validate_source(staged, None)
    assert archived["version"] == expected["version"] and archived["source"] == "archive"
    assert archived["commit"] == expected["commit"]
    (staged / "src/hfp_mcp/hermes_bridge.py").write_text("# changed after freezing\n")
    assert installer.validate_source(staged, None)["version"] != expected["version"]


def test_daemon_record_mismatch_refuses_before_backup_or_publication(tmp_path, source):
    home = tmp_path / "profile"
    home.mkdir()
    (home / "config.yaml").write_text("model: preserve\n")
    expected = installer.validate_source(source.parent, None)
    record = tmp_path / "daemon-record.json"
    record.write_text(json.dumps({"installation_epoch": installer.INSTALLATION_EPOCH, "hermes_home": str(home),
                                  "build_identity": {**expected, "version": "0.1.2.dev999+different"}}))
    with pytest.raises(ValueError, match="differs from the prepared daemon"):
        installer.install_plugin(home, source, daemon_record=record)
    assert (home / "config.yaml").read_text() == "model: preserve\n"
    assert not (home / "hfp-phone-backups").exists()
    assert not (home / "plugins").exists()


def test_source_edit_after_staging_refuses_publication(tmp_path, source, monkeypatch):
    home = tmp_path / "profile"
    home.mkdir()
    (home / "config.yaml").write_text("model: preserve\n")
    original = installer.stage_plugin
    def mutate(*args, **kwargs):
        result = original(*args, **kwargs)
        (source.parent / "src/hfp_mcp/hermes_bridge.py").write_text("# edited during cutover\n")
        return result
    monkeypatch.setattr(installer, "stage_plugin", mutate)
    monkeypatch.setattr(installer, "publish_plugin", lambda *args: pytest.fail("mixed source must never publish"))
    with pytest.raises(ValueError, match="differs from the prepared daemon"):
        installer.install_plugin(home, source)
    assert (home / "config.yaml").read_text() == "model: preserve\n"
    assert not (home / "plugins").exists()


def test_daemon_record_format_requires_integer_not_boolean(tmp_path, source):
    expected = installer.validate_source(source.parent, None)
    record = tmp_path / "invalid-record.json"
    record.write_text(json.dumps({"installation_epoch": installer.INSTALLATION_EPOCH,
                                  "build_identity": {**expected, "format": True}}))
    with pytest.raises(ValueError, match="identity is missing or invalid"):
        installer.daemon_identity(source.parent, record)


def test_daemon_record_argument_survives_managed_bootstrap(tmp_path, monkeypatch):
    home = tmp_path / "profile"
    home.mkdir()
    (home / "config.yaml").write_text("model: existing\n")
    record = tmp_path / "daemon identity.json"
    record.write_text("{}\n")
    monkeypatch.setattr(sys, "argv", ["install_hermes.py", "--home", str(home), "--daemon-record", str(record)])
    calls = []
    def command(launcher, script, arguments, *, env):
        calls.append(arguments)
        return ["/managed/python", "-I", "-c", "pass"]
    monkeypatch.setattr(installer, "managed_script_command", command)
    monkeypatch.setattr(installer.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=0))
    installer.main()
    assert calls == [["--managed-child", "--home", str(home), "--daemon-record", str(record)]]


def test_staged_edit_after_freeze_refuses_publication(tmp_path, source, monkeypatch):
    home = tmp_path / "profile"
    home.mkdir()
    (home / "config.yaml").write_text("model: preserve\n")
    original = installer.stage_plugin
    def mutate(original_source, staged, **kwargs):
        result = original(original_source, staged, **kwargs)
        (staged / "src/hfp_mcp/hermes_bridge.py").write_text("# staged bytes changed after freeze\n")
        return result
    monkeypatch.setattr(installer, "stage_plugin", mutate)
    monkeypatch.setattr(installer, "publish_plugin", lambda *args: pytest.fail("an invalid sealed snapshot cannot publish"))
    with pytest.raises(ValueError, match="Staged phone plugin changed"):
        installer.install_plugin(home, source)
    assert (home / "config.yaml").read_text() == "model: preserve\n"
    assert not (home / "plugins").exists()


def test_mixed_copy_cannot_receive_the_original_source_identity(tmp_path, source, monkeypatch):
    original = installer.shutil.copytree
    def copy(path, destination, **kwargs):
        result = original(path, destination, **kwargs)
        if path == source:
            (Path(destination) / "__init__.py").write_text("# incorrect copied bytes\n")
        return result
    monkeypatch.setattr(installer.shutil, "copytree", copy)
    with pytest.raises(ValueError, match="source changed while its portable snapshot was copied"):
        installer.stage_plugin(source, tmp_path / "staged")
    assert (source / "__init__.py").read_text() == "# current plugin"
