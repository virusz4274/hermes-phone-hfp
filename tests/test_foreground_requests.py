"""Foreground requests use the real client transport without native/provider I/O."""
import asyncio
import json
import time
from types import SimpleNamespace

import httpx
import pytest

from hfp_mcp import gemini_live, server
from hfp_mcp.contracts import RequestLedger
from hfp_mcp.conversations import ConversationStore
from hfp_mcp.hermes_api import HermesAPI, REQUIRED
from hfp_mcp.live_ai import LiveAIState
from hfp_mcp.phone_conversation import PhoneConversation
from hfp_mcp.routing import Endpoint, RoutingConfig
from tests.test_deferred_run_identity import controller, transcript
from tests.test_phone_routing import routing_data


class RunStream(httpx.AsyncByteStream):
    def __init__(self, gateway, run_id):
        self.gateway, self.run_id = gateway, run_id

    async def __aiter__(self):
        gateway, run_id = self.gateway, self.run_id
        gateway.streaming.set()
        if gateway.approval:
            yield ('id: 0\ndata: ' + json.dumps({'event': 'approval.request',
                'request_id': 'approval-' + run_id, 'run_id': run_id}) + '\n\n').encode()
        await gateway.results[run_id].wait()
        gateway.statuses[run_id] = 'completed'
        yield b'id: 1\ndata: {"event":"message.delta","delta":"Verified foreground result."}\n\n'
        yield b'id: 2\ndata: {"event":"run.completed"}\n\n'


class Gateway:
    def __init__(self):
        self.requests, self.leases, self.runs, self.revoked, self.stopped = [], [], [], [], []
        self.sessions, self.session_operations, self.approvals = [], [], []
        self.statuses, self.results = {}, {}
        self.binding_started, self.admitted, self.streaming = asyncio.Event(), asyncio.Event(), asyncio.Event()
        self.binding_gate = self.admission_gate = None
        self.approval = False
        self.admissions_by_key = {}
        self.lose_admission_responses = False

    @staticmethod
    def capabilities():
        return {'version': 1, 'profile': 'default', 'conversation_sessions': True,
                'foreground_phone_requests': True, 'parallel_phone_tasks': False,
                'readiness': {'run_identity': {'available': False}}}

    async def handle(self, request):
        self.requests.append(request)
        path = request.url.path
        if path == '/v1/capabilities':
            return httpx.Response(200, json={'features': {key: True for key in REQUIRED}})
        if path == '/v1/hfp/capabilities':
            return httpx.Response(200, json=self.capabilities())
        if path == '/v1/hfp/bindings':
            body = json.loads(request.content)
            assert body['foreground'] is True and body['parent_binding_id'] == 'hfp-binding'
            lease = 'hfp-fg-' + str(len(self.leases) + 1)
            self.leases.append(lease)
            self.binding_started.set()
            if self.binding_gate:
                await self.binding_gate.wait()
            return httpx.Response(200, json={'session_id': lease, 'caller_id': 'alice', 'foreground': True})
        if request.method == 'DELETE' and path.startswith('/v1/hfp/bindings/'):
            root = path.rsplit('/', 1)[1]
            self.revoked.append(root)
            known = next((run_id for run_id, body in self.runs if body['session_id'] == root), None)
            return httpx.Response(200, json={'ok': True, **({'run_id': known} if known else {})})
        if path == '/v1/hfp/sessions':
            root = 'hfp-chat-' + str(len(self.sessions) + 1)
            self.sessions.append(root)
            return httpx.Response(200, json={'session_id': root})
        if path.startswith('/v1/hfp/sessions/'):
            self.session_operations.append((path.rsplit('/', 1)[1], json.loads(request.content)['action']))
            return httpx.Response(200, json={'status': 'ok'})
        if path == '/v1/runs':
            body = json.loads(request.content)
            assert body['session_id'] == request.headers['X-HFP-Foreground']
            assert body['session_id'] in self.leases
            assert 'X-Hermes-Session-Key' not in request.headers
            assert request.headers['X-HFP-Bridge-Token'] == 'b' * 40
            assert set(body) == {'session_id', 'input'}
            key = request.headers['Idempotency-Key']
            run_id = self.admissions_by_key.get(key)
            if run_id is None:
                run_id = 'run-' + str(len(self.runs) + 1)
                self.admissions_by_key[key] = run_id
                self.runs.append((run_id, body))
                self.statuses[run_id] = 'running'
                self.results[run_id] = asyncio.Event()
            else:
                assert next(saved for known, saved in self.runs if known == run_id) == body
            self.admitted.set()
            if self.admission_gate:
                await self.admission_gate.wait()
            if self.lose_admission_responses:
                raise httpx.ReadError('Native admission acknowledgement was lost')
            return httpx.Response(202, json={'run_id': run_id})
        if path.endswith('/events'):
            return httpx.Response(200, stream=RunStream(self, path.split('/')[3]))
        if path.endswith('/stop'):
            run_id = path.split('/')[3]
            self.stopped.append(run_id)
            self.statuses[run_id] = 'cancelled'
            return httpx.Response(200, json={'status': 'cancelled'})
        if path.endswith('/approval'):
            self.approvals.append((path.split('/')[3], json.loads(request.content)))
            return httpx.Response(200, json={'status': 'ok'})
        if path.startswith('/v1/runs/'):
            run_id = path.rsplit('/', 1)[1]
            return httpx.Response(200, json={'status': self.statuses[run_id], 'output': 'Verified foreground result.'})
        raise AssertionError('Unexpected native API operation: ' + path)


