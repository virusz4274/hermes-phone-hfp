#!/usr/bin/env python3
"""Scoped Hermes-side lifecycle operations; no daemon or optional HFP imports."""
from __future__ import annotations

import argparse
from contextlib import contextmanager, ExitStack
from datetime import datetime, timezone
import hashlib
import hmac
import json
from pathlib import Path
import sqlite3
import sys
import time

sys.dont_write_bytecode = True
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from setup import reset

_LIFECYCLE_FIELDS = {"enabled", "state", "paused_at", "paused_reason", "pending_slot"}
_FINAL = {"completed", "declined", "cancelled", "expired", "exhausted"}
_TASK_FINAL = {"completed", "failed", "cancelled", "interrupted", "uncertain"}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def job_fingerprint(job):
    return digest({k: v for k, v in job.items() if k not in _LIFECYCLE_FIELDS})


def workflow_fingerprint(row):
    value = json.loads(json.dumps(row))
    for attempt in value.get("attempts", []):
        attempt.pop("lifecycle_delivery_held", None)
    return digest(value)


def _operation(payload):
    value = payload.get("operation_id")
    if not isinstance(value, str) or not value or len(value) > 200 or any(c.isspace() for c in value):
        raise ValueError("A valid lifecycle operation ID is required")
    return value


def _info(payload):
    home = reset.safe_path(payload["home"])
    if not (home / "config.yaml").is_file():
        raise ValueError("Choose an existing Hermes profile")
    supplied = payload.get("inventory")
    if supplied is None and all(k in payload for k in ("sessions", "job_ids", "scripts")):
        supplied = payload
    info = dict(supplied) if supplied is not None else reset.profile_inventory(home)
    if Path(info["home"]) != home:
        raise ValueError("Lifecycle profile does not match its inventory")
    for field in ("routing_path", "allowed_state"):
        if field in payload:
            info[field] = payload[field]
    return home, info


@contextmanager
def scope(home):
    from cron.jobs import use_cron_store
    from hermes_constants import set_hermes_home_override, reset_hermes_home_override
    token = set_hermes_home_override(home)
    try:
        with use_cron_store(home):
            yield
    finally:
        reset_hermes_home_override(token)


def _workflow_rows(home):
    path = home / "hfp-phone/workflows.sqlite3"
    if not path.exists():
        return []
    with reset.readonly_db(path) as db:
        return [json.loads(row[0]) for row in reset.table_rows(db, "phone_workflows", ["data"])]


def _workflow_refs(home, job_id, script):
    refs = []
    for row in _workflow_rows(home):
        identifiers = {row.get(k) for k in ("cron_job_id", "reminder_job_id", "notification_job_id")}
        identifiers.update(a.get("report_job_id") for a in row.get("attempts", []))
        identifiers.update(a.get("job_id") for a in row.get("attempts", []))
        marker = "hfp-phone-" + hashlib.sha256(row["id"].encode()).hexdigest() + "-"
        if job_id in identifiers or script.startswith(marker):
            kind = "report" if any(a.get("report_job_id") == job_id for a in row.get("attempts", [])) else (
                "notification" if row.get("notification_job_id") == job_id else "callback")
            refs.append({"id": row["id"], "fingerprint": workflow_fingerprint(row), "kind": kind})
    return refs


def _script_hash(home, marker):
    if not isinstance(marker, str) or Path(marker).name != marker:
        raise ValueError("Native phone runner identity is invalid")
    path = reset.safe_path(home / "scripts" / marker)
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def _future(job):
    schedule = job.get("schedule") or {}
    if schedule.get("kind") != "once" or not isinstance(schedule.get("run_at"), str):
        return False
    try:
        instant = datetime.fromisoformat(schedule["run_at"].replace("Z", "+00:00"))
        return instant.tzinfo is not None and instant.timestamp() > time.time()
    except ValueError:
        return False


