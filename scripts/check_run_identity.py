"""Model-free proof of exact canonical API request identity in real Hermes hooks.

Called by check_hermes.py only inside its disposable, credential-free, network
denied profile. Admission, claims, execution scopes, lineage and plugin dispatch
are native. The runner body observes hooks instead of calling a provider/tool.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import runpy
import time
from types import SimpleNamespace
import uuid


async def exercise(home, bridge, adapter, app):
    from agent.runtime_scope import bind_profile_scope
    from agent.inline_tool_executors import tool_hook_ids
    from agent.turn_context import _collect_pre_llm_call_context
    from gateway.config import GatewayConfig
    from gateway.session import SessionStore
    from gateway.session_authority import SessionAuthority, admission_row
    from gateway.session_api_turn import admit_api_turn
    from gateway.session_contract import SessionRef
    from gateway.session_ingress import execute_admission
    from gateway.session_results import execution_result, finish_result
    from hermes_cli.plugins import PluginContext, PluginManifest, LoadedPlugin, _dispatch_pre_tool_call_hooks
    from hermes_cli import plugins as native_plugins
    from persistence.conversation.sessions import NewSession, SessionLineageKind
    from persistence.conversation.messages import NewMessage
    from persistence.conversation.lineage import CompressionChild
    from persistence_assembly import open_persistence, profile_scope
    from tools.approval_context import set_current_session_key, reset_current_session_key
    from hfp_mcp.hermes_compat import exact_run_reader
    from hfp_mcp.hermes_sessions import create as create_session

    read_identity = exact_run_reader()
    if read_identity is None:
        raise AssertionError("Canonical request identity requires a native exact accessor")

    helper = runpy.run_path(str(Path(__file__).with_name("check_foreground.py")))
    request, middleware_request = helper["request"], helper["middleware_request"]
    persistence = open_persistence(profile_scope(home=home))
    routing = SessionStore(config=GatewayConfig(), sessions_dir=home / "sessions")
    routing._db, routing._persistence_beside = persistence, lambda pinned: pinned
    runner = SimpleNamespace(_draining=False, session_store=routing,
                             config=SimpleNamespace(multiplex_profiles=False))
    authority = SessionAuthority(runner, profile_id=str(home), instance_id="identity-acceptance",
                                 epoch=persistence.runtime.begin_epoch(instance_id="identity-acceptance"),
                                 persistence=persistence)
    runner.session_authority = authority
    # Only this fixture claims rows. The HTTP adapter still admits canonical
    # Runs, and execute_admission supplies their real per-execution context.
    authority._schedule = lambda ref: None
    runner._adapter_for_source = lambda source: adapter
    previous_runner, previous_db = getattr(adapter, "gateway_runner", None), getattr(adapter, "_session_db", None)
    adapter.gateway_runner, adapter._session_db = runner, persistence
    headers = {"Authorization": "Bearer " + "a" * 40, "X-HFP-Bridge-Token": "b" * 40}
    store, callbacks, workers, bindings = bridge.store, {}, [], []
    manager = native_plugins._plugin_manager
    manifest = PluginManifest(name="compat-run-identity", version="0.0.0", source="user")
    manager._plugins[manifest.name] = LoadedPlugin(manifest=manifest, enabled=True)
    context = PluginContext(manifest, manager)
    observations = []

    def observer(kind):
        def receive(**kwargs):
            observations.append((kind, str(kwargs.get("session_id") or ""),
                                 read_identity(), kwargs.get("turn_id")))
        return receive
    handles = [context.register_hook("pre_llm_call", observer("llm")),
               context.register_hook("pre_tool_call", observer("tool"))]

    def observe(session, expected, identity, *, parent="", tool_name="terminal"):
        assert read_identity() == identity
        turn = "identity-observation-" + uuid.uuid4().hex
        agent = SimpleNamespace(session_id=session, model="compat/model", platform="api_server",
                                _parent_session_id=parent, _user_id="api", _persist_disabled=False,
                                _current_turn_id=turn, _inherited_conversation_id=parent)
        blocked = []
        llm = _collect_pre_llm_call_context(agent, effective_task_id=turn, turn_id=turn,
            original_user_message="Synthetic identity acceptance; never execute a tool.",
            messages=[], conversation_history=[], blocks=blocked)
        ids = tool_hook_ids(agent, turn, "identity-tool-" + uuid.uuid4().hex)
        tool, _ = _dispatch_pre_tool_call_hooks(tool_name, {}, **ids)
        actual = [(kind, value) for kind, sid, value, stamp in observations
                  if sid == session and stamp == turn]
        assert actual == [("llm", identity), ("tool", identity)], actual
        if expected == "allowed":
            assert llm and not blocked and not tool, (session, llm, blocked, tool)
        elif expected == "restricted":
            assert llm and not blocked and tool, (session, llm, blocked, tool)
        else:
            assert expected == "blocked" and blocked and tool, (session, llm, blocked, tool)

    def binding(*, caller="+919876543210", background=False):
        name = "hfp-identity-" + uuid.uuid4().hex
        store.bind(session_id=name, call_id="identity-call-" + uuid.uuid4().hex, profile="default",
                   number=caller, policy={"admin": True, "tools": [], "background_tasks": background}, ttl=300)
        bindings.append(name)
        return name

    def managed(lease, *, conversation=None):
        root = store.manage(conversation or uuid.uuid4().hex, lease)
        create_session(store, root, "default")
        return root

    async def submit(root, lease, text):
        response = await middleware_request(app, request("POST", "/v1/runs", {
            "session_id": root, "input": text,
        }, headers={**headers, "X-HFP-Binding": lease, "Idempotency-Key": uuid.uuid4().hex,
                    "X-Hermes-Session-Key": "compat-reused-approval-route"}), adapter._handle_runs)
        assert response.status == 202, response.text
        run_id = json.loads(response.text)["run_id"]
        assert store.run_binding(run_id)["root_id"] == root
        return run_id

    async def handle(event):
        await callbacks[read_identity()](event)
        execution_result.get()["result"] = {"final_response": "Synthetic identity observation", "messages": []}
        return "Synthetic identity observation"
    runner._handle_message = handle

    async def execute(root, identity, callback):
        callbacks[identity] = callback
        record = persistence.admissions.claim(epoch=authority.epoch, session_id=root)
        assert record and record.request_id == identity
        row, response, outcome = admission_row(record), "", "completed"
        try:
            response = await execute_admission(authority, SessionRef(authority.profile_id, root), row)
        except asyncio.CancelledError:
            outcome = "interrupted"
            raise
        except Exception:
            outcome = "failed"
            raise
        finally:
            captured = authority.pending_results.pop(row["admission_id"], {"result": {"failed": True}, "usage": {}})
            finish_result(persistence, epoch=authority.epoch, row=row, response=response,
                          outcome=outcome, result=captured)
            waiter = authority.waiters.pop(row["admission_id"], None)
            if waiter is not None and not waiter.done():
                waiter.set_result(None)
        assert read_identity() is None

    try:
        with bind_profile_scope(home, hydrate_secrets=False):
            assert read_identity() is None
            first_binding = binding()
            conversation = uuid.uuid4().hex
            root = managed(first_binding, conversation=conversation)
            observe(root, "blocked", None)
            first_id = await submit(root, first_binding, "First synthetic phone request")
            released = asyncio.Event()
            descendants = []
            async def first(event):
                assert event.text == "First synthetic phone request"
                observe(root, "allowed", first_id)
                await asyncio.to_thread(observe, root, "allowed", first_id)
                child = "identity-compressed-" + uuid.uuid4().hex
                persistence.lineage.publish_compression_child(
                    root, CompressionChild(child, "api_server", profile_name="default"),
                    [NewMessage("user", "Synthetic identity summary")], require_compression_lease=False)
                delegate = "identity-delegate-" + uuid.uuid4().hex
                persistence.sessions.create(NewSession(delegate, "tool", parent_session_id=child,
                    lineage_kind=SessionLineageKind.DELEGATE, profile_name="default"))
                descendants.extend([child, delegate])
                observe(child, "allowed", first_id, parent=root)
                await asyncio.to_thread(observe, delegate, "allowed", first_id, parent=child)
                async def late():
                    await released.wait()
                    for session in [root, *descendants]:
                        observe(session, "blocked", first_id, parent=root)
                workers.append(asyncio.create_task(late()))
            await execute(root, first_id, first)
            store.revoke(first_binding)

            # The native conversation/approval route is reused, but an inherited
            # old worker must retain the revoked first request's exact identity.
            second_binding = binding()
            assert managed(second_binding, conversation=conversation) == root
            second_id = await submit(root, second_binding, "Second synthetic phone request")
            assert second_id != first_id
            async def second(event):
                observe(root, "allowed", second_id)
                for session in descendants:
                    observe(session, "allowed", second_id, parent=root)
                released.set()
                await asyncio.gather(*workers)
                observe(root, "allowed", second_id)
            await execute(root, second_id, second)

            # Independent callers execute concurrently despite the shared
            # approval-route header; no task can borrow another root's grant.
            other_binding = binding(caller="+919876543211")
            other_root = managed(other_binding)
            left = await submit(root, second_binding, "Concurrent left")
            right = await submit(other_root, other_binding, "Concurrent right")
            entered = [asyncio.Event(), asyncio.Event()]
            async def concurrent(index, own, foreign, identity):
                observe(own, "allowed", identity)
                entered[index].set()
                await entered[1-index].wait()
                await asyncio.to_thread(observe, own, "allowed", identity)
                observe(foreign, "blocked", identity)
            await asyncio.gather(
                execute(root, left, lambda event: concurrent(0, root, other_root, left)),
                execute(other_root, right, lambda event: concurrent(1, other_root, root, right)))

            # Native Chat/Responses admission namespaces are distinct from a
            # caller-supplied key that happens to look like a known Runs ID.
            chat_id = adapter._chat_request_id(request("POST", "/v1/chat/completions", headers={
                **headers, "Idempotency-Key": second_id}))
            assert chat_id.startswith("chat:") and chat_id != second_id
            ordinary_root = "identity-ordinary-" + uuid.uuid4().hex
            admit_api_turn(adapter, session_id=ordinary_root, request_id=chat_id,
                user_message="run_spoofed", conversation_history=[],
                relay_metadata={"admitted_request_id": second_id, "run_id": second_id})
            async def ordinary(event):
                assert read_identity() == chat_id
                observe(root, "blocked", chat_id)
            await execute(ordinary_root, chat_id, ordinary)

            # Even a non-API principal executing on an API-source session cannot
            # inherit a prior API request's identity from payload or route.
            spoof = "run_non_api_" + uuid.uuid4().hex
            persistence.admissions.admit(epoch=authority.epoch, principal_id="local",
                session_id=ordinary_root, request_id=spoof,
                payload={"text": "Never execute", "admitted_request_id": second_id})
            async def non_api(event):
                observe(root, "blocked", None)
            # The callback lookup is test routing only; real identity remains None.
            callbacks[None] = non_api
            await execute(ordinary_root, spoof, non_api)

            # Exercise the registered persistent-task API, its real task registry
            # and Runs middleware instead of manufacturing run associations.
            tasks = bridge.tasks
            previous_task_api = tasks.api
            class InProcessAPI:
                async def request(self, method, path, *, bridge=False, **kwargs):
                    assert method == "POST" and path == "v1/runs"
                    response = await middleware_request(app, request(method, "/" + path,
                        kwargs["json"], headers={**headers, **kwargs.get("headers", {})}), adapter._handle_runs)
                    assert response.status == 202, response.text
                    return json.loads(response.text)
                async def stop(self, run_id):
                    response = await adapter._handle_stop_run(request("POST", "/v1/runs/" + run_id + "/stop",
                        headers=headers, match_info={"run_id": run_id}))
                    assert response.status == 200, response.text
            tasks.api = InProcessAPI()
            task_rows = []
            try:
                task_parent = binding(background=True)
                task_conversation = uuid.uuid4().hex
                managed(task_parent, conversation=task_conversation)
                task_handler = next(r.handler for r in app.router.routes()
                    if r.method == "POST" and r.resource.canonical == "/v1/hfp/tasks/submit")
                for continued in (True, False):
                    response = await task_handler(request("POST", "/v1/hfp/tasks/submit", {
                        "binding_id": task_parent, "conversation_id": task_conversation,
                        "request_id": uuid.uuid4().hex, "text": "Synthetic registered task",
                        "relationship": "new" if continued else "independent", "continue_after_call": continued,
                    }, headers=headers))
                    assert response.status == 200, response.text
                    task_id = json.loads(response.text)["task_id"]
                    await asyncio.gather(*tuple(tasks.children))
                    row = tasks.registry.get(task_id)
                    assert row["status"] == "accepted" and row["run_id"]
                    assert store.run_binding(row["run_id"])["binding_id"] == row["binding_id"]
                    task_rows.append(row)
                    bindings.append(row["binding_id"])
                continued, call_bound = task_rows
                assert continued["session_id"] != call_bound["session_id"]
                entered_tasks = [asyncio.Event(), asyncio.Event()]
                parent_revoked = asyncio.Event()
                async def native_task(index, row):
                    observe(row["session_id"], "allowed", row["run_id"])
                    entered_tasks[index].set()
                    await entered_tasks[1-index].wait()
                    if index == 0:
                        store.revoke(task_parent)
                        parent_revoked.set()
                        observe(row["session_id"], "allowed", row["run_id"])
                        tasks.registry.update(row["task_id"], status="stopping")
                        observe(row["session_id"], "blocked", row["run_id"])
                    else:
                        await parent_revoked.wait()
                        observe(row["session_id"], "blocked", row["run_id"])
                await asyncio.gather(*(execute(row["session_id"], row["run_id"],
                    lambda event, index=index, row=row: native_task(index, row))
                    for index, row in enumerate(task_rows)))
            finally:
                for row in task_rows:
                    tasks.registry.update(row["task_id"], status="cancelled", continue_after_call=False,
                                          delivery="cancelled")
                    store.revoke(row["binding_id"])
                    tasks.capacity.release(row["task_id"])
                tasks.api = previous_task_api

            # A real native one-shot workflow supplies the follow-up admission.
            # Hooks permit only its narrow decision tool, then revoke on expiry.
            from datetime import datetime, timezone
            from cron.jobs import claim_job_for_fire
            from cron.executions import create_execution, mark_execution_running, finish_execution
            from hfp_mcp.hermes_sessions import create_followup
            workflow = bridge.workflows
            scheduled = workflow.schedule({"request_id": "identity-followup-" + uuid.uuid4().hex,
                "number": "+919876543210", "purpose": "Synthetic follow-up; never call or deliver",
                "run_at": datetime.fromtimestamp(time.time()+3600, timezone.utc).isoformat()}, "")
            key = scheduled["callback"]["id"]
            decision_row = workflow.store.get(key)
            execution = None
            try:
                with workflow.jobs.scope():
                    assert claim_job_for_fire(decision_row["cron_job_id"], force=True)
                    execution = create_execution(decision_row["cron_job_id"], source="builtin",
                        scheduled_instant=datetime.fromtimestamp(decision_row["run_at"], timezone.utc).isoformat())
                    assert mark_execution_running(execution["id"])
                _, attempt, _ = workflow.admit(key, decision_row["cron_job_id"], execution["id"])
                workflow.store.update_attempt(key, attempt["id"], status="deciding", decision_deadline=time.time()+120)
                decision_root = create_followup(workflow, key, attempt["id"])
                response = await middleware_request(app, request("POST", "/v1/runs", {
                    "session_id": decision_root, "input": "Synthetic decision; never perform an action",
                }, headers={**headers, "Idempotency-Key": uuid.uuid4().hex,
                            "X-HFP-Workflow": key, "X-HFP-Attempt": attempt["id"]}), adapter._handle_runs)
                assert response.status == 202, response.text
                decision_id = json.loads(response.text)["run_id"]
                assert workflow.store.get(key)["attempts"][0]["decision_run_id"] == decision_id
                async def decide(event):
                    observe(decision_root, "allowed", decision_id, tool_name="hfp_phone_apply_followup_decision")
                    observe(decision_root, "restricted", decision_id)
                    workflow.store.update_attempt(key, attempt["id"], decision_deadline=0)
                    observe(decision_root, "blocked", decision_id, tool_name="hfp_phone_apply_followup_decision")
                await execute(decision_root, decision_id, decide)
            finally:
                if execution is not None:
                    with workflow.jobs.scope():
                        finish_execution(execution["id"], success=True)
                workflow.cancel(key)

            cancelled = await submit(other_root, other_binding, "Synthetic cancelled request")
            started, cancelled_release = asyncio.Event(), asyncio.Event()
            async def cancellable(event):
                observe(other_root, "allowed", cancelled)
                async def late_cancelled():
                    await cancelled_release.wait()
                    observe(other_root, "blocked", cancelled)
                workers.append(asyncio.create_task(late_cancelled()))
                started.set()
                await asyncio.Event().wait()
            task = asyncio.create_task(execute(other_root, cancelled, cancellable))
            await started.wait()
            store.revoke(other_binding)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            assert task.cancelled() and read_identity() is None
            cancelled_release.set()
            await asyncio.gather(*workers)

            # No active execution exists here: even a known run-shaped approval
            # key must not authorize the reusable phone session.
            token = set_current_session_key(second_id)
            try:
                observe(root, "blocked", None)
            finally:
                reset_current_session_key(token)
            print("PASS: exact canonical request identity through native Runs admission, actual LLM/tool hooks, "
                  "thread/compression/delegate contexts, sequential/concurrent callers, revoked late workers, "
                  "ordinary/non-API spoof refusal, registered parallel/background tasks, restricted follow-up decisions "
                  "and cancellation reset; no provider/tool execution")
    finally:
        for lease in bindings:
            store.revoke(lease)
        for task in workers:
            if not task.done():
                task.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        native_tasks = tuple(adapter._active_run_tasks.values())
        for task in native_tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*native_tasks, return_exceptions=True)
        for handle in handles:
            handle.dispose()
        manager._plugins.pop(manifest.name, None)
        adapter.gateway_runner, adapter._session_db = previous_runner, previous_db
        persistence.close()
