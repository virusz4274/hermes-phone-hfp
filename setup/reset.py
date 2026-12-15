#!/usr/bin/env python3
"""Preview or explicitly discard an HFP installation; never reset shared Hermes state."""
from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

sys.dont_write_bytecode = True
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from setup import runtime
from setup.config_paths import canonical_environment_path, canonical_routing_path
from setup.install_hermes import managed_script_command

PLUGIN_NAMES = {"hfp-phone", "hfp-call-awareness"}
TOOLSETS = {"hfp_phone", "hfp_caller"}
TASK_FINAL = {"completed", "failed", "cancelled", "interrupted", "uncertain"}


def safe_path(path, *, allow_link=False):
    """Validate lexical paths before resolving anything, including ancestor symlinks."""
    path = Path(path).expanduser()
    if ".." in path.parts:
        raise ValueError("Refusing path traversal in reset target")
    path = Path(os.path.abspath(path))
    for part in reversed([path, *path.parents]):
        if part.is_symlink() and not (allow_link and part == path):
            raise ValueError(f"Refusing symlink path: {part}")
    if path.exists() or path.is_symlink():
        if path.lstat().st_uid != os.getuid():
            raise ValueError(f"Path is not owned by the service user: {path}")
    return path


def identity(path):
    if not path.exists() and not path.is_symlink():
        return None
    info = path.lstat()
    return [info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns]


def env_values(path):
    """Parse assignments as data, never shell-source credentials or expansions."""
    result = {}
    if not path.exists():
        return result
    safe_path(path)
    for line in path.read_text().splitlines():
        key, sep, value = line.strip().removeprefix("export ").partition("=")
        key = key.strip()
        if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", key):
            continue
        try:
            parsed = shlex.split(value, comments=True)
        except ValueError:
            raise ValueError(f"Invalid or multiline environment assignment in {path}; review it manually") from None
        if not key.startswith("HFP_"):
            continue
        if len(parsed) > 1:
            raise ValueError(f"Invalid HFP environment assignment in {path}")
        value = parsed[0] if parsed else ""
        if key in result and result[key] != value:
            raise ValueError(f"Conflicting HFP environment assignments in {path}")
        result[key] = value
    return result


@contextmanager
def readonly_db(path):
    """Read a stable DB+WAL copy; SQLite may create SHM only in disposable state."""
    safe_path(path)
    wal = safe_path(Path(str(path) + "-wal"))
    with tempfile.TemporaryDirectory(prefix="hfp-reset-db-") as directory:
        snapshot = Path(directory) / path.name
        before = [identity(p) for p in (path, wal)]
        shutil.copyfile(path, snapshot)
        if before[1] is not None:
            shutil.copyfile(wal, Path(str(snapshot) + "-wal"))
        if before != [identity(p) for p in (path, wal)]:
            raise ValueError("Database changed during reset discovery; rerun when idle")
        db = sqlite3.connect(snapshot.as_uri() + "?mode=ro", uri=True)
        try:
            db.execute("PRAGMA query_only=ON")
            yield db
        finally:
            db.close()


def table_rows(db, table, columns):
    existing = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if table not in existing:
        return []
    actual = {r[1] for r in db.execute(f'PRAGMA table_info("{table}")')}
    if not set(columns) <= actual:
        raise ValueError(f"Unsupported HFP database schema: {table}")
    return db.execute('SELECT ' + ','.join(columns) + ' FROM ' + table).fetchall()


