"""Standard-library installation identity, journal and stable command launcher."""
from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import shlex
import uuid

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from setup import runtime
from setup.config_paths import environment_path

_GATE_FILE = Path(__file__).resolve().parents[1] / "src/hfp_mcp/management_gate.py"
_spec = importlib.util.spec_from_file_location("_hfp_management_gate", _GATE_FILE)
gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate)
read_state, write_state, state_path = gate.read_state, gate.write_state, gate.state_path
LAUNCHER_MARKER = "# hfp-mcp managed host launcher format=1"
HOST_PYTHON = "/usr/bin/python3"


def launcher_path():
    return Path.home() / ".local/bin/hfp-mcp"


def _repo(repo):
    repo = Path(repo).expanduser().absolute()
    gate._safe(repo)
    if not (repo / "setup/cli.py").is_file() or not (repo / "pyproject.toml").is_file():
        raise ValueError("HFP source checkout is missing; restore it or reinstall from a fresh checkout")
    return repo


def launcher_content(repo):
    repo = str(_repo(repo))
    return ("#!/usr/bin/python3\n" + LAUNCHER_MARKER + "\n"
            "import os, runpy, sys\n"
            "from pathlib import Path\n"
            f"_hfp_repo = Path({repo!r})\n"
            f"os.environ['HFP_MCP_MANAGEMENT_FILE'] = {str(gate._safe(state_path()))!r}\n"
            "_hfp_cli = _hfp_repo / 'setup/cli.py'\n"
            "if not _hfp_cli.is_file():\n"
            "    sys.exit('HFP source checkout is missing; restore it or reinstall from a fresh checkout')\n"
            "sys.dont_write_bytecode = True\n"
            "sys.path.insert(0, str(_hfp_repo))\n"
            "runpy.run_path(str(_hfp_cli), run_name='__main__')\n")


def validate_launcher(repo):
    path = gate._safe(launcher_path())
    if path.exists():
        owned = False
        if path.is_file():
            source = path.read_text()
            if source.startswith("#!/usr/bin/python3\n" + LAUNCHER_MARKER + "\n"):
                try:
                    tree = ast.parse(source)
                    owned = any(isinstance(node, ast.Assign) and len(node.targets) == 1
                                and isinstance(node.targets[0], ast.Name) and node.targets[0].id == "_hfp_repo"
                                and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name)
                                and node.value.func.id == "Path" and len(node.value.args) == 1
                                and isinstance(node.value.args[0], ast.Constant)
                                and node.value.args[0].value == str(_repo(repo))
                                for node in tree.body)
                except SyntaxError:
                    pass
        if not owned:
            raise ValueError("An unrelated hfp-mcp launcher already exists; keep it or move it explicitly")
    return path


def publish_launcher(repo):
    path = validate_launcher(repo)
    parent = gate._safe(path.parent)
    parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    if parent.stat().st_uid != os.getuid() or parent.stat().st_mode & 0o002:
        raise ValueError("Launcher directory must belong to the service user and not be world-writable")
    fd, temporary = tempfile.mkstemp(prefix=".hfp-launcher-", dir=parent)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(launcher_content(repo))
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o755)
        validate_launcher(repo)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return path


def remove_launcher(repo):
    path = validate_launcher(repo)
    path.unlink(missing_ok=True)


def _record(repo, record):
    if record is not None:
        return record
    try:
        return runtime.read_installation(repo)[1]
    except ValueError:
        return {}


def prepare_installation(repo, record=None, *, fresh=False):
    """Persist intended mode before cutover; callers hold the management lock."""
    repo = _repo(repo)
    validate_launcher(repo)
    record = _record(repo, record)
    previous = read_state()
    if previous and previous.get("repo") and Path(previous["repo"]).absolute() != repo:
        raise ValueError("Another HFP checkout owns this management installation")
    if not fresh and previous and previous["mode"] in {"uninstalled", "not-installed"}:
        raise ValueError("HFP is not installed; use hfp-mcp install before updating")
    operation = (previous or {}).get("operation") or {}
    action = "install" if fresh else "update"
    if operation and operation.get("action") != action:
        raise ValueError("A lifecycle operation is unfinished; finish it before updating")
    operation = {**operation, "id": operation.get("id") or uuid.uuid4().hex}
    mode = "enabled" if fresh else (previous or {}).get("mode")
    if mode is None:
        active = runtime.service_state(runtime.DAEMON_UNIT)
        enabled = subprocess.run(["systemctl", "--user", "is-enabled", "--quiet", runtime.DAEMON_UNIT],
                                 check=False, capture_output=True).returncode == 0
        mode = "enabled" if active or enabled else "disabled"
    state = {**(previous or {}), "format": 1, "mode": mode,
             "admissions_closed": True if fresh else (previous or {}).get("admissions_closed", mode != "enabled"),
             "repo": str(repo), "hermes_home": record.get("hermes_home"),
             "hermes_launcher": record.get("hermes_launcher"),
             "operation": {**operation, "action": action, "phase": "preparing"}}
    if fresh:
        state.pop("upgrade", None)
        if "migration_level" in record:
            state["operation"]["fresh_target"] = {
                key: record[key] for key in ("migration_level", "migration_digest")
            }
    if "installation_epoch" in record:
        state["installation_epoch"] = record["installation_epoch"]
    else:
        state.pop("installation_epoch", None)
    write_state(state)
    _save_management_reference(repo)
    return state


