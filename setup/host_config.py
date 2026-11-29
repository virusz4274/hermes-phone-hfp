"""Preflight and private backups for the host-changing Bluetooth installer."""

from __future__ import annotations

import argparse
import datetime
import json
import os
from pathlib import Path
import pwd
import shlex
import shutil
import stat
import sys
import tempfile

sys.dont_write_bytecode = True
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from setup.runtime import probe_python, validate_fresh
from setup.config_paths import canonical_environment_path, canonical_routing_path, environment_path


def config_paths(home: Path) -> list[Path]:
    return [
        Path("/etc/bluetooth/main.conf"),
        Path("/etc/dbus-1/system.d/hfp-mcp.conf"),
        Path("/etc/wireplumber/wireplumber.conf.d/90-hfp-mcp.conf"),
        Path("/etc/wireplumber/bluetooth.lua.d/90-hfp-mcp.lua"),
        home / ".config/wireplumber/wireplumber.conf.d/90-hfp-mcp.conf",
        home / ".config/wireplumber/bluetooth.lua.d/90-hfp-mcp.lua",
        home / ".config/systemd/user/hfp-mcp.service",
        canonical_environment_path(home),
        canonical_routing_path(home),
        home / ".local/state/hfp-mcp/control.token",
    ]


def preflight(repo: Path, user: str, python="/usr/bin/python3", *, keep_config=False, hermes_home=None) -> list[Path]:
    probe_python(python)
    account = pwd.getpwnam(user)
    if account.pw_uid == 0:
        raise ValueError("Choose a non-root SERVICE_USER")
    if not Path("/run/systemd/system").is_dir():
        raise ValueError("A running systemd host is required")
    for command in (
        "apt-get",
        "dpkg-query",
        "systemctl",
        "loginctl",
        "runuser",
        "getent",
    ):
        if not shutil.which(command):
            raise ValueError(
                f"Missing prerequisite: {command}; use Debian-family Linux"
            )
    # Whitespace would break the generated systemd ExecStart path.
    if any(c.isspace() for c in str(repo)) or any(c in str(repo) for c in "%\\"):
        raise ValueError(
            "Checkout path must not contain whitespace, percent signs, or backslashes"
        )
    required = (
        "pyproject.toml",
        "hatch_hooks.py",
        "src/hfp_mcp/server.py",
        "src/hfp_mcp/build_identity.py",
        "setup/hfp-mcp.service",
        "setup/hfp-mcp.env.example",
        "setup/bluetooth-policy.conf",
        "setup/90-hfp-mcp.conf",
        "setup/90-hfp-mcp.lua",
        "setup/render_hfp_env.py",
        "setup/update_bluez_main_conf.py",
        "setup/runtime.py",
        "setup/update.py",
        "setup/cli.py",
        "setup/management.py",
        "setup/lifecycle.py",
        "setup/host_lifecycle.py",
        "setup/native_lifecycle.py",
        "setup/install_hermes.py",
        "setup/config_paths.py",
        "src/hfp_mcp/config_paths.py",
        "scripts/check_hermes.py",
    )
    for name in required:
        if not (repo / name).is_file():
            raise ValueError(f"Incomplete checkout: missing {name}")
    validate_fresh(repo, user_home=Path(account.pw_dir), hermes_home=hermes_home,
                   keep_config=keep_config, management_file=os.environ.get("HFP_MCP_MANAGEMENT_FILE"))
    paths = config_paths(Path(account.pw_dir))
    for path in paths:
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError(f"Configuration target must be a regular file: {path}")
    if keep_config:
        from setup.install_hermes import validate_preserved_config
        env_path = environment_path(home=Path(account.pw_dir))
        validate_preserved_config(hermes_home, service_env=env_path, expected_uid=account.pw_uid)
        selected = os.environ.get("HFP_MCP_MANAGEMENT_FILE")
        protected_envs = [env_path]
        if hermes_home is not None:
            protected_envs.append(Path(hermes_home).expanduser() / ".env")
        for path in protected_envs:
            # The validated files belong to the service user. This preflight
            # runs as root, so do not use reset's current-user ownership guard.
            pins = []
            for line in path.read_text().splitlines():
                key, separator, value = line.strip().removeprefix("export ").partition("=")
                if separator and key.strip() == "HFP_MCP_MANAGEMENT_FILE":
                    parsed = shlex.split(value, comments=True)
                    pins.append(parsed[0] if len(parsed) == 1 else None)
            if not selected or not pins or any(pin != selected for pin in pins):
                raise ValueError("Preserved environments must already select this installation's management file")
    return paths


def backup(paths: list[Path], destination: Path) -> Path:
    """Create a unique snapshot; absence and metadata are part of the snapshot."""
    destination.mkdir(parents=True, exist_ok=True, mode=0o700)
    destination.chmod(0o700)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ-")
    snapshot = Path(tempfile.mkdtemp(prefix=stamp, dir=destination))
    entries = []
    for index, path in enumerate(paths):
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError(f"Cannot back up non-regular configuration: {path}")
        entry = {"path": str(path), "existed": path.exists()}
        if path.exists():
            original = path.stat()
            saved = snapshot / str(index)
            shutil.copyfile(path, saved)
            saved.chmod(0o600)
            entry.update(
                file=saved.name,
                mode=stat.S_IMODE(original.st_mode),
                uid=original.st_uid,
                gid=original.st_gid,
                mtime_ns=original.st_mtime_ns,
            )
        entries.append(entry)
    manifest = snapshot / "manifest.json"
    manifest.write_text(json.dumps({"version": 1, "files": entries}, indent=2) + "\n")
    manifest.chmod(0o600)
    return snapshot


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--user", required=True)
    parser.add_argument("--backup-dir", type=Path)
    parser.add_argument("--python", default="/usr/bin/python3")
    parser.add_argument("--keep-config", action="store_true")
    parser.add_argument("--hermes-home", type=Path)
    args = parser.parse_args()
    try:
        paths = preflight(args.repo.resolve(), args.user, args.python,
                          keep_config=args.keep_config, hermes_home=args.hermes_home)
        if args.backup_dir:
            print(backup(paths, args.backup_dir))
        else:
            print("Host and configuration preflight passed; no changes made.")
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"Preflight failed: {exc}\n")


if __name__ == "__main__":
    main()