def profile_inventory(home):
    """Recover exact native identities from old ledgers without opening writer stores."""
    result = {"home": str(home), "sessions": [], "job_ids": [], "scripts": {}, "active": False}
    sessions, jobs = set(), set()
    callers = home / "hfp-phone/callers.sqlite3"
    if callers.exists():
        with readonly_db(callers) as db:
            foreground = {row[0] for row in table_rows(db, "foreground_requests", ["root_id"])}
            if any(not isinstance(root, str) or not re.fullmatch(r"hfp-fg-[a-f0-9]{32}", root) for root in foreground):
                raise ValueError("Invalid foreground ownership in HFP ledger")
            foreground_sessions = set(foreground)
            for session, root in table_rows(db, "foreground_members", ["session_id", "root_id"]):
                if root not in foreground or not isinstance(session, str) or not session:
                    raise ValueError("Invalid foreground member ownership in HFP ledger")
                foreground_sessions.add(session)
            if foreground_sessions:
                sessions.update(foreground_sessions)
                result["foreground_sessions"] = sorted(foreground_sessions)
            for (root,) in table_rows(db, "managed_sessions", ["root_id"]):
                sessions.add(root)
            for (root,) in table_rows(db, "phone_task_sessions", ["root_id"]):
                sessions.add(root)
            for root, data in table_rows(db, "phone_tasks", ["root_id", "data"]):
                sessions.add(root)
                row = json.loads(data)
                result["active"] |= row.get("status") not in TASK_FINAL
                for receipt in row.get("schedule_receipts", []):
                    jobs.update(receipt.get(k) for k in ("job_id", "cron_job_id", "reminder_job_id", "notification_job_id"))
    workflows = home / "hfp-phone/workflows.sqlite3"
    if workflows.exists():
        with readonly_db(workflows) as db:
            for (data,) in table_rows(db, "phone_workflow_operations", ["data"]):
                if data is None:
                    raise ValueError("Unresolved phone operation requires review before reset")
                operation = json.loads(data)
                for receipt in (operation, operation.get("callback", {}), operation.get("reminder", {})):
                    jobs.update(receipt.get(k) for k in ("job_id", "cron_job_id", "reminder_job_id", "notification_job_id"))
            for (data,) in table_rows(db, "phone_workflows", ["data"]):
                row = json.loads(data)
                result["active"] |= row.get("status") == "firing"
                endpoint = row["authority"]["endpoint"]
                digest = hashlib.sha256(row["id"].encode()).hexdigest()
                for ordinal in range(1, len(row.get("attempts", [])) + 2):
                    result["scripts"][f"hfp-phone-{digest}-{ordinal}.py"] = (
                        'from hfp_mcp.phone_workflow_runner import main\nmain('
                        + repr(row["id"]) + ', ' + repr(endpoint) + ')\n')
                result["scripts"][f"hfp-reminder-{digest}.py"] = (
                    'from hfp_mcp.phone_workflow_runner import notification_main\nnotification_main('
                    + repr(row["id"]) + ', ' + repr(endpoint) + ')\n')
                jobs.update(row.get(k) for k in ("cron_job_id", "reminder_job_id", "notification_job_id"))
                for attempt in row.get("attempts", []):
                    sessions.add(attempt.get("decision_session"))
                    jobs.update(attempt.get(k) for k in ("job_id", "report_job_id"))
                    marker = "hfp-phone-report-" + hashlib.sha256(attempt["id"].encode()).hexdigest() + ".py"
                    result["scripts"][marker] = (
                        'from hfp_mcp.phone_workflow_runner import report_main\nreport_main('
                        + repr(row["id"]) + ', ' + repr(endpoint) + ', ' + repr(attempt["id"]) + ')\n')
    if any(not isinstance(x, str) or not x for x in (sessions | jobs) - {None}):
        raise ValueError("Invalid native identity in HFP ledger")
    result["sessions"] = sorted(sessions - {None})
    result["job_ids"] = sorted(jobs - {None})
    return result


def add_path(plan, path, *, link=False):
    path = safe_path(path, allow_link=link)
    broad = {Path("/"), Path.home(), Path.home() / ".config"}
    if plan["home"] is not None:
        broad.add(Path(plan["home"]))
    if path in broad:
        raise ValueError(f"Refusing broad reset target: {path}")
    if identity(path) is not None:
        plan["paths"].append({"path": str(path), "identity": identity(path), "link": link})


def _state_children(plan):
    """Inventory the contents to discard, retaining only the control credential."""
    retained = plan["retained_state"]
    state = safe_path(retained["path"])
    current, expected = identity(state), retained["identity"]
    if (current is None) != (expected is None) or (current is not None and current[:3] != expected[:3]):
        raise ValueError("HFP state directory changed during reset; rerun preview")
    if current is None:
        return
    if not state.is_dir():
        raise ValueError("HFP state must be a dedicated directory")
    plan["paths"] = [item for item in plan["paths"] if not item.get("state_child")]
    for child in sorted(state.iterdir()):
        if child.name == "control.token":
            safe_path(child)
            if not child.is_file():
                raise ValueError("The retained control token must be a regular file")
            if str(child) not in plan["preserved"]:
                plan["preserved"].append(str(child))
        else:
            count = len(plan["paths"])
            add_path(plan, child, link=child.is_symlink())
            if len(plan["paths"]) > count:
                plan["paths"][-1]["state_child"] = True


def _cleanup_file(current, former):
    """Recognize former names only for guarded ownership cleanup, never runtime use."""
    for path in (current, former):
        safe_path(path)
        if path.exists() and not path.is_file():
            raise ValueError("HFP cleanup configuration must be a regular file")
    if current.exists() and former.exists() and current.read_bytes() != former.read_bytes():
        raise ValueError("Conflicting current and former HFP files require ownership review before cleanup")
    return current if current.exists() or not former.exists() else former


def _require_current_preservation(repo):
    """An old installation cannot carry its configuration across the clean boundary."""
    from setup import management, upgrades
    saved = management.read_state() or {}
    try:
        _, record = runtime.read_installation(repo)
    except ValueError:
        record = saved
        pending = record.get("operation") or {}
        operation_id = pending.get("id")
        if (record.get("repo") != str(repo) or pending.get("action") != "reset"
                or pending.get("keep_config") is not True or not isinstance(operation_id, str)
                or not operation_id or any(character.isspace() for character in operation_id)):
            raise ValueError("The clean-install boundary requires a full reset without --keep-config") from None
    runtime.require_current_installation(record)
    manifest = upgrades.local_manifest(repo)
    level = upgrades.level_of(record, manifest)
    if "installation_epoch" in saved:
        runtime.require_current_installation(saved)
    committed = (upgrades.level_of(saved, manifest)
                 if "migration_level" in saved or "migration_digest" in saved else 0)
    if saved.get("upgrade") or committed != level:
        raise ValueError("Resolve the unfinished upgrade or mismatched migration receipts before retaining settings.")
    if any(step["scope"] == "config" for step in manifest["steps"][level:]):
        raise ValueError("Run hfp-mcp update to migrate settings before a reset with --keep-config.")


