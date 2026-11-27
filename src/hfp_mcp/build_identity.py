"""Dependency-free identity for rolling source snapshots and installed packages.

Installed readers never run Git. Only explicit source inspection uses Git; future
packaging freezes the observed identity into ``_build_identity.json``.
"""
from __future__ import annotations

import hashlib
from fnmatch import fnmatchcase
from importlib.metadata import PackageNotFoundError, distribution
import json
import os
from pathlib import Path
import re
import subprocess
import tomllib

FORMAT = 1
BASE_VERSION = "0.1.2"
STAMP_NAME = "_build_identity.json"
PACKAGE_DIR = Path(__file__).resolve().parent
_DEFAULT_INPUTS = (
    "src", "hermes_phone_plugin", "setup", "docs", "tests", "scripts",
    "README.md", "LICENSE", "CONTRIBUTING.md", "SECURITY.md", "CHANGELOG.md",
    "pyproject.toml", "hatch_hooks.py", "plugin.yaml", "__init__.py",
)
_HEX = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9.!+_-]{0,199}\Z")
_HATCH_EXCLUDED_DIRECTORIES = frozenset({
    ".git", ".hg", ".hatch", ".tox", ".nox", ".mypy_cache", ".pixi",
    "__pycache__", ".venv", ".ruff_cache", ".pytest_cache",
})
_HATCH_EXCLUDED_FILES = frozenset({".DS_Store", ".git"})


def normalize_identity(value):
    """Return safe optional identity fields without consulting another source."""
    data = value if isinstance(value, dict) else {}
    if "format" in data and (type(data["format"]) is not int or data["format"] != FORMAT):
        data = {}
    version = data.get("version")
    commit = data.get("commit")
    digest = data.get("content_digest")
    source = data.get("source")
    return {
        "format": FORMAT,
        "version": version if isinstance(version, str) and _VERSION.fullmatch(version) else None,
        "commit": commit if isinstance(commit, str) and _HEX.fullmatch(commit) else None,
        "dirty": data.get("dirty") if type(data.get("dirty")) is bool else None,
        "source": source if isinstance(source, str) and source in {"git", "archive", "installed", "unknown"} else "unknown",
        "content_digest": digest if isinstance(digest, str) and _DIGEST.fullmatch(digest) else None,
    }


def _read_stamp(path):
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError, UnicodeError):
        return None
    if not isinstance(value, dict) or type(value.get("format")) is not int or value["format"] != FORMAT:
        return None
    result = normalize_identity(value)
    if not result["version"] or not result["content_digest"]:
        return None
    return result


def _git(root, *arguments):
    try:
        result = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(root), *arguments], capture_output=True, text=True,
            stdin=subprocess.DEVNULL, timeout=5, check=False,
            env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def _git_details(root):
    top = _git(root, "rev-parse", "--show-toplevel")
    if not top or Path(top).resolve() != root.resolve():
        return None
    revision = _git(root, "show", "-s", "--format=%H%x00%ct", "HEAD")
    if revision is None:
        return None
    parts = revision.split("\0")
    if len(parts) != 2 or not _HEX.fullmatch(parts[0]) or not parts[1].isdigit():
        return None
    status = _git(root, "status", "--porcelain=v1", "--untracked-files=normal")
    if status is None or _git(root, "rev-parse", "HEAD") != parts[0]:
        return None
    matches = _git_inputs_match(root, parts[0])
    if matches is None or _git(root, "rev-parse", "HEAD") != parts[0]:
        return None
    return parts[0], int(parts[1]), bool(status) or not matches


def _excluded(relative, rules):
    # Positive basename rules mirror the explicit Hatch selection contract.
    # Defaults are unconditional in Hatch and cannot be undone by file rules.
    return any(
        part in _HATCH_EXCLUDED_DIRECTORIES or part in _HATCH_EXCLUDED_FILES
        or fnmatchcase(part, "*.py[cdo]") or any(fnmatchcase(part, rule) for rule in rules)
        for part in relative.parts
    )


def _input_contract(root):
    root = Path(root).resolve()
    override = root / "hatch.toml"
    if override.exists() or override.is_symlink():
        raise ValueError("hatch.toml overrides are unsupported; keep source selection in pyproject.toml")
    try:
        config = tomllib.loads((root / "pyproject.toml").read_text())
    except (OSError, ValueError):
        config = {}
    build = config.get("tool", {}).get("hatch", {}).get("build", {})
    target = build.get("targets", {}).get("sdist", {})
    exclusions = build.get("exclude", [])
    if not isinstance(exclusions, list) or any(not isinstance(rule, str) or "/" in rule or rule.startswith("!") for rule in exclusions):
        raise ValueError("Source identity exclusions must be positive filename patterns")
    selected = target.get("only-include", _DEFAULT_INPUTS)
    if not isinstance(selected, list | tuple) or any(not isinstance(name, str) for name in selected):
        raise ValueError("Invalid source identity input configuration")
    # The custom hook is consumed for both archive metadata and wheel metadata.
    selected = (*selected, "hatch_hooks.py")
    return selected, exclusions


def _included(relative, selected, exclusions):
    if _excluded(relative, exclusions) or relative.as_posix() == "src/hfp_mcp/" + STAMP_NAME:
        return False
    return any(relative == Path(name) or Path(name) in relative.parents for name in selected)


