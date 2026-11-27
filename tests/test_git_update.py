"""Git source updates exercise only temporary repositories, never live refs."""
from pathlib import Path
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
        git_update.synchronize(checkout)
    assert git(checkout, "rev-parse", "HEAD") == initial
    assert (checkout / "local").read_text() == "preserve"
    assert not (checkout / ".git/MERGE_HEAD").exists()


def test_local_commits_ahead_of_upstream_are_kept(repositories):
    checkout, _ = repositories
    (checkout / "local").write_text("preserve")
    git(checkout, "add", ".")
    git(checkout, "commit", "-m", "local change")
    initial = git(checkout, "rev-parse", "HEAD")
    assert git_update.synchronize(checkout)["head"] == initial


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


@pytest.mark.parametrize("kind", ["missing-dispatcher", "new-protocol", "tracked-lock"])
def test_incompatible_source_is_fetched_but_not_selected(repositories, kind):
    checkout, author = repositories
    initial = git(checkout, "rev-parse", "HEAD")
    if kind == "missing-dispatcher":
        (author / "setup/cli.py").unlink()
    elif kind == "new-protocol":
        (author / "setup/cli.py").write_text("MANAGEMENT_PROTOCOL = 2\n")
    else:
        (author / ".hfp-update.lock").write_text("must not replace live lock")
    advance(author)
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
