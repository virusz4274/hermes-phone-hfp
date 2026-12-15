"""Git source updates exercise only temporary repositories, never live refs."""
import subprocess

import pytest

from setup import git_update, runtime


def git(repo, *arguments):
    result = subprocess.run(["git", "-C", str(repo), *arguments], check=True, capture_output=True, text=True)
    return result.stdout.strip()


@pytest.fixture
def repositories(tmp_path):
    upstream = tmp_path / "upstream.git"
    upstream.mkdir()
    git(upstream, "init", "--bare")
    author = tmp_path / "author"
    author.mkdir()
    git(author, "init")
    git(author, "config", "user.name", "Offline fixture")
    git(author, "config", "user.email", "fixture@example.invalid")
    git(author, "config", "commit.gpgsign", "false")
    for relative in git_update.REQUIRED:
        path = author / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("MANAGEMENT_PROTOCOL = 1\n" if relative == "setup/cli.py" else "# fixture\n")
    (author / git_update.MANIFEST).write_text('{"format": 1, "epoch": 1, "steps": []}\n')
    (author / "README.md").write_text("initial\n")
    git(author, "add", ".")
    git(author, "commit", "-m", "initial")
    git(author, "branch", "-M", "topic/phone")
    git(author, "remote", "add", "upstream", str(upstream))
    git(author, "push", "-u", "upstream", "topic/phone")
    checkout = tmp_path / "checkout"
    subprocess.run(["git", "clone", "--origin", "upstream", "--branch", "topic/phone", str(upstream), str(checkout)],
                   check=True, capture_output=True, text=True)
    git(checkout, "config", "user.name", "Offline fixture")
    git(checkout, "config", "user.email", "fixture@example.invalid")
    git(checkout, "config", "commit.gpgsign", "false")
    return checkout, author


def advance(author, content="new source\n"):
    (author / "README.md").write_text(content)
    git(author, "add", ".")
    git(author, "commit", "-m", "advance")
    git(author, "push")
    return git(author, "rev-parse", "HEAD")


def test_check_uses_actual_tracked_branch_without_fetch_or_checkout(repositories):
    checkout, author = repositories
    initial = git(checkout, "rev-parse", "HEAD")
    latest = advance(author)
    assert not (checkout / ".git/FETCH_HEAD").exists()
    result = git_update.inspect(checkout)
    assert result["branch"] == "topic/phone" and result["remote"] == "upstream"
    assert result["head"] == initial and result["remote_head"] == latest
    assert result["source_sync"] == "remote-differs"
    assert git(checkout, "rev-parse", "HEAD") == initial
    assert not (checkout / ".git/FETCH_HEAD").exists()
    assert (checkout / "README.md").read_text() == "initial\n"


def test_apply_fast_forwards_current_custom_branch_under_lock(repositories):
    checkout, author = repositories
    latest = advance(author)
    with runtime.update_lock(checkout):
        result = git_update.synchronize(checkout)
    assert result["head"] == latest and result["source_sync"] == "fast-forwarded"
    assert git(checkout, "branch", "--show-current") == "topic/phone"
    assert (checkout / "README.md").read_text() == "new source\n"
    assert git(checkout, "status", "--porcelain", "--", ".", ":(exclude).hfp-update.lock") == ""


def test_preview_reads_tracking_target_without_executing_or_writing_to_checkout(repositories):
    checkout, author = repositories
    git(checkout, "remote", "set-url", "upstream", "../upstream.git")
    initial = git(checkout, "rev-parse", "HEAD")
    advance(author, "skipped commit\n")
    marker = checkout.parent / "unexpected-execution"
    (author / "setup/cli.py").write_text(f"MANAGEMENT_PROTOCOL = 1\nopen({str(marker)!r}, 'w')\n")
    manifest = '{"migrations": [{"id": 1}]}\n'
    (author / git_update.MANIFEST).write_text(manifest)
    latest = advance(author)

    def inventory():
        return {p.relative_to(checkout): p.read_bytes() for p in checkout.rglob("*") if p.is_file()}

    before = inventory()
    result = git_update.inspect_target(checkout)
    assert result["target"] == result["remote_head"] == latest
    assert result["head"] == initial and result["source_sync"] == "remote-differs"
    assert result["manifest"] == manifest
    assert not marker.exists()
    assert inventory() == before