@pytest.fixture(params=[False, True], ids=['no-continuity', 'continuity'])
async def foreground(request, tmp_path, monkeypatch):
    monkeypatch.setenv('FG_API_TOKEN', 'a' * 40)
    monkeypatch.setenv('FG_BRIDGE_TOKEN', 'b' * 40)
    ledger = RequestLedger(tmp_path / 'calls.db')
    c = controller(continuity=request.param, ledger=ledger)
    c.snapshot()['call']['generation'] = 7
    gateway = Gateway()
    c.api = HermesAPI(Endpoint('default', 'http://localhost:8642', 'FG_API_TOKEN', 'FG_BRIDGE_TOKEN'),
                      transport=httpx.MockTransport(gateway.handle))
    c.capabilities = gateway.capabilities()
    engine = None
    if request.param:
        engine = c.conversation = PhoneConversation(c, ConversationStore(ledger))
        await engine.start()
        engine.capture(transcript('Earlier retained dialogue is context only.', 'retained'))
    try:
        yield c, gateway
    finally:
        await c.cancel_request()
        if engine:
            await engine.close()
        if c.api:
            await c.api.close()
        ledger.close()


def ask(key='request', **arguments):
    return SimpleNamespace(name='ask_hermes', request_id=key,
                           arguments={'task': 'Check the host memory.', **arguments})


async def until(predicate):
    async with asyncio.timeout(2):
        while not predicate():
            await asyncio.sleep(0)


