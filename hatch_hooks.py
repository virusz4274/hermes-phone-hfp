"""Freeze rolling package identity when a build is explicitly requested.

These hooks read source metadata during resolution. They write only disposable
hook storage during a future build, never generated files into the checkout.
"""
from pathlib import Path
import json
import runpy
import tempfile

from hatchling.builders.hooks.plugin.interface import BuildHookInterface
from hatchling.metadata.plugin.interface import MetadataHookInterface


def identity_tools(root):
    return runpy.run_path(str(Path(root) / "src/hfp_mcp/build_identity.py"))


class CustomMetadataHook(MetadataHookInterface):
    def update(self, metadata):
        tools = identity_tools(self.root)
        metadata["version"] = tools["source_identity"](self.root)["version"]


class CustomBuildHook(BuildHookInterface):
    def initialize(self, version, build_data):
        tools = identity_tools(self.root)
        identity = tools["source_identity"](self.root)
        if self.metadata.version != identity["version"]:
            raise ValueError("Source changed after package metadata was resolved; retry from a stable checkout")
        frozen = tools["freeze_identity"](self.root, identity)
        self._observed_identity = identity
        self._identity_storage = tempfile.TemporaryDirectory(prefix="hfp-build-identity-")
        path = Path(self._identity_storage.name) / tools["STAMP_NAME"]
        path.write_text(json.dumps(frozen, sort_keys=True) + "\n")
        target = "src/hfp_mcp/" if self.target_name == "sdist" else "hfp_mcp/"
        build_data.setdefault("force_include", {})[str(path)] = target + tools["STAMP_NAME"]

    def finalize(self, version, build_data, artifact_path):
        try:
            tools = identity_tools(self.root)
            observed = tools["source_identity"](self.root)
            original = self._observed_identity
            if any(observed.get(key) != original.get(key) for key in ("version", "commit", "dirty", "content_digest")):
                raise ValueError("Source changed during packaging; discard the result and retry from a stable checkout")
        finally:
            self._identity_storage.cleanup()
