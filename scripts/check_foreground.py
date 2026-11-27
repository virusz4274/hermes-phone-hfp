"""Model-free acceptance of foreground phone requests against the real Hermes runtime.

Loaded by check_hermes.py only after its disposable home and network denial are
in place. Native admission, claims, execution scopes, hook dispatch and lineage
are real; only the runner body is replaced by observations instead of a model.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
import uuid


def request(method, path, body=None, *, headers=None, match_info=None):
    from aiohttp.test_utils import make_mocked_request
    result = make_mocked_request(method, path, headers=headers or {}, match_info=match_info or {})
    result._read_bytes = json.dumps(body or {}).encode()
    return result


async def middleware_request(app, incoming, handler):
    for middleware in reversed(app.middlewares):
        previous = handler
        async def handler(incoming, previous=previous, middleware=middleware):
            return await middleware(incoming, previous)
    return await handler(incoming)


def hook_observation(session_id, *, parent=""):
    """Use Hermes's actual agent-to-plugin argument builders and dispatchers."""
    from agent.inline_tool_executors import tool_hook_ids
    from agent.turn_context import _collect_pre_llm_call_context
    from hermes_cli.plugins import _dispatch_pre_tool_call_hooks
    agent = SimpleNamespace(session_id=session_id, model="compat/model", platform="api_server",
                            _parent_session_id=parent, _user_id="api", _persist_disabled=False,
                            _current_turn_id="compat-turn", _inherited_conversation_id=parent)
    blocks = []
    context = _collect_pre_llm_call_context(
        agent, effective_task_id="compat-task", turn_id="compat-turn",
        original_user_message="Synthetic foreground acceptance; never execute a tool.",
        messages=[], conversation_history=[], blocks=blocks,
    )
    ids = tool_hook_ids(agent, "compat-task", "compat-tool")
    assert ids["session_id"] == session_id, "Hermes dropped the native tool-hook session identity"
    tool_block, _ = _dispatch_pre_tool_call_hooks("terminal", {}, **ids)
    return context, blocks, tool_block


def assert_hooks(session_id, expected, *, parent=""):
    context, blocks, tool_block = hook_observation(session_id, parent=parent)
    if expected == "allowed":
        assert context and not blocks and not tool_block, (session_id, context, blocks, tool_block)
    elif expected == "blocked":
        assert blocks and tool_block, (session_id, context, blocks, tool_block)
    else:
        assert expected == "unrelated" and not context and not blocks and not tool_block


