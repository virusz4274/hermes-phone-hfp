import asyncio
import time
from types import SimpleNamespace

import pytest

from hfp_mcp import phone_controller as controller_module
from hfp_mcp.phone_controller import PhoneController
from hfp_mcp.routing import RoutingConfig
from tests.test_phone_routing import routing_data


class _API:
    async def check(self):
        return {}

    async def bind(self, call_id, *args, **kwargs):
        return {"session_id": f"binding-{call_id}", "caller_id": "caller"}

    async def revoke(self, session_id):
        pass

    async def stop(self):
        pass

    async def close(self):
        pass


class _Voice:
    name = "test"

    def __init__(self):
        self.started = False
        self.stopped = False

    async def start(self, *args):
        self.started = True

    async def stop(self):
        self.stopped = True

    def healthy(self):
        return True


def _idle_state():
    return {
        "connection": {"state": "disconnected"},
        "call": {"id": None, "state": "idle"},
    }


def _set_call(state, phase, *, number="+919876543210"):
    state["call"] = {
        "id": "call-1",
        "state": phase,
        "remote_number": number,
        "remote_number_verified": bool(number),
    }


def _controller(state, **kwargs):
    calls = SimpleNamespace(answers=[], ends=[], voices=[], bindings=[])

    async def answer(call_id):
        calls.answers.append(call_id)
        state["call"]["state"] = "active"

    async def end(call_id):
        calls.ends.append(call_id)
        state["call"] = {"id": None, "state": "idle"}

    def voice(*args):
        result = _Voice()
        calls.voices.append(result)
        return result

    class API(_API):
        async def bind(self, call_id, *args, **kwargs):
            calls.bindings.append(call_id)
            return await super().bind(call_id, *args, **kwargs)

    config = RoutingConfig.parse({**routing_data(), "auto_reconnect": True})
    return PhoneController(
        config, snapshot=lambda: state, answer=answer, end=end,
        make_voice=voice, api_factory=lambda endpoint: API(), **kwargs,
    ), calls


async def _wait_for(predicate):
    async with asyncio.timeout(2):
        while not predicate():
            await asyncio.sleep(0.01)


@pytest.mark.parametrize("phase", ["incoming", "active"])
async def test_pending_reconnect_does_not_block_call_admission(phase):
    state = _idle_state()
    entered, release = asyncio.Event(), asyncio.Event()

    async def connect():
        entered.set()
        await release.wait()
        return {"ok": True}

    controller, calls = _controller(state, connect=connect)
    controller.start()
    try:
        await asyncio.wait_for(entered.wait(), 2)
        state["connection"]["state"] = "connected"
        _set_call(state, phase)
        await _wait_for(lambda: controller.status.get("state") == "ready")
        assert not controller._reconnect_task.done()
        assert calls.answers == (["call-1"] if phase == "incoming" else [])
        assert calls.voices[0].started
        assert calls.ends == []
        release.set()
        await controller._reconnect_task
    finally:
        await controller.close()


@pytest.mark.parametrize("raises", [False, True])
async def test_late_reconnect_failure_does_not_fail_admitted_call(raises, caplog):
    state = _idle_state()
    entered, release = asyncio.Event(), asyncio.Event()

    async def connect():
        entered.set()
        await release.wait()
        if raises:
            raise RuntimeError("delayed connection failure")
        return {"ok": False, "error": "delayed connection failure"}

    controller, calls = _controller(state, connect=connect)
    controller.start()
    try:
        await asyncio.wait_for(entered.wait(), 2)
        state["connection"]["state"] = "connected"
        _set_call(state, "active")
        await _wait_for(lambda: controller.status.get("state") == "ready")
        release.set()
        await controller._reconnect_task
        assert "Automatic HFP reconnect failed" in caplog.text
        assert controller.call_id == "call-1"
        assert controller.status["state"] == "ready"
        assert calls.ends == []
        assert not calls.voices[0].stopped
    finally:
        await controller.close()


