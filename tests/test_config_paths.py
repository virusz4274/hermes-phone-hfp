import pytest

from hfp_mcp.config_paths import (
    canonical_environment_path,
    canonical_routing_path,
    environment_path,
    routing_path,
)


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    path.chmod(0o600)
    return path


@pytest.mark.parametrize("resolve,canonical,key", [
    (environment_path, ".config/hfp-mcp/.env", "HFP_MCP_ENV_FILE"),
    (routing_path, ".config/hfp-mcp/routing.yaml", "HFP_MCP_CONFIG"),
])
def test_default_and_explicit_selection_do_not_create_files(tmp_path, resolve, canonical, key):
    selected = tmp_path / canonical
    assert resolve({}, tmp_path) == selected
    assert not selected.parent.exists()
    explicit = tmp_path / "custom/missing"
    assert resolve({key: str(explicit)}, tmp_path) == explicit
    assert not explicit.parent.exists()


@pytest.mark.parametrize("resolve,key", [
    (environment_path, "HFP_MCP_ENV_FILE"),
    (routing_path, "HFP_MCP_CONFIG"),
])
def test_explicit_mapping_does_not_inherit_process_path(tmp_path, monkeypatch, resolve, key):
    monkeypatch.setenv(key, str(tmp_path / "process-selected"))
    assert resolve({}, tmp_path) != tmp_path / "process-selected"
    assert resolve(home=tmp_path) == tmp_path / "process-selected"


def test_runtime_and_routing_read_same_canonical_layout(tmp_path, monkeypatch):
    from hfp_mcp.routing import RoutingConfig
    from hfp_mcp.settings import RuntimeConfig, service_environment

    monkeypatch.setenv("HOME", str(tmp_path))
    for key in ("HFP_MCP_ENV_FILE", "HFP_MCP_CONFIG", "HFP_DEFAULT_REGION", "HFP_MCP_PORT"):
        monkeypatch.delenv(key, raising=False)
    env = write(canonical_environment_path(), "HFP_MCP_PORT=8123\n")
    routing = write(canonical_routing_path(), "phone: {version: 1, default_region: AU}\n")
    before = {p: (p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns) for p in (env, routing)}

    assert service_environment()["HFP_MCP_PORT"] == "8123"
    runtime = RuntimeConfig.load()
    assert (runtime.port, runtime.default_region) == (8123, "AU")
    assert RoutingConfig.load().region == "AU"
    assert {p: (p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns) for p in (env, routing)} == before


def test_explicit_runtime_environment_stays_independent_of_saved_environment(tmp_path, monkeypatch):
    from hfp_mcp.settings import RuntimeConfig

    monkeypatch.setenv("HOME", str(tmp_path))
    write(canonical_environment_path(), "HFP_MCP_PORT=8123\n")
    config = RuntimeConfig.load(environ={"HFP_MCP_CONFIG": str(tmp_path / "absent.yaml")})
    assert config.port == 8000
    config = RuntimeConfig.load(environ={
        "HFP_MCP_ENV_FILE": str(tmp_path / "absent.env"),
        "HFP_MCP_CONFIG": str(tmp_path / "absent.yaml"),
    }, include_service_env=True)
    assert config.port == 8000


def test_canonical_helpers_follow_selected_home(tmp_path):
    assert canonical_environment_path(tmp_path) == tmp_path / ".config/hfp-mcp/.env"
    assert canonical_routing_path(tmp_path) == tmp_path / ".config/hfp-mcp/routing.yaml"


def test_enrollment_updates_canonical_environment(tmp_path, monkeypatch):
    from hfp_mcp import diagnostics
    from hfp_mcp.settings import _load_service_environment

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("HFP_MCP_ENV_FILE", raising=False)
    path = write(canonical_environment_path(), "# Keep existing settings\nHFP_MCP_PORT=8123\n")
    monkeypatch.setattr(diagnostics.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(diagnostics, "_command_ok", lambda *args: (True, ""))
    monkeypatch.setattr(diagnostics, "open_gate", lambda timeout: None)
    monkeypatch.setattr(diagnostics, "close_gate", lambda: None)
    monkeypatch.setattr(diagnostics, "_find_enrolled_hfp_phone", lambda: "AA:BB:CC:DD:EE:FF")
    ticks = iter((0, 1))
    monkeypatch.setattr(diagnostics.time, "monotonic", lambda: next(ticks))

    assert diagnostics.enroll_main(["--timeout", "30"]) == 0
    assert path.read_text().startswith("# Keep existing settings\n")
    assert _load_service_environment(path) == {
        "HFP_MCP_PORT": "8123", "HFP_PHONE_ADDRESS": "AA:BB:CC:DD:EE:FF",
    }
