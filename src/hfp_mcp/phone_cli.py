"""Administrative routing, caller context and exact-run approval commands."""

import json
import os
import sys
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.parse import urlencode

from .caller_context import CallerStore
from .contracts import normalize_phone_number
from .management_gate import storage_access
from .routing import _NAME, RoutingConfig
from .settings import RuntimeConfig
from .cli_parser import ControlResponseError, build_parser


def control(path, body=None, *, timeout=100):
    config = RuntimeConfig.load()
    token = config.bearer_token or config.bearer_token_file.read_text().strip()
    base = config.daemon_url or f"http://127.0.0.1:{config.port}"
    base = base.rstrip("/").removesuffix("/mcp")
    request = Request(
        base + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
        },
    )
    with urlopen(request, timeout=timeout) as response:
        result = json.load(response)
    if not isinstance(result, dict):
        raise ControlResponseError("Phone control returned an invalid response")
    return result


def main(argv):
    parser = build_parser()
    return execute(parser.parse_args(argv), parser=parser)


def render_phone_status(result):
    """Render existing status fields without echoing arbitrary remote error text."""
    if not isinstance(result, dict):
        raise ControlResponseError("invalid phone status response")
    enabled = result.get("enabled")
    print("Automatic routing:", "enabled" if enabled is True else "disabled" if enabled is False else "unknown")
    state = result.get("state")
    known_states = {"idle", "disabled", "declined", "connecting", "starting", "routing", "ready", "active", "failed", "stopping", "disconnected"}
    print("Phone assistant:", state if isinstance(state, str) and state in known_states else "unknown")
    groups = result.get("native_phone_tasks")
    if isinstance(groups, list) and all(isinstance(group, dict) for group in groups):
        available = all(group.get("status") == "ok" and isinstance(group.get("tasks", []), list)
                        for group in groups)
        if available:
            terminal = {"completed", "failed", "cancelled", "interrupted", "uncertain"}
            active = sum(task.get("status") not in terminal for group in groups
                         for task in group.get("tasks", []) if isinstance(task, dict))
            print("Native phone tasks:", active, "active")
        else:
            print("Native phone tasks: unavailable")
    callbacks = result.get("scheduled_callbacks")
    if isinstance(callbacks, list):
        print("Scheduled phone requests:", len(callbacks))
    if result.get("reason") == "management_disabled":
        print("Next: run hfp-mcp status to inspect integration mode; if disabled, run hfp-mcp enable when you want phone integration again.")
    elif enabled is False:
        print("Next: run hfp-mcp route validate and configure the caller routes you want to admit.")
    elif state == "declined":
        print("Next: run hfp-mcp route validate and review caller admission rules.")
    elif state == "failed":
        print("Next: run hfp-mcp doctor to inspect the unavailable component.")


def execute(args, *, parser):
    if args.command == "route":
        try:
            config = RoutingConfig.load(args.config)
            result = (
                config.explain(args.number, outbound=args.outgoing)
                if args.action == "explain"
                else {"valid": True, "enabled": config.enabled}
            )
        except ValueError as exc:
            parser.error(str(exc))
        except OSError:
            print("hfp-mcp route: could not read configuration; check its path and permissions", file=sys.stderr)
            return 1
        print(json.dumps(result, indent=2))
    elif args.command == "caller":
        if not _NAME.fullmatch(args.profile):
            parser.error("invalid profile name")
        home = Path(os.getenv("HERMES_HOME", "~/.hermes")).expanduser()
        if args.profile != "default":
            home = home / "profiles" / args.profile
        path = args.store or home / "hfp-phone" / "callers.sqlite3"
        if not path.exists():
            print(json.dumps({"notes": "", "exists": False}))
            return 0
        with storage_access():
            store = CallerStore(path)
            try:
                identity = store.caller_id(
                    normalize_phone_number(args.number, RoutingConfig.load().region)
                )
                if args.action == "forget":
                    store.forget(args.profile, identity)
                    print(json.dumps({"forgotten": True}))
                else:
                    print(
                        json.dumps({"notes": store.read(args.profile, identity)}, indent=2)
                    )
            finally:
                store.close()
    elif args.command == "transcript":
        if args.action == "list":
            result = control("/v1/phone/transcripts/calls")
        else:
            query = {"call_id": args.call_id} if args.call_id else {}
            result = control("/v1/phone/transcripts?" + urlencode(query))
            # Pin the selected call across pages even if another call arrives.
            while result.get("has_more"):
                page = control("/v1/phone/transcripts?" + urlencode({
                    "call_id": result["session_id"], "after_id": result["next_after_id"],
                }))
                result["events"].extend(page["events"])
                result.update(has_more=page["has_more"], next_after_id=page["next_after_id"])
        output = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
        if args.output:
            fd = os.open(args.output.expanduser(), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as file:
                file.write(output)
            print(args.output.expanduser().resolve())
        else:
            print(output, end="")
    elif args.command == "phone":
        if args.action != "status" and not args.request_id:
            parser.error("--request-id is required")
        if args.action != "status" and args.human:
            parser.error("--human is available only for phone status")
        result = (
            control("/v1/phone", timeout=5)
            if args.action == "status"
            else control(
                "/v1/phone/approval",
                {
                    "request_id": args.request_id,
                    "choice": "once" if args.action == "approve" else "deny",
                },
            )
        )
        if args.action == "status" and (not isinstance(result, dict) or type(result.get("enabled")) is not bool):
            raise ControlResponseError("invalid phone status response")
        if args.human:
            render_phone_status(result)
        else:
            print(json.dumps(result, indent=2))
    else:
        parser.error("expected route, caller, phone or transcript")
    return 0
