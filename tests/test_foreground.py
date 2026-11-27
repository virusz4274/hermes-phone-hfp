"""Isolated foreground leases cannot migrate to successor or ambiguous work."""
from contextlib import contextmanager
from dataclasses import asdict
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from hfp_mcp.caller_context import CallerStore
from hfp_mcp.foreground import ForegroundRequests
from hfp_mcp.hermes_bridge import PhoneBridge
from hfp_mcp.routing import RoutingConfig
from tests.test_phone_routing import routing_data


@pytest.fixture
def foreground(tmp_path, monkeypatch):
    store = CallerStore(tmp_path / "profile/hfp-phone/callers.sqlite3")
    bridge = PhoneBridge(RoutingConfig.parse(routing_data()), store, profile="default", profile_config={})
    records, admissions = {}, {}
    db = SimpleNamespace(
        scope=SimpleNamespace(name="default"),
        sessions=SimpleNamespace(get=records.get),
        admissions=SimpleNamespace(list=lambda *, session_id, pending_only=False: admissions.get(session_id, [])),
    )

    @contextmanager
    def native_db(*args, **kwargs):
        assert kwargs == {"read_only": True}
        yield db

    monkeypatch.setattr("hfp_mcp.hermes_sessions.native_db", native_db)

    def allocate(root="hfp-fg-one", *, call_id="call-one", run_id="run_first", started=True):
        parent = "hfp-parent-" + call_id
        with store._lock:
            exists = store.db.execute("SELECT 1 FROM bindings WHERE session_id=?", (parent,)).fetchone()
        if not exists:
            store.bind(session_id=parent, call_id=call_id, profile="default", number="+919876543210",
                       policy={"admin": True, "tools": []}, ttl=300)
        store.bind(session_id=root, call_id=call_id, profile="default", number="+919876543210",
                   policy={"admin": True, "tools": []}, ttl=300)
        bridge.foreground.allocate(root, parent)
        records[root] = SimpleNamespace(parent_session_id=None)
        body = {"session_id": root, "input": "Read the current time"}
        bridge.foreground.claim(root, "req-" + root, body)
        bridge.foreground.admitted(root, run_id)
        admissions[root] = [SimpleNamespace(principal_id="api", request_id=run_id,
                                           status="started" if started else "queued")]
        return root

    yield SimpleNamespace(store=store, bridge=bridge, records=records, admissions=admissions, allocate=allocate, db=db)
    store.close()


def test_foreground_authorizes_only_original_single_native_admission_and_descendants(foreground):
    f = foreground
    root = f.allocate()
    f.records["compressed"] = SimpleNamespace(parent_session_id=root)
    f.records["delegated"] = SimpleNamespace(parent_session_id="compressed")
    for member in (root, "compressed", "delegated"):
        assert f.bridge.before_llm(session_id=member)["context"]
        assert f.bridge.before_tool(session_id=member, tool_name="terminal") is None
        assert f.bridge.execution_binding(member)["binding_id"] == root
    f.records["unrelated-native"] = SimpleNamespace(parent_session_id=None)
    assert f.bridge.before_llm(session_id="unrelated-native") is None
    assert f.bridge.before_tool(session_id="unrelated-native", tool_name="terminal") is None


@pytest.mark.parametrize("status", ["queued", "terminal", "unknown"])
def test_foreground_native_not_started_denies_tools_and_llm(foreground, status):
    f = foreground
    root = f.allocate()
    f.admissions[root][0].status = status
    assert f.bridge.before_llm(session_id=root)["action"] == "block"
    assert f.bridge.before_tool(session_id=root, tool_name="terminal")["action"] == "block"


@pytest.mark.parametrize("tamper", ["wrong_run", "wrong_principal", "second_turn", "missing_root", "wrong_profile"])
def test_foreground_requires_exact_native_admission_evidence(foreground, tamper):
    f = foreground
    root = f.allocate()
    if tamper == "wrong_run":
        f.admissions[root][0].request_id = "run_other"
    elif tamper == "wrong_principal":
        f.admissions[root][0].principal_id = "owner"
    elif tamper == "second_turn":
        f.admissions[root].append(SimpleNamespace(principal_id="api", request_id="run_other", status="queued"))
    elif tamper == "missing_root":
        f.records.pop(root)
    else:
        f.db.scope.name = "other"
    assert f.bridge.before_llm(session_id=root)["action"] == "block"
    assert f.bridge.before_tool(session_id=root, tool_name="terminal")["action"] == "block"


