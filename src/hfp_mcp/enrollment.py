"""Time-bounded, first-device Bluetooth enrollment gate.

The canonical daemon may start before a phone is configured, but its pairing
agent and HFP profile remain fail-closed unless this private runtime gate is
open.  The first device that requests pairing owns the window; all others are
rejected until the gate closes.
"""

from __future__ import annotations

import json
import os
import fcntl
from contextlib import contextmanager
import stat
import tempfile
import time
from pathlib import Path

from .contracts import validate_mac
from .security import xdg_runtime_path


def gate_path() -> Path:
    return xdg_runtime_path("enrollment.json")


@contextmanager
def phone_configuration_lock():
    """Serialize enrollment and unenrollment of the single selected handset."""
    path = xdg_runtime_path("phone-configuration.lock")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory = path.parent.stat()
    if not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid() or directory.st_mode & 0o077:
        raise PermissionError("phone runtime directory must be private and owned by this user")
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError("phone configuration lock must be private and owned by this user")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("another phone enrollment operation is in progress") from None
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _atomic_private_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.parent.chmod(0o700)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        os.fchmod(descriptor, 0o600)
        payload = content.encode("utf-8")
        offset = 0
        while offset < len(payload):
            offset += os.write(descriptor, payload[offset:])
        os.fsync(descriptor)
        os.close(descriptor)
        descriptor = -1
        os.replace(temporary, path)
        path.chmod(0o600)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            Path(temporary).unlink()
        except FileNotFoundError:
            pass


def open_gate(timeout_seconds: int) -> Path:
    timeout = int(timeout_seconds)
    if timeout < 30 or timeout > 600:
        raise ValueError("enrollment timeout must be between 30 and 600 seconds")
    path = gate_path()
    _atomic_private_write(
        path,
        json.dumps(
            {"expires_at": time.time() + timeout, "candidate_address": None},
            separators=(",", ":"),
        ),
    )
    return path


def close_gate() -> None:
    try:
        gate_path().unlink()
    except FileNotFoundError:
        pass


def _read_gate() -> tuple[Path, dict] | None:
    path = gate_path()
    try:
        if stat.S_IMODE(path.stat().st_mode) & 0o077:
            return None
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or float(payload.get("expires_at", 0)) <= time.time():
            close_gate()
            return None
        return path, payload
    except (FileNotFoundError, OSError, ValueError, TypeError, json.JSONDecodeError):
        return None


def enrollment_candidate() -> str | None:
    gate = _read_gate()
    if gate is None:
        return None
    candidate = gate[1].get("candidate_address")
    try:
        return validate_mac(str(candidate)) if candidate else None
    except ValueError:
        return None


def authorize_enrollment_address(address: str, *, claim: bool = True) -> bool:
    """Allow only the first Bluetooth address observed during an open window."""
    normalized = validate_mac(address)
    gate = _read_gate()
    if gate is None:
        return False
    path, payload = gate
    candidate = payload.get("candidate_address")
    if candidate:
        try:
            return validate_mac(str(candidate)) == normalized
        except ValueError:
            return False
    if not claim:
        return True
    payload["candidate_address"] = normalized
    _atomic_private_write(path, json.dumps(payload, separators=(",", ":")))
    return True


def address_from_bluez_path(device_path: str) -> str:
    marker = "/dev_"
    if marker not in device_path:
        raise ValueError("invalid BlueZ device path")
    return validate_mac(device_path.rsplit(marker, 1)[1].replace("_", ":"))


def set_phone_in_service_env(path: Path, address: str) -> None:
    """Set the canonical phone address and remove the unused default alias."""
    normalized = validate_mac(address)
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    output: list[str] = []
    key = "HFP_PHONE_ADDRESS"
    replaced = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("HFP_PHONE_DEFAULT_ADDRESS="):
            continue
        if stripped.startswith(f"{key}="):
            if not replaced:
                output.append(f"{key}={normalized}")
                replaced = True
            continue
        output.append(line)
    if not replaced:
        output.extend(("", f"{key}={normalized}"))
    _atomic_private_write(path, "\n".join(output).rstrip() + "\n")


def clear_phone_in_service_env(path: Path, *, expected: bytes | None) -> None:
    """Clear only the selected MAC and suppress any YAML address fallback.

    The caller must hold ``phone_configuration_lock``.  Do not overwrite a
    configuration changed since the caller inspected the selected phone.
    """
    current = path.read_bytes() if path.exists() else None
    if current != expected:
        raise RuntimeError("phone configuration changed during unenrollment")
    text = current.decode("utf-8") if current is not None else ""
    output = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("export "):
            stripped = stripped[7:].lstrip()
        if stripped.startswith("HFP_PHONE_ADDRESS=") or stripped.startswith("HFP_PHONE_DEFAULT_ADDRESS="):
            continue
        output.append(line)
    output.append("HFP_PHONE_ADDRESS=")
    _atomic_private_write(path, "\n".join(output).rstrip() + "\n")
