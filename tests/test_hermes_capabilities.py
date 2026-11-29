"""Modern storage stays usable while unavailable agent execution stays closed."""

from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from hfp_mcp import hermes_compat
from hfp_mcp import hermes_sessions
from hfp_mcp.caller_context import CallerStore
from hfp_mcp.hermes_bridge import PhoneBridge
from hfp_mcp.phone_tasks import GatewayTasks
from hfp_mcp.routing import RoutingConfig
from hfp_mcp.settings import RuntimeConfig
from tests.test_phone_routing import routing_data


@pytest.fixture
def bridge_app(tmp_path, monkeypatch):
    monkeypatch.setenv('TEST_BRIDGE_TOKEN', 'b' * 40)
    monkeypatch.setattr(RuntimeConfig, 'load', lambda: RuntimeConfig(database_file=tmp_path / 'capacity.sqlite3'))
    monkeypatch.setattr(hermes_compat, 'native_readiness', lambda _: {'sessions': True, 'compaction': False, 'missing': []})
    monkeypatch.setattr(hermes_compat, 'run_identity_readiness', lambda: {'available': False, 'missing': ['gateway.session_api_turn.current_api_request_id']})

    async def no_observer(self, app=None):
        pass

    monkeypatch.setattr(GatewayTasks, 'start', no_observer)
    store = CallerStore(tmp_path / 'profile' / 'hfp-phone' / 'callers.sqlite3')
    bridge = PhoneBridge(RoutingConfig.parse(routing_data()), store, profile='default', profile_config={})
    app = web.Application()
    bridge.wire(app, SimpleNamespace())
    yield bridge, app
    bridge.tasks.capacity.db.close()
    store.close()


async def test_storage_capability_is_independent_of_exact_run_identity(bridge_app, monkeypatch):
    bridge, app = bridge_app
    headers = {'X-HFP-Bridge-Token': 'b' * 40}
    async with TestClient(TestServer(app)) as client:
        assert (await client.get('/v1/hfp/capabilities')).status == 401
        response = await client.get('/v1/hfp/capabilities', headers=headers)
        capabilities = await response.json()
        assert capabilities['conversation_sessions'] is True
        assert capabilities['parallel_phone_tasks'] is False
        assert capabilities['in_call_delegation'] is False
        assert capabilities['automatic_followup_decisions'] is False
        assert capabilities['hermes_phone_workflows'] is True
        assert capabilities['readiness']['run_identity']['available'] is False

        monkeypatch.setattr(hermes_compat, 'run_identity_readiness', lambda: {'available': True, 'missing': []})
        capabilities = await (await client.get('/v1/hfp/capabilities', headers=headers)).json()
        assert capabilities['parallel_phone_tasks'] is True
        assert capabilities['in_call_delegation'] is True
        assert capabilities['automatic_followup_decisions'] is True


async def test_missing_identity_refuses_phone_execution_before_native_admission(bridge_app):
    bridge, app = bridge_app
    admitted = []

    async def submit(request):
        admitted.append(await request.json())
        return web.json_response({'run_id': 'new-run'}, status=202)

    app.router.add_post('/v1/runs', submit)
    headers = {'X-HFP-Bridge-Token': 'b' * 40}
    async with TestClient(TestServer(app)) as client:
        for session in ['hfp-chat-managed', 'hfp-followup-decision', 'hfp-live-call']:
            assert (await client.post('/v1/runs', json={'session_id': session})).status == 401
            response = await client.post('/v1/runs', json={'session_id': session}, headers=headers)
            assert response.status == 503
            assert 'exact run identity' in await response.text()
        response = await client.post('/v1/hfp/tasks/submit', headers=headers, json={})
        assert response.status == 503
        assert not bridge.tasks.registry.rows()
        assert not admitted
        response = await client.post('/v1/runs', json={'session_id': 'owner-chat'})
        assert response.status == 202
        assert admitted == [{'session_id': 'owner-chat'}]


async def test_native_busy_delete_returns_conflict_and_keeps_authority_retired(bridge_app, monkeypatch):
    bridge, app = bridge_app
    bridge.store.bind(session_id='hfp-live', call_id='call', profile='default',
                      number='+919876543210', policy={'admin': True, 'tools': []}, ttl=300)
    root = bridge.store.manage('a' * 32, 'hfp-live')

    def guarded_delete(*args):
        raise hermes_sessions.NativeSessionBusy('Native session is busy; wait for active work before deleting.')

    monkeypatch.setattr(hermes_sessions, 'remove', guarded_delete)
    async with TestClient(TestServer(app)) as client:
        response = await client.delete('/v1/hfp/sessions/' + root,
            headers={'X-HFP-Bridge-Token': 'b' * 40}, json={'binding_id': 'hfp-live'})
        assert response.status == 409
        assert 'busy' in await response.text()
        assert not bridge.store.managed(root)['active']