def discover(repo, home, *, keep_config=False):
    repo = safe_path(repo)
    home = safe_path(home) if home is not None else None
    if not (repo / "pyproject.toml").is_file() or 'name = "hfp-mcp"' not in (repo / "pyproject.toml").read_text():
        raise ValueError("Run reset from the HFP source checkout")
    if home is not None and not (home / "config.yaml").is_file():
        raise ValueError("Choose an existing Hermes home with --hermes-home")
    if keep_config:
        _require_current_preservation(repo)
    config_root = Path.home() / ".config"
    state_root = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    runtime_root = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    plan = {"repo": str(repo), "home": str(home) if home is not None else None, "profiles": [],
            "paths": [], "env_files": [], "keep_config": keep_config, "preserved": []}
    homes = [home] if home is not None else []
    if home is not None and (home / "profiles").exists():
        safe_path(home / "profiles")
        homes += [p for p in sorted((home / "profiles").iterdir()) if not p.name.startswith(".")
                  and ((p / "hfp-phone").exists() or any((p / "plugins" / name).exists() for name in PLUGIN_NAMES)
                       or any((p / "plugins").glob("hfp-phone.backup-*")))]
    former_env = config_root / "hfp-mcp.env"
    former_config = config_root / "hfp-mcp/config.yaml"
    current_env, current_config = canonical_environment_path(), canonical_routing_path()
    service_env = _cleanup_file(current_env, former_env)
    expected_config = _cleanup_file(current_config, former_config)
    standard_envs, standard_configs = {current_env, former_env}, {current_config, former_config}
    if former_env.exists() and not env_values(former_env) and any(
            line.strip() and not line.lstrip().startswith("#") for line in former_env.read_text().splitlines()):
        raise ValueError("Cannot prove ownership of the former HFP environment; review it before cleanup")
    if os.environ.get("HFP_MCP_ENV_FILE"):
        service_env = Path(os.environ["HFP_MCP_ENV_FILE"]).expanduser()
    if service_env not in standard_envs:
        raise ValueError("Custom HFP_MCP_ENV_FILE requires manual ownership review; reset supports the standard layout")
    daemon_values = env_values(service_env)
    selected_configs = [Path(value).expanduser() for value in (
        daemon_values.get("HFP_MCP_CONFIG"), os.environ.get("HFP_MCP_CONFIG")) if value]
    if any(path not in standard_configs for path in selected_configs):
        raise ValueError("Custom/shared phone YAML requires manual ownership review; reset supports the standard routing layout")
    if len(set(selected_configs)) > 1:
        raise ValueError("Conflicting daemon and Hermes routing selections require review before cleanup")
    if selected_configs:
        expected_config = selected_configs[0]
    if keep_config and (service_env != current_env or expected_config != current_config
                        or former_env.exists() or former_config.exists()):
        raise ValueError("Former HFP configuration requires a full reset without --keep-config")
    configured_states = [daemon_values, os.environ]
    for profile in homes:
        safe_path(profile)
        safe_path(profile / "config.yaml")
        info = profile_inventory(profile)
        plan["profiles"].append(info)
        env_file = profile / ".env"
        values = env_values(env_file)
        configured_states.append(values)
        for selected in (values.get("HFP_MCP_CONFIG"), daemon_values.get("HFP_MCP_CONFIG"), os.environ.get("HFP_MCP_CONFIG")):
            if selected and Path(selected).expanduser() not in standard_configs:
                raise ValueError("Custom/shared phone YAML requires manual ownership review; reset supports the standard routing layout")
            if selected and Path(selected).expanduser() != expected_config:
                raise ValueError("Conflicting daemon and Hermes routing selections require review before cleanup")
        plan["env_files"].append({"path": str(env_file), "identity": identity(env_file)})
        for relative in ("hfp-phone", "hfp-phone-backups"):
            add_path(plan, profile / relative)
        skill = profile / "skills/communications/phone-call-operations"
        if skill.exists():
            source = safe_path(skill / "SKILL.md").read_text()
            if "hfp_phone" not in source and "hfp-mcp" not in source:
                raise ValueError("Cannot prove ownership of old phone operations skill")
            add_path(plan, skill)
    # Reject custom state outside the dedicated HFP trees rather than guess its ownership.
    allowed = {"HFP_MCP_DATABASE": state_root / "hfp-mcp/calls.db",
               "HFP_MCP_TOKEN_FILE": state_root / "hfp-mcp/control.token",
               "HFP_MCP_STATE_FILE": runtime_root / "hfp-mcp/state.json"}
    for values in configured_states:
        for key, expected in allowed.items():
            if values.get(key) and Path(values[key]).expanduser() != expected:
                raise ValueError("Custom HFP state path requires manual ownership review")
    for info in plan["profiles"]:
        info["allowed_state"] = {key: str(value) for key, value in allowed.items()}
        info["routing_path"] = str(expected_config)
    if keep_config:
        # Configuration may contain operator-supplied credential files as well
        # as routing. Keep that dedicated tree, but discard the known retained
        # profile snapshots created by a previous uninstall.
        path = safe_path(config_root / "hfp-mcp")
        if path.exists():
            plan["preserved"].append(str(path))
        add_path(plan, config_root / "hfp-mcp/retained-profiles")
        state = safe_path(state_root / "hfp-mcp")
        plan["retained_state"] = {"path": str(state), "identity": identity(state)}
        _state_children(plan)
        add_path(plan, runtime_root / "hfp-mcp")
    else:
        for path in (config_root / "hfp-mcp", former_env, state_root / "hfp-mcp", runtime_root / "hfp-mcp"):
            add_path(plan, path)
    unit = config_root / "systemd/user/hfp-mcp.service"
    plan["unit"] = str(unit)
    if unit.exists():
        safe_path(unit)
        text = unit.read_text()
        if str(repo / ".venv/bin/hfp-mcp-server") not in text:
            raise ValueError("HFP service belongs to a different checkout; run reset from that checkout")
        add_path(plan, unit)
    add_path(plan, config_root / "systemd/user/hfp-mcp.service.d")
    dropin = config_root / "systemd/user/hermes-gateway.service.d/20-hfp-phone.conf"
    if dropin.exists():
        if "hfp-mcp" not in safe_path(dropin).read_text():
            raise ValueError("Cannot prove ownership of legacy service drop-in")
        add_path(plan, dropin)
    alias = repo / ".venv"
    if alias.is_symlink():
        safe_path(alias, allow_link=True)
        target = alias.resolve()
        if target.parent != repo or not target.name.startswith(".venv-"):
            raise ValueError("Refusing daemon environment link outside this checkout")
        if target.exists():
            record = safe_path(target / runtime.RECORD)
            metadata = json.loads(record.read_text()) if record.is_file() else {}
            if metadata.get("format") != 1 or metadata.get("extras") not in (["daemon"], ["daemon", "gemini-live"]):
                raise ValueError("Cannot prove selected daemon environment belongs to HFP")
        add_path(plan, alias, link=True)
    elif alias.exists():
        safe_path(alias)
        metadata = list(alias.glob("lib/python*/site-packages/hfp_mcp-*.dist-info/METADATA"))
        installed = any("Name: hfp-mcp\n" in p.read_text() for p in metadata)
        service_proof = unit.exists() and (alias / "bin/hfp-mcp-server").is_file()
        if not (alias / "pyvenv.cfg").is_file() or not (installed or service_proof):
            raise ValueError("Cannot prove legacy .venv belongs to HFP")
        add_path(plan, alias)
    for candidate in sorted(repo.glob(".venv-*")):
        if not candidate.is_dir() or candidate.is_symlink():
            continue
        record = candidate / runtime.RECORD
        if record.is_file():
            metadata = json.loads(safe_path(record).read_text())
            if metadata.get("format") == 1 and metadata.get("extras") in (["daemon"], ["daemon", "gemini-live"]):
                add_path(plan, candidate)
    plan["daemon_values"] = daemon_values
    return plan


