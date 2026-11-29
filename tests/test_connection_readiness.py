"""Automatic call handling waits for the current connection's initial CLCC."""

import asyncio
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest
import pytest_asyncio

from hfp_mcp import server
from hfp_mcp.hfp.protocol import ATProtocolError
from hfp_mcp.hfp.session import ATCommandError, ATCommandTimeout, ATConnectionClosed
from hfp_mcp.routing import RoutingConfig
from hfp_mcp.settings import RuntimeConfig
from hfp_mcp.state import ConnectionState, HFPState
from tests.test_phone_routing import routing_data


ADDRESS = "AA:BB:CC:DD:EE:FF"


@pytest_asyncio.fixture
async def connection(monkeypatch):
    state = HFPState()
    generation = state.set_connected(ADDRESS, object())
    context = server.RFCOMMConnectionContext(
        address=ADDRESS,
        generation=generation,
        sock=state.rfcomm_socket,
        loop=asyncio.get_running_loop(),
        event_queue=asyncio.Queue(),
        command_queue=asyncio.Queue(),
        broker=SimpleNamespace(abort=lambda _reason: None),
    )
    monkeypatch.setattr(server, "_state", state)
    monkeypatch.setattr(server, "_connection_context", context)
    monkeypatch.setattr(server, "_runtime_config", RuntimeConfig(device_address=ADDRESS))
    monkeypatch.setattr(server, "_request_ledger", None)
    monkeypatch.setattr(server, "_rfcomm_threads", {})
    monkeypatch.setattr(server, "_dispatcher_tasks", {})
    monkeypatch.setattr(server, "_session_tasks", {})
    monkeypatch.setattr(server, "_rfcomm_thread", None)
    monkeypatch.setattr(server, "_dispatcher_task", None)
    monkeypatch.setattr(server, "_at_broker", None)
    monkeypatch.setattr(server, "_profile_ref", None)
    controller = server._create_phone_controller(RoutingConfig.parse(routing_data()))
    return state, context, controller


async def test_call_readiness_requires_initial_sync_after_hfp_ready(connection):
    state, context, controller = connection
    state.set_handshake_complete(context.generation)

    assert not controller.call_ready(state.versioned_snapshot())
    context.initial_call_sync.set()
    assert controller.call_ready(state.versioned_snapshot())


@pytest.mark.parametrize("phase", [ConnectionState.CONNECTING, ConnectionState.HANDSHAKING, ConnectionState.DISCONNECTED])
async def test_initial_sync_cannot_make_unready_connection_callable(connection, phase):
    state, context, controller = connection
    context.initial_call_sync.set()
    state.connection_state = phase

    assert not controller.call_ready(state.versioned_snapshot())


@pytest.mark.parametrize("field,value", [("generation", 999), ("device_address", "11:22:33:44:55:66")])
async def test_call_readiness_rejects_snapshot_of_another_connection(connection, field, value):
    state, context, controller = connection
    state.set_handshake_complete(context.generation)
    context.initial_call_sync.set()
    snapshot = deepcopy(state.versioned_snapshot())
    snapshot["connection"][field] = value

    assert not controller.call_ready(snapshot)


async def test_call_readiness_rejects_retired_context(connection, monkeypatch):
    state, context, controller = connection
    state.set_handshake_complete(context.generation)
    context.initial_call_sync.set()
    snapshot = state.versioned_snapshot()
    monkeypatch.setattr(server, "_connection_context", None)

    assert not controller.call_ready(snapshot)


async def test_call_readiness_rechecks_current_generation(connection):
    state, context, controller = connection
    state.set_handshake_complete(context.generation)
    context.initial_call_sync.set()
    old_snapshot = state.versioned_snapshot()
    state.set_connected(ADDRESS, object())

    assert not controller.call_ready(old_snapshot)


