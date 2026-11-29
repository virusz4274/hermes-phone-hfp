import httpx
import pytest

from hfp_mcp.hermes_api import REQUIRED, HermesAPI
from hfp_mcp.routing import Endpoint


@pytest.fixture
def endpoint(monkeypatch):
    monkeypatch.setenv("TEST_API_TOKEN", "a" * 40)
    monkeypatch.setenv("TEST_BRIDGE_TOKEN", "b" * 40)
    return Endpoint(
        "default", "http://localhost:8642", "TEST_API_TOKEN", "TEST_BRIDGE_TOKEN"
    )


async def test_runs_retry_exact_identity_then_consume_native_events(endpoint):
    creates = []

    def handler(request):
        path = request.url.path
        if path == "/v1/runs":
            creates.append(request)
            if len(creates) == 1:
                raise httpx.ReadError("connection lost after submission")
            return httpx.Response(202, json={"run_id": "run-1"})
        if path.endswith("/events"):
            return httpx.Response(
                200,
                text='data: {"event":"message.delta","delta":"Done."}\n\ndata: {"event":"run.completed"}\n\n',
            )
        return httpx.Response(200, json={"status": "completed", "output": "Done."})

    api = HermesAPI(endpoint, transport=httpx.MockTransport(handler))
    events = [
        event
        async for event in api.events(
            session_id="hfp-a", caller_id="caller-a", text="book", request_id="req-a"
        )
    ]
    assert creates[0].content == creates[1].content
    assert (
        creates[0].headers["Idempotency-Key"]
        == creates[1].headers["Idempotency-Key"]
        == "req-a"
    )
    assert events[0] == {
        "event": "message.delta",
        "delta": "Done.",
        "type": "message.delta",
    }
    assert events[-1]["status"] == "completed"
    await api.close()


async def test_wrong_profile_bridge_rejected(endpoint):
    def handler(request):
        if request.url.path.endswith("hfp/capabilities"):
            assert request.headers["X-HFP-Bridge-Token"] == "b" * 40
            return httpx.Response(200, json={"version": 1, "profile": "wrong"})
        return httpx.Response(200, json={"features": {key: True for key in REQUIRED}})

    api = HermesAPI(endpoint, transport=httpx.MockTransport(handler))
    with pytest.raises(RuntimeError, match="profile mismatch"):
        await api.check()
    await api.close()


async def test_disconnected_event_stream_reattaches_without_new_run(endpoint):
    counts = {"creates": 0, "events": 0}

    def handler(request):
        if request.url.path == "/v1/runs":
            counts["creates"] += 1
            return httpx.Response(202, json={"run_id": "run-1"})
        if request.url.path.endswith("/events"):
            counts["events"] += 1
            raise httpx.ReadError("dropped stream")
        return httpx.Response(200, json={"status": "completed", "output": "Done"})

    api = HermesAPI(endpoint, transport=httpx.MockTransport(handler))
    events = [
        event
        async for event in api.events(
            session_id="hfp-a", caller_id="a", text="book", request_id="request"
        )
    ]
    assert counts["creates"] == 1
    assert events[-1]["output"] == "Done"
    await api.close()


async def test_early_consumer_close_stops_exact_run(endpoint):
    stopped = []

    def handler(request):
        if request.url.path == "/v1/runs":
            return httpx.Response(202, json={"run_id": "run-exact"})
        if request.url.path.endswith("/events"):
            return httpx.Response(
                200, text='data: {"event":"message.delta","delta":"Working"}\n\n'
            )
        if request.url.path.endswith("/stop"):
            stopped.append(request.url.path)
            return httpx.Response(200, json={"status": "stopping"})
        raise AssertionError(request.url.path)

    api = HermesAPI(endpoint, transport=httpx.MockTransport(handler))
    events = api.events(
        session_id="hfp-a", caller_id="a", text="book", request_id="req-a"
    )
    await anext(events)
    await events.aclose()
    assert stopped == ["/v1/runs/run-exact/stop"]
    await api.close()


