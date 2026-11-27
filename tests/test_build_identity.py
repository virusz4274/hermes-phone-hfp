"""Rolling identity checks use source/JSON fixtures only, never package builds."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from packaging.version import Version

from hfp_mcp import build_identity as identity


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "source"
    package = root / "src/hfp_mcp"
    package.mkdir(parents=True)
    (root / "pyproject.toml").write_text('''[project]
name = "hfp-mcp"
dynamic = ["version"]
[tool.hatch.build]
ignore-vcs = true
exclude = ["__pycache__", "*.pyc", ".env", ".env.*", "*.env", "!*.env.example", "!*.env.*.example", "*.db", "*.db-*", "*.so"]
[tool.hatch.build.targets.sdist]
only-include = ["src", "pyproject.toml", "README.md", "hatch_hooks.py"]
''')
    (root / "README.md").write_text("source documentation\n")
    (root / "hatch_hooks.py").write_text("# consumed metadata hook\n")
    (package / "__init__.py").write_text("# synthetic source\n")
    return root


def stamp(root, value):
    path = root / "src/hfp_mcp" / identity.STAMP_NAME
    path.write_text(json.dumps(value))
    return path


def git_identity(monkeypatch, *, commit="a" * 40, timestamp=1700000000, dirty=False):
    monkeypatch.setattr(identity, "_git_details", lambda root: (commit, timestamp, dirty))


def test_clean_source_version_is_tagless_and_stable_without_history_count(tree, monkeypatch):
    git_identity(monkeypatch)
    first = identity.source_identity(tree)
    second = identity.source_identity(tree)
    assert first == second
    assert first["version"] == "0.1.2.dev1700000000+g" + "a" * 40
    assert Version(first["version"])
    assert first["dirty"] is False and first["source"] == "git"
    assert not list(tree.rglob(identity.STAMP_NAME))


def test_same_timestamp_different_commits_still_have_distinct_versions(tree, monkeypatch):
    git_identity(monkeypatch)
    first = identity.source_identity(tree)
    git_identity(monkeypatch, commit="b" * 40)
    second = identity.source_identity(tree)
    assert first["version"] != second["version"]


def test_dirty_versions_are_deterministic_and_follow_consumed_content(tree, monkeypatch):
    git_identity(monkeypatch, dirty=True)
    first = identity.source_identity(tree)
    assert first == identity.source_identity(tree)
    (tree / "src/hfp_mcp/added.py").write_text("# changed code\n")
    second = identity.source_identity(tree)
    assert first["version"] != second["version"]
    assert first["content_digest"] != second["content_digest"]
    assert ".d" in second["version"] and Version(second["version"])
    (tree / "src/hfp_mcp/added.py").unlink()
    assert identity.source_identity(tree) == first


def test_frozen_archive_recovers_exact_identity_but_edits_revoke_it(tree, monkeypatch):
    git_identity(monkeypatch, dirty=True)
    source = identity.source_identity(tree)
    stamp(tree, identity.freeze_identity(tree, source))
    monkeypatch.setattr(identity, "_git_details", lambda root: None)
    archived = identity.source_identity(tree)
    assert archived["commit"] == source["commit"]
    assert archived["version"] == source["version"]
    assert archived["dirty"] is True and archived["source"] == "archive"
    (tree / "src/hfp_mcp/__init__.py").write_text("# edited after extraction\n")
    edited = identity.source_identity(tree)
    assert edited["commit"] is None and edited["dirty"] is None
    assert edited["version"] != source["version"]
    assert Version(edited["version"])


def test_stale_archive_stamp_cannot_override_current_git_or_failed_git(tree, monkeypatch):
    git_identity(monkeypatch)
    first = identity.source_identity(tree)
    stamp(tree, identity.freeze_identity(tree, first))
    git_identity(monkeypatch, commit="b" * 40, timestamp=1700000001)
    assert identity.source_identity(tree)["commit"] == "b" * 40
    (tree / ".git").mkdir()
    monkeypatch.setattr(identity, "_git_details", lambda root: None)
    assert identity.source_identity(tree)["commit"] is None


def test_enclosing_repository_is_not_a_snapshot_identity(tree, monkeypatch):
    seen = []
    def git(root, *arguments):
        seen.append(arguments)
        return str(tree.parent)
    monkeypatch.setattr(identity, "_git", git)
    result = identity.source_identity(tree)
    assert result["commit"] is None and result["source"] == "unknown"
    assert seen == [("rev-parse", "--show-toplevel")]


def test_unknown_archive_ignores_unrelated_distribution_metadata(tree, monkeypatch):
    monkeypatch.setattr(identity, "_git_details", lambda root: None)
    monkeypatch.setattr(identity, "distribution", lambda name: pytest.fail("source cannot read another installation"))
    observed = identity.source_identity(tree)
    assert observed["commit"] is None and observed["dirty"] is None
    assert "+source." in observed["version"]
    assert Version(observed["version"])


def test_frozen_preimage_must_remain_stable_unless_explicitly_retargeted(tree, monkeypatch):
    git_identity(monkeypatch)
    source = identity.source_identity(tree)
    (tree / "README.md").write_text("changed packaging input\n")
    with pytest.raises(ValueError, match="Source changed"):
        identity.freeze_identity(tree, source)
    target = identity.freeze_identity(tree, source, retarget=True)
    assert target["version"] == source["version"] and target["commit"] == source["commit"]
    assert target["content_digest"] != source["content_digest"]


def test_shared_exclusions_match_privacy_inputs_and_keep_examples(tree):
    package = tree / "src/hfp_mcp"
    before = identity.content_digest(tree)
    for name in ("private.env", ".env", ".env.local", "cache.pyc", "calls.db", "calls.db-wal", "native.so"):
        (package / name).write_text("ignored fixture content\n")
    cache = package / "__pycache__"
    cache.mkdir()
    (cache / "example.env.example").write_text("must stay ignored under excluded ancestor\n")
    assert identity.content_digest(tree) == before
    example = package / "settings.env.example"
    example.write_text("# public configuration example\n")
    assert identity.content_digest(tree) != before
    example.unlink()
    assert identity.content_digest(tree) == before


def test_identity_module_source_never_uses_git_for_installed_reads(tree, monkeypatch):
    monkeypatch.setattr(identity, "PACKAGE_DIR", tree / "src/hfp_mcp")
    monkeypatch.setattr(identity, "_git", lambda *args: pytest.fail("installed reader must not invoke Git"))
    monkeypatch.setattr(identity, "distribution", lambda name: SimpleNamespace(
        version="99.99", locate_file=lambda name: tree / "unrelated-package"))
    assert identity.installed_identity()["version"] is None
    assert identity.installed_identity()["commit"] is None
    frozen = {"format": 1, "version": "0.1.2.dev1+g" + "a" * 40,
              "commit": "a" * 40, "dirty": False, "source": "git", "content_digest": "b" * 64}
    stamp(tree, frozen)
    observed = identity.installed_identity()
    assert observed["commit"] == frozen["commit"] and observed["source"] == "installed"


@pytest.mark.parametrize("value", [None, [], 1, {"format": True}, {"format": 2},
    {"version": "injected\nvalue", "commit": [], "dirty": 1, "source": [], "content_digest": {}},
    {"version": {}, "commit": "not-a-sha", "dirty": "false", "source": {}}])
def test_normalization_never_throws_or_claims_malformed_fields(value):
    result = identity.normalize_identity(value)
    assert result["format"] == 1
    assert result["version"] is None and result["commit"] is None
    assert result["dirty"] is None and result["source"] == "unknown"


def test_display_uses_installed_commit_or_honest_unknown():
    assert identity.display_identity({"version": "long-package-version", "commit": "a" * 40, "dirty": True}) == "commit aaaaaaaaaaaa dirty"
    assert identity.display_identity({"content_digest": "b" * 64}) == "source bbbbbbbbbbbb (commit unknown)"
    assert identity.display_identity({"version": "0.1.1rc3"}) == "package 0.1.1rc3 (commit unknown)"
