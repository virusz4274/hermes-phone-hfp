"""Run local, reviewed upgrade steps only while the installation is fenced."""
from __future__ import annotations

import ast
from contextlib import closing
from dataclasses import dataclass, replace
import hashlib
import os
from pathlib import Path
import runpy
import sqlite3
import uuid

from setup import management, reset, runtime, upgrades
from setup.config_paths import canonical_environment_path, canonical_routing_path, environment_path, routing_path


@dataclass(frozen=True)
class Context:
    state_dir: Path
    environment: Path
    routing: Path
    profiles: tuple[Path, ...]
    profile: Path | None = None

    @staticmethod
    def atomic_text(path, text):
        management._atomic_text(path, text)

    @staticmethod
    def transaction(path, change):
        """Only modify an existing owned store. The callback must not commit."""
        path = reset.safe_path(path)
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
            try:
                db.execute("BEGIN IMMEDIATE")
                change(db)
                db.commit()
            except BaseException:
                db.rollback()
                raise

    def backup_paths(self):
        paths = [self.environment.parent, self.state_dir]
        for home in self.profiles:
            paths.extend(home / name for name in (
                ".env", "config.yaml", "hfp-phone", "plugins/hfp-phone",
                "plugins/.install-metadata.json", "state.db", "state.db-wal", "state.db-journal", "cron",
            ))
            for pattern in ("hfp-phone-*.py", "hfp-reminder-*.py", "hfp-message-*.py"):
                paths.extend((home / "scripts").glob(pattern))
        return sorted(reset.safe_path(path) for path in paths if reset.safe_path(path).exists())


def inventory(repo, record):
    # Reuse the ownership checks for custom paths, database locations and profiles.
    # Read-only discovery copies SQLite + WAL and never opens a writer store.
    home = record.get("hermes_home")
    plan = reset.discover(repo, Path(home) if home else None)
    if (environment_path() != canonical_environment_path() or routing_path() != canonical_routing_path()
            or (Path.home() / ".config/hfp-mcp.env").exists()
            or (canonical_environment_path().parent / "config.yaml").exists()
            or Path(plan["daemon_values"].get("HFP_MCP_CONFIG", canonical_routing_path())).expanduser()
            != canonical_routing_path()):
        raise ValueError("Nonstandard HFP paths require manual review before migrating.")
    root = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    return Context(reset.safe_path(root / "hfp-mcp"), reset.safe_path(canonical_environment_path()),
                   reset.safe_path(canonical_routing_path()),
                   tuple(Path(p["home"]) for p in plan["profiles"]))


def require_quiet(context, record):
    from setup import lifecycle
    if runtime.service_state(runtime.DAEMON_UNIT):
        raise ValueError("Daemon restarted while preparing migration. Stop it and retry.")
    reset.daemon_absent(reset.env_values(context.environment))
    for home in context.profiles:
        if lifecycle.gateway_running(home, record["hermes_launcher"]):
            raise ValueError("A Hermes gateway restarted while preparing migration. Stop it and retry.")


def snapshot(context):
    """Fingerprint the backup set without retaining any of its contents."""
    digest = hashlib.sha256()
    paths = context.backup_paths()

    def visit(path):
        path = reset.safe_path(path)
        before = reset.identity(path)
        digest.update(os.fsencode(path) + b"\0")
        if path.is_dir():
            for child in sorted(path.iterdir()):
                visit(child)
        elif path.is_file():
            with path.open("rb") as stream:
                digest.update(hashlib.file_digest(stream, "sha256").digest())
        else:
            raise ValueError("Unexpected file type in backup set. Inspect the affected data.")
        if before != reset.identity(path):
            raise ValueError("Saved data changed while preparing the backup. Stop other writers and retry.")

    for path in paths:
        visit(path)
    return {"backup_paths": list(map(str, paths)), "fingerprint": digest.hexdigest()}


def _handler_path(repo, step):
    path = Path(repo) / "setup/migrations" / (step["handler"] + ".py")
    if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
        raise ValueError(f"Missing migration handler {step['id']}. Restore the complete source.")
    try:
        functions = {node.name for node in ast.parse(path.read_bytes()).body if isinstance(node, ast.FunctionDef)}
    except (SyntaxError, ValueError):
        raise ValueError(f"Invalid handler for migration {step['id']}") from None
    if "verify" not in functions or (step["kind"] == "automatic" and "apply" not in functions):
        raise ValueError(f"Incomplete handler for migration {step['id']}")
    return path


def _load(path, step):
    try:
        module = runpy.run_path(str(path))
    except Exception:
        raise ValueError(f"Cannot load migration {step['id']}. Restore the complete source.") from None
    if not callable(module.get("verify")) or (step["kind"] == "automatic" and not callable(module.get("apply"))):
        raise ValueError(f"Invalid handler for migration {step['id']}")
    return module


def _targets(context, step):
    if step["scope"] == "profile":
        for index, home in enumerate(context.profiles):
            yield f"{step['id']}:{index}", replace(context, profile=home)
    else:
        yield str(step["id"]), context


def _verified(handler, context, step):
    try:
        result = handler["verify"](context)
        if type(result) is bool:
            return result
    except Exception:
        pass
    raise ValueError(f"Could not verify migration {step['id']}. Inspect local prerequisites and retry.") from None