def managed(launcher, home, action, payload):
    env = {**os.environ, "HERMES_HOME": str(home), "HERMES_DISABLE_LAZY_INSTALLS": "1",
           "PYTHONDONTWRITEBYTECODE": "1"}
    with tempfile.TemporaryDirectory(prefix="hfp-reset-") as directory:
        path = Path(directory) / "request.json"
        path.write_text(json.dumps(payload))
        path.chmod(0o600)
        command = managed_script_command(launcher, Path(__file__).resolve(),
                                         ["--managed-action", action, "--payload", str(path)], env=env)
        result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=300)
        if result.returncode:
            raise ValueError(f"Hermes reset {action} refused or failed (exit {result.returncode}); HFP ledgers were retained. "
                             "Finish native work and check the managed runtime before retrying")
        # Native plugin removal may write informational output; our final line is the envelope.
        return json.loads(result.stdout.strip().splitlines()[-1])


def yaml_mapping(path):
    import yaml
    class UniqueLoader(yaml.SafeLoader):
        pass
    def mapping(loader, node, deep=False):
        loader.flatten_mapping(node)
        result = {}
        for key_node, value_node in node.value:
            key = loader.construct_object(key_node, deep=deep)
            if not isinstance(key, (str, int, float, bool, type(None))) or key in result:
                raise ValueError("Duplicate or invalid shared configuration key")
            result[key] = loader.construct_object(value_node, deep=deep)
        return result
    UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, mapping)
    try:
        value = yaml.load(path.read_text(), Loader=UniqueLoader)
    except (yaml.YAMLError, UnicodeError):
        raise ValueError(f"Cannot safely parse shared configuration: {path}") from None
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"Shared configuration must be a mapping: {path}")
    return value


