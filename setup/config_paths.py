"""Load shared configuration paths without daemon dependencies."""

from pathlib import Path
import runpy

_paths = runpy.run_path(str(Path(__file__).resolve().parents[1] / "src/hfp_mcp/config_paths.py"))
environment_path = _paths["environment_path"]
routing_path = _paths["routing_path"]
canonical_environment_path = _paths["canonical_environment_path"]
canonical_routing_path = _paths["canonical_routing_path"]