def prepare(repo, record, manifest, report, pending):
    """Inspect every manual prerequisite up front, including ones after automatic steps."""
    steps = manifest["steps"][report["from_level"]:]
    context = inventory(repo, record) if steps else None
    targets = [(key, step["kind"]) for step in steps for key, _ in _targets(context, step)]
    automatic = any(kind == "automatic" for _, kind in targets)
    completed = (pending or {}).get("completed", [])
    if pending:
        phase = pending["phase"]
        keys = [key for key, _ in targets]
        if (not isinstance(completed, list) or completed != keys[:len(completed)]
                or (phase in ("preparing", "backup") and completed)
                or (phase == "publishing" and completed != keys)
                or (phase == "backup" and not automatic)
                or (phase in ("migrating", "publishing") and automatic
                    and (not pending.get("window") or not pending.get("fingerprint")))):
            raise ValueError("Inconsistent migration progress. Restore the original upgrade journal.")
    handlers = []
    for step in steps:
        path = _handler_path(repo, step)
        if step["kind"] == "manual":
            handler = _load(path, step)
            for key, target in _targets(context, step):
                if key not in completed and not _verified(handler, target, step):
                    raise upgrades.Blocked("manual", step["summary"], step["instructions"],
                                           steps=report["steps"], migration_id=step["id"])
        handlers.append((step, path))
    if report["state"] == "backup_required" and not automatic:
        report.update(state="ready", next_action="Run hfp-mcp update.")
    return context, handlers


def start_window(context, record, report, candidate):
    state = management.read_state()
    pending = state["upgrade"]
    # Invalidate any older confirmation before reading the files. Even a
    # failed inventory after shutdown must leave a cancellable pause.
    pending["phase"] = "backup"
    pending["candidate"] = candidate.name
    pending["candidate_digest"] = hashlib.sha256((candidate / runtime.RECORD).read_bytes()).hexdigest()
    for key in ("window", "fingerprint", "backup_paths"):
        pending.pop(key, None)
    state["operation"]["phase"] = "awaiting-backup"
    management.write_state(state)
    pending.update(window=uuid.uuid4().hex, **snapshot(context))
    require_quiet(context, record)
    management.write_state(state)
    return upgrades.waiting_report(pending, report)


def confirm(context, pending, token):
    if not token or pending.get("phase") != "backup" or pending.get("window") != token:
        raise ValueError("No matching backup window. Run hfp-mcp update --check for the current action.")
    if snapshot(context)["fingerprint"] != pending["fingerprint"]:
        raise upgrades.Blocked("backup_changed", "The saved data changed during backup.",
                               "Run hfp-mcp update --prepare-backup again and make a new backup.")


def execute(context, handlers, *, backup_confirmed=None):
    state = management.read_state()
    if not state["admissions_closed"]:
        raise ValueError("Admission must be closed for migration")
    pending = state["upgrade"]
    if pending["phase"] == "backup":
        confirm(context, pending, backup_confirmed)
    elif pending["phase"] == "preparing" and any(
            step["kind"] == "automatic" and (step["scope"] != "profile" or context.profiles)
            for step, _ in handlers):
        raise ValueError("A confirmed backup is required before migrating saved data.")
    # Commit the point of no return before invoking a writer. A crash after a
    # DB commit but before the journal write is resolved by verify on retry.
    if pending["phase"] != "publishing":
        pending["phase"] = "migrating"
        state["operation"]["phase"] = "migrating"
        management.write_state(state)
        for step, path in handlers:
            handler = None
            for key, target in _targets(context, step):
                if key in pending["completed"]:
                    continue
                if handler is None:
                    handler = _load(path, step)
                if not _verified(handler, target, step):
                    if step["kind"] == "manual":
                        raise upgrades.Blocked("manual", step["summary"], step["instructions"])
                    try:
                        handler["apply"](target)
                    except Exception:
                        raise ValueError(f"Migration {step['id']} failed. Fix the cause and retry hfp-mcp update.") from None
                    if not _verified(handler, target, step):
                        raise ValueError(f"Migration {step['id']} failed verification. Retry hfp-mcp update.")
                pending["completed"].append(key)
                management.write_state(state)
        pending["phase"] = "publishing"
        state["operation"]["phase"] = "publishing"
        management.write_state(state)


def source_identity(repo):
    tools = runtime.identity_helpers()
    return {"digest": tools["content_digest"](repo),
            "head": tools["_git"](repo, "rev-parse", "HEAD") if (repo / ".git").exists() else None}


def pin(repo, record, manifest, report, context, *, keep_config, patch_hermes, python):
    return {"source": source_identity(repo), "target": upgrades.receipt(manifest),
            "from_level": report["from_level"], "home": record["hermes_home"],
            "launcher": record["hermes_launcher"], "extras": record["extras"],
            "paths": [str(context.state_dir), str(context.environment), str(context.routing)] if context else [],
            "profiles": ([str(home) for home in context.profiles] if context
                         else [record["hermes_home"]] if record["hermes_home"] else []),
            "keep_config": keep_config, "patch_hermes": patch_hermes, "python": python}


def check_pin(pending, expected):
    if pending is not None and any(pending.get(key) != value for key, value in expected.items()):
        raise upgrades.Blocked("interrupted", "Source, options or profiles changed during an unfinished update.",
                               "Restore the original checkout, profiles and update options before retrying.")