def inventory(payload):
    home, info = _info(payload)
    info = reset.native_inventory(info)
    if info.get("active"):
        raise ValueError("Phone tasks or workflows remain active")
    candidates = []
    from cron.jobs import _normalize_job_record
    raw = json.loads(reset.safe_path(home / "cron/jobs.json").read_text()) if info["jobs"] else {"jobs": []}
    records = {j["id"]: j for j in (raw if isinstance(raw, list) else raw["jobs"])}
    with scope(home):
        for owned in info["jobs"]:
            job = _normalize_job_record(records[owned["id"]]) if owned["id"] in records else None
            if not job or job.get("state") != "scheduled" or job.get("enabled", True) is not True:
                continue
            candidates.append({"id": job["id"], "script": owned["script"],
                               "fingerprint": job_fingerprint(job),
                               "script_sha256": _script_hash(home, owned["script"]),
                               "schedule": job.get("schedule"),
                               "workflow_refs": _workflow_refs(home, job["id"], owned["script"])})
    return {**info, "pause_candidates": candidates}


def pause(payload):
    from cron import jobs
    home, _ = _info(payload)
    op = _operation(payload)
    info = inventory(payload)
    prepared = payload.get("jobs", payload.get("paused_jobs", info["pause_candidates"]))
    if not isinstance(prepared, list):
        raise ValueError("Invalid prepared phone-job inventory")
    owned = {item["id"]: item["script"] for item in info["jobs"]}
    result = {"home": str(home), "operation_id": op, "jobs": [], "held": []}
    reason = "hfp-mcp disabled:" + op
    with scope(home):
        for snapshot in prepared:
            key = snapshot["id"]
            if owned.get(key) != snapshot["script"]:
                result["held"].append({"id": key, "reason": "job_missing_or_changed"})
                continue
            with jobs._fire_job_lock(key) as acquired:
                if not acquired:
                    raise ValueError("Native phone firing fence is unavailable")
                reset.native_inventory(info)  # refuses live/unknown work under the fence
                job = jobs.get_job(key)
                if (not job or job.get("fire_claim") or job.get("run_claim")
                        or job_fingerprint(job) != snapshot["fingerprint"]
                        or _script_hash(home, snapshot["script"]) != snapshot["script_sha256"]):
                    result["held"].append({"id": key, "reason": "job_changed"})
                    continue
                if job.get("state") == "paused" and job.get("paused_reason") == reason:
                    result["jobs"].append(dict(snapshot))  # recover a lost pause response
                    continue
                if job.get("state") != "scheduled" or job.get("enabled", True) is not True:
                    result["held"].append({"id": key, "reason": "already_paused_or_closed"})
                    continue
                observed = jobs.pause_job(key, reason=reason)
                if (not observed or observed.get("state") != "paused"
                        or observed.get("paused_reason") != reason
                        or job_fingerprint(observed) != snapshot["fingerprint"]):
                    raise ValueError("Native phone pause was not confirmed")
                result["jobs"].append(dict(snapshot))
    result["held_task_reports"] = _hold_task_reports(home, op)
    result.update(_hold_workflow_recovery(home, op))
    return result


def _hold_task_reports(home, operation_id):
    path = home / "hfp-phone/callers.sqlite3"
    if not path.exists():
        return 0
    reset.safe_path(path)
    count = 0
    with sqlite3.connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        for key, data in reset.table_rows(db, "phone_tasks", ["id", "data"]):
            row = json.loads(data)
            if row.get("lifecycle_delivery_held") == operation_id:
                count += 1
                continue
            if row.get("status") in _TASK_FINAL and row.get("delivery") == "pending":
                row.update(delivery="suppressed", lifecycle_delivery_held=operation_id)
                db.execute("UPDATE phone_tasks SET data=? WHERE id=?", (json.dumps(row), key))
                count += 1
    return count


