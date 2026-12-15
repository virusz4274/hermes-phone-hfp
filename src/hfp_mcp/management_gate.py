"""Dependency-free admission gate shared by the host CLI and phone runtime."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import stat
import tempfile

MODES = frozenset({"enabled", "disabled", "not-installed", "uninstalled"})


class ManagementDisabled(PermissionError):
    """Phone admission is closed by a lifecycle operation or saved mode."""


class ManagementBusy(ManagementDisabled):
    """An admission or management operation currently holds the gate."""


def state_path():
    explicit = os.environ.get("HFP_MCP_MANAGEMENT_FILE")
    if explicit:
        return _safe(Path(explicit).expanduser())
    base = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state"))).expanduser()
    if not base.is_absolute():
        raise ValueError("XDG_STATE_HOME must be an absolute path")
    return base / "hfp-mcp-management/state.json"


def _safe(path):
    path = Path(path).expanduser()
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Management paths must be absolute without traversal")
    for part in (path, *path.parents):
        if part.is_symlink():
            raise ValueError("Management paths must not contain symlinks")
    if path.exists() and path.stat().st_uid != os.getuid():
        raise ValueError("Management state must belong to the service user")
    return path


def _directory(path):
    path = _safe(path)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    _safe(path)
    if not path.is_dir() or path.stat().st_mode & 0o022:
        raise ValueError("Management directory must be private and user-owned")
    return path


def _validate(value):
    if (not isinstance(value, dict) or type(value.get("format")) is not int
            or value["format"] != 1 or not isinstance(value.get("mode"), str) or value["mode"] not in MODES
            or type(value.get("admissions_closed")) is not bool):
        raise ValueError("Unsupported or invalid HFP management state")
    for name in ("repo", "hermes_home", "hermes_launcher"):
        if name in value and value[name] is not None and not isinstance(value[name], str):
            raise ValueError("Invalid HFP management installation reference")
    if "operation" in value and value["operation"] is not None and not isinstance(value["operation"], dict):
        raise ValueError("Invalid HFP management operation")
    return value


def read_state(path=None):
    path = _safe(path or state_path())
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_mode & 0o077:
        raise ValueError("Management state must be a private regular file")
    try:
        value = json.loads(path.read_text())
    except (ValueError, UnicodeError):
        raise ValueError("HFP management state cannot be read") from None
    return _validate(value)


def write_state(state, path=None):
    _validate(state)
    path = _safe(path or state_path())
    _directory(path.parent)
    lock = _safe(path.parent / "admission.lock")
    descriptor = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Admission lock must be a private user-owned regular file")
    finally:
        os.close(descriptor)
    if path.exists() and not path.is_file():
        raise ValueError("Management state must be a regular file")
    fd, temporary = tempfile.mkstemp(prefix=".state-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(state, stream, sort_keys=True, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        _safe(path)
        os.replace(temporary, path)
        directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return state


def require_storage_available():
    """Keep startup and direct CLI writers out of a backup or migration."""
    try:
        state = read_state()
    except (OSError, ValueError):
        raise ManagementDisabled("HFP management state is unavailable; inspect hfp-mcp status") from None
    pending = (state or {}).get("upgrade")
    if pending is not None:
        phase = pending.get("phase") if isinstance(pending, dict) else None
        operation = state.get("operation") or {}
        # Cancellation restarts the unchanged services before reopening admission.
        cancelling = (phase == "backup" and operation.get("action") == "update"
                      and operation.get("cancel_backup") is True)
        if phase not in ("preparing", "publishing") and not cancelling:
            raise ManagementDisabled("Phone data is paused for migration. Inspect hfp-mcp status.")
    return state


def require_enabled(row=None):
    if row is not None and row.get("lifecycle_retired"):
        raise ManagementDisabled("This saved phone request was retired by uninstall")
    state = require_storage_available()
    if state is not None and (state["mode"] != "enabled" or state["admissions_closed"]):
        raise ManagementDisabled("HFP is disabled or a management operation is in progress")
    return state


@contextmanager
def _gate(exclusive, *, check=require_enabled):
    try:
        legacy = not exclusive and read_state() is None
    except (OSError, ValueError):
        raise ManagementDisabled("HFP admission gate is unavailable") from None
    if legacy:
        yield None
        return
    try:
        directory = _directory(state_path().parent) if exclusive else _safe(state_path().parent)
        path = _safe(directory / "admission.lock")
        flags = os.O_RDWR | os.O_CREAT if exclusive else os.O_RDONLY
        descriptor = os.open(path, flags | os.O_NOFOLLOW, 0o600)
    except (OSError, ValueError):
        raise ManagementDisabled("HFP admission gate is unavailable") from None
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ManagementDisabled("Admission lock must be a private user-owned regular file")
        try:
            fcntl.flock(descriptor, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ManagementBusy("Phone admission is busy; finish active work and retry") from None
        try:
            yield None if exclusive else check()
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


def admission():
    return _gate(False)


@contextmanager
def storage_access():
    """Fence standalone writers while still permitting disabled-mode maintenance."""
    with _gate(False, check=require_storage_available) as state:
        if state and state.get("upgrade") and state["admissions_closed"]:
            raise ManagementDisabled("Phone data is paused for an update. Inspect hfp-mcp status.")
        yield


def exclusive_admission():
    return _gate(True)