async def test_foreground_waits_for_result_and_uses_fresh_roots_without_native_task_sessions(foreground):
    c, gateway = foreground
    first = asyncio.create_task(c.delegate(ask('first')))
    await gateway.streaming.wait()
    assert not first.done() and c.request_binding['session_id'] == gateway.leases[0]
    status = await c.delegate(SimpleNamespace(name='phone_status', arguments={}, request_id='status'))
    assert status['status'] == 'ok' and status['foreground_requests_available']
    assert status['hermes_delegation_available'] and not status['hermes_tasks_available']
    assert status['foreground_request_pending'] and not status['background_tasks_available']
    busy = await c.delegate(ask('concurrent'))
    assert busy['status'] == 'error' and 'not started' in busy['message']
    assert len(gateway.runs) == 1
    gateway.results['run-1'].set()
    assert await first == {'status': 'ok', 'message': 'Verified foreground result.'}
    assert gateway.revoked == [gateway.leases[0]] and not gateway.stopped
    assert c.request_binding is None and c._foreground_request is None

    gateway.streaming.clear()
    second = asyncio.create_task(c.delegate(ask('second')))
    await gateway.streaming.wait()
    gateway.results['run-2'].set()
    assert (await second)['status'] == 'ok'
    roots = [body['session_id'] for _, body in gateway.runs]
    assert roots == gateway.leases and len(set(roots)) == 2
    assert not set(roots).intersection(gateway.sessions)
    if c.conversation:
        assert c.conversation.observer is None
        assert 'Earlier retained dialogue' in gateway.runs[0][1]['input']
        assert c.conversation.conversation['hermes_session'] == gateway.sessions[0]
    assert not c.native_tasks_available and not c.run_identity_available


@pytest.mark.parametrize('phase', ['binding', 'admission', 'events'])
async def test_foreground_cancellation_cleans_up_exact_late_acknowledgement(foreground, phase):
    c, gateway = foreground
    gate = asyncio.Event()
    if phase == 'binding':
        gateway.binding_gate = gate
    elif phase == 'admission':
        gateway.admission_gate = gate
    task = asyncio.create_task(c.delegate(ask()))
    await {'binding': gateway.binding_started, 'admission': gateway.admitted,
           'events': gateway.streaming}[phase].wait()
    cancelling = asyncio.create_task(c.cancel_request())
    await asyncio.sleep(0)
    if phase != 'events':
        busy = await c.delegate(ask('during-cancellation'))
        assert busy['status'] == 'error'
        gate.set()
    assert await cancelling
    with pytest.raises(asyncio.CancelledError):
        await task
    assert gateway.revoked == gateway.leases
    assert gateway.stopped == ([] if phase == 'binding' else ['run-1'])
    assert c._foreground_request is None and c.request_binding is None
    assert not c._lock.locked()


async def test_foreground_result_cannot_cross_physical_call_generation(foreground):
    c, gateway = foreground
    task = asyncio.create_task(c.delegate(ask()))
    await gateway.streaming.wait()
    c.snapshot()['call']['generation'] += 1
    gateway.results['run-1'].set()
    result = await task
    assert result['status'] == 'cancelled' and result['speak_to_caller'] is False
    assert 'Verified foreground result' not in result['message']
    assert not c.history
    assert gateway.revoked == gateway.leases


async def test_foreground_revoke_recovers_exact_native_identity_after_both_responses_are_lost(foreground):
    c, gateway = foreground
    gateway.lose_admission_responses = True
    with pytest.raises(httpx.ReadError):
        await c.delegate(ask())
    assert len(gateway.runs) == 1
    creates = [request for request in gateway.requests if request.url.path == '/v1/runs']
    assert len(creates) == 2 and creates[0].content == creates[1].content
    assert creates[0].headers['Idempotency-Key'] == creates[1].headers['Idempotency-Key']
    assert gateway.revoked == gateway.leases and gateway.stopped == ['run-1']
    assert c.api.run_id == 'run-1' and c._foreground_request is None


@pytest.mark.parametrize('invalid', ['another-native-run', '../another-run', ' run-1 '])
async def test_foreground_revoke_cannot_replace_native_identity(foreground, monkeypatch, invalid):
    c, gateway = foreground
    revoke = c.api.revoke
    async def changed_receipt(session_id):
        receipt = await revoke(session_id)
        return {**receipt, 'run_id': invalid}
    monkeypatch.setattr(c.api, 'revoke', changed_receipt)
    task = asyncio.create_task(c.delegate(ask()))
    await gateway.streaming.wait()
    gateway.results['run-1'].set()
    with pytest.raises((PermissionError, ValueError)):
        await task
    assert c.api.run_id == 'run-1' and not gateway.stopped
    assert c.status['reason'] == 'request_authority_unavailable'
    assert len(gateway.runs) == 1