def _hold_workflow_recovery(home, operation_id):
    path = home / "hfp-phone/workflows.sqlite3"
    totals = {"held_report_attempts": 0, "held_workflows": 0}
    if not path.exists():
        return totals
    reset.safe_path(path)
    with sqlite3.connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        for key, data in reset.table_rows(db, "phone_workflows", ["id", "data"]):
            row = json.loads(data)
            changed = False
            if row.get("status") == "holding" and not row.get("lifecycle_scheduling_held"):
                row["lifecycle_scheduling_held"] = operation_id
                changed = True
            if row.get("lifecycle_scheduling_held") == operation_id:
                totals["held_workflows"] += 1
            for attempt in row.get("attempts", []):
                if (attempt.get("report") and not attempt.get("report_claimed") and not attempt.get("report_job_id")
                        and not attempt.get("lifecycle_delivery_held")):
                    attempt["lifecycle_delivery_held"] = operation_id
                    changed = True
                if attempt.get("lifecycle_delivery_held") == operation_id:
                    totals["held_report_attempts"] += 1
            if changed:
                db.execute("UPDATE phone_workflows SET data=? WHERE id=?", (json.dumps(row), key))
    return totals


def _authorized(home, info, snapshot):
    # Routing validation is needed only for enable. Inventory/disable/uninstall
    # keep working without optional HFP packages or with malformed old routing.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from hfp_mcp.routing import RoutingConfig
    config = RoutingConfig.load(Path(info["routing_path"])) if info.get("routing_path") else RoutingConfig.load()
    profile = home.name if home.parent.name == "profiles" else "default"
    rows = {row["id"]: row for row in _workflow_rows(home)}
    refs = snapshot.get("workflow_refs") or []
    if not refs:
        return False  # Legacy message receipts lack a saved, revalidatable grant.
    for ref in refs:
        row = rows.get(ref["id"])
        if (not row or workflow_fingerprint(row) != ref["fingerprint"] or row.get("lifecycle_retired")
                or row.get("lifecycle_scheduling_held")):
            return False
        if ref.get("kind") == "report":
            if not any(a.get("report_job_id") == snapshot["id"] and not a.get("report_claimed")
                       and not a.get("lifecycle_delivery_held") for a in row.get("attempts", [])):
                return False
        elif row.get("status") != "scheduled" or time.time() >= row["deadline"]:
            return False
        auth = row["authority"]
        endpoint = config.endpoints.get(auth["endpoint"])
        if not config.enabled or row["profile"] != profile or not endpoint or endpoint.profile != profile:
            return False
        if auth["kind"] == "caller":
            route, _ = config.resolve(auth["number"])
            key = reset.safe_path(home / "hfp-phone/callers.key").read_text().strip().encode()
            caller_id = hmac.new(key, auth["number"].encode(), hashlib.sha256).hexdigest()[:32]
            if (not route or route.endpoint != auth["endpoint"] or route.policy != auth["policy"]
                    or not config.policies[route.policy].admin or caller_id != auth["caller_id"]):
                return False
        elif auth["kind"] != "owner_chat":
            return False
        route, _ = config.resolve_outbound(row["number"])
        if not route or config.endpoints[route.endpoint].profile != profile:
            return False
    return True


def resume(payload):
    from cron import jobs
    home, info = _info(payload)
    op = _operation(payload)
    snapshots = payload.get("jobs", payload.get("paused_jobs", []))
    result = {"home": str(home), "operation_id": op, "resumed": [], "held": [], "jobs": []}
    with scope(home):
        for snapshot in snapshots:
            key = snapshot["id"]
            reason = None
            with jobs._fire_job_lock(key) as acquired:
                if not acquired:
                    raise ValueError("Native phone firing fence is unavailable")
                job = jobs.get_job(key)
                if not job:
                    reason = "job_missing"
                elif job.get("fire_claim") or job.get("run_claim"):
                    reason = "job_claimed"
                elif not snapshot.get("script_sha256"):
                    reason = "runner_unavailable"
                elif (job.get("script") != snapshot["script"] or job_fingerprint(job) != snapshot["fingerprint"]
                        or _script_hash(home, snapshot["script"]) != snapshot["script_sha256"]):
                    reason = "job_changed"
                elif not _future(job):
                    reason = "occurrence_elapsed_or_unsupported"
                else:
                    try:
                        authorized = _authorized(home, info, snapshot)
                    except Exception:
                        authorized = False
                    if not authorized:
                        reason = "authority_changed_or_unavailable"
                    elif job.get("state") == "scheduled" and job.get("enabled", True) is True:
                        result["resumed"].append(key)  # same operation's lost response
                        continue
                    elif (job.get("state") != "paused" or job.get("paused_reason") != "hfp-mcp disabled:" + op
                          or job.get("fire_claim") or job.get("run_claim")):
                        reason = "not_paused_by_this_operation"
                    else:
                        observed = jobs.resume_job(key)
                        if not observed or observed.get("state") != "scheduled" or not _future(observed):
                            raise ValueError("Native phone resume was not confirmed")
                        result["resumed"].append(key)
                        continue
            result["held"].append({"id": key, "reason": reason})
            result["jobs"].append(snapshot)
    return result


