"""CI compares synthetic Git histories without ever executing a migration."""
import io
import json
from pathlib import Path
import subprocess
import tarfile

import pytest

from scripts import check_artifacts, check_upgrades as policy


BASELINE = {"format": 1, "epoch": 1, "steps": []}
STEP = {"id": 1, "kind": "automatic", "summary": "Add a test column",
        "scope": "daemon", "handler": "add_column"}
HANDLER = "setup/migrations/add_column.py"
CODE = "raise AssertionError('never import')\ndef verify(context): return True\ndef apply(context): pass\n"


def write(repo, path, content):
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)


def commit(repo):
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "commit", "--quiet", "--no-gpg-sign", "-m", "test"], cwd=repo, check=True)
    return policy.git(repo, "rev-parse", "HEAD").strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    from setup import runtime
    monkeypatch.setattr(runtime, "INSTALLATION_EPOCH", 1)
    subprocess.run(["git", "init", "-q", tmp_path], check=True)
    write(tmp_path, "README.md", "Example\n")
    commit(tmp_path)
    return tmp_path


def add_migration(repo):
    write(repo, policy.MANIFEST, json.dumps({**BASELINE, "steps": [STEP]}))
    write(repo, HANDLER, CODE)
    write(repo, "tests/test_upgrade.py", "def test_upgrade(): pass\n")
    write(repo, "docs/upgrades.md", "Back up the test column.\n")


def test_initial_rollout_and_clean_checkout(repo):
    write(repo, policy.MANIFEST, json.dumps(BASELINE))
    write(repo, "tests/test_upgrade.py", "def test_adoption(): pass\n")
    write(repo, "docs/upgrades.md", "No reset is required.\n")
    policy.check(repo, "HEAD")
    commit(repo)
    policy.check(repo, "0" * 40)
    policy.check(repo, "HEAD")
    with pytest.raises(ValueError, match="Fetch the base"):
        policy.check(repo, "not-an-available-ref")


@pytest.mark.parametrize("action", ["rewrite", "remove", "handler", "delete-handler"])
def test_published_steps_and_handlers_are_immutable(repo, action):
    add_migration(repo)
    base = commit(repo)
    if action == "handler":
        write(repo, HANDLER, CODE + "# different\n")
    elif action == "delete-handler":
        (repo / HANDLER).unlink()
    else:
        steps = [{**STEP, "summary": "Rewrite"}] if action == "rewrite" else []
        write(repo, policy.MANIFEST, json.dumps({**BASELINE, "steps": steps}))
    with pytest.raises(ValueError, match="append-only|published migration"):
        policy.check(repo, base)


def test_multi_commit_push_cannot_introduce_and_rewrite_a_step(repo):
    base = policy.git(repo, "rev-parse", "HEAD").strip()
    add_migration(repo)
    commit(repo)
    write(repo, HANDLER, CODE + "# replacement\n")
    commit(repo)
    with pytest.raises(ValueError, match="published migration"):
        policy.check(repo, base)


def test_manual_step_can_follow_automatic_step_without_apply(repo):
    add_migration(repo)
    base = commit(repo)
    manual = {"id": 2, "kind": "manual", "handler": "select_provider", "scope": "config",
              "summary": "Select provider", "instructions": "Choose a supported provider."}
    write(repo, policy.MANIFEST, json.dumps({**BASELINE, "steps": [STEP, manual]}))
    write(repo, "setup/migrations/select_provider.py", "def verify(context): return True\n")
    write(repo, "tests/test_migration_config.py", "def test_select_provider(): pass\n")
    write(repo, "docs/upgrades.md", "Select the provider.\n")
    commit(repo)
    policy.check(repo, base)


def test_new_step_requires_working_handler_docs_and_upgrade_test(repo):
    add_migration(repo)
    policy.check(repo, "HEAD")
    (repo / HANDLER).unlink()
    with pytest.raises(ValueError, match="handler"):
        policy.check(repo, "HEAD")
    write(repo, HANDLER, "def verify(context): return True\n")
    with pytest.raises(ValueError, match="apply"):
        policy.check(repo, "HEAD")
    write(repo, HANDLER, CODE)
    (repo / "docs/upgrades.md").unlink()
    with pytest.raises(ValueError, match="operators"):
        policy.check(repo, "HEAD")
    (repo / "tests/test_upgrade.py").rename(repo / "tests/test_misc.py")
    with pytest.raises(ValueError, match="Registry changes"):
        policy.check(repo, "HEAD")


def test_registry_rejects_skipped_ids_and_mismatched_epoch(repo):
    add_migration(repo)
    write(repo, policy.MANIFEST, json.dumps({**BASELINE, "steps": [{**STEP, "id": 2}]}))
    with pytest.raises(ValueError):
        policy.check(repo, "HEAD")
    write(repo, policy.MANIFEST, json.dumps({**BASELINE, "epoch": 2}))
    with pytest.raises(ValueError, match="generations disagree"):
        policy.check(repo, "HEAD")


def test_reset_boundary_and_epoch_cannot_be_lowered():
    old = {**BASELINE, "reset_config_before": 1, "steps": [STEP]}
    with pytest.raises(ValueError, match="reset boundary"):
        policy.check_history(old, {**BASELINE, "steps": [STEP]}, set())
    with pytest.raises(ValueError, match="epoch"):
        policy.check_history({**BASELINE, "epoch": 2}, old, set())
    policy.check_history(old, {**BASELINE, "epoch": 2}, {HANDLER})


@pytest.mark.parametrize("file", [
    "setup/update.py", "setup/hermes_patch.py", "src/hfp_mcp/caller_context.py", "src/hfp_mcp/routing.py",
    "src/hfp_mcp/hermes_compat.py", "hermes_phone_plugin/plugin.yaml",
])
def test_sensitive_changes_need_tests_but_no_release_metadata(repo, file):
    add_migration(repo)
    commit(repo)
    write(repo, "README.md", "Normal documentation change\n")
    policy.check(repo, "HEAD")
    write(repo, file, "changed\n")
    (repo / "tests/test_upgrade.py").unlink()
    with pytest.raises(ValueError, match="compatibility test"):
        policy.check(repo, "HEAD")
    write(repo, "tests/test_compatibility.py", "def test_user_settings_survive(): pass\n")
    policy.check(repo, "HEAD")


def test_checked_in_manifest_includes_handlers():
    root = Path(__file__).resolve().parents[1]
    policy.check_handlers(root, policy.upgrades.local_manifest(root))


def test_hermes_patch_compatibility_needs_operator_guidance():
    changed = {"setup/hermes-api-run-identity.patch", "tests/test_hermes_patch.py"}
    with pytest.raises(ValueError, match="operators"):
        policy.check_evidence(changed, changed)
    policy.check_evidence(changed, changed | {"docs/compatibility.md"})


def test_source_archive_requires_migration_handlers(tmp_path):
    archive = tmp_path / "synthetic.tar.gz"
    data = json.dumps({**BASELINE, "steps": [STEP]}).encode()
    with tarfile.open(archive, "w:gz") as source:
        item = tarfile.TarInfo(f"synthetic/{policy.MANIFEST}")
        item.size = len(data)
        source.addfile(item, io.BytesIO(data))
    assert f"Missing release asset: {HANDLER}" in check_artifacts.check(archive)