def test_foreground_cannot_borrow_new_call_lease_after_revocation_or_missing_ancestry(foreground):
    f = foreground
    old = f.allocate()
    f.records["native-child"] = SimpleNamespace(parent_session_id=old)
    assert f.bridge.before_tool(session_id="native-child", tool_name="terminal") is None
    f.store.revoke(old)
    fresh = f.allocate("hfp-fg-two", run_id="run_second")
    assert f.bridge.before_tool(session_id=fresh, tool_name="terminal") is None
    assert f.bridge.before_tool(session_id="native-child", tool_name="terminal")["action"] == "block"
    f.records.pop("native-child")
    f.records.pop(old)
    assert f.bridge.before_tool(session_id="native-child", tool_name="terminal")["action"] == "block"
    assert f.bridge.before_tool(session_id="unknown-child", parent_session_id=fresh,
                                tool_name="terminal")["action"] == "block"


def test_foreground_rejects_independent_admission_on_intermediate_descendant(foreground):
    f = foreground
    root = f.allocate()
    f.records["branch"] = SimpleNamespace(parent_session_id=root)
    f.records["leaf"] = SimpleNamespace(parent_session_id="branch")
    f.admissions["branch"] = [SimpleNamespace(request_id="unrelated", status="started", principal_id="api")]
    assert f.bridge.before_tool(session_id="leaf", tool_name="terminal")["action"] == "block"


def test_foreground_prevents_overlapping_leases_and_replaced_native_run(foreground):
    f = foreground
    root = f.allocate()
    with pytest.raises(PermissionError, match="already owns"):
        f.allocate("hfp-fg-other")
    with pytest.raises(PermissionError, match="cannot be replaced"):
        f.bridge.foreground.admitted(root, "run_other")
    with pytest.raises(PermissionError, match="immutable"):
        f.bridge.foreground.claim(root, "req-new", {"session_id": root, "input": "second"})


def test_foreground_owner_lookup_uses_the_same_native_proof(foreground):
    f = foreground
    root = f.allocate()
    body = {"source_endpoint": "owner", "binding_id": root, "run_id": "run_first"}
    assert f.bridge.owner_authority(body) == {"authorized": True, "profile": "default"}
    with pytest.raises(PermissionError):
        f.bridge.owner_authority({**body, "run_id": "run_other"})
    f.admissions[root][0].status = "terminal"
    with pytest.raises(PermissionError):
        f.bridge.owner_authority(body)


def test_foreground_parent_revocation_invalidates_all_authority_and_renewal(foreground):
    f = foreground
    root = f.allocate()
    f.store.revoke("hfp-parent-call-one")
    assert f.bridge.before_llm(session_id=root)["action"] == "block"
    assert f.bridge.before_tool(session_id=root, tool_name="terminal")["action"] == "block"
    with pytest.raises(PermissionError):
        f.bridge.foreground.check_binding(root)
    with pytest.raises(PermissionError):
        f.bridge.foreground.claim(root, "req-" + root, {"session_id": root, "input": "Read the current time"})


def test_foreground_unknown_worker_reader_failure_is_an_explicit_block(foreground, monkeypatch):
    f = foreground
    f.allocate()

    @contextmanager
    def failed_reader(*args, **kwargs):
        raise OSError("native reader unavailable")
        yield

    monkeypatch.setattr("hfp_mcp.hermes_sessions.native_db", failed_reader)
    assert f.bridge.before_llm(session_id="unseen-uuid")["action"] == "block"
    assert f.bridge.before_tool(session_id="unseen-uuid", tool_name="terminal")["action"] == "block"


def test_foreground_request_claim_is_immutable_across_store_connections(foreground):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    f = foreground
    root = f.allocate()
    with f.store.db:
        f.store.db.execute("UPDATE foreground_requests SET request_key=NULL,fingerprint=NULL,run_id=NULL WHERE root_id=?", (root,))
    second = CallerStore(f.store.path)
    start = Barrier(2)

    def claim(owner, key):
        start.wait(timeout=5)
        try:
            owner.claim(root, key, {"session_id": root, "input": key})
            return "accepted"
        except PermissionError:
            return "denied"

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(claim, f.bridge.foreground, "first")
            other = pool.submit(claim, ForegroundRequests(second, "default"), "second")
            assert sorted([first.result(timeout=10), other.result(timeout=10)]) == ["accepted", "denied"]
    finally:
        second.close()