def native_inventory(info):
    """Managed child: validate shared configuration and exact native ownership."""
    home = safe_path(info["home"])
    config = yaml_mapping(home / "config.yaml")
    if info.get("routing_path"):
        routing = safe_path(info["routing_path"])
        if routing.exists():
            try:
                raw = yaml_mapping(routing)
            except ValueError:
                # This dedicated HFP file can be discarded even if its old syntax is invalid.
                raw = {}
            fields = {"HFP_MCP_DATABASE": ("privacy", "database_file"),
                      "HFP_MCP_TOKEN_FILE": ("server", "token_file"),
                      "HFP_MCP_STATE_FILE": ("server", "state_file")}
            for key, (section, field) in fields.items():
                part = raw.get(section)
                if isinstance(part, dict) and part.get(field):
                    if not isinstance(part[field], str) or Path(part[field]).expanduser() != Path(info["allowed_state"][key]):
                        raise ValueError("Custom HFP YAML state path requires manual ownership review")
    for key in ("mcp_servers", "platform_toolsets"):
        if key in config and not isinstance(config[key], dict):
            raise ValueError("Unsupported shared Hermes configuration")
    plugins = []
    plugin_root = home / "plugins"
    if plugin_root.exists():
        safe_path(plugin_root)
        for path in sorted(plugin_root.iterdir()):
            if path.name in PLUGIN_NAMES or path.name.startswith("hfp-phone.backup-"):
                safe_path(path)
                manifest = safe_path(path / "plugin.yaml")
                if yaml_mapping(manifest).get("name") not in PLUGIN_NAMES:
                    raise ValueError("Cannot prove installed phone plugin identity")
                plugins.append(path.name)
    # Raw read avoids native list_jobs' execution-store initialization during --check.
    jobs_path = home / "cron/jobs.json"
    jobs = []
    if jobs_path.exists():
        value = json.loads(safe_path(jobs_path).read_text())
        jobs = value if isinstance(value, list) else value["jobs"]
    expected = dict(info["scripts"])
    owned = []
    for job in jobs:
        linked = job["id"] in info["job_ids"]
        generated = job.get("script") in expected
        if not linked and not generated:
            continue
        marker = job.get("script")
        if not isinstance(marker, str) or Path(marker).name != marker or not job.get("no_agent"):
            raise ValueError("Linked native job ownership is ambiguous")
        script = safe_path(home / "scripts" / marker)
        if generated:
            if script.exists() and script.read_text() != expected[marker]:
                raise ValueError("Generated phone script identity changed")
        elif not re.fullmatch(r"hfp-message-[a-f0-9]{64}\.py", marker):
            raise ValueError("Linked native job is not a generated HFP runner")
        else:
            # Legacy message-only reminders are owned by exact ledger linkage plus a
            # literal print-only runner; never execute a script to classify it.
            import ast
            if script.exists():
                tree = ast.parse(script.read_text())
                body, function = tree.body, "print"
                if len(body) == 2 and isinstance(body[0], ast.ImportFrom):
                    imported = body[0]
                    if (imported.module != "hfp_mcp.phone_workflow_runner" or imported.level
                            or len(imported.names) != 1 or imported.names[0].name != "message_main"
                            or imported.names[0].asname is not None):
                        raise ValueError("Linked reminder script identity changed")
                    body, function = body[1:], "message_main"
                if (len(body) != 1 or not isinstance(body[0], ast.Expr)
                        or not isinstance(body[0].value, ast.Call)):
                    raise ValueError("Linked reminder script identity changed")
                call = body[0].value
                if (not isinstance(call.func, ast.Name) or call.func.id != function or call.keywords
                        or len(call.args) != 1 or not isinstance(call.args[0], ast.Constant)
                        or not isinstance(call.args[0].value, str) or not call.args[0].value.startswith("Reminder: ")):
                    raise ValueError("Linked reminder script identity changed")
                expected[marker] = script.read_text()
        if job.get("run_claim") or job.get("fire_claim") or job.get("state") in {"running", "firing"}:
            raise ValueError("Native phone job is active or unresolved")
        owned.append({"id": job["id"], "script": marker})
    execution_path = home / "cron/executions.db"
    if execution_path.exists():
        with readonly_db(execution_path) as db:
            for job_id in {j["id"] for j in owned} | set(info["job_ids"]):
                rows = db.execute("SELECT status FROM executions WHERE job_id=? AND status IN ('claimed','running','unknown')", (job_id,)).fetchall()
                if rows:
                    raise ValueError("Native phone execution is active or unresolved")
    scripts = []
    for marker, content in expected.items():
        path = safe_path(home / "scripts" / marker)
        if path.exists():
            if path.read_text() != content:
                raise ValueError("Generated phone script identity changed")
            scripts.append({"path": str(path), "identity": identity(path)})
    foreground = _foreground_inventory(home, info.get("foreground_sessions", []))
    if foreground:
        info = {**info, "foreground_sessions": foreground,
                "sessions": sorted(set(info["sessions"]) | set(foreground))}
    return {**info, "plugins": plugins, "jobs": owned, "script_paths": scripts}