def test_preview_refuses_moving_branch(repositories, monkeypatch):
    checkout, author = repositories
    advance(author, "first remote commit\n")
    inspected = git_update.inspect(checkout)
    advance(author, "branch advanced\n")
    monkeypatch.setattr(git_update, "inspect", lambda *a, **kw: inspected)
    with pytest.raises(ValueError, match="changed during preview"):
        git_update.inspect_target(checkout)
    assert not (checkout / ".git/FETCH_HEAD").exists()


def test_target_guard_runs_before_fast_forward_and_cached_preview_needs_no_fetch(repositories, monkeypatch):
    checkout, author = repositories
    initial = git(checkout, "rev-parse", "HEAD")
    manifest = '{"migrations": [{"id": 2}]}\n'
    (author / git_update.MANIFEST).write_text(manifest)
    latest = advance(author)

    def refuse(commit, text):
        assert (commit, text) == (latest, manifest)
        raise ValueError("manual action needed")

    with pytest.raises(ValueError, match="manual action needed"):
        git_update.synchronize(checkout, check_target=refuse)
    assert git(checkout, "rev-parse", "HEAD") == initial
    assert (checkout / git_update.MANIFEST).read_text() != manifest
    monkeypatch.setattr(git_update, "_preview_remote", lambda *a: pytest.fail("unexpected fetch"))
    assert git_update.inspect_target(checkout)["manifest"] == manifest
    allowed = []
    result = git_update.synchronize(checkout, check_target=lambda *args: allowed.append(args))
    assert result["head"] == latest and allowed == [(latest, manifest)]
    assert git_update.inspect_target(checkout)["source_sync"] == "current"


@pytest.mark.parametrize("symlink", [True, False])
def test_missing_or_linked_manifest_cannot_be_selected(repositories, symlink):
    checkout, author = repositories
    initial = git(checkout, "rev-parse", "HEAD")
    path = author / git_update.MANIFEST
    path.unlink()
    if symlink:
        path.symlink_to("management_gate.py")
    advance(author)
    with pytest.raises(ValueError, match="upgrade manifest"):
        git_update.inspect_target(checkout)
    with pytest.raises(ValueError, match="upgrade manifest"):
        git_update.synchronize(checkout, check_target=lambda *a: pytest.fail("unreadable target"))
    assert git(checkout, "rev-parse", "HEAD") == initial


def test_no_pull_guards_actual_working_manifest_and_handles_archives(repositories):
    checkout, _ = repositories
    archive = checkout / "snapshot"
    (archive / git_update.MANIFEST).parent.mkdir(parents=True)
    for repo, head in [(checkout, git(checkout, "rev-parse", "HEAD")), (archive, None)]:
        path = repo / git_update.MANIFEST
        path.write_text('{"migrations": [{"id": 3}]}')
        assert git_update.inspect_target(repo, no_pull=True) == {
            "head": head, "target": head, "manifest": path.read_text(), "source_sync": "skipped"}
        selected = []
        source = git_update.synchronize(repo, no_pull=True, check_target=lambda *args: selected.append(args))
        assert selected == [(head, path.read_text())]
        git_update.validate_prepared(repo, source, no_pull=True)
        path.write_text('{"other": true}')
        with pytest.raises(ValueError, match="manifest changed"):
            git_update.validate_prepared(repo, source, no_pull=True)
        path.unlink()
        path.symlink_to(checkout / "README.md")
        with pytest.raises(ValueError, match="symlink"):
            git_update.inspect_target(repo, no_pull=True)


