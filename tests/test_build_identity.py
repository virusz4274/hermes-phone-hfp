"""Rolling identity checks use source/JSON fixtures only, never package builds."""
import hashlib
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
exclude = ["__pycache__", "*.pyc", ".env", ".env.*", "*.env", "*.db", "*.db-*", "*.so"]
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


def git_tree_listing(root, algorithm=hashlib.sha1):
    records = []
    for path in identity._input_files(root):
        data = path.read_bytes()
        blob = algorithm(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
        mode = "100755" if path.stat().st_mode & 0o100 else "100644"
        records.append(mode + " blob " + blob + "\t" + path.relative_to(root).as_posix() + "\0")
    return "".join(records)


def mocked_clean_status_git(monkeypatch, root, listing, commit="a" * 40):
    def git(repo, *arguments):
        assert repo == root
        if arguments == ("rev-parse", "--show-toplevel"):
            return str(root)
        if arguments == ("show", "-s", "--format=%H%x00%ct", "HEAD"):
            return commit + "\0" + "1700000000"
        if arguments == ("status", "--porcelain=v1", "--untracked-files=normal"):
            return ""  # Model ignored files and Git assume-unchanged flags.
        if arguments == ("rev-parse", "HEAD"):
            return commit
        if arguments == ("ls-tree", "-r", "-z", "--full-tree", commit):
            return listing
        pytest.fail("Unexpected non-read-only Git probe: " + repr(arguments))
    monkeypatch.setattr(identity, "_git", git)


def test_ignored_consumed_file_is_dirty_despite_clean_git_status(tree, monkeypatch):
    mocked_clean_status_git(monkeypatch, tree, git_tree_listing(tree))
    clean = identity.source_identity(tree)
    assert clean["dirty"] is False
    (tree / "src/hfp_mcp/ignored-by-global-gitignore.json").write_text('{"changed": true}\n')
    observed = identity.source_identity(tree)
    assert observed["dirty"] is True and observed["version"] != clean["version"]


@pytest.mark.parametrize("change", ["edit", "delete", "executable"])
def test_consumed_head_files_cannot_hide_behind_assume_unchanged(tree, monkeypatch, change):
    mocked_clean_status_git(monkeypatch, tree, git_tree_listing(tree))
    clean = identity.source_identity(tree)
    target = tree / "src/hfp_mcp/__init__.py"
    if change == "edit":
        target.write_text("# changed bytes hidden from git status\n")
    elif change == "delete":
        target.unlink()
    else:
        target.chmod(0o755)
    observed = identity.source_identity(tree)
    assert observed["dirty"] is True and observed["version"] != clean["version"]
    assert observed["content_digest"] != clean["content_digest"]


def test_sha256_git_repository_input_proof(tree, monkeypatch):
    mocked_clean_status_git(monkeypatch, tree, git_tree_listing(tree, hashlib.sha256), "b" * 64)
    clean = identity.source_identity(tree)
    assert clean["commit"] == "b" * 64 and clean["dirty"] is False
    (tree / "README.md").write_text("changed bytes\n")
    assert identity.source_identity(tree)["dirty"] is True


def test_failed_git_input_proof_does_not_claim_a_clean_commit(tree, monkeypatch):
    mocked_clean_status_git(monkeypatch, tree, None)
    observed = identity.source_identity(tree)
    assert observed["commit"] is None and observed["dirty"] is None


def test_negated_exclusions_are_rejected_instead_of_claiming_false_preimage(tree):
    project = tree / "pyproject.toml"
    project.write_text(project.read_text().replace('exclude = [', 'exclude = ["!*.env.example", '))
    with pytest.raises(ValueError, match="positive filename patterns"):
        identity.content_digest(tree)


def test_hatch_override_cannot_change_consumed_inputs_behind_the_stamp(tree):
    (tree / "hatch.toml").write_text('[build]\nexclude = ["src"]\n')
    with pytest.raises(ValueError, match="hatch.toml overrides are unsupported"):
        identity.content_digest(tree)


def test_cached_metadata_version_must_agree_before_any_future_build_action():
    expected = {"version": "0.1.2.dev1+source.abc"}
    identity.require_metadata_version(expected["version"], expected)
    with pytest.raises(ValueError, match="Source changed after package metadata"):
        identity.require_metadata_version("0.0.0", expected)


def test_git_probes_disable_lazy_fetch_prompts_and_optional_index_writes(tree, monkeypatch):
    calls = []
    def run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(returncode=1, stdout="")
    monkeypatch.setattr(identity.subprocess, "run", run)
    assert identity._git(tree, "ls-tree", "HEAD") is None
    command, options = calls[0]
    assert command[:2] == ["git", "--no-optional-locks"]
    assert options["env"]["GIT_NO_LAZY_FETCH"] == "1"
    assert options["env"]["GIT_TERMINAL_PROMPT"] == "0"
    assert options["stdin"] == identity.subprocess.DEVNULL


@pytest.mark.parametrize(("mode", "changed"), [(0o654, False), (0o645, False), (0o744, True)])
def test_canonical_executable_state_uses_only_owner_execute_bit(tree, monkeypatch, mode, changed):
    mocked_clean_status_git(monkeypatch, tree, git_tree_listing(tree))
    original = identity.source_identity(tree)
    (tree / "src/hfp_mcp/__init__.py").chmod(mode)
    observed = identity.source_identity(tree)
    assert observed["dirty"] is changed
    assert (observed["content_digest"] != original["content_digest"]) is changed
    assert (observed["version"] != original["version"]) is changed
