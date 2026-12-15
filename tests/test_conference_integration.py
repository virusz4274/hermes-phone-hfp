import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hfp_mcp import server
from hfp_mcp.settings import RuntimeConfig
from hfp_mcp.state import CallState


def test_conference_destinations_are_ordered_and_validated(tmp_path):
    config = RuntimeConfig.load(environ={
        'HFP_MCP_CONFIG': str(tmp_path / 'missing.yaml'),
        'HFP_PHONE_OWNER_NUMBER': '+14155552670',
        'HFP_PHONE_CONFERENCE_NUMBERS': '+14155552671,+14155552672',
    })
    assert config.conference_numbers == ('+14155552671', '+14155552672')
    with pytest.raises(ValueError):
        RuntimeConfig.load(environ={
            'HFP_MCP_CONFIG': str(tmp_path / 'missing.yaml'),
            'HFP_PHONE_CONFERENCE_NUMBERS': 'not-a-number',
        })


def test_hermes_profile_display_name_is_structured_and_optional(tmp_path):
    from hfp_mcp.hermes_bridge import _profile_display_name
    assert _profile_display_name(tmp_path) is None
    (tmp_path / 'profile.yaml').write_text('display_name: "  Atlas  "\n')
    assert _profile_display_name(tmp_path) == 'Atlas'
    (tmp_path / 'profile.yaml').write_text('display_name: [not, a, name]\n')
    assert _profile_display_name(tmp_path) is None
    (tmp_path / 'profile.yaml').write_text('display_name: [invalid\n')
    assert _profile_display_name(tmp_path) is None


@pytest.mark.parametrize('soul, expected', [
    ("You are Miss Minutes, the user's main Hermes assistant. Private: secret", 'Miss Minutes'),
    ('# Persona\n\nYour name is Atlas. Speak clearly.', 'Atlas'),
    ('<!-- instructions -->\nYou are **Nova**, a helper.', 'Nova'),
    ('---\nassistant_name: Ada\n---\nBe helpful.', 'Ada'),
    ('---\nname: Atlas\nagent_name: Nova\n---\nBe helpful.', None),
    ('---\nname: Atlas\n---\nYou are Nova, an assistant.', None),
    ('You are a helpful assistant. The user is Alice.', None),
    ('You are A Helpful Assistant, here to help.', None),
    ('You are Personal Assistant, helping the owner.', None),
    ('The user is Alice. Your name is Atlas.', None),
    ('You are Atlas or Nova, a helper.', None),
    ('You are Atlas. Your name is Nova.', None),
    ('You are Atlas, an assistant.\nYour name is Nova.', None),
    ('Your name is nova.', 'nova'),
    ('---\nassistant_name: nova\n---\nBe helpful.', 'nova'),
    ('Your name is helpful assistant.', None),
    ('You are तारा, एक सहायक।', 'तारा'),
    ('Your name is മിസ് മിനിറ്റ്സ്.', 'മിസ് മിനിറ്റ്സ്'),
    ('```\nYou are Atlas, a helper.\n```', None),
    ('---\nagent_name: [invalid\n---\nYou are Atlas.', None),
])
def test_hermes_soul_extracts_only_an_explicit_safe_name(tmp_path, soul, expected):
    from hfp_mcp.hermes_bridge import _profile_assistant_name
    (tmp_path / 'SOUL.md').write_text(soul)
    assert _profile_assistant_name(tmp_path) == expected


def test_hermes_soul_uses_the_selected_profile_home(tmp_path):
    from hfp_mcp.hermes_bridge import _profile_assistant_name
    owner = tmp_path / 'owner'
    guest = tmp_path / 'guest'
    owner.mkdir()
    guest.mkdir()
    (owner / 'SOUL.md').write_text('You are Miss Minutes, an assistant.')
    (guest / 'SOUL.md').write_text('You are Nova, an assistant.')
    assert _profile_assistant_name(owner) == 'Miss Minutes'
    assert _profile_assistant_name(guest) == 'Nova'
    assert _profile_assistant_name(tmp_path) is None


