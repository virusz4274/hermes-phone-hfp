"""Fetch and fast-forward only the checked-out branch's configured upstream."""
from __future__ import annotations

import ast
import os
import shutil
import subprocess

REQUIRED = ("setup/cli.py", "setup/runtime.py", "setup/management.py", "setup/update.py",
            "src/hfp_mcp/cli_parser.py", "src/hfp_mcp/management_gate.py")


def _git(repo, arguments, *, required=True):
    try:
        result = subprocess.run(["git", "-C", str(repo), *arguments], capture_output=True, text=True,
                                stdin=subprocess.DEVNULL, timeout=60,
                                env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except (OSError, subprocess.SubprocessError):
        raise ValueError("Git source operation failed or timed out; check the repository and remote access") from None
    if result.returncode:
        if not required:
            return None
        raise ValueError("Git source operation failed; check tracking, history and remote access")
    return result.stdout.strip()


def head(repo):
    if not shutil.which("git"):
        return None
    return _git(repo, ["rev-parse", "--verify", "HEAD"], required=False)


def _snapshot(repo):
    branch = _git(repo, ["symbolic-ref", "--quiet", "--short", "HEAD"], required=False)
    if not branch:
        raise ValueError("Source updates need a checked-out tracked branch; use --no-pull for local repair")
    remote = _git(repo, ["config", "--get", f"branch.{branch}.remote"], required=False)
    merge = _git(repo, ["config", "--get", f"branch.{branch}.merge"], required=False)
    if (not remote or remote.startswith("-") or any(c.isspace() for c in remote)
            or not merge or not merge.startswith("refs/heads/")):
        raise ValueError("The current branch has no supported upstream; configure tracking or use --no-pull")
    if _git(repo, ["status", "--porcelain=v1", "--untracked-files=normal", "--", ".", ":(exclude).hfp-update.lock"]):
        raise ValueError("Source checkout has local changes; commit them or explicitly use --no-pull")
    return {"branch": branch, "remote": remote, "merge": merge, "head": head(repo)}


def inspect(repo, *, no_pull=False):
    """No fetch, lock, checkout, runtime bootstrap or user-state writes."""
    if no_pull:
        return {"head": head(repo), "source_sync": "skipped"}
    source = _snapshot(repo)
    output = _git(repo, ["ls-remote", "--exit-code", source["remote"], source["merge"]])
    lines = [line.split() for line in output.splitlines()]
    matches = [parts[0] for parts in lines if len(parts) == 2 and parts[1] == source["merge"]]
    if len(matches) != 1:
        raise ValueError("The tracked remote branch is unavailable or ambiguous")
    return {**source, "remote_head": matches[0],
            "source_sync": "current" if matches[0] == source["head"] else "remote-differs"}


def _compatible_tree(repo, revision):
    if _git(repo, ["cat-file", "-e", revision + ":.hfp-update.lock"], required=False) is not None:
        raise ValueError("Tracked source must not replace the active installation lock")
    for path in REQUIRED:
        if _git(repo, ["cat-file", "-e", revision + ":" + path], required=False) is None:
            raise ValueError("Tracked source lacks the supported management dispatcher; source was not switched")
    source = _git(repo, ["show", revision + ":setup/cli.py"])
    try:
        tree = ast.parse(source)
        compatible = any(isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "MANAGEMENT_PROTOCOL"
                         for t in node.targets) and isinstance(node.value, ast.Constant) and node.value.value == 1
                         for node in tree.body)
    except SyntaxError:
        compatible = False
    if not compatible:
        raise ValueError("Tracked source uses an unsupported management dispatcher protocol; source was not switched")


def synchronize(repo, *, no_pull=False):
    if no_pull:
        return {"head": head(repo), "source_sync": "skipped"}
    before = _snapshot(repo)
    _git(repo, ["fetch", "--no-tags", before["remote"], before["merge"]])
    target = _git(repo, ["rev-parse", "--verify", "FETCH_HEAD^{commit}"])
    if _snapshot(repo) != before:
        raise ValueError("Source branch, HEAD or tracking changed during fetch; retry from a stable checkout")
    ahead = _git(repo, ["merge-base", "--is-ancestor", target, before["head"]], required=False) is not None
    forward = _git(repo, ["merge-base", "--is-ancestor", before["head"], target], required=False) is not None
    if not ahead and not forward:
        raise ValueError("Local and upstream histories diverged; resolve them manually or use --no-pull")
    _compatible_tree(repo, before["head"] if ahead else target)
    if not ahead:
        _git(repo, ["merge", "--ff-only", "--no-edit", target])
    after = _snapshot(repo)
    expected = before["head"] if ahead else target
    if after["head"] != expected or any(after[key] != before[key] for key in ("branch", "remote", "merge")):
        raise ValueError("Source identity changed during fast-forward; inspect the checkout before retrying")
    return {**after, "source_sync": "current" if after["head"] == before["head"] else "fast-forwarded"}


def validate_prepared(repo, prepared, *, no_pull=False):
    if head(repo) != prepared.get("head"):
        raise ValueError("Source changed after synchronization; retry from a stable checkout")
    if not no_pull:
        current = _snapshot(repo)
        if any(current[key] != prepared.get(key) for key in ("head", "branch", "remote", "merge")):
            raise ValueError("Source branch or tracking changed during dispatcher restart; retry")