async def test_foreground_http_single_use_transport_stays_available_without_run_identity(foreground, monkeypatch):
    f = foreground
    monkeypatch.setenv("TEST_BRIDGE_TOKEN", "b" * 40)
    monkeypatch.setattr("hfp_mcp.foreground.readiness", lambda adapter=None: {"available": True, "missing": []})
    monkeypatch.setattr("hfp_mcp.hermes_compat.run_identity_readiness", lambda: {"available": False, "missing": ["accessor"]})
    app = web.Application()
    admitted = []

    async def native_runs(request):
        admitted.append(await request.json())
        return web.json_response({"run_id": "run_native"}, status=202)

    app.router.add_post("/v1/runs", native_runs)
    f.bridge.wire(app)
    secret = {"X-HFP-Bridge-Token": "b" * 40}
    async with TestClient(TestServer(app)) as client:
        capabilities = await (await client.get("/v1/hfp/capabilities", headers=secret)).json()
        assert capabilities["foreground_phone_requests"] is True
        assert capabilities["parallel_phone_tasks"] is False
        assert capabilities["in_call_delegation"] is False
        failed = await client.post("/v1/hfp/bindings", headers=secret, json={
            "number": "+919876543210", "call_id": "call-without-parent", "endpoint": "owner",
            "policy": "owner", "foreground": True,
        })
        assert failed.status == 403
        assert f.store.db.execute("SELECT active FROM bindings WHERE call_id='call-without-parent'").fetchall() == [(0,)]
        # Use the policy encoded by the real binding route, including all defaults.
        encoded = asdict(f.bridge.config.policies["owner"])
        encoded["tools"] = sorted(encoded["tools"])
        f.store.bind(session_id="hfp-call-parent", call_id="call-http", profile="default", number="+919876543210",
                     policy=encoded, ttl=300)
        response = await client.post("/v1/hfp/bindings", headers=secret, json={
            "number": "+919876543210", "call_id": "call-http", "endpoint": "owner",
            "policy": "owner", "foreground": True, "parent_binding_id": "hfp-call-parent",
        })
        assert response.status == 200
        lease = await response.json()
        root = lease["session_id"]
        assert root.startswith("hfp-fg-") and lease["foreground"] is True
        body = {"session_id": root, "input": "read the time"}
        headers = {**secret, "X-HFP-Foreground": root, "Idempotency-Key": "req-native"}
        assert (await client.post("/v1/runs", headers={**headers, "X-Hermes-Session-Key": "shared"}, json=body)).status == 403
        assert (await client.post("/v1/runs", headers=headers, json=body)).status == 202
        # An exact transport retry can only replay its same native run identity.
        assert (await client.post("/v1/runs", headers=headers, json=body)).status == 202
        assert (await client.post("/v1/runs", headers=headers, json={**body, "input": "different action"})).status == 403
        assert len(admitted) == 2
        with pytest.raises(PermissionError):
            f.store.binding(root)
        revoked = await client.delete("/v1/hfp/bindings/" + root, headers=secret)
        assert await revoked.json() == {"ok": True, "run_id": "run_native"}
        assert (await client.post("/v1/runs", headers=secret, json={"session_id": "hfp-chat-old", "input": "unsafe"})).status == 503


@pytest.mark.parametrize("revoke_fails", [False, True])
async def test_unexpected_foreground_allocation_failure_revokes_created_lease_and_keeps_cause(
    foreground, monkeypatch, revoke_fails,
):
    f = foreground
    monkeypatch.setenv("TEST_BRIDGE_TOKEN", "b" * 40)
    monkeypatch.setattr("hfp_mcp.foreground.readiness", lambda adapter=None: {"available": True, "missing": []})
    original = RuntimeError("allocation failed")
    failures, revocations = [], []

    def allocate(*args):
        raise original

    revoke = f.store.revoke

    def record_revoke(root):
        revocations.append(root)
        if revoke_fails:
            raise OSError("cleanup also failed")
        revoke(root)

    @web.middleware
    async def capture_failure(request, handler):
        try:
            return await handler(request)
        except RuntimeError as exc:
            failures.append(exc)
            return web.Response(status=500)

    monkeypatch.setattr(f.bridge.foreground, "allocate", allocate)
    monkeypatch.setattr(f.store, "revoke", record_revoke)
    app = web.Application(middlewares=[capture_failure])
    f.bridge.wire(app)
    async with TestClient(TestServer(app)) as client:
        response = await client.post("/v1/hfp/bindings", headers={"X-HFP-Bridge-Token": "b" * 40}, json={
            "number": "+919876543210", "call_id": "failed-allocation", "endpoint": "owner",
            "policy": "owner", "foreground": True,
        })
        assert response.status == 500
    assert failures == [original]
    assert len(revocations) == 1 and revocations[0].startswith("hfp-fg-")
    assert f.store.db.execute("SELECT active FROM bindings WHERE session_id=?", (revocations[0],)).fetchone() == (int(revoke_fails),)
    with pytest.raises(PermissionError):
        f.bridge.foreground.authorize(revocations[0])
