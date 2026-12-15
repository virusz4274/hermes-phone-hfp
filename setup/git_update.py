"""Fetch and fast-forward only the checked-out branch's configured upstream."""
from __future__ import annotations

import ast
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from setup.upgrades import MANIFEST

REQUIRED = ("setup/cli.py", "setup/runtime.py", "setup/management.py", "setup/update.py",
            "setup/git_update.py", "setup/upgrades.py", "setup/migration_runner.py",
            "src/hfp_mcp/cli_parser.py", "src/hfp_mcp/management_gate.py")


def _git(repo, arguments, *, required=True, strip=True, preview_url=None):
    # In particular, never let a preview's fetch inherit the real object store.
    env = os.environ.copy()
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
                "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_SHALLOW_FILE"):
        env.pop(key, None)
    env.update(GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1")
    if preview_url is not None:
        # A remote URL can contain credentials. Keep it off the command line.
        env["HFP_PREVIEW_URL"] = preview_url
        arguments = ["--config-env=remote.hfp-preview.url=HFP_PREVIEW_URL", *arguments]
    try:
        result = subprocess.run(["git", "-C", str(repo), *arguments], capture_output=True, text=True,
                                stdin=subprocess.DEVNULL, timeout=60, env=env)
    except (OSError, UnicodeError, subprocess.SubprocessError):
        raise ValueError("Git source operation failed or timed out; check the repository and remote access") from None
    if result.returncode:
        if not required:
            return None
        raise ValueError("Git source operation failed; check tracking, history and remote access")
    return result.stdout.strip() if strip else result.stdout


def head(repo):
    if not (Path(repo) / ".git").exists() or not shutil.which("git"):
        return None
    return _git(repo, ["rev-parse", "--verify", "HEAD"], required=False)


def _snapshot(repo):
    if not (Path(repo) / ".git").exists():
        raise ValueError("Source updates need a Git checkout; use --no-pull for a source archive")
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
    if len(matches) != 1 or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", matches[0]):
        raise ValueError("The tracked remote branch is unavailable or ambiguous")
    return {**source, "remote_head": matches[0],
            "source_sync": "current" if matches[0] == source["head"] else "remote-differs"}


def _compatible_tree(repo, revision):
    entries = _git(repo, ["ls-tree", revision, "--", ".hfp-update.lock", *REQUIRED])
    modes = {path: mode for mode, _, _, path in (line.split() for line in entries.splitlines())}
    if ".hfp-update.lock" in modes:
        raise ValueError("Tracked source must not replace the active installation lock")
    if any(modes.get(path) not in ("100644", "100755") for path in REQUIRED):
        raise ValueError("Tracked source lacks the supported management dispatcher; source was not switched")
    source = _git(repo, ["cat-file", "blob", revision + ":setup/cli.py"])
    try:
        tree = ast.parse(source)
        compatible = any(isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "MANAGEMENT_PROTOCOL"
                         for t in node.targets) and isinstance(node.value, ast.Constant)
                         and type(node.value.value) is int and node.value.value == 1
                         for node in tree.body)
    except SyntaxError:
        compatible = False
    if not compatible:
        raise ValueError("Tracked source uses an unsupported management dispatcher protocol; source was not switched")


def _manifest(repo, revision=None):
    if revision is not None:
        entry = _git(repo, ["ls-tree", revision, "--", MANIFEST])
        if not entry.startswith(("100644 blob ", "100755 blob ")):
            raise ValueError("Target lacks a regular upgrade manifest; use a supported revision")
        return _git(repo, ["cat-file", "blob", f"{revision}:{MANIFEST}"], strip=False)
    path = Path(repo) / MANIFEST
    try:
        if any((Path(repo) / part).is_symlink() for part in (MANIFEST, *MANIFEST.parents)):
            raise ValueError("Upgrade manifest paths must not contain symlinks")
        if path.is_file():
            return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        pass
    raise ValueError("Cannot read the local upgrade manifest; restore a supported checkout")


def _select(repo, local, remote):
    """Both preview and apply retain an ahead branch and refuse divergence."""
    if _git(repo, ["merge-base", "--is-ancestor", remote, local], required=False) is not None:
        target = local
    elif _git(repo, ["merge-base", "--is-ancestor", local, remote], required=False) is not None:
        target = remote
    else:
        raise ValueError("Local and upstream histories diverged; resolve them manually or use --no-pull")
    _compatible_tree(repo, target)
    return target