def _input_files(root):
    root = Path(root).resolve()
    selected, exclusions = _input_contract(root)
    paths = set()
    for name in selected:
        item = Path(name)
        if item.is_absolute() or ".." in item.parts:
            raise ValueError("Source identity inputs must stay inside the source tree")
        path = root / item
        if path.is_symlink():
            raise ValueError("Source identity inputs must not contain symlinks")
        if path.is_dir():
            paths.update(path.rglob("*"))
        elif path.exists():
            paths.add(path)
    for path in sorted(paths):
        relative = path.relative_to(root)
        if _excluded(relative, exclusions) or relative.as_posix() == "src/hfp_mcp/" + STAMP_NAME:
            continue
        if path.is_symlink():
            raise ValueError("Source identity inputs must not contain symlinks")
        if not path.is_file():
            continue
        yield path


def _git_inputs_match(root, commit):
    """Prove consumed bytes against HEAD, including Git-ignored/hidden edits."""
    listing = _git(root, "ls-tree", "-r", "-z", "--full-tree", commit)
    if listing is None:
        return None
    selected, exclusions = _input_contract(root)
    expected = {}
    for entry in listing.split("\0"):
        if not entry:
            continue
        try:
            header, name = entry.split("\t", 1)
            mode, kind, blob = header.split(" ")
        except ValueError:
            return None
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts or not _HEX.fullmatch(blob):
            return None
        if _included(relative, selected, exclusions):
            expected[relative] = (mode, kind, blob)
    actual = set()
    for path in _input_files(root):
        relative = path.relative_to(root)
        actual.add(relative)
        item = expected.get(relative)
        if item is None:
            return False
        mode, kind, blob = item
        if kind != "blob" or mode not in {"100644", "100755"}:
            return False
        content = path.read_bytes()
        algorithm = hashlib.sha1 if len(blob) == 40 else hashlib.sha256
        observed = algorithm(b"blob " + str(len(content)).encode() + b"\0" + content).hexdigest()
        executable = bool(path.stat().st_mode & 0o100)
        if observed != blob or executable != (mode == "100755"):
            return False
    return actual == set(expected)


def content_digest(root):
    """Hash consumed paths, bytes and canonical executable bits.

    The explicit input list is shared by repository and extracted source trees.
    Staged portable snapshots have a smaller input set and receive a stamp with
    their own digest, while retaining the original package version/commit.
    """
    root = Path(root).resolve()
    digest = hashlib.sha256()
    for path in _input_files(root):
        content = path.read_bytes()
        name = path.relative_to(root).as_posix().encode()
        digest.update(len(name).to_bytes(8, "big"))
        digest.update(name)
        digest.update(bytes([bool(path.stat().st_mode & 0o100)]))
        digest.update(len(content).to_bytes(8, "big"))
        digest.update(content)
    return digest.hexdigest()


def source_identity(repo):
    """Identify this explicit source tree; never borrow an enclosing Git repo."""
    root = Path(repo).resolve()
    digest = content_digest(root)
    git = _git_details(root)
    if git is not None:
        commit, timestamp, dirty = git
        version = f"{BASE_VERSION}.dev{timestamp}+g{commit}"
        if dirty:
            version += ".d" + digest
        return {"format": FORMAT, "version": version, "commit": commit,
                "dirty": dirty, "source": "git", "content_digest": digest}
    stamp = None if (root / ".git").exists() else _read_stamp(root / "src/hfp_mcp" / STAMP_NAME)
    if stamp is not None and stamp["content_digest"] == digest:
        return {**stamp, "source": "archive"}
    # An unstamped/modified archive still gets distinct usable package metadata,
    # but no claimed Git revision. No other installation is a source of authority.
    return {"format": FORMAT, "version": f"{BASE_VERSION}.dev0+source.{digest}",
            "commit": None, "dirty": None, "source": "unknown", "content_digest": digest}


def require_metadata_version(version, identity):
    """Reject cached package metadata that differs from the observed source."""
    expected = normalize_identity(identity)["version"]
    if not isinstance(version, str) or not expected or version != expected:
        raise ValueError("Source changed after package metadata was resolved; retry from a stable checkout")


def freeze_identity(root, identity, *, retarget=False):
    """Create stamp data for a future snapshot without writing anything."""
    result = normalize_identity(identity)
    if not result["version"]:
        raise ValueError("A package version is required to freeze source identity")
    observed = content_digest(root)
    if not retarget and result["content_digest"] != observed:
        raise ValueError("Source changed while its package identity was being frozen")
    result["content_digest"] = observed
    return result


def installed_identity():
    """Read the imported package's frozen identity; never inspect a checkout."""
    stamp = _read_stamp(PACKAGE_DIR / STAMP_NAME)
    if stamp is not None:
        return {**stamp, "source": "installed"}
    result = normalize_identity(None)
    # A legacy distribution can supply its package version, but not a commit.
    # Refuse unrelated installed metadata when this helper is loaded from source.
    try:
        metadata = distribution("hfp-mcp")
        if Path(metadata.locate_file("hfp_mcp")).resolve() == PACKAGE_DIR:
            result["version"] = normalize_identity({"version": metadata.version})["version"]
    except (OSError, ValueError, PackageNotFoundError):
        pass
    return result


def package_version():
    return installed_identity()["version"] or "unknown"


def display_identity(identity):
    identity = normalize_identity(identity)
    if identity["commit"]:
        suffix = " dirty" if identity["dirty"] is True else ""
        return f"commit {identity['commit'][:12]}{suffix}"
    if identity["content_digest"]:
        return f"source {identity['content_digest'][:12]} (commit unknown)"
    version = identity["version"] or "unknown"
    return f"package {version} (commit unknown)"