@pytest.mark.parametrize('action', ['new', 'delete'])
async def test_confirmed_session_reset_revokes_foreground_before_selecting_new_chat(foreground, action):
    c, gateway = foreground
    if not c.conversation:
        pytest.skip('Route has no retained conversation to reset')
    engine = c.conversation
    old = engine.conversation['id']
    task = asyncio.create_task(c.delegate(ask()))
    await gateway.streaming.wait()
    confirmation = await engine.session_control({'action': action})
    engine.capture(transcript('Yes, change the session.', 'confirm'))
    result = await engine.session_control({'action': 'confirm', 'confirmation_token': confirmation['confirmation_token']})
    assert result['status'] == 'ok' and engine.conversation['id'] != old
    with pytest.raises(asyncio.CancelledError):
        await task
    assert gateway.revoked == gateway.leases and gateway.stopped == ['run-1']
    assert gateway.session_operations == [(gateway.sessions[0], 'archive' if action == 'new' else 'delete')]
    assert len(gateway.sessions) == 2 and len(gateway.runs) == 1


async def test_foreground_approval_targets_exact_request_even_with_continuity(foreground):
    c, gateway = foreground
    gateway.approval = True
    task = asyncio.create_task(c.delegate(ask()))
    await until(lambda: c.status.get('approval'))
    with pytest.raises(ValueError):
        await c.approve('approval-other-run', 'once')
    assert await c.approve('approval-run-1', 'once') == {'status': 'ok'}
    assert gateway.approvals == [('run-1', {'request_id': 'approval-run-1', 'choice': 'once'})]
    await c.cancel_request()
    with pytest.raises(asyncio.CancelledError):
        await task
    with pytest.raises(ValueError):
        await c.approve('approval-run-1', 'once')


async def test_physical_hangup_revokes_foreground_and_stops_its_exact_run(foreground):
    c, gateway = foreground
    task = asyncio.create_task(c.delegate(ask()))
    await gateway.streaming.wait()
    c.snapshot()['call']['state'] = 'idle'
    await c.finish()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert set(gateway.revoked) == {'hfp-binding', *gateway.leases}
    assert gateway.stopped == ['run-1']
    assert c.api is None and c.binding is None and c._foreground_request is None


async def broker(c):
    async def ok(*args):
        return {'ok': True}
    manager = gemini_live.GeminiLiveManager(
        ensure_stream=ok, clear_playback=ok, hangup=ok, request_handler=c.delegate,
        allowed_tools={'ask_hermes', 'phone_status'})
    manager._session_id = c.call_id
    manager._state = LiveAIState.RUNNING
    manager._task = asyncio.create_task(asyncio.Event().wait())
    sent = []
    class Session:
        async def send_tool_response(self, *, function_responses):
            sent.extend(function_responses)
    manager._live_session = Session()
    return manager, sent


async def tool_call(manager, name, key, arguments):
    await manager._handle_tool_calls(SimpleNamespace(tool_call=SimpleNamespace(
        function_calls=[SimpleNamespace(id=key, name=name, args=arguments)])))