async def test_reconnect_retry_keeps_thirty_second_start_cadence(monkeypatch):
    state, clock, attempts = _idle_state(), [100.0], []
    monkeypatch.setattr(controller_module, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    async def connect():
        attempts.append(clock[0])
        return {"ok": False, "error": "phone unavailable"}

    controller, _ = _controller(state, connect=connect)
    try:
        controller._maybe_start_reconnect(state)
        await controller._reconnect_task
        assert attempts == [100.0]
        assert controller._next_connect == 130.0
        clock[0] = 129.9
        previous = controller._reconnect_task
        controller._maybe_start_reconnect(state)
        assert controller._reconnect_task is previous
        clock[0] = 130.0
        controller._maybe_start_reconnect(state)
        await controller._reconnect_task
        assert attempts == [100.0, 130.0]
    finally:
        await controller.close()


async def test_pending_reconnect_stays_single_even_after_retry_deadline(monkeypatch):
    state, clock, attempts = _idle_state(), [100.0], []
    release = asyncio.Event()
    monkeypatch.setattr(controller_module, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    async def connect():
        attempts.append(clock[0])
        await release.wait()

    controller, _ = _controller(state, connect=connect)
    try:
        controller._maybe_start_reconnect(state)
        await _wait_for(lambda: attempts)
        previous = controller._reconnect_task
        clock[0] = 131.0
        controller._maybe_start_reconnect(state)
        assert controller._reconnect_task is previous
        assert attempts == [100.0]
        release.set()
        await previous
        controller._maybe_start_reconnect(state)
        await controller._reconnect_task
        assert attempts == [100.0, 131.0]
    finally:
        await controller.close()


@pytest.mark.parametrize("reason", ["disabled", "suspended", "connected", "call", "closing"])
async def test_ineligible_state_does_not_schedule_reconnect(reason):
    state, attempts = _idle_state(), []

    async def connect():
        attempts.append(True)

    controller, _ = _controller(state, connect=connect)
    if reason == "disabled":
        controller.config = RoutingConfig()
    elif reason == "suspended":
        controller.suspended = 1
    elif reason == "connected":
        state["connection"]["state"] = "connected"
    elif reason == "call":
        _set_call(state, "active")
    else:
        controller._closing = True
    controller._maybe_start_reconnect(state)
    assert controller._reconnect_task is None
    assert attempts == []
    await controller.close()


@pytest.mark.parametrize("changed", ["suspended", "connected", "call"])
async def test_reconnect_rechecks_state_before_callback(changed):
    state, attempts = _idle_state(), []

    async def connect():
        attempts.append(True)

    controller, _ = _controller(state, connect=connect)
    try:
        controller._maybe_start_reconnect(state)
        if changed == "suspended":
            controller.suspended = 1
        elif changed == "connected":
            state["connection"]["state"] = "connected"
        else:
            _set_call(state, "incoming")
        await controller._reconnect_task
        assert attempts == []
        assert controller._next_connect == 0
    finally:
        await controller.close()


async def test_close_cancels_owned_reconnect_and_prevents_new_attempts():
    state = _idle_state()
    entered, cancelled = asyncio.Event(), asyncio.Event()

    async def connect():
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    controller, _ = _controller(state, connect=connect)
    controller.start()
    await asyncio.wait_for(entered.wait(), 2)
    attempt = controller._reconnect_task
    await controller.close()
    assert cancelled.is_set()
    assert attempt.cancelled()
    assert controller.task.done()
    assert controller._reconnect_task is None
    controller._maybe_start_reconnect(state)
    assert controller._reconnect_task is None


@pytest.mark.parametrize("phase", ["incoming", "active"])
async def test_call_waits_for_handshake_and_initial_identity_sync(phase):
    state, synced = _idle_state(), asyncio.Event()
    state["connection"]["state"] = "handshaking"
    _set_call(state, phase)
    controller, calls = _controller(
        state, call_ready=lambda snapshot: snapshot["connection"]["state"] == "connected" and synced.is_set(),
    )
    controller.start()
    try:
        await asyncio.sleep(0.25)
        assert calls.bindings == calls.answers == calls.ends == []
        state["connection"]["state"] = "connected"
        await asyncio.sleep(0.25)
        assert calls.bindings == calls.answers == calls.ends == []
        synced.set()
        await _wait_for(lambda: controller.status.get("state") == "ready")
        assert calls.bindings == ["call-1"]
    finally:
        await controller.close()


async def test_unknown_caller_grace_starts_after_readiness(monkeypatch):
    state, synced, clock = _idle_state(), asyncio.Event(), [100.0]
    monkeypatch.setattr(controller_module, "time", SimpleNamespace(monotonic=lambda: clock[0], time=time.time))
    state["connection"]["state"] = "handshaking"
    _set_call(state, "incoming", number=None)
    controller, calls = _controller(state, call_ready=lambda snapshot: synced.is_set())
    controller.start()
    try:
        await asyncio.sleep(0.25)
        clock[0] = 110.0
        state["connection"]["state"] = "connected"
        await asyncio.sleep(0.25)
        assert calls.ends == []
        synced.set()
        await _wait_for(lambda: controller._seen == "call-1")
        assert controller._arrived == 110.0
        clock[0] = 111.9
        await asyncio.sleep(0.25)
        assert calls.ends == []
        clock[0] = 112.1
        await _wait_for(lambda: calls.ends)
        assert calls.ends == ["call-1"]
        assert calls.bindings == []
    finally:
        await controller.close()


async def test_disconnected_call_cleanup_runs_when_new_admission_is_unready():
    state, ready = _idle_state(), [True]
    state["connection"]["state"] = "connected"
    _set_call(state, "active")
    controller, calls = _controller(state, call_ready=lambda snapshot: ready[0])
    controller.start()
    try:
        await _wait_for(lambda: controller.status.get("state") == "ready")
        ready[0] = False
        state["connection"]["state"] = "disconnected"
        state["call"] = {"id": None, "state": "idle"}
        await _wait_for(lambda: controller.api is None)
        assert controller.call_id is None
        assert calls.voices[0].stopped
    finally:
        await controller.close()