@pytest.mark.parametrize("kind", ["tracked", "untracked"])
def test_dirty_source_is_preserved_and_requires_explicit_no_pull(repositories, kind):
    checkout, _ = repositories
    path = checkout / ("README.md" if kind == "tracked" else "local-note")
    path.write_text("LOCAL-CONTENT")
    with pytest.raises(ValueError, match="local changes"):
        git_update.inspect(checkout)
    with pytest.raises(ValueError, match="local changes"):
        git_update.synchronize(checkout)
    assert git_update.synchronize(checkout, no_pull=True)["source_sync"] == "skipped"
    assert path.read_text() == "LOCAL-CONTENT"


def test_diverged_history_is_never_merged_or_reset(repositories):
    checkout, author = repositories
    (checkout / "local").write_text("preserve")
    git(checkout, "add", ".")
    git(checkout, "commit", "-m", "local change")
    initial = git(checkout, "rev-parse", "HEAD")
    advance(author)
    with pytest.raises(ValueError, match="diverged"):
        git_update.inspect_target(checkout)
    with pytest.raises(ValueError, match="diverged"):
        git_update.synchronize(checkout)
    assert git(checkout, "rev-parse", "HEAD") == initial
    assert (checkout / "local").read_text() == "preserve"
    assert not (checkout / ".git/MERGE_HEAD").exists()


def test_local_commits_ahead_of_upstream_are_kept(repositories):
    checkout, _ = repositories
    (checkout / "local").write_text("preserve")
    (checkout / git_update.MANIFEST).write_text('{"migrations":[{"id":1}]}')
    git(checkout, "add", ".")
    git(checkout, "commit", "-m", "local change")
    initial = git(checkout, "rev-parse", "HEAD")
    source = git_update.inspect_target(checkout)
    assert source["target"] == initial != source["remote_head"]
    assert source["manifest"] == (checkout / git_update.MANIFEST).read_text()
    selected = []
    assert git_update.synchronize(checkout, check_target=lambda *a: selected.append(a))["head"] == initial
    assert selected == [(initial, source["manifest"])]


@pytest.mark.parametrize("kind", ["detached", "untracked-branch"])
def test_nontracking_source_needs_explicit_no_pull(repositories, kind):
    checkout, _ = repositories
    if kind == "detached":
        git(checkout, "checkout", "--detach")
    else:
        git(checkout, "branch", "--unset-upstream")
    with pytest.raises(ValueError, match="tracked|upstream"):
        git_update.synchronize(checkout)
    assert git_update.inspect(checkout, no_pull=True)["source_sync"] == "skipped"


@pytest.mark.parametrize("kind", ["missing-dispatcher", "missing-runner", "linked-dispatcher", "new-protocol", "tracked-lock"])
def test_incompatible_source_is_fetched_but_not_selected(repositories, kind):
    checkout, author = repositories
    initial = git(checkout, "rev-parse", "HEAD")
    if kind == "missing-dispatcher":
        (author / "setup/cli.py").unlink()
    elif kind == "missing-runner":
        (author / "setup/migration_runner.py").unlink()
    elif kind == "linked-dispatcher":
        (author / "setup/upgrades.py").unlink()
        (author / "setup/upgrades.py").symlink_to("runtime.py")
    elif kind == "new-protocol":
        (author / "setup/cli.py").write_text("MANAGEMENT_PROTOCOL = 2\n")
    else:
        (author / ".hfp-update.lock").write_text("must not replace live lock")
    advance(author)
    with pytest.raises(ValueError, match="dispatcher|lock"):
        git_update.inspect_target(checkout)
    with pytest.raises(ValueError, match="dispatcher|lock"):
        git_update.synchronize(checkout)
    assert git(checkout, "rev-parse", "HEAD") == initial


def test_source_archive_no_pull_does_not_need_git_repository(tmp_path):
    assert git_update.synchronize(tmp_path, no_pull=True) == {"head": None, "source_sync": "skipped"}


def test_fresh_dispatcher_rechecks_tracking_even_when_head_is_unchanged(repositories):
    checkout, _ = repositories
    prepared = git_update.synchronize(checkout)
    git(checkout, "branch", "--unset-upstream")
    assert git_update.head(checkout) == prepared["head"]
    with pytest.raises(ValueError, match="upstream"):
        git_update.validate_prepared(checkout, prepared)