async def exercise(home, bridge, adapter, app):
    from aiohttp import web
    from agent.runtime_scope import bind_profile_scope
    from gateway.config import GatewayConfig
    from gateway.session import SessionStore
    from gateway.session_authority import SessionAuthority, admission_row
    from gateway.session_api_turn import admit_api_turn
    from gateway.session_contract import SessionRef
    from gateway.session_ingress import execute_admission
    from gateway.session_results import execution_result, finish_result
    from persistence.conversation.sessions import NewSession, SessionLineageKind
    from persistence.conversation.messages import NewMessage
    from persistence.conversation.lineage import CompressionChild
    from persistence_assembly import open_persistence, profile_scope
    from hfp_mcp.foreground import readiness
    from hfp_mcp.hermes_compat import run_identity_readiness

    persistence = open_persistence(profile_scope(home=home))
    routing = SessionStore(config=GatewayConfig(), sessions_dir=home / "sessions")
    routing._db, routing._persistence_beside = persistence, lambda pinned: pinned
    runner = SimpleNamespace(_draining=False, session_store=routing,
                             config=SimpleNamespace(multiplex_profiles=False))
    authority = SessionAuthority(runner, profile_id=str(home), instance_id="foreground-acceptance",
                                 epoch=persistence.runtime.begin_epoch(instance_id="foreground-acceptance"),
                                 persistence=persistence)
    runner.session_authority = authority
    # Native API observers may request a drain, but this acceptance fixture alone
    # claims/executes the rows. No agent, provider or tool executor is started.
    authority._schedule = lambda ref: None
    runner._adapter_for_source = lambda source: adapter
    previous_runner = getattr(adapter, "gateway_runner", None)
    previous_db = getattr(adapter, "_session_db", None)
    adapter.gateway_runner, adapter._session_db = runner, persistence
    headers = {"Authorization": "Bearer " + "a" * 40, "X-HFP-Bridge-Token": "b" * 40}
    created_tasks = []
    physical_bindings = {}

    def route(method, path):
        return next(r.handler for r in app.router.routes()
                    if r.method == method and r.resource.canonical == path)

    async def bind(call_id):
        body = {
            "call_id": call_id, "number": "+919876543210", "endpoint": "personal",
            "policy": "admin",
        }
        if call_id not in physical_bindings:
            parent = await route("POST", "/v1/hfp/bindings")(
                request("POST", "/v1/hfp/bindings", body, headers=headers))
            assert parent.status == 200, parent.text
            physical_bindings[call_id] = json.loads(parent.text)["session_id"]
        response = await route("POST", "/v1/hfp/bindings")(request("POST", "/v1/hfp/bindings", {
            **body, "foreground": True, "parent_binding_id": physical_bindings[call_id],
        }, headers=headers))
        assert response.status == 200, response.text
        value = json.loads(response.text)
        assert value["foreground"] is True and value["session_id"].startswith("hfp-fg-")
        return value["session_id"]

    async def submit(root, *, key=None, text="Synthetic foreground request", extra_headers=None):
        selected = {**headers, "X-HFP-Foreground": root, "Idempotency-Key": key or root,
                    **(extra_headers or {})}
        return await middleware_request(app, request("POST", "/v1/runs", {
            "input": text, "session_id": root,
        }, headers=selected), adapter._handle_runs)

    async def revoke(root):
        response = await route("DELETE", "/v1/hfp/bindings/{session_id}")(request(
            "DELETE", "/v1/hfp/bindings/" + root, headers=headers, match_info={"session_id": root}))
        assert response.status == 200

    async def execute(root, callback):
        record = persistence.admissions.claim(epoch=authority.epoch, session_id=root)
        assert record, "native foreground request was not claimable"
        row = admission_row(record)
        async def handle(event):
            await callback(event)
            execution_result.get()["result"] = {"final_response": "Synthetic observation complete", "messages": []}
            return "Synthetic observation complete"
        runner._handle_message = handle
        response = await execute_admission(authority, SessionRef(authority.profile_id, root), row)
        captured = authority.pending_results.pop(row["admission_id"])
        finish_result(persistence, epoch=authority.epoch, row=row, response=response,
                      outcome="completed", result=captured)
        waiter = authority.waiters.pop(row["admission_id"], None)
        if waiter is not None and not waiter.done():
            waiter.set_result(None)
        return row

    try:
        with bind_profile_scope(home, hydrate_secrets=False):
            assert readiness(adapter)["available"], readiness(adapter)
            # The upstream exact identity API is independent of this restricted path.
            identity = run_identity_readiness()["available"]
            capabilities = json.loads((await route("GET", "/v1/hfp/capabilities")(
                request("GET", "/v1/hfp/capabilities", headers=headers))).text)
            assert capabilities["foreground_phone_requests"] is True
            assert capabilities["parallel_phone_tasks"] is identity
            assert capabilities["automatic_followup_decisions"] is identity
            if not identity:
                try:
                    await route("POST", "/v1/hfp/tasks/submit")(
                        request("POST", "/v1/hfp/tasks/submit", {}, headers=headers))
                except web.HTTPServiceUnavailable:
                    pass
                else:
                    raise AssertionError("foreground compatibility enabled background phone tasks")

            owner_session = "unrelated-owner-" + uuid.uuid4().hex
            persistence.sessions.create(NewSession(owner_session, "api_server", profile_name="default"))
            persistence.messages.append(owner_session, NewMessage("user", "Unrelated owner history"))
            original_owner = (persistence.sessions.get(owner_session),
                              tuple(persistence.messages.read_conversation(owner_session)))

            root = await bind("compat-foreground-call")
            assert_hooks(root, "blocked")  # binding alone grants no execution
            try:
                await bind("compat-foreground-call")
            except web.HTTPForbidden:
                pass
            else:
                raise AssertionError("one call acquired parallel foreground leases")
            accepted = await submit(root)
            assert accepted.status == 202, accepted.text
            run_id = json.loads(accepted.text)["run_id"]
            assert bridge.foreground._record(root)["run_id"] == run_id
            repeated = await submit(root)
            assert repeated.status == 202 and json.loads(repeated.text)["run_id"] == run_id
            admissions = persistence.admissions.list(session_id=root, pending_only=False)
            assert len(admissions) == 1 and admissions[0].request_id == run_id
            assert_hooks(root, "blocked")  # queued work has no tool/LLM authority

            late_ready = asyncio.Event()
            descendants = []
            async def current(event):
                assert event.text == "Synthetic foreground request"
                assert_hooks(root, "allowed")
                assert_hooks(owner_session, "unrelated")
                compressed = "compressed-" + uuid.uuid4().hex
                persistence.lineage.publish_compression_child(
                    root, CompressionChild(compressed, "api_server", profile_name="default"),
                    [NewMessage("user", "Synthetic retained summary")], require_compression_lease=False)
                delegate = "delegate-" + uuid.uuid4().hex
                persistence.sessions.create(NewSession(delegate, "tool", parent_session_id=compressed,
                    lineage_kind=SessionLineageKind.DELEGATE, profile_name="default"))
                descendants.extend([compressed, delegate])
                assert_hooks(compressed, "allowed", parent=root)
                assert_hooks(delegate, "allowed", parent=compressed)
                # Native hints may classify a missing phone child, never grant it authority.
                assert_hooks("missing-native-child", "blocked", parent=root)
                assert_hooks("", "blocked", parent=root)
                # The first hook for a child must also refuse if native ancestry
                # cannot be read; real delegated-agent metadata still classifies
                # it as phone work without granting an unverified ancestry.
                from contextlib import contextmanager
                from hfp_mcp import hermes_sessions
                unseen = "unseen-delegate-" + uuid.uuid4().hex
                persistence.sessions.create(NewSession(unseen, "tool", parent_session_id=compressed,
                    lineage_kind=SessionLineageKind.DELEGATE, profile_name="default"))
                original_native_db = hermes_sessions.native_db
                @contextmanager
                def unavailable(*args, **kwargs):
                    raise OSError("synthetic native reader unavailable")
                    yield
                hermes_sessions.native_db = unavailable
                try:
                    assert_hooks(unseen, "blocked", parent=root)
                finally:
                    hermes_sessions.native_db = original_native_db
                persistence.admissions.admit(epoch=authority.epoch, principal_id="background",
                    session_id=delegate, request_id="independent-delegate-work", payload={"text": "Never execute"})
                assert_hooks(delegate, "blocked", parent=compressed)
                async def late_worker():
                    await late_ready.wait()
                    for session in [root, *descendants]:
                        assert_hooks(session, "blocked", parent=root)
                created_tasks.append(asyncio.create_task(late_worker()))

            await execute(root, current)
            # Same real inherited execution context, after native settlement but
            # before explicit daemon revocation: late workers must already refuse.
            late_ready.set()
            await asyncio.gather(*created_tasks)
            await revoke(root)
            next_root = await bind("compat-foreground-call")
            assert next_root != root
            for session in [root, *descendants]:
                assert_hooks(session, "blocked", parent=root)

            # A foreground lease has no second turn, no shared conversation key,
            # and no authority to admit an independent native delegate request.
            accepted = await submit(next_root)
            assert accepted.status == 202, accepted.text
            try:
                await submit(next_root, key="different-request", text="different objective")
            except web.HTTPForbidden:
                pass
            else:
                raise AssertionError("foreground root admitted a second request")
            assert len(persistence.admissions.list(session_id=next_root, pending_only=False)) == 1
            assert_hooks(next_root, "blocked")
            await revoke(next_root)

            hangup_root = await bind("compat-foreground-hangup")
            accepted = await submit(hangup_root)
            assert accepted.status == 202, accepted.text
            async def hangup(event):
                assert_hooks(hangup_root, "allowed")
                child = "hangup-delegate-" + uuid.uuid4().hex
                persistence.sessions.create(NewSession(child, "tool", parent_session_id=hangup_root,
                    lineage_kind=SessionLineageKind.DELEGATE, profile_name="default"))
                assert_hooks(child, "allowed", parent=hangup_root)
                # Revoking only the physical call must invalidate even a worker
                # whose own foreground-child revoke response has not arrived.
                await revoke(physical_bindings["compat-foreground-hangup"])
                assert_hooks(hangup_root, "blocked")
                assert_hooks(child, "blocked", parent=hangup_root)
            await execute(hangup_root, hangup)
            await revoke(hangup_root)

            cancelled_root = await bind("compat-foreground-cancel")
            try:
                await submit(cancelled_root, extra_headers={"X-Hermes-Session-Key": "owner-conversation"})
            except web.HTTPForbidden:
                pass
            else:
                raise AssertionError("foreground request inherited a shared owner conversation route")
            assert not persistence.admissions.list(session_id=cancelled_root, pending_only=False)
            accepted = await submit(cancelled_root)
            cancel_run = json.loads(accepted.text)["run_id"]
            stopped = await adapter._handle_stop_run(request(
                "POST", "/v1/runs/" + cancel_run + "/stop", headers=headers,
                match_info={"run_id": cancel_run}))
            assert stopped.status == 200, stopped.text
            rows = persistence.admissions.list(session_id=cancelled_root, pending_only=False)
            assert len(rows) == 1 and rows[0].status == "terminal"
            assert_hooks(cancelled_root, "blocked")
            await revoke(cancelled_root)

            assert original_owner == (persistence.sessions.get(owner_session),
                                      tuple(persistence.messages.read_conversation(owner_session)))
            assert adapter._declared_conversation_session("hfp-default") is None
            print("PASS: real foreground Runs admission, native execution hook dispatch, immutable/replayed request, "
                  "compression/delegate ancestry, terminal/revoked late-worker refusal, native cancellation and owner-history isolation")
    finally:
        for task in created_tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*created_tasks, return_exceptions=True)
        native_tasks = tuple(adapter._active_run_tasks.values())
        for task in native_tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*native_tasks, return_exceptions=True)
        adapter.gateway_runner, adapter._session_db = previous_runner, previous_db
        persistence.close()