def _preview_remote(repo, source):
    # Share existing objects read-only. The temporary bare repo owns FETCH_HEAD,
    # its references and incoming objects. Never check out or import target code.
    with tempfile.TemporaryDirectory(prefix="hfp-source-preview-") as directory:
        preview = Path(directory) / "preview.git"
        url = _git(repo, ["ls-remote", "--get-url", source["remote"]])
        _git(repo, ["clone", "--bare", "--shared", "--no-tags", "--template=", "--", ".", str(preview)])
        # Keep the original working directory for relative remote URLs.
        _git(repo, ["--git-dir=" + str(preview), "-c", "core.hooksPath=/dev/null",
                    "fetch", "--no-tags", "--no-recurse-submodules", "hfp-preview", source["merge"]],
             preview_url=url)
        remote = _git(preview, ["rev-parse", "--verify", "FETCH_HEAD^{commit}"])
        if remote != source["remote_head"]:
            raise ValueError("The remote branch changed during preview; retry the check")
        target = _select(preview, source["head"], remote)
        return target, _manifest(preview, target)


def inspect_target(repo, *, no_pull=False):
    """Read the same target an update would select without changing the checkout."""
    source = inspect(repo, no_pull=no_pull)
    if no_pull:
        return {**source, "target": source["head"], "manifest": _manifest(repo)}
    remote = source["remote_head"]
    if _git(repo, ["cat-file", "-e", remote + "^{commit}"], required=False) is None:
        target, manifest = _preview_remote(repo, source)
    else:
        target = _select(repo, source["head"], remote)
        manifest = _manifest(repo, target)
    validate_prepared(repo, source)
    if target == source["head"] and manifest != _manifest(repo):
        raise ValueError("Local upgrade manifest differs from HEAD; inspect the checkout before updating")
    return {**source, "target": target, "manifest": manifest}


def synchronize(repo, *, no_pull=False, check_target=None):
    if no_pull:
        source = inspect(repo, no_pull=True)
        if check_target is not None:
            manifest = _manifest(repo)
            check_target(source["head"], manifest)
            source["manifest_sha256"] = hashlib.sha256(manifest.encode()).hexdigest()
        return source
    before = _snapshot(repo)
    _git(repo, ["fetch", "--no-tags", before["remote"], before["merge"]])
    target = _git(repo, ["rev-parse", "--verify", "FETCH_HEAD^{commit}"])
    if _snapshot(repo) != before:
        raise ValueError("Source branch, HEAD or tracking changed during fetch; retry from a stable checkout")
    expected = _select(repo, before["head"], target)
    if check_target is not None:
        manifest = _manifest(repo, expected)
        check_target(expected, manifest)
        validate_prepared(repo, before)
    if expected != before["head"]:
        _git(repo, ["merge", "--ff-only", "--no-edit", expected])
    after = _snapshot(repo)
    if after["head"] != expected or any(after[key] != before[key] for key in ("branch", "remote", "merge")):
        raise ValueError("Source identity changed during fast-forward; inspect the checkout before retrying")
    if check_target is not None:
        if _manifest(repo) != manifest:
            raise ValueError("Upgrade manifest changed during fast-forward; inspect the checkout before retrying")
        after["manifest_sha256"] = hashlib.sha256(manifest.encode()).hexdigest()
    return {**after, "source_sync": "current" if after["head"] == before["head"] else "fast-forwarded"}


def validate_prepared(repo, prepared, *, no_pull=False):
    if head(repo) != prepared.get("head"):
        raise ValueError("Source changed after synchronization; retry from a stable checkout")
    if not no_pull:
        current = _snapshot(repo)
        if any(current[key] != prepared.get(key) for key in ("head", "branch", "remote", "merge")):
            raise ValueError("Source branch or tracking changed during dispatcher restart; retry")
    if "manifest_sha256" in prepared and hashlib.sha256(_manifest(repo).encode()).hexdigest() != prepared["manifest_sha256"]:
        raise ValueError("Upgrade manifest changed during dispatcher restart; retry from a stable checkout")