def _fake_session(monkeypatch, state, context, *, query_error=None, after_query=None):
    entered = asyncio.Event()
    release = asyncio.Event()

    class Thread:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            pass

        def stop(self):
            pass

        def join(self, _timeout):
            pass

    class Handshaker:
        def __init__(self, *args, **kwargs):
            pass

        async def run(self):
            state.set_handshake_complete(context.generation)

    class Dispatcher:
        def __init__(self, *args, **kwargs):
            pass

        async def run(self):
            await asyncio.Event().wait()

        async def query_current_calls(self, *, timeout):
            assert timeout == 3.0
            entered.set()
            await release.wait()
            if after_query:
                after_query()
            if query_error:
                raise query_error
            return ()

    monkeypatch.setattr(server, "RFCOMMThread", Thread)
    monkeypatch.setattr(server, "HFPHandshaker", Handshaker)
    monkeypatch.setattr(server, "ATEventDispatcher", Dispatcher)
    return entered, release


async def _stop_dispatchers():
    tasks = tuple(server._dispatcher_tasks.values())
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.parametrize("query_error", [None, ATCommandError("AT+CLCC\r", "ERROR"), ATCommandTimeout("AT+CLCC\r", "timeout"), ATProtocolError("malformed CLCC entry")])
async def test_session_marks_call_ready_after_initial_query_settles(connection, monkeypatch, query_error):
    state, context, controller = connection
    entered, release = _fake_session(monkeypatch, state, context, query_error=query_error)
    task = asyncio.create_task(server._run_handshake_and_session(context))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        assert state.connection_state == ConnectionState.CONNECTED
        assert not context.initial_call_sync.is_set()
        assert not controller.call_ready(state.versioned_snapshot())

        release.set()
        await asyncio.wait_for(task, 1)

        assert context.initial_call_sync.is_set()
        assert controller.call_ready(state.versioned_snapshot())
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await _stop_dispatchers()


async def test_cancelled_initial_query_does_not_admit_calls(connection, monkeypatch):
    state, context, controller = connection
    entered, _release = _fake_session(monkeypatch, state, context)
    task = asyncio.create_task(server._run_handshake_and_session(context))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert not context.initial_call_sync.is_set()
        assert not controller.call_ready(state.versioned_snapshot())
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await _stop_dispatchers()


async def test_unexpected_initial_query_failure_does_not_admit_calls(connection, monkeypatch):
    state, context, controller = connection
    entered, release = _fake_session(monkeypatch, state, context, query_error=RuntimeError("dispatcher failed"))
    task = asyncio.create_task(server._run_handshake_and_session(context))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        release.set()
        with pytest.raises(RuntimeError, match="dispatcher failed"):
            await task

        assert not context.initial_call_sync.is_set()
        assert not controller.call_ready(state.versioned_snapshot())
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await _stop_dispatchers()


async def test_completed_query_cannot_ready_replacement_connection(connection, monkeypatch):
    state, context, controller = connection

    def replace_connection():
        generation = state.set_connected(ADDRESS, object())
        replacement = replace(context, generation=generation, sock=state.rfcomm_socket, initial_call_sync=asyncio.Event())
        monkeypatch.setattr(server, "_connection_context", replacement)
        state.set_handshake_complete(generation)

    entered, release = _fake_session(monkeypatch, state, context, after_query=replace_connection)
    task = asyncio.create_task(server._run_handshake_and_session(context))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        release.set()
        await asyncio.wait_for(task, 1)

        assert not context.initial_call_sync.is_set()
        assert not server._connection_context.initial_call_sync.is_set()
        assert not controller.call_ready(state.versioned_snapshot())
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await _stop_dispatchers()


async def test_connection_closed_during_initial_query_does_not_admit_calls(connection, monkeypatch):
    state, context, controller = connection
    entered, release = _fake_session(
        monkeypatch,
        state,
        context,
        query_error=ATConnectionClosed("AT+CLCC\r", "disconnected"),
        after_query=lambda: state.set_disconnected(context.generation),
    )
    task = asyncio.create_task(server._run_handshake_and_session(context))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        release.set()
        await asyncio.wait_for(task, 1)

        assert not context.initial_call_sync.is_set()
        assert not controller.call_ready(state.versioned_snapshot())
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await _stop_dispatchers()