def _atomic_text(path, text):
    path = gate._safe(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".hfp-management-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        gate._safe(path)
        os.replace(temporary, path)
        directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _save_management_reference(repo):
    try:
        environment, record = runtime.read_installation(repo)
    except ValueError:
        return
    record["management_file"] = str(gate._safe(state_path()))
    _atomic_text(environment / runtime.RECORD, json.dumps(record, indent=2) + "\n")


def sync_management_environment(repo):
    """Pin the same gate in daemon and selected local Hermes environments."""
    from setup.reset import env_values
    repo = _repo(repo)
    record = _record(repo, None)
    recorded = record.get("management_file")
    if recorded:
        os.environ["HFP_MCP_MANAGEMENT_FILE"] = str(gate._safe(recorded))
    selected = str(gate._safe(state_path()))
    daemon_env = environment_path()
    if not daemon_env.is_file():
        raise ValueError("Daemon environment is missing; install it before syncing management state")
    paths = [daemon_env]
    home = (read_state() or {}).get("hermes_home") or record.get("hermes_home")
    if home:
        home = gate._safe(Path(home).expanduser().absolute())
        paths.append(home / ".env")
        profiles = home / "profiles"
        if profiles.exists():
            gate._safe(profiles)
            for profile in profiles.iterdir():
                if not profile.name.startswith(".") and ((profile / "hfp-phone").exists()
                        or (profile / "plugins/hfp-phone").exists() or (profile / "plugins/hfp-call-awareness").exists()):
                    gate._safe(profile)
                    paths.append(profile / ".env")
    prepared = []
    for path in paths:
        path = gate._safe(path)
        env_values(path)  # Reject ambiguous/multiline quoted assignments before any edit.
        original = path.read_text() if path.exists() else ""
        lines = [line for line in original.splitlines(keepends=True)
                 if line.strip().removeprefix("export ").partition("=")[0].strip() != "HFP_MCP_MANAGEMENT_FILE"]
        updated = "".join(lines)
        if updated and not updated.endswith("\n"):
            updated += "\n"
        updated += "HFP_MCP_MANAGEMENT_FILE=" + shlex.quote(selected) + "\n"
        prepared.append((path, original, updated))
    for path, original, updated in prepared:
        if original != updated:
            _atomic_text(path, updated)
    _save_management_reference(repo)
    return selected


def close_installation(repo):
    state = read_state()
    if not state or state.get("repo") != str(_repo(repo)):
        raise ValueError("HFP management installation identity is unavailable")
    state.update(admissions_closed=True,
                 operation={**(state.get("operation") or {}), "phase": "cutover"})
    write_state(state)
    return state


def commit_upgrade(state):
    """Build the final journal image for both direct and native fenced commits."""
    operation = state.get("operation") or {}
    if operation.get("action") == "install":
        state.update(operation.get("fresh_target", {}))
    elif operation.get("action") == "update" and state.get("upgrade"):
        pending = state.pop("upgrade")
        if operation.get("cancel_backup") and pending["phase"] == "backup":
            return state
        if pending["phase"] != "publishing":
            raise ValueError("Upgrade publication is incomplete")
        state.update(pending["target"])
    return state


def finish_installation(repo, *, success=True):
    repo = _repo(repo)
    state = read_state()
    if not state or state.get("repo") != str(repo):
        raise ValueError("HFP management installation identity is unavailable")
    if success:
        commit_upgrade(state)
        operation = state.get("operation") or {}
        if operation.get("id"):
            state["last_operation"] = {"id": operation["id"], "action": operation.get("action"), "complete": True}
        state.update(admissions_closed=state["mode"] != "enabled", operation=None)
    else:
        state["admissions_closed"] = True
        state["operation"] = {**(state.get("operation") or {}), "phase": "failed"}
    write_state(state)
    return state


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "finish", "publish", "sync"])
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--fresh", action="store_true")
    args = parser.parse_args(argv)
    if args.action == "prepare":
        prepare_installation(args.repo, fresh=args.fresh)
    elif args.action == "finish":
        finish_installation(args.repo)
    elif args.action == "publish":
        print(publish_launcher(args.repo))
    else:
        sync_management_environment(args.repo)


if __name__ == "__main__":
    main()
