"""Phone dialogue stays usable while native task identity is unavailable."""

import time
from types import SimpleNamespace

import pytest

from hfp_mcp import server
from hfp_mcp.contracts import RequestLedger
from hfp_mcp.conversations import ConversationStore
from hfp_mcp.phone_controller import PhoneController
from hfp_mcp.phone_conversation import PhoneConversation
from hfp_mcp.routing import RoutingConfig
from tests.test_phone_routing import routing_data


def capabilities(*, identity=False, tasks=False):
    return {
        "conversation_sessions": True,
        "parallel_phone_tasks": tasks,
        "readiness": {"run_identity": {"available": identity}},
    }


def controller(*, continuity=True, ledger=None, voice="gemini_live"):
    data = routing_data()
    data["numbers"]["+919876543210"].update(continuity=continuity, voice=voice)
    state = {"call": {"id": "call-1", "state": "active", "direction": "incoming"}}
    c = PhoneController(RoutingConfig.parse(data), snapshot=lambda: state,
                        answer=None, end=None, make_voice=None, ledger=ledger)
    c.call_id, c._number = "call-1", "+919876543210"
    c.route = c.config.resolve(c._number)[0]
    c.binding = {"session_id": "hfp-binding", "caller_id": "alice", "persistent": True}
    c.capabilities = capabilities()
    return c


class DialogueAPI:
    def __init__(self):
        self.session_operations = []
        self.task_requests = []

    async def check(self):
        return capabilities()

    async def create_session(self, binding, conversation):
        self.session_operations.append(("create", conversation))
        return {"session_id": "hfp-chat-" + conversation}

    async def session_control(self, binding, session, action):
        self.session_operations.append((action, session))
        return {"status": "ok", "message": action}

    async def phone_tasks(self, *args, **kwargs):
        self.task_requests.append((args, kwargs))
        raise AssertionError("deferred tasks must not reach the native task API")

    async def events(self, **kwargs):
        raise AssertionError("deferred identity must not admit a native run")
        yield


def transcript(text, event_id):
    return {"session_id": "call-1", "provider": "gemini", "timestamp": time.time(),
            "direction": "input", "text": text, "event_id": event_id}


@pytest.mark.parametrize("declared", [{}, {"readiness": {}}, {"readiness": None},
                                    {"readiness": {"run_identity": {"available": False}}},
                                    {"parallel_phone_tasks": True}])
def test_unknown_or_missing_identity_never_enables_tasks(declared):
    c = controller()
    c.capabilities = declared
    assert not c.run_identity_available
    assert not c.native_tasks_available


@pytest.mark.parametrize("continuity", [False, True])
async def test_delegation_and_classic_events_are_rejected_before_admission(continuity):
    c = controller(continuity=continuity)
    c.api = DialogueAPI()
    if continuity:
        c.conversation = SimpleNamespace(submit=lambda *_: pytest.fail("task submitted"))
    result = await c.delegate(SimpleNamespace(name="ask_hermes", arguments={"task": "send a message"}, request_id="req"))
    assert result["status"] == "unavailable"
    assert "No task was started" in result["message"]
    events = [event async for event in c.events("send a message", "req")]
    assert events[0]["status"] == "failed"
    assert not c.work_started
    assert c.request_binding is None


async def test_retained_dialogue_and_confirmed_reset_work_without_tasks(tmp_path):
    ledger = RequestLedger(tmp_path / "calls.db")
    c = controller(ledger=ledger)
    c.api = DialogueAPI()
    engine = c.conversation = PhoneConversation(c, ConversationStore(ledger))
    try:
        await engine.start()
        assert engine.observer is None
        assert engine.writer is not None
        old = engine.conversation["id"]
        engine.capture(transcript("Remember our earlier discussion", "first"))
        assert (await engine.recall({}))["messages"][0]["text"] == "Remember our earlier discussion"
        context = await engine.context()
        assert "Hermes task delegation is unavailable" in context
        assert "Native task snapshot" not in context
        denied = await engine.submit("external task", SimpleNamespace(request_id="req", arguments={}))
        assert denied["status"] == "unavailable"
        assert (await engine.task_control({"action": "wait"}))["status"] == "unavailable"
        assert not engine.wait_for_confirmation
        confirmation = await engine.session_control({"action": "new"})
        engine.capture(transcript("Yes, start fresh", "confirm"))
        result = await engine.session_control({"action": "confirm", "confirmation_token": confirmation["confirmation_token"]})
        assert result["status"] == "ok"
        assert engine.conversation["id"] != old
        assert any(action == "archive" for action, _ in c.api.session_operations)
        assert not c.api.task_requests
    finally:
        await engine.close()
        ledger.close()


