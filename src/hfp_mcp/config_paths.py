"""Configuration locations shared by runtime and stdlib-only setup helpers."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping


def canonical_environment_path(home: Path | None = None) -> Path:
    return (Path.home() if home is None else Path(home)) / ".config/hfp-mcp/.env"


def canonical_routing_path(home: Path | None = None) -> Path:
    return (Path.home() if home is None else Path(home)) / ".config/hfp-mcp/routing.yaml"


def _selected(environ, key, canonical):
    environ = os.environ if environ is None else environ
    return Path(environ[key]).expanduser() if key in environ else canonical


def environment_path(
    environ: Mapping[str, str] | None = None, home: Path | None = None
) -> Path:
    """Select an explicit environment file or the canonical default, without I/O."""
    return _selected(environ, "HFP_MCP_ENV_FILE", canonical_environment_path(home))


def routing_path(
    environ: Mapping[str, str] | None = None, home: Path | None = None
) -> Path:
    """Select routing independently of environment and retain explicit overrides."""
    return _selected(environ, "HFP_MCP_CONFIG", canonical_routing_path(home))
