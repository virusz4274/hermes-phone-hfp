"""An unavailable phone classification must return a block, not a failed hook."""
import sys
from types import ModuleType

import pytest

from hfp_mcp.caller_context import CallerStore
from hfp_mcp.hermes_bridge import PhoneBridge
from hfp_mcp.routing import RoutingConfig
from tests.test_phone_routing import routing_data


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    store = CallerStore(tmp_path / 'callers.sqlite3')
    store.bind(session_id='physical-parent', call_id='call', profile='default',
               number='+919876543210', policy={'admin': True, 'tools': []}, ttl=300)
    root = store.manage('a' * 32, 'physical-parent')
    execution = ModuleType('gateway.session_api_turn')
    execution.current_api_request_id = lambda: None
    monkeypatch.setitem(sys.modules, 'gateway.session_api_turn', execution)
    result = PhoneBridge(RoutingConfig.parse(routing_data()), store,
                         profile='default', profile_config={})
    yield result, root, execution
    store.close()


def invoke(bridge, hook, **hints):
    return getattr(bridge, hook)(session_id='unseen-native-uuid', tool_name='terminal',
                                **{'parent_session_id': 'native-parent', 'conversation_id': 'native-conversation',
                                   **hints})


@pytest.mark.parametrize('hook', ['before_tool', 'before_llm'])
@pytest.mark.parametrize('surface', ['foreground', 'managed'])
def test_unavailable_classification_returns_explicit_block(bridge, monkeypatch, hook, surface):
    target, _, _ = bridge
    def unavailable(*args, **kwargs):
        raise RuntimeError('native lineage cannot be read')
    if surface == 'foreground':
        monkeypatch.setattr(target.foreground, 'root', unavailable)
    else:
        monkeypatch.setattr('hfp_mcp.hermes_sessions.managed_root', unavailable)
    decision = invoke(target, hook)
    assert decision['action'] == 'block'


@pytest.mark.parametrize('hook', ['before_tool', 'before_llm'])
@pytest.mark.parametrize('native_row_exists', [False, True])
def test_exact_accessor_failure_does_not_escape_phone_descendant_hook(bridge, monkeypatch, hook, native_row_exists):
    target, root, execution = bridge
    def unavailable():
        raise RuntimeError('native execution context cannot be read')
    execution.current_api_request_id = unavailable
    monkeypatch.setattr('hfp_mcp.hermes_sessions.managed_root', lambda *args: root if native_row_exists else None)
    assert invoke(target, hook)['action'] == 'block'


@pytest.mark.parametrize('hook', ['before_tool', 'before_llm'])
@pytest.mark.parametrize('value', ['', False, {}, 123])
def test_malformed_accessor_blocks_deleted_unremembered_child(bridge, monkeypatch, hook, value):
    target, _, execution = bridge
    execution.current_api_request_id = lambda: value
    monkeypatch.setattr('hfp_mcp.hermes_sessions.managed_root', lambda *args: None)
    assert invoke(target, hook)['action'] == 'block'


@pytest.mark.parametrize('hook', ['before_tool', 'before_llm'])
@pytest.mark.parametrize('hint', ['parent_session_id', 'conversation_id'])
def test_native_phone_hint_cannot_grant_deleted_child_authority(bridge, monkeypatch, hook, hint):
    target, root, execution = bridge
    execution.current_api_request_id = lambda: None
    monkeypatch.setattr('hfp_mcp.hermes_sessions.managed_root', lambda *args: None)
    assert invoke(target, hook, **{hint: root})['action'] == 'block'


@pytest.mark.parametrize('hook', ['before_tool', 'before_llm'])
def test_native_compressed_parent_hint_stays_phone_without_child_row(bridge, monkeypatch, hook):
    target, root, _ = bridge
    monkeypatch.setattr('hfp_mcp.hermes_sessions.managed_root',
                        lambda store, session: root if session == 'compressed-parent' else None)
    assert invoke(target, hook, parent_session_id='compressed-parent')['action'] == 'block'


@pytest.mark.parametrize('hook', ['before_tool', 'before_llm'])
def test_readable_unrelated_owner_session_remains_unrestricted(bridge, monkeypatch, hook):
    target, _, _ = bridge
    monkeypatch.setattr('hfp_mcp.hermes_sessions.managed_root', lambda *args: None)
    assert invoke(target, hook) is None
