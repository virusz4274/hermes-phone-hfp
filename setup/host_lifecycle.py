#!/usr/bin/env python3
"""Own only Hermes Phone's fixed host files; never manage user data as root."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys
import tempfile

WP05 = b'''# WirePlumber 0.5: hfp-mcp owns the HFP Hands-Free UUID and SCO transport.
# Keep media A2DP roles, but do not let WirePlumber register hfp_hf/hsp_hs.
monitor.bluez.properties = {
  bluez5.roles = [ a2dp_sink a2dp_source ]
}
'''
WP04 = b'''-- WirePlumber 0.4: hfp-mcp owns the HFP Hands-Free UUID and SCO transport.
-- Retain A2DP media roles while preventing hfp_hf/hsp_hs registration.
bluez_monitor.properties["bluez5.roles"] = "[ a2dp_sink a2dp_source ]"
'''
FILES = {
    "wireplumber05": "etc/wireplumber/wireplumber.conf.d/90-hfp-mcp.conf",
    "wireplumber04": "etc/wireplumber/bluetooth.lua.d/90-hfp-mcp.lua",
    "dbus": "etc/dbus-1/system.d/hfp-mcp.conf",
}
MANIFEST = "var/lib/hfp-mcp-host/host-state.json"
KNOWN_WP = {WP05, WP04}


def digest(data):
    return hashlib.sha256(data).hexdigest() if data is not None else None


def checked(path, *, owner=None):
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Host paths must be absolute without traversal")
    for part in [path, *path.parents]:
        if part.is_symlink():
            raise ValueError(f"Refusing a symlink in host configuration: {part}")
    if path.exists():
        info = path.stat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"Host configuration is not a regular file: {path}")
        if owner is not None and info.st_uid != owner:
            raise ValueError(f"Unexpected host configuration owner: {path}")
        if owner is not None and info.st_mode & 0o022:
            raise ValueError(f"Host configuration is writable by other users: {path}")
    return path


def contents(path, *, owner=None):
    checked(path, owner=owner)
    return path.read_bytes() if path.exists() else None


def atomic(path, data, mode=0o644):
    checked(path)
    # Every privileged caller supplies only a fixed allowlisted target.
    path.parent.mkdir(parents=True, exist_ok=True)
    for part in [path.parent, *path.parent.parents]:
        if part.is_symlink():
            raise ValueError("Host configuration ancestor changed")
    fd, temporary = tempfile.mkstemp(prefix=".hfp-host-", dir=path.parent)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def policy_template(repo, username):
    template = repo / "setup/bluetooth-policy.conf"
    text = template.read_text()
    if "__SERVICE_USER__" not in text or "org.bluez.ProfileManager1" not in text:
        raise ValueError("Missing supported HFP D-Bus policy template")
    import html
    return text.replace("__SERVICE_USER__", html.escape(username, quote=True)).encode()


def wp_version():
    query = subprocess.run(["dpkg-query", "-W", "-f=${Version}", "wireplumber"],
                           capture_output=True, text=True, timeout=10)
    if query.returncode == 0:
        old = subprocess.run(["dpkg", "--compare-versions", query.stdout.strip(), "lt", "0.5"],
                             capture_output=True, timeout=10)
        if old.returncode == 0:
            return "0.4"
    return "0.5"


def _manifest(root):
    path = root / MANIFEST
    raw = contents(path, owner=0 if root == Path("/") else os.geteuid())
    if raw is None:
        return None
    try:
        result = json.loads(raw)
    except (ValueError, UnicodeError):
        raise ValueError("Host ownership record is unreadable; retained for recovery") from None
    if (not isinstance(result, dict) or result.get("format") != 1
            or type(result.get("owner_uid")) is not int or not isinstance(result.get("artifacts"), dict)):
        raise ValueError("Unsupported host ownership record")
    if set(result["artifacts"]) - set(FILES):
        raise ValueError("Host ownership record contains unsupported targets")
    return result


def _save(root, record):
    # Metadata has no credential/preimage values and is readable for --check.
    atomic(root / MANIFEST, (json.dumps(record, indent=2) + "\n").encode())


def _bluez_setting(data):
    lines = data.decode().splitlines(keepends=True)
    section, matches = None, []
    for index, line in enumerate(lines):
        header = re.match(r"^\s*\[([^]]+)\]", line)
        if header:
            section = header[1]
        elif section == "Policy" and re.match(r"^\s*#?\s*AutoEnable\s*=", line):
            matches.append((index, line))
    if len(matches) > 1:
        raise ValueError("Ambiguous BlueZ AutoEnable settings; review before host setup")
    return lines, matches[0] if matches else None


def _set_auto_enable(data):
    lines, match = _bluez_setting(data)
    if match:
        lines[match[0]] = "AutoEnable=true\n"
    else:
        section = None
        inserted = False
        for index, line in enumerate(lines):
            header = re.match(r"^\s*\[([^]]+)\]", line)
            if header:
                if section == "Policy":
                    lines.insert(index, "AutoEnable=true\n")
                    inserted = True
                    break
                section = header[1]
        if not inserted:
            if section == "Policy":
                if lines and not lines[-1].endswith("\n"):
                    lines[-1] += "\n"
                lines.append("AutoEnable=true\n")
            else:
                if lines and not lines[-1].endswith("\n"):
                    lines[-1] += "\n"
                lines.extend(["\n[Policy]\n", "AutoEnable=true\n"])
    return "".join(lines).encode(), match[1] if match else None


def _restore_auto_enable(data, previous):
    lines, match = _bluez_setting(data)
    if not match or match[1].strip() != "AutoEnable=true":
        return None
    if previous is None:
        del lines[match[0]]
    else:
        lines[match[0]] = previous
    return "".join(lines).encode()


def inspect_host(uid=None, *, root=Path("/")):
    """Read-only view; can be called by status without sudo or state creation."""
    uid = os.getuid() if uid is None else uid
    root = Path(root)
    try:
        record = _manifest(root)
        known_policy = policy_template(Path(__file__).resolve().parents[1], pwd.getpwuid(uid).pw_name)
        artifacts = {}
        for name in ("wireplumber05", "wireplumber04", "dbus"):
            data = contents(root / FILES[name])
            item = (record or {}).get("artifacts", {}).get(name)
            artifacts[name] = {"present": data is not None,
                               "owned": bool(item and digest(data) == item.get("applied_sha")),
                               "known_template": data in KNOWN_WP if name != "dbus" else data == known_policy}
        owned = bool(record and record["owner_uid"] == uid)
        active = any(artifacts[name]["present"] and
                     (artifacts[name]["owned"] or artifacts[name]["known_template"])
                     for name in ("wireplumber05", "wireplumber04"))
        unknown = any(artifacts[name]["present"] and not
                      (artifacts[name]["owned"] or artifacts[name]["known_template"])
                      for name in ("wireplumber05", "wireplumber04", "dbus"))
        if unknown:
            return {"state": "unknown", "owner_uid": (record or {}).get("owner_uid"),
                    "ownership_record": owned, "artifacts": artifacts,
                    "pending": (record or {}).get("pending"),
                    "reasons": ["A present HFP host override has unknown or edited contents"]}
        return {"state": "owned" if active else "released", "owner_uid": (record or {}).get("owner_uid"),
                "ownership_record": owned, "artifacts": artifacts,
                "pending": (record or {}).get("pending"), "reasons": []}
    except (OSError, ValueError, UnicodeError):
        return {"state": "unknown", "artifacts": {}, "reasons": ["Host audio ownership could not be inspected"]}


@contextmanager
def host_lock(root):
    path = (root / MANIFEST).parent / ".host.lock"
    checked(path, owner=os.geteuid())
    try:
        path.parent.mkdir(parents=True, mode=0o755)
    except FileExistsError:
        pass
    else:
        # Fresh installers use umask 077. This directory contains only public
        # ownership metadata; private configuration backups use a separate root.
        path.parent.chmod(0o755)
    parent = path.parent.stat()
    if (parent.st_uid != os.geteuid() or parent.st_mode & 0o022
            or parent.st_mode & 0o005 != 0o005):
        raise ValueError("Host ownership directory must be root-owned and publicly inspectable")
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("Host ownership lock has unsafe permissions")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Another HFP host ownership change is in progress") from None
        yield
    finally:
        os.close(descriptor)


def apply_host(repo, uid, action, *, root=Path("/"), version=None, reload_bus=True):
    with host_lock(Path(root)):
        return _apply_host(repo, uid, action, root=Path(root), version=version, reload_bus=reload_bus)


def _apply_host(repo, uid, action, *, root, version, reload_bus):
    """Internal root operation. ``root`` injection is for disposable tests only."""
    if action not in {"install", "enable", "release", "remove"}:
        raise ValueError("Unsupported host operation")
    root, repo = Path(root), Path(repo).absolute()
    account = pwd.getpwuid(uid)
    if uid == 0:
        raise ValueError("Choose an unprivileged HFP service user")
    if not (repo / "pyproject.toml").is_file():
        raise ValueError("A retained HFP source checkout is required")
    desired_policy = policy_template(repo, account.pw_name)
    record = _manifest(root)
    if record and record["owner_uid"] != uid:
        raise ValueError("Another service user owns the global HFP host configuration")
    if record and record.get("repo") != str(repo):
        old_repo = Path(record.get("repo", "/"))
        unit = Path(account.pw_dir) / ".config/systemd/user/hfp-mcp.service"
        if unit.exists() or (old_repo / ".venv").exists():
            raise ValueError("Another checkout owns this HFP installation; reset it before rebinding")
    if record is None:
        record = {"format": 1, "owner_uid": uid, "repo": str(repo), "artifacts": {}, "pending": None}
        record["legacy"] = any((root / relative).exists() for relative in FILES.values())
    elif action == "install" and record.get("mode") == "removed":
        # A new explicit install starts a new shared-key baseline, rather than
        # reapplying an old before-image after unrelated later configuration.
        record.pop("bluez", None)
        record["legacy"] = False
    record["repo"] = str(repo)
    if action == "install" and "bluez" not in record and not record.get("legacy"):
        # Validate the shared file before changing any owned artifact.
        _set_auto_enable(contents(root / "etc/bluetooth/main.conf", owner=os.geteuid()) or b"")
    expected = {"wireplumber05": WP05, "wireplumber04": WP04, "dbus": desired_policy}
    # Validate every target before the first mutation. Existing unknown data is never adopted.
    for name, relative in FILES.items():
        path = root / relative
        data = contents(path, owner=os.geteuid())
        item = record["artifacts"].get(name)
        if item:
            allowed = {item.get("applied_sha"), item.get("baseline_sha"), None}
            if digest(data) not in allowed:
                raise ValueError(f"Owned host configuration was edited: {path}; review it before changing HFP")
        elif data is not None:
            if data != expected[name]:
                raise ValueError(f"Cannot prove ownership of host configuration: {path}")
            record["artifacts"][name] = {"applied_sha": digest(data), "baseline_sha": None,
                                          "legacy": True, "active": True}
        elif action in {"install", "enable"}:
            record["artifacts"][name] = {"applied_sha": digest(expected[name]), "baseline_sha": None,
                                          "legacy": False, "active": False}
    record["pending"] = action
    _save(root, record)
    changed, warnings = [], []
    selected = "wireplumber04" if (version or wp_version()) == "0.4" else "wireplumber05"
    for name, item in record["artifacts"].items():
        path = root / FILES[name]
        data = contents(path, owner=os.geteuid())
        active = action in {"install", "enable"} and (name == selected or name == "dbus")
        if name == "dbus" and action == "release":
            continue
        target = expected[name] if active else None
        # Baselines for named HFP-only files are absent. Legacy files can only
        # be adopted when they match our exact template; no arbitrary preimage is overwritten.
        if data != target:
            if name == "dbus":
                record["reload_pending"] = True
                _save(root, record)
            if target is None:
                checked(path, owner=os.geteuid())
                path.unlink(missing_ok=True)
            else:
                atomic(path, target)
            changed.append(name)
        item.update(active=active, applied_sha=digest(expected[name]))
        _save(root, record)
    bluez = root / "etc/bluetooth/main.conf"
    if action == "install" and "bluez" not in record:
        original = contents(bluez, owner=os.geteuid()) or b""
        if record.get("legacy"):
            record["bluez"] = {"legacy": True, "changed": False}
        else:
            updated, prior = _set_auto_enable(original)
            # Only a single shared key is remembered/restored, never an entire old config.
            record["bluez"] = {"legacy": False, "changed": updated != original,
                                 "previous_line": prior, "applied_line": "AutoEnable=true", "complete": False}
            _save(root, record)
            if updated != original:
                atomic(bluez, updated)
                changed.append("bluez")
            record["bluez"]["complete"] = True
            _save(root, record)
    elif action == "install" and not record.get("bluez", {}).get("legacy") and not record.get("bluez", {}).get("complete", True):
        current = contents(bluez, owner=os.geteuid()) or b""
        _, match = _bluez_setting(current)
        previous = record["bluez"].get("previous_line")
        observed = match[1] if match else None
        if observed not in (previous, "AutoEnable=true\n"):
            raise ValueError("BlueZ settings changed during installation; review before retrying")
        updated, _ = _set_auto_enable(current)
        if updated != current:
            atomic(bluez, updated)
            changed.append("bluez")
        record["bluez"]["complete"] = True
        _save(root, record)
    if action == "remove":
        setting = record.get("bluez", {})
        if setting.get("changed"):
            current = contents(bluez, owner=os.geteuid())
            restored = _restore_auto_enable(current, setting.get("previous_line")) if current is not None else None
            if restored is None:
                warnings.append("BlueZ AutoEnable changed since installation; retained")
            elif restored != current:
                atomic(bluez, restored)
                changed.append("bluez")
        elif setting.get("legacy") or record.get("legacy"):
            warnings.append("Legacy BlueZ AutoEnable provenance is unknown; retained shared setting")
    if record.get("reload_pending") and reload_bus:
        result = subprocess.run(["systemctl", "reload", "dbus.service"], capture_output=True, timeout=30)
        if result.returncode:
            raise ValueError("D-Bus policy changed but reload failed; retry the same operation")
        record["reload_pending"] = False
    record["pending"] = None
    record["mode"] = "removed" if action == "remove" else "released" if action == "release" else "owned"
    _save(root, record)
    return {"ok": True, "state": record["mode"], "changed": changed, "warnings": warnings}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--uid", required=True, type=int)
    parser.add_argument("--action", required=True, choices=["install", "enable", "release", "remove"])
    args = parser.parse_args(argv)
    if os.geteuid() != 0:
        parser.error("Only fixed host changes require sudo; run the main hfp-mcp command without sudo")
    if os.environ.get("SUDO_UID") and int(os.environ["SUDO_UID"]) != args.uid:
        parser.error("Host changes must target the original invoking service user")
    try:
        result = apply_host(args.repo, args.uid, args.action)
    except ValueError as exc:
        parser.exit(1, f"Host ownership operation refused: {exc}\n")
    except (OSError, KeyError, TypeError, subprocess.SubprocessError):
        parser.exit(1, "Host ownership operation refused or incomplete; review owned files and retry.\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
