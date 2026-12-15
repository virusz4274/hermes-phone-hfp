"""Rolling upgrade policy. Previews parse data only, never code from a remote tree."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

MANIFEST = Path("src/hfp_mcp/upgrades.json")


class Blocked(ValueError):
    """A redacted operator action that is safe to report in machine output."""

    def __init__(self, state, message, next_action, **details):
        self.report = dict(details, state=state, message=message, next_action=next_action)
        super().__init__(f"{message} {next_action}")


def _unique(items):
    if len(dict(items)) != len(items):
        raise ValueError("Duplicate upgrade registry key")
    return dict(items)


def parse_manifest(text):
    try:
        data = json.loads(text, object_pairs_hook=_unique)
    except (ValueError, TypeError, RecursionError):
        raise ValueError("Unreadable upgrade registry. Restore a complete, supported checkout.") from None
    if (not isinstance(data, dict) or data.keys() - {"format", "epoch", "steps", "reset_config_before"}
            or type(data.get("format")) is not int or data["format"] != 1
            or type(data.get("epoch")) is not int or data["epoch"] < 1
            or not isinstance(data.get("steps"), list)
            or type(data.get("reset_config_before", 0)) is not int
            or not 0 <= data.get("reset_config_before", 0) <= len(data["steps"])):
        raise ValueError("Unsupported upgrade registry. Check the source revision.")
    handlers = set()
    for number, step in enumerate(data["steps"], 1):
        if (not isinstance(step, dict)
                or step.keys() - {"id", "handler", "kind", "scope", "summary", "instructions"}
                or type(step.get("id")) is not int or step["id"] != number
                or step.get("kind") not in ("automatic", "manual")
                or step.get("scope") not in ("daemon", "profile", "config")
                or not isinstance(step.get("handler"), str)
                or not re.fullmatch("[a-z][a-z0-9_]*", step["handler"])
                or step["handler"] in handlers):
            raise ValueError(f"Invalid or out-of-order migration {number}")
        handlers.add(step["handler"])
        if step["kind"] == "manual" and not step.get("instructions"):
            raise ValueError(f"Migration {number} needs operator instructions")
        for value in (step.get("summary"), step.get("instructions", "OK")):
            if not isinstance(value, str) or not value.strip() or not value.isprintable() or len(value) > 500:
                raise ValueError(f"Invalid upgrade description at migration {number}")
    return data


def local_manifest(repo):
    from setup.runtime import INSTALLATION_EPOCH
    path = Path(repo) / MANIFEST
    if not path.is_file() or path.is_symlink():
        raise ValueError("Missing upgrade registry. Restore the complete source checkout.")
    manifest = parse_manifest(path.read_text(encoding="utf-8"))
    if manifest["epoch"] != INSTALLATION_EPOCH:
        raise ValueError("Installer and upgrade registry generations disagree. Restore the checkout.")
    return manifest


def receipt(manifest, level=None):
    """A level alone cannot distinguish two branches with conflicting migrations."""
    if level is None:
        level = len(manifest["steps"])
    steps = json.dumps(manifest["steps"][:level], separators=(",", ":"), sort_keys=True)
    return {"migration_level": level, "migration_digest": hashlib.sha256(steps.encode()).hexdigest()}


def level_of(record, manifest):
    # Only a pre-registry generation-1 installation may omit both fields.
    if ("migration_level" not in record and "migration_digest" not in record
            and record.get("installation_epoch") == 1):
        return 0
    level = record.get("migration_level")
    if type(level) is not int or level < 0:
        raise ValueError("Invalid migration receipt. Inspect the installation before retrying.")
    if level > len(manifest["steps"]):
        raise Blocked("downgrade", "Saved data needs a newer migration level.",
                      "Select the same or a newer compatible checkout. Do not reset.")
    if record.get("migration_digest") != receipt(manifest, level)["migration_digest"]:
        raise Blocked("incompatible", "The installed migration history differs from this branch.",
                      "Restore the branch containing the original migrations.")
    return level


def check_epoch(epoch, target):
    if epoch is not None and (type(epoch) is not int or epoch < 0):
        raise Blocked("incompatible", "Invalid installation generation.",
                      "Restore a valid installation record. Do not reset.")
    if type(epoch) is int and epoch > target:
        raise Blocked("downgrade", "This checkout predates the installed data generation.",
                      "Select a newer compatible checkout. Do not reset.")
    if type(epoch) is not int or epoch != target:
        raise Blocked("reset_required", "This breaking change requires a full HFP reset and clean installation. "
                      "This deletes HFP configuration, credentials, call history and scheduled work.",
                      "Back up first. Preview with hfp-mcp reset --check, then explicitly run reset --apply "
                      "without --keep-config and install again. No configuration or data was migrated.")


def plan(record, state, manifest, *, keep_config=False):
    """Assess the entire pending range before starting even the first step."""
    state = state or {}
    check_epoch(record.get("installation_epoch"), manifest["epoch"])
    current = level_of(record, manifest)
    pending = state.get("upgrade")
    if pending is not None and not isinstance(pending, dict):
        raise ValueError("Invalid unfinished upgrade. Inspect the management journal.")
    if "installation_epoch" in state:
        check_epoch(state["installation_epoch"], manifest["epoch"])
    committed = level_of(state, manifest) if "migration_level" in state or "migration_digest" in state else 0
    target = len(manifest["steps"])
    if pending is not None:
        if (pending.get("target") != receipt(manifest) or pending.get("from_level") != committed
                or current not in (committed, target)
                or pending.get("phase") not in ("preparing", "backup", "migrating", "publishing")):
            raise Blocked("interrupted", "An unfinished upgrade requires the original target.",
                          "Restore its exact checkout and retry hfp-mcp update.")
    elif current != committed:
        raise ValueError("The installation and management migration receipts disagree. Restore matching records.")
    steps = manifest["steps"][committed:]
    report = {"from_level": committed, "target_level": target, "epoch": manifest["epoch"],
              "steps": [{k: v for k, v in step.items() if k != "handler"} for step in steps]}
    config = any(step["scope"] == "config" for step in steps)
    if committed < manifest.get("reset_config_before", 0):
        if config:
            raise Blocked("reset_required", "Saved settings cannot survive the required data reset.",
                          "Back up settings and history. Preview a full reset with hfp-mcp reset --check.", **report)
        raise Blocked("reset_keep_config", "Reset must delete HFP history and jobs. Credentials and routes can be kept "
                      "on a supported single-profile installation.",
                      "Back up first. Preview hfp-mcp reset --keep-config --check before explicitly applying "
                      "and reinstalling with --keep-config.", **report)
    if config and keep_config:
        raise Blocked("manual", "A pending migration must change configuration.",
                      "Review the changes and retry without --keep-config.", **report)
    if pending and pending["phase"] == "backup":
        if not pending.get("window"):
            return dict(report, state="backup_required", next_action="The services are paused. Retry "
                        "hfp-mcp update --prepare-backup or run hfp-mcp update --cancel-backup.")
        return waiting_report(pending, report)
    if pending and pending["phase"] in ("migrating", "publishing"):
        return dict(report, state="interrupted", next_action="Retry hfp-mcp update with the original options.")
    if any(step["kind"] == "automatic" for step in steps):
        return dict(report, state="backup_required", next_action="Run hfp-mcp update --prepare-backup when idle.")
    if pending:
        return dict(report, state="interrupted", next_action="Retry hfp-mcp update with the original options.")
    return dict(report, state="ready", next_action="Run hfp-mcp update.")


def waiting_report(pending, report):
    window = pending["window"]
    if not isinstance(window, str) or not re.fullmatch("[0-9a-f]{32}", window):
        raise ValueError("Invalid backup operation ID")
    return dict(report, state="awaiting_backup", operation_id=window, backup_paths=pending["backup_paths"],
                next_action=f"Make a private backup of the listed paths, then run hfp-mcp update "
                            f"--backup-confirmed {window}. To resume unchanged use hfp-mcp update --cancel-backup.")


def summary(repo, record, state):
    """Bounded local observations. No fetching, handlers, native imports or store reads."""
    from setup import hermes_patch
    try:
        report = plan(record, state, local_manifest(repo))
        if report.pop("backup_paths", None) is not None:
            report["next_action"] = "Run hfp-mcp update --check for backup paths and confirmation instructions."
        if report["state"] == "ready":
            if report["steps"]:
                report.update(state="pending", next_action="Run hfp-mcp update --check to inspect pending migrations.")
            else:
                report.update(state="current", next_action=None)
        if record.get("hermes_home"):
            patch = hermes_patch.patch_status(record["hermes_home"])
            report["hermes_patch"] = patch["state"]
            if patch.get("next_action") and not report.get("next_action"):
                report.update(state="hermes_attention", next_action=patch["next_action"])
        return report
    except Blocked as exc:
        return exc.report
    except (OSError, ValueError, KeyError, TypeError):
        return {"state": "unknown", "next_action": "Run hfp-mcp update --check to inspect upgrade compatibility."}