@pytest.mark.parametrize("sequence_field", ["id", "seq"])
async def test_reconnected_stream_resumes_cursor_and_ignores_replay(endpoint, sequence_field):
    streams, creates = [], []

    def frame(seq, delta):
        if sequence_field == "id":
            return f'id: {seq}\ndata: {{"event":"message.delta","delta":"{delta}"}}\n\n'
        return f'data: {{"event":"message.delta","delta":"{delta}","seq":{seq}}}\n\n'

    def handler(request):
        if request.url.path == "/v1/runs":
            creates.append(request)
            return httpx.Response(202, json={"run_id": "run-exact"})
        if request.url.path.endswith("/events"):
            streams.append(request)
            # An overlapping proxy/cache replay must also be harmless even
            # though native Hermes honors the supplied cursor.
            replay = frame(0, "First.")
            if len(streams) > 1:
                replay += frame(1, "Second.")
            return httpx.Response(200, text=replay)
        if request.url.path == "/v1/runs/run-exact":
            return httpx.Response(200, json={
                "status": "running" if len(streams) == 1 else "completed",
                "output": "First. Second.",
            })
        raise AssertionError(request.url.path)

    api = HermesAPI(endpoint, transport=httpx.MockTransport(handler))
    try:
        events = [event async for event in api.events(
            session_id="hfp-a", caller_id="a", text="book", request_id="req-a"
        )]
    finally:
        await api.close()

    assert len(creates) == 1
    assert "Last-Event-ID" not in streams[0].headers
    assert streams[1].headers["Last-Event-ID"] == "0"
    assert [event["delta"] for event in events if "delta" in event] == ["First.", "Second."]
    assert events[-1]["status"] == "completed"


async def test_sse_event_name_is_scoped_to_its_frame(endpoint):
    def handler(request):
        if request.url.path == "/v1/runs":
            return httpx.Response(202, json={"run_id": "run-exact"})
        if request.url.path.endswith("/events"):
            return httpx.Response(200, text=(
                'event: approval.request\ndata: {"request_id":"approval-1"}\n\n'
                'data: {"output":"Done."}\n\n'
            ))
        return httpx.Response(200, json={"status": "completed", "output": "Done."})

    api = HermesAPI(endpoint, transport=httpx.MockTransport(handler))
    try:
        events = [event async for event in api.events(
            session_id="hfp-a", caller_id="a", text="book", request_id="req-a"
        )]
    finally:
        await api.close()
    assert events[0]["type"] == "approval.request"
    assert events[1]["type"] == ""


async def test_transient_status_outage_reconnects_existing_run(endpoint):
    counts = {"create": 0, "events": 0, "status": 0, "stop": 0}

    def handler(request):
        if request.url.path == "/v1/runs":
            counts["create"] += 1
            return httpx.Response(202, json={"run_id": "run-exact"})
        if request.url.path.endswith("/events"):
            counts["events"] += 1
            if counts["events"] == 1:
                raise httpx.ReadError("gateway temporarily unavailable")
            return httpx.Response(200, text='id: 0\ndata: {"event":"run.completed"}\n\n')
        if request.url.path.endswith("/stop"):
            counts["stop"] += 1
            return httpx.Response(200, json={"status": "stopping"})
        counts["status"] += 1
        if counts["status"] == 1:
            raise httpx.ReadError("gateway temporarily unavailable")
        return httpx.Response(200, json={"status": "completed", "output": "Done."})

    api = HermesAPI(endpoint, transport=httpx.MockTransport(handler))
    try:
        events = [event async for event in api.events(
            session_id="hfp-a", caller_id="a", text="book", request_id="req-a"
        )]
    finally:
        await api.close()
    assert events[-1]["status"] == "completed"
    assert counts == {"create": 1, "events": 2, "status": 2, "stop": 0}


@pytest.mark.parametrize('retained_stream', [True, False])
async def test_interrupted_run_is_terminal_without_reconnect_or_stop(endpoint, retained_stream):
    counts = {'create': 0, 'events': 0, 'status': 0, 'stop': 0}
    state = {'run_id': 'run-exact', 'status': 'interrupted',
             'error': 'Gateway shutdown interrupted the run.'}

    def handler(request):
        if request.url.path == '/v1/runs':
            counts['create'] += 1
            return httpx.Response(202, json={'run_id': 'run-exact'})
        if request.url.path.endswith('/events'):
            counts['events'] += 1
            if not retained_stream:
                # A restarted gateway retains the durable result but may no
                # longer have the previous process's in-memory event stream.
                return httpx.Response(404, json={'error': 'Run stream unavailable'})
            return httpx.Response(200, text='id: 0\ndata: {"event":"run.interrupted","seq":0}\n\n')
        if request.url.path.endswith('/stop'):
            counts['stop'] += 1
            return httpx.Response(200, json=state)
        assert request.url.path == '/v1/runs/run-exact'
        counts['status'] += 1
        return httpx.Response(200, json=state)

    api = HermesAPI(endpoint, transport=httpx.MockTransport(handler))
    try:
        events = [event async for event in api.events(
            session_id='hfp-a', caller_id='a', text='book', request_id='req-a'
        )]
    finally:
        await api.close()
    assert events[-1] == {'type': 'result', **state}
    assert counts == {'create': 1, 'events': 1, 'status': 1, 'stop': 0}
