"""Check the working tree against a Git base without loading migration handlers."""
from __future__ import annotations

import argparse
import ast
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from setup import upgrades

MANIFEST = upgrades.MANIFEST.as_posix()
HANDLERS = "setup/migrations"
WATCHED_MODULES = {
    "src/hfp_mcp/" + name + ".py" for name in (
        "build_identity", "call_memory", "callbacks", "caller_context", "cli_parser",
        "config", "config_paths", "contracts", "conversations", "diagnostics", "enrollment",
        "foreground", "lifecycle_guard", "management_gate", "memory_capture", "phone_cli",
        "phone_controller", "phone_tasks", "phone_workflow_runner", "phone_workflows", "reminders", "routing",
        "security", "settings", "workflow_execution",
    )
}
HERMES_CHECKS = {
    "scripts/check_hermes.py", "scripts/check_foreground.py", "scripts/check_run_identity.py",
    "scripts/check_lifecycle.py", "scripts/check_reset.py",
}


def git(repo, *args):
    result = subprocess.run(["git", "--no-optional-locks", "-C", repo, *args],
                            capture_output=True, text=True, timeout=60)
    if result.returncode:
        raise ValueError("Cannot compare upgrade history. Fetch the base commit and its history first.")
    return result.stdout


def committed_manifest(repo, revision):
    if git(repo, "ls-tree", "--name-only", revision, "--", MANIFEST):
        return upgrades.parse_manifest(git(repo, "show", f"{revision}:{MANIFEST}"))
    return None  # Before the registry was introduced.


def handler_path(step):
    return f"{HANDLERS}/{step['handler']}.py"


def check_history(previous, current, changed):
    if previous is None:
        return
    if current is None or current["epoch"] < previous["epoch"]:
        raise ValueError("Cannot remove the upgrade registry or decrease its installation epoch.")
    if current["epoch"] > previous["epoch"]:
        return  # Prior generations require a full reset.
    old = previous["steps"]
    if old != current["steps"][:len(old)]:
        raise ValueError("Migration history is append-only. Add a new step instead of editing an old one.")
    if current.get("reset_config_before", 0) < previous.get("reset_config_before", 0):
        raise ValueError("Cannot lower an existing reset boundary.")
    for step in old:
        if handler_path(step) in changed:
            raise ValueError(f"Cannot edit published migration handler {handler_path(step)}.")


def check_handlers(repo, manifest):
    for step in manifest["steps"]:
        path = repo / handler_path(step)
        if not path.is_file() or path.is_symlink() or path.parent.is_symlink():
            raise ValueError(f"Missing or unsafe migration handler {handler_path(step)}.")
        functions = {node.name for node in ast.parse(path.read_text(), filename=str(path)).body
                     if isinstance(node, ast.FunctionDef)}
        needed = {"verify", "apply"} if step["kind"] == "automatic" else {"verify"}
        if needed - functions:
            raise ValueError(f"Missing {sorted(needed - functions)} in {handler_path(step)}.")


def check_evidence(changed, additions):
    """Require reviewable tests, with stronger coverage for changes to the registry."""
    sensitive = changed & (WATCHED_MODULES | {MANIFEST, "pyproject.toml", "hatch_hooks.py"})
    if not sensitive and not any(path.startswith(("setup/", "hermes_phone_plugin/", "src/hfp_mcp/hermes_"))
                                 for path in changed if path != "setup/test-constraints.txt"):
        return
    tests = {path for path in additions if path.startswith("tests/test_") and path.endswith(".py")}
    if not (tests or additions & HERMES_CHECKS):
        raise ValueError("Add a compatibility test for the affected installation, storage or Hermes interface.")
    if MANIFEST in changed and not any(
        path.startswith(("tests/test_upgrade", "tests/test_migration", "tests/test_runtime_update",
                         "tests/test_clean_install_boundary")) for path in tests
    ):
        raise ValueError("Registry changes need upgrade, migration or clean-install tests.")
    if MANIFEST in changed or any(
        path.startswith("setup/hermes") and path.endswith(".patch") for path in changed
    ):
        if not any(path in {"README.md", "CHANGELOG.md"} or
                   (path.startswith("docs/") and path.endswith(".md")) for path in additions):
            raise ValueError("Document the upgrade or Hermes patch impact for operators.")


def check(repo, base):
    if not base or base == "0" * 40:  # Dispatch or a branch's first push.
        history = git(repo, "rev-list", "--parents", "-n", "1", "HEAD").split()
        base = history[1] if len(history) > 1 else "HEAD"
    base = git(repo, "rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}").strip()
    previous = committed_manifest(repo, base)
    # A multi-commit push can publish and then overwrite a migration in one go.
    revisions = git(repo, "rev-list", "--first-parent", "--reverse", f"{base}..HEAD",
                    "--", MANIFEST, HANDLERS).splitlines()
    prior = base
    for revision in revisions:
        manifest = committed_manifest(repo, revision)
        edits = git(repo, "diff", "--no-renames", "--name-only", "-z", prior, revision, "--", HANDLERS)
        check_history(previous, manifest, set(edits.split("\0")))
        previous, prior = manifest, revision

    current = upgrades.local_manifest(repo)
    edits = git(repo, "diff", "--no-renames", "--name-only", "-z", prior, "--", HANDLERS)
    check_history(previous, current, set(edits.split("\0")))
    check_handlers(repo, current)

    untracked = set(filter(None, git(repo, "ls-files", "--others", "--exclude-standard", "-z").split("\0")))
    changed = set(untracked)
    additions = {name for name in untracked if (repo / name).is_file() and (repo / name).stat().st_size}
    for entry in git(repo, "diff", "--no-renames", "--numstat", "-z", base, "--").split("\0"):
        if entry:
            added, _, path = entry.split("\t", 2)
            changed.add(path)
            if added not in {"0", "-"}:
                additions.add(path)
    check_evidence(changed, additions)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="HEAD", help="Git revision to compare with the working tree")
    args = parser.parse_args()
    try:
        check(ROOT, args.base)
    except (OSError, SyntaxError, ValueError, subprocess.SubprocessError) as exc:
        raise SystemExit(f"Upgrade check failed: {exc}") from None
    print("Upgrade registry, history and compatibility evidence checked.")


if __name__ == "__main__":
    main()
