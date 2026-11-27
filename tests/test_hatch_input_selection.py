"""Read actual Hatch input selection; never run a build or create an archive."""
import json
from pathlib import Path
import tomllib

import pytest

from hfp_mcp import build_identity


SdistBuilder = pytest.importorskip("hatchling.builders.sdist").SdistBuilder
constants = pytest.importorskip("hatchling.builders.constants")
GitIgnoreSpec = pytest.importorskip("pathspec").GitIgnoreSpec
normalize_file_permissions = pytest.importorskip("hatchling.builders.utils").normalize_file_permissions
ROOT = Path(__file__).resolve().parents[1]


def rules():
    return tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["hatch"]["build"]["exclude"]


def snapshot(root):
    return {path.relative_to(root).as_posix(): path.read_bytes()
            for path in root.rglob("*") if path.is_file()}


def selected(root):
    before = snapshot(root)
    result = {item.relative_path.replace("\\", "/")
              for item in SdistBuilder(str(root)).recurse_selected_project_files()}
    assert snapshot(root) == before  # Selection must remain read-only.
    return result


def write(root, name):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("synthetic source-selection fixture\n")


def test_hatch_implicit_exclusions_are_part_of_the_explicit_digest_contract():
    configured = set(rules())
    assert constants.EXCLUDED_DIRECTORIES | constants.EXCLUDED_FILES <= configured
    assert "*.py[cdo]" in configured


@pytest.mark.parametrize("name", [
    "src/hfp_mcp/stale.pyc", "src/hfp_mcp/stale.pyo", "src/hfp_mcp/stale.pyd",
    "src/hfp_mcp/.DS_Store", "src/hfp_mcp/.mypy_cache/facts.json",
    "src/hfp_mcp/.hg/facts.json", "src/hfp_mcp/.hatch/facts.json",
    "src/hfp_mcp/.tox/facts.json", "src/hfp_mcp/.nox/facts.json",
    "src/hfp_mcp/.pixi/facts.json", "src/hfp_mcp/.env.example",
    "src/hfp_mcp/.local-backups/settings.env.example",
    "src/hfp_mcp/build/settings.env.example",
    "src/hfp_mcp/.venv-secret/settings.env.example",
    "src/hfp_mcp/private.env/settings.env.example",
])
def test_real_pathspec_and_identity_both_exclude_private_or_generated_inputs(name):
    configured = rules()
    # Virtual names cover compiled-file suffixes without writing fake artifacts.
    actual = GitIgnoreSpec.from_lines(["*.py[cdo]", "/dist", *configured])
    assert actual.match_file(name)
    assert build_identity._excluded(Path(name), configured)


def test_actual_hatch_selection_and_digest_ignore_private_ancestors_and_keep_public_examples(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    project = ('[project]\nname = "hfp-mcp"\nversion = "0.1.2"\n'
               '[tool.hatch.build]\nignore-vcs = true\nexclude = ' + json.dumps(rules()) + '\n'
               '[tool.hatch.build.targets.sdist]\nonly-include = ["src", "setup", "pyproject.toml"]\n')
    (root / "pyproject.toml").write_text(project)
    write(root, "src/hfp_mcp/__init__.py")
    original_files, original_digest = selected(root), build_identity.content_digest(root)
    for name in (
        "src/hfp_mcp/.local-backups/settings.env.example",
        "src/hfp_mcp/build/settings.env.example",
        "src/hfp_mcp/.venv-secret/settings.env.example",
        "src/hfp_mcp/private.env/settings.env.example",
        "src/hfp_mcp/.mypy_cache/facts.json",
        "src/hfp_mcp/.hg/facts.json",
        "src/hfp_mcp/.hatch/facts.json",
        "src/hfp_mcp/.tox/facts.json",
        "src/hfp_mcp/.nox/facts.json",
        "src/hfp_mcp/.pixi/facts.json",
        "src/hfp_mcp/.DS_Store",
    ):
        write(root, name)
    assert selected(root) == original_files
    assert build_identity.content_digest(root) == original_digest
    for name in ("setup/hfp-mcp.env.example", "src/hfp_mcp/settings.env.example"):
        write(root, name)
        assert name in selected(root)
        assert build_identity.content_digest(root) != original_digest


def test_cached_archive_metadata_keeps_frozen_version_and_refuses_edits_before_build(tmp_path, monkeypatch):
    root = tmp_path / "source"
    package = root / "src/hfp_mcp"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("# original source\n")
    for relative in ("hatch_hooks.py", "src/hfp_mcp/build_identity.py"):
        (root / relative).write_bytes((ROOT / relative).read_bytes())
    project = ('[project]\nname = "hfp-mcp"\ndynamic = ["version"]\n'
               '[tool.hatch.build]\nignore-vcs = true\nexclude = ' + json.dumps(rules()) + '\n'
               '[tool.hatch.metadata.hooks.custom]\npath = "hatch_hooks.py"\n'
               '[tool.hatch.build.targets.sdist]\nonly-include = ["src", "pyproject.toml", "hatch_hooks.py"]\n')
    (root / "pyproject.toml").write_text(project)
    identity = build_identity.source_identity(root)
    (package / build_identity.STAMP_NAME).write_text(json.dumps(build_identity.freeze_identity(root, identity)))
    # A plain fixture input models cached metadata. No archive is constructed.
    (root / "PKG-INFO").write_text("Metadata-Version: 2.4\nName: hfp-mcp\nVersion: " + identity["version"] + "\n")

    def cached_metadata():
        metadata = SdistBuilder(str(root)).metadata
        hook = metadata.hatch.metadata.hooks["custom"]
        monkeypatch.setattr(hook, "update", lambda _: pytest.fail("cached Version should bypass metadata update"))
        return metadata

    before = snapshot(root)
    metadata = cached_metadata()
    assert metadata.version == identity["version"] and metadata.core.dynamic == []
    build_identity.require_metadata_version(metadata.version, build_identity.source_identity(root))
    assert snapshot(root) == before
    (package / "__init__.py").write_text("# edited source invalidates the frozen snapshot\n")
    before = snapshot(root)
    metadata = cached_metadata()
    assert metadata.version == identity["version"]
    with pytest.raises(ValueError, match="Source changed after package metadata"):
        # Exercise the production preflight condition without initialize/finalize.
        build_identity.require_metadata_version(metadata.version, build_identity.source_identity(root))
    assert snapshot(root) == before


@pytest.mark.parametrize("mode", [0o644, 0o654, 0o645, 0o655, 0o744, 0o754, 0o745, 0o755])
def test_digest_is_stable_under_actual_hatch_permission_normalization(tmp_path, mode):
    root = tmp_path / "source"
    package = root / "src/hfp_mcp"
    package.mkdir(parents=True)
    (root / "pyproject.toml").write_text(
        '[project]\nname = "hfp-mcp"\nversion = "0.1.2"\n'
        '[tool.hatch.build.targets.sdist]\nonly-include = ["src", "pyproject.toml"]\n')
    source = package / "__init__.py"
    source.write_text("# permission-normalization fixture\n")
    source.chmod(0o644)
    ordinary = build_identity.content_digest(root)
    source.chmod(mode)
    observed = build_identity.content_digest(root)
    normalized = normalize_file_permissions(source.stat().st_mode)
    assert (observed != ordinary) is bool(normalized & 0o100)
    source.chmod(normalized & 0o777)
    assert build_identity.content_digest(root) == observed