def _foreground_inventory(home, sessions):
    """Include every native child, even before its first authorization hook."""
    if not sessions:
        return []
    from hermes_constants import set_hermes_home_override, reset_hermes_home_override
    from persistence_assembly import open_persistence_reader, profile_scope, store_exists
    from persistence.conversation.sessions import SessionWindow
    token = set_hermes_home_override(home)
    try:
        scope = profile_scope(home=home)
        if store_exists(scope):
            with open_persistence_reader(home) as db:
                # One typed read includes hidden, archived and fork rows. The
                # continuation-only descendants API omits several child kinds.
                parents = {entry.session.session_id: entry.session.parent_session_id for entry in
                           db.sessions.search_sessions(window=SessionWindow(limit=None))}
                owned = set(sessions)
                children = {}
                for child, parent in parents.items():
                    children.setdefault(parent, []).append(child)
                pending = list(owned)
                while pending:
                    for child in children.get(pending.pop(), []):
                        if child not in owned:
                            owned.add(child)
                            pending.append(child)
                sessions = sorted(owned)
                if any(db.admissions.list(session_id=session, pending_only=True) for session in sessions):
                    raise ValueError("Native foreground phone execution is active or unresolved")
        return sorted(sessions)
    finally:
        reset_hermes_home_override(token)


def native_cleanup(info):
    from cron import jobs
    from hermes_constants import set_hermes_home_override, reset_hermes_home_override
    from persistence_assembly import open_persistence, profile_scope, store_exists
    from gateway.session_ingress_media import native_inputs_root
    from session_retention import after_sessions_removed
    from gateway.status import live_gateway_pid_for_home

    home = Path(info["home"])
    if live_gateway_pid_for_home(home) is not None:
        raise ValueError("Hermes gateway is still running; native cleanup refused")
    fresh = native_inventory(info)
    if (fresh["jobs"] != info["jobs"] or fresh["script_paths"] != info["script_paths"]
            or fresh["sessions"] != info["sessions"]):
        raise ValueError("Native ownership changed; rerun reset preview")
    token = set_hermes_home_override(home)
    try:
        with jobs.use_cron_store(home):
            for job in info["jobs"]:
                with jobs._fire_job_lock(job["id"]) as acquired:
                    if not acquired:
                        raise ValueError("Native firing fence is unavailable")
                    current = jobs.get_job(job["id"])
                    if current is None:
                        continue
                    if current.get("script") != job["script"] or current.get("run_claim") or current.get("fire_claim"):
                        raise ValueError("Native job changed or is active")
                    # Read again under the same fence before remove_job, which otherwise cancels live work.
                    native_inventory(info)
                    if not jobs.remove_job(job["id"]):
                        raise ValueError("Native job removal was not confirmed")
        scope = profile_scope(home=home)
        if info["sessions"] and store_exists(scope):
            with open_persistence(scope) as db:
                _persist_foreground_cleanup(home, info.get("foreground_sessions", []), db)
                for root in info["sessions"]:
                    if db.sessions.get(root) is None:
                        continue
                    removed = db.sessions.delete(root, refuse_guarded=True, include_compression_chain=True,
                                                 media_root=str(native_inputs_root()))
                    after_sessions_removed(db, scope.profile_dir, removed, reason="delete", primary=root,
                                           sessions_dir=scope.profile_dir / "sessions")
        for item in info["script_paths"]:
            remove_path(item)
    finally:
        reset_hermes_home_override(token)
    return {"ok": True}


def _persist_foreground_cleanup(home, sessions, native):
    """Keep proven ownership if a later guarded delete fails after orphaning."""
    if not sessions:
        return
    path = safe_path(home / "hfp-phone/callers.sqlite3")
    with sqlite3.connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        roots = {row[0] for row in db.execute("SELECT root_id FROM foreground_requests")}
        known = dict(db.execute("SELECT session_id,root_id FROM foreground_members"))
        for session in sessions:
            current, seen = session, set()
            while current not in roots and current not in known:
                if not current or current in seen:
                    raise ValueError("Foreground native ownership changed before cleanup")
                seen.add(current)
                row = native.sessions.get(current)
                current = row.parent_session_id if row is not None else None
            root = current if current in roots else known[current]
            if root not in roots:
                raise ValueError("Foreground native ownership changed before cleanup")
            db.execute("INSERT OR IGNORE INTO foreground_members(session_id,root_id) VALUES (?,?)", (session, root))
            known[session] = root


def strip_env(path):
    if not path.exists():
        return
    safe_path(path)
    env_values(path)  # Refuse multiline assignments before editing a shared file.
    original = path.read_text()
    updated = "".join(line for line in original.splitlines(keepends=True)
                      if not re.match(r"^\s*(?:export\s+)?HFP_[A-Za-z_0-9]*\s*=", line))
    if updated != original:
        atomic_text(path, updated)