async def test_capabilities_read_current_profile_soul_without_exposing_contents(tmp_path, monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from hfp_mcp import hermes_compat
    from hfp_mcp.caller_context import CallerStore
    from hfp_mcp.hermes_bridge import PhoneBridge
    from hfp_mcp.phone_tasks import GatewayTasks
    from hfp_mcp.routing import RoutingConfig
    from tests.test_phone_routing import routing_data

    monkeypatch.setenv('TEST_BRIDGE_TOKEN', 'b' * 40)
    monkeypatch.setattr(RuntimeConfig, 'load', lambda: RuntimeConfig(database_file=tmp_path / 'capacity.sqlite3'))
    monkeypatch.setattr(hermes_compat, 'native_readiness', lambda _: {'sessions': True, 'compaction': False, 'missing': []})
    monkeypatch.setattr(hermes_compat, 'run_identity_readiness', lambda: {'available': False, 'missing': []})

    async def no_observer(self, app=None):
        pass

    monkeypatch.setattr(GatewayTasks, 'start', no_observer)
    profile = tmp_path / 'profile'
    profile.mkdir()
    soul = profile / 'SOUL.md'
    soul.write_text('You are Miss Minutes, an assistant. Private token: SECRET_DO_NOT_EXPOSE')
    store = CallerStore(profile / 'hfp-phone' / 'callers.sqlite3')
    bridge = PhoneBridge(RoutingConfig.parse(routing_data()), store, profile='default',
                         profile_config={}, display_name='Unrelated Profile', profile_home=profile)
    app = web.Application()
    bridge.wire(app, SimpleNamespace())
    try:
        async with TestClient(TestServer(app)) as client:
            assert (await client.get('/v1/hfp/capabilities')).status == 401
            headers = {'X-HFP-Bridge-Token': 'b' * 40}
            response = await client.get('/v1/hfp/capabilities', headers=headers)
            data = await response.json()
            assert data['assistant_name'] == 'Miss Minutes'
            assert data['display_name'] == 'Unrelated Profile'
            assert 'SECRET_DO_NOT_EXPOSE' not in str(data)
            soul.write_text('Your name is Nova.')
            data = await (await client.get('/v1/hfp/capabilities', headers=headers)).json()
            assert data['assistant_name'] == 'Nova'
            soul.write_text('You are a helpful assistant.')
            data = await (await client.get('/v1/hfp/capabilities', headers=headers)).json()
            assert data['assistant_name'] == 'Hermes'
    finally:
        bridge.tasks.capacity.db.close()
        store.close()


@pytest.mark.parametrize('first, expected_dials', [
    ('failed', ['+14155552671', '+14155552672']),
    ('uncertain', ['+14155552671']),
])
async def test_escalation_gates_before_dial_and_does_not_retry_uncertain(
    monkeypatch, first, expected_dials,
):
    state = SimpleNamespace(call_id='call-1', call_state=CallState.ACTIVE,
                            conference_phase='idle', versioned_snapshot=lambda: {})
    state.set_conference_phase = lambda phase: setattr(state, 'conference_phase', phase)
    manager = SimpleNamespace(running=True, set_conference_mode=AsyncMock())
    controller = SimpleNamespace(call_id='call-1', _number='+14155552670',
        voice=SimpleNamespace(manager=manager), capabilities={'display_name': 'Alex'}, status={})
    config = RuntimeConfig(default_region='US', self_number='+14155552673',
        conference_numbers=('+14155552671', '+14155552672'))
    dials = []

    class Physical:
        async def add_participant(self, number):
            assert manager.set_conference_mode.await_args_list[0].kwargs['muted'] is True
            dials.append(number)
            status = first if len(dials) == 1 else 'active'
            state.conference_phase = 'idle' if status == 'failed' else status
            return {'status': status}

    monkeypatch.setattr(server, '_state', state)
    monkeypatch.setattr(server, '_phone_controller', controller)
    monkeypatch.setattr(server, '_runtime_config', config)
    monkeypatch.setattr(server, '_conference_controller', Physical())
    monkeypatch.setattr(server, '_conference_request_task', None)

    result = await server._request_owner_conference_unlocked('call-1')
    assert result['status'] == 'pending'
    await server._conference_request_task
    assert dials == expected_dials
    if first == 'failed':
        assert manager.set_conference_mode.await_args_list[-1].kwargs['muted'] is False
    else:
        assert manager.set_conference_mode.await_count == 1
    assert controller.status['conference']['status'] == ('active' if first == 'failed' else 'uncertain')


async def test_conference_rejects_handset_and_original_number(monkeypatch):
    state = SimpleNamespace(call_id='call-1', call_state=CallState.ACTIVE,
                            conference_phase='idle')
    manager = SimpleNamespace(running=True, set_conference_mode=AsyncMock())
    controller = SimpleNamespace(call_id='call-1', _number='+14155552670',
        voice=SimpleNamespace(manager=manager), capabilities={}, status={})
    monkeypatch.setattr(server, '_state', state)
    monkeypatch.setattr(server, '_phone_controller', controller)
    monkeypatch.setattr(server, '_runtime_config', RuntimeConfig(default_region='US',
        self_number='+14155552671', conference_numbers=('+14155552670', '+14155552671')))
    monkeypatch.setattr(server, '_conference_controller', object())
    monkeypatch.setattr(server, '_conference_request_task', None)
    result = await server._request_owner_conference_unlocked('call-1')
    assert result['status'] == 'unavailable'
    manager.set_conference_mode.assert_not_awaited()


@pytest.mark.parametrize('observed_phase', ['idle', 'uncertain'])
async def test_merge_result_races_with_first_monitor_update(monkeypatch, observed_phase):
    state = SimpleNamespace(call_id='call-1', call_state=CallState.ACTIVE,
                            conference_phase='idle')
    manager = SimpleNamespace(running=True, set_conference_mode=AsyncMock())
    controller = SimpleNamespace(call_id='call-1', _number='+14155552670',
        voice=SimpleNamespace(manager=manager), capabilities={}, status={})
    config = RuntimeConfig(default_region='US', owner_number='+14155552671')
    class Physical:
        async def add_participant(self, number):
            # Merge was confirmed, then CLCC changed before the operation
            # returned to the integration layer.
            state.conference_phase = observed_phase
            return {'ok': True, 'status': 'active'}
    monkeypatch.setattr(server, '_state', state)
    monkeypatch.setattr(server, '_phone_controller', controller)
    monkeypatch.setattr(server, '_runtime_config', config)
    monkeypatch.setattr(server, '_conference_controller', Physical())
    monkeypatch.setattr(server, '_conference_request_task', None)
    await server._request_owner_conference_unlocked('call-1')
    await server._conference_request_task
    if observed_phase == 'idle':
        assert manager.set_conference_mode.await_args.args == (False,)
        assert not controller._conference_seen_active
    else:
        assert manager.set_conference_mode.await_count == 1
        assert controller._conference_seen_active
        assert controller._conference_last_phase == 'uncertain'


async def test_hangup_preempts_conference_without_misattributing_at_reply(monkeypatch):
    state = SimpleNamespace(_lock=threading.RLock(), connection_generation=1,
        call_generation=2, call_id='call-1', call_state=CallState.ACTIVE,
        transition_call_state=lambda *a, **kw: True)
    target = (1, 2, 'call-1')
    acquired = asyncio.Event()
    async def conference():
        async with server._loop_lock(server._call_control_locks):
            acquired.set()
            await asyncio.Event().wait()
    task = asyncio.create_task(conference())
    await acquired.wait()
    broker = SimpleNamespace(terminal_quarantined=False, execute=AsyncMock())
    monkeypatch.setattr(server, '_state', state)
    monkeypatch.setattr(server, '_conference_request_task', task)
    monkeypatch.setattr(server, '_conference_request_identity', target)
    monkeypatch.setattr(server, '_call_command_matches', lambda *a: True)
    monkeypatch.setattr(server, 'get_at_command_broker', lambda *a: broker)
    result = await asyncio.wait_for(server.hangup(), timeout=1)
    assert result['ok'] and task.cancelled()
    assert broker.execute.await_args.args[0] == 'AT+CHUP\r'


async def test_gemini_request_still_dials_after_scope_invalidation(monkeypatch):
    from hfp_mcp.live_ai import LiveAIRequest, LiveAIState
    from hfp_mcp.routing import RoutingConfig
    from tests.test_phone_routing import routing_data
    state = SimpleNamespace(call_id='call-1', call_state=CallState.ACTIVE,
        conference_phase='idle', versioned_snapshot=lambda: {
            'call': {'id': 'call-1', 'state': 'active', 'conference_phase': state.conference_phase}})
    dials = []
    class Physical:
        async def add_participant(self, number):
            dials.append(number)
            state.conference_phase = 'active'
            return {'ok': True, 'status': 'active'}
    monkeypatch.setattr(server, '_state', state)
    monkeypatch.setattr(server, '_runtime_config', RuntimeConfig(default_region='US', owner_number='+14155552671'))
    monkeypatch.setattr(server, '_request_ledger', None)
    monkeypatch.setattr(server, '_conference_controller', Physical())
    monkeypatch.setattr(server, '_conference_request_task', None)
    monkeypatch.setattr(server, '_connection_context', None)
    routing = RoutingConfig.parse(routing_data())
    controller = server._create_phone_controller(routing)
    controller.call_id = 'call-1'
    controller._number = '+14155552670'
    controller.route = routing.resolve_outbound('+919876543210')[0]
    controller.binding = {'session_id': 'sid'}
    controller.api = object()
    controller.voice = controller.make_voice('gemini_live', controller)
    monkeypatch.setattr(server, '_phone_controller', controller)
    manager = controller.voice.manager
    provider = asyncio.create_task(asyncio.Event().wait())
    manager._task = provider
    manager._state = LiveAIState.RUNNING
    request = LiveAIRequest(request_id='req', function_call_id='fn', name='request_conference',
                            arguments={}, created_at=0, session_id='call-1')
    try:
        assert manager.add_request(request)
        direct = manager._direct_requests['req']
        await direct
        await server._conference_request_task
        assert dials == ['+14155552671']
        assert request.stale is True
    finally:
        provider.cancel()
        await asyncio.gather(provider, return_exceptions=True)


async def test_conference_uncertainty_mutes_until_confirmed_and_departure_restores():
    from hfp_mcp.phone_controller import PhoneController
    controller = PhoneController.__new__(PhoneController)
    manager = SimpleNamespace(set_conference_mode=AsyncMock())
    controller.call_id = 'call-1'
    controller.voice = SimpleNamespace(manager=manager)
    controller.capabilities = {'display_name': 'Alex'}
    controller._conference_seen_active = False
    controller._conference_guarded = False
    controller._conference_last_phase = 'idle'
    async def sync(phase):
        await controller._sync_conference_voice({'call': {'conference_phase': phase}}, 'call-1', 'active')
    await sync('active')
    await sync('uncertain')
    assert manager.set_conference_mode.await_args.kwargs['muted'] is True
    await sync('active')
    assert manager.set_conference_mode.await_args.kwargs['muted'] is False
    await sync('idle')
    assert manager.set_conference_mode.await_args.args == (False,)


async def test_unowned_multicall_is_muted_until_original_call_is_restored():
    from hfp_mcp.phone_controller import PhoneController
    controller = PhoneController.__new__(PhoneController)
    manager = SimpleNamespace(set_conference_mode=AsyncMock())
    controller.call_id = 'call-1'
    controller.voice = SimpleNamespace(manager=manager)
    controller.capabilities = {'display_name': 'Alex'}
    controller._conference_seen_active = False
    controller._conference_guarded = False
    controller._conference_last_phase = 'idle'
    await controller._sync_conference_voice({'call': {'conference_phase': 'uncertain'}}, 'call-1', 'active')
    assert manager.set_conference_mode.await_args.kwargs['muted'] is True
    await controller._sync_conference_voice({'call': {'conference_phase': 'idle'}}, 'call-1', 'active')
    assert manager.set_conference_mode.await_args.args == (False,)


@pytest.mark.parametrize('retain_full', [True, False])
def test_shared_transcript_is_not_attributed_to_caller_memory_or_continuity(retain_full):
    from hfp_mcp.phone_controller import PhoneController
    controller = PhoneController.__new__(PhoneController)
    memory, continuity, full = [], [], []
    controller.call_id = 'call-1'
    controller.voice = SimpleNamespace(manager=SimpleNamespace(_conference_mode=False))
    controller.snapshot = lambda: {'call': {'conference_phase': 'uncertain'}}
    controller.memory_capture = SimpleNamespace(capture=memory.append)
    controller.conversation = SimpleNamespace(capture=continuity.append)
    controller.full_transcripts = retain_full
    controller.transcript_sink = full.append
    controller.status = {}
    controller.record_transcript('input', 'Shared speech')
    assert memory == [] and continuity == []
    assert len(full) == int(retain_full)
    if retain_full:
        assert full[0]['metadata']['shared_conference'] is True


def test_unowned_multicall_blocks_ordinary_media_before_watch_runs(monkeypatch):
    from hfp_mcp.routing import RoutingConfig
    from tests.test_phone_routing import routing_data
    state = SimpleNamespace(call_id='call-1', call_state=CallState.ACTIVE,
                            conference_phase='idle', versioned_snapshot=lambda: {})
    monkeypatch.setattr(server, '_state', state)
    monkeypatch.setattr(server, '_gemini_live_manager', None)
    monkeypatch.setattr(server, '_runtime_config', None)
    routing = RoutingConfig.parse(routing_data())
    controller = server._create_phone_controller(routing)
    controller.route = routing.resolve_outbound('+919876543210')[0]
    controller.call_id = 'call-1'
    controller.snapshot = lambda: {'call': {'id': 'call-1', 'state': 'active'}}
    voice = controller.make_voice('gemini_live', controller)
    manager = voice.manager
    assert not manager._conference_mode
    assert manager._conference_media_allowed()
    state.conference_phase = 'uncertain'
    assert not manager._conference_media_allowed()
    assert not manager._conference_mode  # No periodic watcher has run yet.


def test_phone_bound_hermes_authority_cannot_target_another_call():
    from hfp_mcp.hermes_bridge import _conference_binding_allowed
    bridge = SimpleNamespace(foreground=SimpleNamespace(root=lambda *a, **kw: False),
        is_managed=lambda *a, **kw: False,
        execution_binding=lambda *a, **kw: {'call_id': 'bound-call'})
    assert _conference_binding_allowed(bridge, 'bound-call', 'hfp-session', {})
    assert not _conference_binding_allowed(bridge, 'other-call', 'hfp-session', {})
    assert _conference_binding_allowed(bridge, 'any-call', 'owner-chat', {})
    def unavailable(*args, **kwargs):
        raise RuntimeError('authority unavailable')
    bridge.execution_binding = unavailable
    assert not _conference_binding_allowed(bridge, 'bound-call', 'hfp-session', {})


def test_conference_http_requires_bearer_and_exact_call_id(tmp_path, monkeypatch):
    from starlette.testclient import TestClient
    config = RuntimeConfig.load(environ={
        'HFP_MCP_CONFIG': str(tmp_path / 'missing.yaml'),
        'HFP_MCP_DATABASE': str(tmp_path / 'calls.db'),
    })
    requested = []
    async def request(call_id):
        requested.append(call_id)
        return {'status': 'pending'}
    monkeypatch.setattr(server, 'request_owner_conference', request)
    monkeypatch.setattr(server, '_audio_stream_server', None)
    monkeypatch.setattr(server.mcp, '_session_manager', None)
    app = server.create_http_app(config, 'x' * 48, start_bluetooth=False)
    headers = {'Authorization': 'Bearer ' + 'x' * 48}
    with TestClient(app, base_url='http://127.0.0.1') as client:
        assert client.post('/v1/phone/conference', json={'call_id': 'c'}).status_code == 401
        assert client.post('/v1/phone/conference', json={'call_id': 'c', 'number': '+14155552671'}, headers=headers).status_code == 400
        assert client.post('/v1/phone/conference', json={'call_id': 'c'}, headers=headers).json()['status'] == 'pending'
    assert requested == ['c']


@pytest.mark.parametrize('phase, expected', [('active', 'active'), ('uncertain', 'uncertain'), ('idle', 'ended')])
def test_phone_status_reports_physical_conference_phase(monkeypatch, phase, expected):
    from starlette.applications import Starlette
    from starlette.testclient import TestClient
    from hfp_mcp.http_routes import HttpRuntime, control_routes
    from hfp_mcp.routing import RoutingConfig
    monkeypatch.setattr(RoutingConfig, 'load', classmethod(lambda cls: RoutingConfig()))
    state = SimpleNamespace(versioned_snapshot=lambda: {'call': {'conference_phase': phase}})
    controller = SimpleNamespace(status={'conference': {'status': 'active'}})
    runtime = HttpRuntime(state=state, sync_state=lambda: None, controller=lambda: controller,
        ledger=lambda: None, audio_server=lambda: None, transcript=lambda: None,
        transcripts=lambda: None, start_call=lambda: None)
    with TestClient(Starlette(routes=control_routes(RuntimeConfig(), runtime))) as client:
        conference = client.get('/v1/phone').json()['conference']
        assert conference['phase'] == phase
        assert conference['status'] == expected