def resume_batch(payload):
    """Commit enabled while every candidate's native firing fence remains held."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from hfp_mcp.management_gate import exclusive_admission, read_state, write_state
    profiles = payload.get("profiles")
    commit = payload.get("commit_state")
    if (not isinstance(profiles, list) or not isinstance(commit, dict)
            or commit.get("mode") != "enabled" or commit.get("admissions_closed") is not False):
        raise ValueError("A prepared enabled lifecycle state is required")
    if profiles:
        from cron import jobs
    commit = json.loads(json.dumps(commit))
    initial = read_state()
    if initial is None or not initial.get("admissions_closed"):
        raise ValueError("Admission must remain closed until native jobs are committed")
    results, rollback = [], []
    commit_attempted = False
    with ExitStack() as fences:
        for profile in sorted(profiles, key=lambda p: p["home"]):
            home, _ = _info(profile)
            fences.enter_context(scope(home))
            snapshots = profile.get("jobs", profile.get("paused_jobs", []))
            for snapshot in sorted(snapshots, key=lambda s: s["id"]):
                if not fences.enter_context(jobs._fire_job_lock(snapshot["id"])):
                    raise ValueError("Native phone firing fence is unavailable")
                before = jobs.get_job(snapshot["id"])
                if (before and before.get("state") == "paused"
                        and before.get("paused_reason") == "hfp-mcp disabled:" + profile["operation_id"]
                        and job_fingerprint(before) == snapshot["fingerprint"]):
                    rollback.append((profile, snapshot))
        try:
            for profile in profiles:
                result = resume(profile)
                results.append(result)
            # Startup/read-back work can cross a due boundary. Never commit an
            # occurrence that elapsed while admission was still closed.
            for profile, result in zip(profiles, results):
                snapshots = {s["id"]: s for s in profile.get("jobs", profile.get("paused_jobs", []))}
                with scope(Path(profile["home"])):
                    for key in list(result["resumed"]):
                        job = jobs.get_job(key)
                        snapshot = snapshots[key]
                        if (job is None or job.get("state") != "scheduled" or job.get("enabled", True) is not True
                                or job_fingerprint(job) != snapshot["fingerprint"]
                                or _script_hash(Path(profile["home"]), snapshot["script"]) != snapshot["script_sha256"]):
                            raise ValueError("Native phone job changed before lifecycle commit")
                        if not _future(job):
                            if job is not None:
                                jobs.pause_job(key, reason="hfp-mcp disabled:" + profile["operation_id"])
                            result["resumed"].remove(key)
                            result["held"].append({"id": key, "reason": "occurrence_elapsed_before_commit"})
                            result["jobs"].append(snapshots[key])
            attempted = {(profile["home"], profile["operation_id"]) for profile in profiles}
            retained = [group for group in commit.get("paused_profiles", [])
                        if (group["home"], group["operation_id"]) not in attempted]
            for profile, result in zip(profiles, results):
                if result["jobs"] or any(profile.get(key) for key in ("held_task_reports", "held_report_attempts", "held_workflows")):
                    retained.append({**profile, "jobs": result["jobs"], "held": result["held"],
                                     "held_task_reports": profile.get("held_task_reports", 0)})
            commit["paused_profiles"] = retained
            with exclusive_admission():
                if read_state() != initial:
                    raise ValueError("Lifecycle operation changed before native resume commit")
                commit_attempted = True
                write_state(commit)
            return {"profiles": results, "committed": True}
        except BaseException:
            # An atomic write may have succeeded before fsync reported a failure.
            # Observe the exact committed operation rather than replaying it.
            if commit_attempted:
                try:
                    if read_state() == commit:
                        return {"profiles": results, "committed": True}
                except (OSError, ValueError):
                    pass
            for profile, snapshot in rollback:
                with scope(Path(profile["home"])):
                    current = jobs.get_job(snapshot["id"])
                    if (current and current.get("state") == "scheduled"
                            and job_fingerprint(current) == snapshot["fingerprint"]
                            and not current.get("fire_claim") and not current.get("run_claim")):
                        jobs.pause_job(snapshot["id"], reason="hfp-mcp disabled:" + profile["operation_id"])
            raise


def _retire_records(home, operation_id):
    marker = {"operation_id": operation_id, "at": time.time(), "reason": "uninstalled"}
    totals = {"retired_workflows": 0, "retired_tasks": 0, "revoked_bindings": 0}
    path = home / "hfp-phone/workflows.sqlite3"
    if path.exists():
        reset.safe_path(path)
        with sqlite3.connect(path) as db:
            db.execute("BEGIN IMMEDIATE")
            rows = reset.table_rows(db, "phone_workflows", ["id", "data"])
            for key, data in rows:
                row = json.loads(data)
                if row.get("lifecycle_retired"):
                    continue
                row["lifecycle_retired"] = marker
                if row["status"] not in _FINAL:
                    row["status"] = "cancelled"
                    row["revision"] += 1
                db.execute("UPDATE phone_workflows SET data=? WHERE id=?", (json.dumps(row), key))
                totals["retired_workflows"] += 1
    path = home / "hfp-phone/callers.sqlite3"
    if path.exists():
        reset.safe_path(path)
        with sqlite3.connect(path) as db:
            db.execute("BEGIN IMMEDIATE")
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "bindings" in tables:
                reset.table_rows(db, "bindings", ["session_id", "active"])
                totals["revoked_bindings"] = db.execute("UPDATE bindings SET active=0 WHERE active<>0").rowcount
            for key, data in reset.table_rows(db, "phone_tasks", ["id", "data"]):
                row = json.loads(data)
                if row.get("lifecycle_retired"):
                    continue
                row["lifecycle_retired"] = marker
                if row["status"] not in _TASK_FINAL:
                    row["status"] = "cancelled"
                row.update(continue_after_call=False, delivery="cancelled")
                db.execute("UPDATE phone_tasks SET data=? WHERE id=?", (json.dumps(row), key))
                totals["retired_tasks"] += 1
    return totals


def retire(payload):
    from cron import jobs
    from gateway.status import live_gateway_pid_for_home
    home, _ = _info(payload)
    op = _operation(payload)
    if live_gateway_pid_for_home(home) is not None:
        raise ValueError("Stop the guarded Hermes gateway before uninstalling phone work")
    info = inventory(payload)
    totals = _retire_records(home, op)
    removed = []
    with scope(home):
        for owned in info["jobs"]:
            with jobs._fire_job_lock(owned["id"]) as acquired:
                if not acquired:
                    raise ValueError("Native phone firing fence is unavailable")
                reset.native_inventory(info)
                current = jobs.get_job(owned["id"])
                if current is None:
                    continue
                if (current.get("script") != owned["script"] or current.get("fire_claim") or current.get("run_claim")
                        or not current.get("no_agent")):
                    raise ValueError("Native phone job changed or is active")
                if not jobs.remove_job(owned["id"]):
                    raise ValueError("Native phone job removal was not confirmed")
                removed.append(owned["id"])
    for item in info["script_paths"]:
        reset.remove_path(item)
    return {"home": str(home), "operation_id": op, **totals,
            "removed_jobs": removed, "removed_scripts": len(info["script_paths"]), "native_sessions_preserved": True}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--action", required=True, choices=["inventory", "pause", "resume", "resume_batch", "retire"])
    parser.add_argument("--payload", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        payload = json.loads(reset.safe_path(args.payload).read_text())
        print(json.dumps({"inventory": inventory, "pause": pause, "resume": resume,
                          "resume_batch": resume_batch, "retire": retire}[args.action](payload)))
    except Exception:
        parser.exit(1, f"Native lifecycle {args.action} refused; check ownership, idle work and managed runtime.\n")


if __name__ == "__main__":
    main()