async def test_connection_status_reports_task_limitation_without_becoming_unavailable(tmp_path):
    ledger = RequestLedger(tmp_path / "calls.db")
    c = controller(ledger=ledger)
    c.api = DialogueAPI()
    engine = c.conversation = PhoneConversation(c, ConversationStore(ledger))
    try:
        await engine.start()
        result = await c.delegate(SimpleNamespace(name="phone_status", arguments={}, request_id="status"))
        assert result["status"] == "ok"
        assert result["hermes_tasks_available"] is False
        assert result["message"] == "Connected to Hermes."
        assert not c.api.task_requests
    finally:
        await engine.close()
        ledger.close()


@pytest.mark.parametrize("identity,tasks", [(False, False), (False, True), (True, False), (True, True)])
def test_gemini_declares_only_available_task_tools(monkeypatch, identity, tasks):
    monkeypatch.setattr(server, "_gemini_live_manager", None)
    monkeypatch.setattr(server, "_gemini_allowed_tools", frozenset())
    c = server._create_phone_controller(RoutingConfig.parse(routing_data()))
    c.route = c.config.resolve("+919876543210")[0]
    c.capabilities = capabilities(identity=identity, tasks=tasks)
    c.conversation = SimpleNamespace(capture=None, context=None, voice_ready=None)
    c.snapshot = lambda: {"call": {"direction": "incoming"}}
    voice = c.make_voice("gemini_live", c)
    allowed = voice.manager._allowed_tools
    assert {"phone_recall", "phone_session", "end_call", "phone_status"} <= allowed
    assert ("ask_hermes" in allowed) is (identity and tasks)
    assert ("hermes_task" in allowed) is (identity and tasks)


async def test_classic_route_is_rejected_before_answer_without_run_identity():
    c = controller(continuity=False, voice="classic")
    c.api_factory = lambda _: DialogueAPI()
    answered = []
    ended = []
    async def answer(call_id):
        answered.append(call_id)
    async def end(call_id):
        ended.append(call_id)
    c.answer, c.end = answer, end
    await c.serve(c.call_id, c._number, c.route)
    assert c.status["state"] == "failed"
    assert answered == []
    assert ended == ["call-1"]


async def test_gemini_continuity_route_reaches_ready_without_native_tasks(tmp_path):
    ledger = RequestLedger(tmp_path / "calls.db")
    c = controller(ledger=ledger)
    state = {"call": {"id": "call-1", "state": "incoming", "direction": "incoming"}}
    c.snapshot = lambda: state
    answered, context = [], []

    class API(DialogueAPI):
        async def bind(self, *args, **kwargs):
            return {"session_id": "hfp-binding", "caller_id": "alice", "persistent": True}
        async def revoke(self, *args):
            pass
        async def stop(self):
            pass
        async def close(self):
            pass

    api = API()
    c.api_factory = lambda _: api
    async def answer(call_id):
        answered.append(call_id)
        state["call"]["state"] = "active"
    async def end(call_id):
        state["call"]["state"] = "idle"
    async def start(call_id, initial_context):
        context.append(initial_context)
        state["call"]["state"] = "idle"
    async def stop():
        pass
    c.answer, c.end = answer, end
    c.make_voice = lambda *_: SimpleNamespace(name="gemini_live", start=start, stop=stop, healthy=lambda: True)
    try:
        await c.serve(c.call_id, c._number, c.route)
        assert c.status["state"] == "ready"
        assert c.status["hermes_tasks_available"] is False
        assert c.conversation.observer is None
        assert answered == ["call-1"]
        assert api.session_operations[0][0] == "create"
        assert "Hermes task delegation is unavailable" in context[0]
        assert not api.task_requests
    finally:
        await c.finish()
        ledger.close()