def atomic_text(path, content):
    fd, temporary = tempfile.mkstemp(prefix=".hfp-reset-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(content)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def native_remove_plugins(info):
    import yaml
    from hermes_cli.plugins_cmd_remove import dashboard_remove_user_plugin
    for name in info["plugins"]:
        if not dashboard_remove_user_plugin(name).get("ok"):
            raise ValueError("Native plugin removal failed")
    path = Path(info["home"]) / "config.yaml"
    config = yaml_mapping(path)
    plugins = config.get("plugins", {})
    if not isinstance(plugins, dict):
        raise ValueError("Unsupported shared plugin configuration")
    for key in ("enabled", "disabled"):
        if key in plugins:
            if not isinstance(plugins[key], list):
                raise ValueError("Unsupported shared plugin selection")
            plugins[key] = [name for name in plugins[key] if name not in PLUGIN_NAMES]
    entries = plugins.get("entries", {})
    if not isinstance(entries, dict):
        raise ValueError("Unsupported shared plugin entries")
    for name in PLUGIN_NAMES:
        entries.pop(name, None)
    # Native removal clears its own selection/grants. Remove only obsolete HFP registrations.
    for key in ("mcp_servers",):
        for name in ("hfp-phone", "hfp-mcp", "hfp_phone", "hfp_caller"):
            config.get(key, {}).pop(name, None)
    for values in config.get("platform_toolsets", {}).values():
        if isinstance(values, list):
            values[:] = [x for x in values if x not in TOOLSETS]
    known = config.get("known_plugin_toolsets")
    if isinstance(known, list):
        config["known_plugin_toolsets"] = [x for x in known if x not in TOOLSETS]
    elif isinstance(known, dict):
        for name in TOOLSETS:
            known.pop(name, None)
    if config != yaml_mapping(path):
        atomic_text(path, yaml.safe_dump(config, sort_keys=False))
    return {"ok": True}


def daemon_base(values):
    base = values.get("HFP_MCP_DAEMON_URL", "http://127.0.0.1:" + values.get("HFP_MCP_PORT", "8000")).rstrip("/").removesuffix("/mcp")
    parsed = urlsplit(base)
    if (parsed.scheme not in {"http", "https"} or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment or parsed.path):
        raise ValueError("Cannot safely check the local daemon; use its supported loopback URL")
    return base


def daemon_absent(values):
    parsed = urlsplit(daemon_base(values))
    try:
        connection = socket.create_connection((parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)), timeout=3)
    except ConnectionRefusedError:
        return
    except OSError:
        raise ValueError("Cannot confirm the local daemon has stopped") from None
    connection.close()
    raise ValueError("A local daemon/listener is running outside the stopped HFP service; stop it before reset")


def daemon_idle(values):
    base = daemon_base(values)
    token = values.get("HFP_MCP_BEARER_TOKEN")
    if not token:
        path = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "hfp-mcp/control.token"
        token = safe_path(path).read_text().strip()
    try:
        def read(route):
            with urlopen(Request(base + route, headers={"Authorization": "Bearer " + token}), timeout=5) as response:
                return json.load(response)
        state, phone = read("/v1/state"), read("/v1/phone")
        if (state.get("call", {}).get("state") != "idle"
                or (phone.get("enabled") and phone.get("state") != "idle")
                or any(x.get("status") == "firing" for x in phone.get("scheduled_callbacks", []))):
            raise ValueError("Finish active calls and phone workers before resetting")
    except (OSError, ValueError) as exc:
        raise ValueError("Daemon activity is not confirmed idle; finish calls/check local daemon health before resetting") from None


def remove_path(item):
    path = safe_path(item["path"], allow_link=item.get("link", False))
    current = identity(path)
    if current is None:
        return
    # Directory mtimes legitimately change when stopped processes flush stores.
    expected = item["identity"]
    if current[:3] != expected[:3] or (not stat.S_ISDIR(current[2]) and current != expected):
        raise ValueError(f"Reset target changed: {path}; rerun preview")
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()


