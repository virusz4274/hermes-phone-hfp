"""Runtime tests must never read or lock the operator's saved lifecycle mode."""
from pathlib import Path

import pytest


def pytest_configure(config):
    config.addinivalue_line("markers", "management_paths: exercise real lifecycle path resolution in isolated user state")


@pytest.fixture(autouse=True)
def isolated_management_gate(request, monkeypatch, tmp_path):
    if request.node.get_closest_marker("management_paths"):
        return
    from hfp_mcp import management_gate
    monkeypatch.setattr(management_gate, "state_path", lambda: tmp_path / "hfp-mcp-management/state.json")