async def close_broker(manager):
    await manager._invalidate_tool_scope('test_finished')
    tasks = [manager._task, *manager._direct_requests.values()]
    manager._task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def test_gemini_receives_foreground_result_while_status_and_speech_remain_available(foreground):
    c, gateway = foreground
    manager, sent = await broker(c)
    try:
        await tool_call(manager, 'ask_hermes', 'external', {'task': 'Check the host memory.'})
        await gateway.streaming.wait()
        # The receiver can process caller input and control functions while the
        # direct request awaits Hermes; no second model/provider is invoked.
        manager._handle_transcriptions(SimpleNamespace(
            input_transcription=SimpleNamespace(text='Are you still there?', finished=True),
            output_transcription=None))
        await tool_call(manager, 'phone_status', 'status', {})
        await until(lambda: any(item.id == 'status' for item in sent))
        status = next(item.response for item in sent if item.id == 'status')
        assert status['status'] == 'ok' and status['foreground_request_pending']
        assert not any(item.id == 'external' for item in sent)
        await tool_call(manager, 'ask_hermes', 'parallel', {'task': 'Another request.'})
        assert len(gateway.runs) == 1
        gateway.results['run-1'].set()
        await until(lambda: any(item.id == 'external' for item in sent))
        result = next(item.response for item in sent if item.id == 'external')
        assert result['status'] == 'ok' and result['message'] == 'Verified foreground result.'
        assert result['speak_to_caller'] is True
    finally:
        await close_broker(manager)


@pytest.mark.parametrize('origin', ['provider', 'operator', 'deadline'])
async def test_gemini_cancellation_revokes_foreground_without_background_continuation(foreground, origin):
    c, gateway = foreground
    manager, sent = await broker(c)
    try:
        await tool_call(manager, 'ask_hermes', 'external', {'task': 'Check the host memory.'})
        await gateway.streaming.wait()
        if origin == 'provider':
            await manager._handle_tool_cancellations(SimpleNamespace(
                tool_call_cancellation=SimpleNamespace(ids=['external'])))
        elif origin == 'operator':
            manager.cancel_request('external', 'operator_cancelled')
        else:
            async with manager._request_resolution_lock:
                await manager._expire_tool_request_locked('external')
        await until(lambda: c._foreground_request is None)
        assert gateway.revoked == gateway.leases and gateway.stopped == ['run-1']
        assert len(gateway.runs) == 1 and not c.request_binding
        assert not any(item.response.get('status') == 'ok' for item in sent if item.id == 'external')
    finally:
        await close_broker(manager)


@pytest.mark.parametrize('options', [{'continue_after_call': True}, {'relationship': 'independent'},
                                    {'relationship': 'follow_up'}, {'task_id': 'old-task'}])
async def test_foreground_rejects_background_and_existing_task_controls_before_admission(foreground, options):
    c, gateway = foreground
    result = await c.delegate(ask(**options))
    assert result['status'] == 'unavailable' and 'No task was started' in result['message']
    assert not gateway.runs and not gateway.leases


@pytest.mark.parametrize('identity,tasks,foreground_enabled', [
    (False, False, True), (False, True, True), (True, False, True),
    (True, True, True), (False, False, False)])
def test_gemini_separates_foreground_and_background_capabilities(monkeypatch, identity, tasks, foreground_enabled):
    monkeypatch.setattr(server, '_gemini_live_manager', None)
    monkeypatch.setattr(server, '_gemini_allowed_tools', frozenset())
    c = server._create_phone_controller(RoutingConfig.parse(routing_data()))
    c.route = c.config.resolve('+919876543210')[0]
    c.capabilities = {'foreground_phone_requests': foreground_enabled, 'parallel_phone_tasks': tasks,
                      'readiness': {'run_identity': {'available': identity}}}
    c.conversation = SimpleNamespace(capture=None, context=None, voice_ready=None)
    c.snapshot = lambda: {'call': {'direction': 'incoming'}}
    voice = c.make_voice('gemini_live', c)
    allowed = voice.manager._allowed_tools
    assert ('ask_hermes' in allowed) is (foreground_enabled or (identity and tasks))
    assert ('hermes_task' in allowed) is (identity and tasks)
    declarations = {item['name']: item for item in gemini_live._function_declarations(allowed)}
    if foreground_enabled and not (identity and tasks):
        assert 'continue_after_call' not in declarations['ask_hermes']['parameters']['properties']
        instruction = gemini_live._live_config('Call context', None, allowed)['system_instruction']
        assert 'one foreground request at a time' in instruction
        assert 'Do not start a parallel request' in instruction