def perform_reset(repo, home, launcher, *, apply=False, keep_config=False, _lock_held=False, _before_cleanup=None):
    plan = discover(repo, home, keep_config=keep_config)
    for i, info in enumerate(plan["profiles"]):
        plan["profiles"][i] = managed(launcher, info["home"], "inventory", info)
    if any(info["active"] for info in plan["profiles"]):
        raise ValueError("Phone tasks/workflows remain active; finish them before resetting")
    daemon_active = runtime.service_state(runtime.DAEMON_UNIT)
    if daemon_active:
        daemon_idle(plan["daemon_values"])
    else:
        daemon_absent(plan["daemon_values"])
    print("HFP reset APPLY" if apply else "HFP reset PREVIEW (no HFP data or service changes)", flush=True)
    for item in plan["paths"]:
        print("Remove:", item["path"], flush=True)
    for path in plan["preserved"]:
        print("Keep:", path, flush=True)
    for info in plan["profiles"]:
        print(f"Profile: {info['home']}; {len(info['jobs'])} native jobs; {len(info['sessions'])} recorded session roots; "
              f"{len(info['script_paths'])} generated scripts; plugins: {', '.join(info['plugins']) or 'none'}", flush=True)
    print(("Keep existing environment, routing and credentials; remove HFP history/state and registrations."
           if keep_config else "Remove HFP-only assignments/registrations; preserve shared Hermes data and Bluetooth pairing."), flush=True)
    if not apply:
        print("Run again with --apply to permanently discard these HFP files and records.")
        return plan
    with nullcontext() if _lock_held else runtime.update_lock(Path(repo)):
        for item in plan["paths"]:
            if item.get("state_child"):
                # SQLite may checkpoint or remove sidecars at daemon shutdown.
                # Reinventory only this proven dedicated directory once stopped.
                continue
            safe_path(item["path"], allow_link=item["link"])
            current, expected = identity(Path(item["path"])), item["identity"]
            if current is None or (current[:3] != expected[:3] if stat.S_ISDIR(expected[2]) else current != expected):
                raise ValueError("Installation changed during preview; rerun reset")
        for info in plan["profiles"]:
            env = {**os.environ, "HERMES_HOME": info["home"], "HERMES_DISABLE_LAZY_INSTALLS": "1"}
            # Native stop refuses active work. Never pass --yes/--interrupt.
            runtime.run([launcher, "gateway", "stop"], env=env, timeout=120)
        if daemon_active:
            daemon_idle(plan["daemon_values"])
        if daemon_active or Path(plan["unit"]).exists():
            runtime.systemctl("disable", runtime.DAEMON_UNIT)
            runtime.systemctl("stop", runtime.DAEMON_UNIT)
        if runtime.service_state(runtime.DAEMON_UNIT):
            raise ValueError("HFP service is still running; cleanup refused")
        daemon_absent(plan["daemon_values"])
        if keep_config:
            _state_children(plan)
        if _before_cleanup is not None:
            _before_cleanup()
        # Repeat ledger discovery after shutdown to catch last-moment admissions.
        for info in plan["profiles"]:
            fresh = managed(launcher, info["home"], "inventory", profile_inventory(Path(info["home"])))
            if fresh["active"] or any(fresh[k] != info[k] for k in ("sessions", "job_ids", "scripts")):
                raise ValueError("Phone work changed during shutdown; services remain stopped; rerun reset")
            from setup import hermes_patch
            hermes_patch.remove(repo, info["home"], launcher)
        # Refuse overlapping core edits before deleting any profile's history.
        for info in plan["profiles"]:
            managed(launcher, info["home"], "cleanup", info)
        # Last native phase: removing plugin dependencies can invalidate the current managed runtime.
        for info in plan["profiles"]:
            managed(launcher, info["home"], "remove-plugins", info)
        for item in plan["env_files"]:
            path = Path(item["path"])
            if identity(path) != item["identity"]:
                raise ValueError("Shared environment changed; HFP ledgers retained; rerun reset")
            if not keep_config:
                strip_env(path)
        # Keep ownership ledgers until native cleanup/plugin removal have all succeeded.
        for item in plan["paths"]:
            remove_path(item)
        runtime.run(["systemctl", "--user", "daemon-reload"], timeout=30)
    print("HFP reset complete. Services remain stopped. Run the combined installer, then configure credentials and routes.")
    return plan


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hermes-home", type=Path, default=Path(os.environ.get("HERMES_HOME", "~/.hermes")).expanduser())
    parser.add_argument("--hermes", default="hermes")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--check", action="store_true", help="Preview only (the default)")
    action.add_argument("--apply", action="store_true", help="Permanently discard HFP-owned data and installation")
    parser.add_argument("--keep-config", action="store_true", help="Preserve existing environment, routing and credentials")
    parser.add_argument("--managed-action", choices=["inventory", "cleanup", "remove-plugins"], help=argparse.SUPPRESS)
    parser.add_argument("--payload", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        if args.managed_action:
            payload = json.loads(args.payload.read_text())
            handlers = {"inventory": native_inventory, "cleanup": native_cleanup, "remove-plugins": native_remove_plugins}
            print(json.dumps(handlers[args.managed_action](payload)))
            return
        if os.geteuid() == 0:
            parser.error("Run reset as the service user, without sudo")
        repo = Path(__file__).resolve().parents[1]
        from setup.lifecycle import perform
        perform(repo, "reset", check=not args.apply, keep_config=args.keep_config,
                home=args.hermes_home, launcher=args.hermes)
    except ValueError as exc:
        parser.exit(1, f"Reset refused: {exc}. No automatic rollback/replay was attempted.\n")
    except (OSError, KeyError, TypeError, SyntaxError, sqlite3.Error, subprocess.SubprocessError):
        # Never echo raw YAML/JSON, tokens, database contents or native exception messages.
        parser.exit(1, "Reset refused or failed; no automatic rollback/replay was attempted. "
                    "Check paths, ownership, idle services and the managed Hermes runtime, then rerun --check.\n")


if __name__ == "__main__":
    main()
