"""Execution identity compatibility must never substitute conversation authority."""
import sys
from contextvars import ContextVar
from types import ModuleType, SimpleNamespace

import pytest

from hfp_mcp.hermes_compat import RunIdentityUnavailable, current_run_id, exact_run_reader, run_identity_readiness


@pytest.fixture
def execution(monkeypatch):
    module = ModuleType('gateway.session_api_turn')
    module.api_execution = ContextVar('api_execution', default=None)
    module.current_api_run_id = lambda: (module.api_execution.get() or {}).get('run_id')
    approval = ModuleType('tools.approval_context')
    approval.get_current_session_key = lambda: 'run_legacy'
    monkeypatch.setitem(sys.modules, 'gateway.session_api_turn', module)
    monkeypatch.setitem(sys.modules, 'tools.approval_context', approval)
    return module


def test_canonical_identity_precedes_approval_route(execution):
    execution.api_execution.set({'run_id': 'run_canonical'})
    assert current_run_id() == 'run_canonical'


def test_public_request_identity_needs_no_private_execution_state(monkeypatch):
    module = ModuleType('gateway.session_api_turn')
    request = ContextVar('accepted_request', default=None)
    module.current_api_request_id = request.get
    approval = ModuleType('tools.approval_context')
    approval.get_current_session_key = lambda: 'conversation-approval-route'
    monkeypatch.setitem(sys.modules, 'gateway.session_api_turn', module)
    monkeypatch.setitem(sys.modules, 'tools.approval_context', approval)
    assert run_identity_readiness()['available']
    reader = exact_run_reader()
    assert reader() is None
    request.set('run_public')
    assert reader() == 'run_public'
    assert current_run_id() == 'run_public'


def test_public_request_identity_outside_execution_cannot_borrow_approval_route(execution):
    execution.current_api_request_id = lambda: None
    execution.api_execution.set({'run_id': 'run_obsolete'})
    with pytest.raises(PermissionError, match='no admitted run') as caught:
        current_run_id()
    assert not isinstance(caught.value, RunIdentityUnavailable)


def test_canonical_execution_without_run_fails_closed(execution):
    execution.api_execution.set({})
    with pytest.raises(PermissionError, match='no admitted run'):
        current_run_id()


def test_exact_legacy_accessor_outside_execution_cannot_borrow_approval_route(execution):
    with pytest.raises(PermissionError, match='no admitted run'):
        current_run_id()


def test_legacy_direct_run_without_exact_accessor_remains_supported(execution):
    del execution.current_api_run_id
    assert exact_run_reader() is None
    assert current_run_id() == 'run_legacy'


@pytest.mark.parametrize('value', ['', '   ', False, {}, 123])
def test_malformed_exact_request_identity_cannot_borrow_approval_route(execution, value):
    execution.current_api_request_id = lambda: value
    with pytest.raises(RunIdentityUnavailable, match='malformed admitted run'):
        current_run_id()


def test_exact_accessor_failure_is_an_authority_denial(execution):
    failure = RuntimeError('native execution context is unavailable')
    def getter():
        raise failure
    execution.current_api_request_id = getter
    with pytest.raises(RunIdentityUnavailable, match='identity is unavailable') as caught:
        current_run_id()
    assert caught.value.__cause__ is failure


def test_readiness_requires_exact_accessor_not_approval_or_provider_identity(monkeypatch):
    module = ModuleType('gateway.session_api_turn')
    module.api_request_id = 'provider-request'
    approval = ModuleType('tools.approval_context')
    approval.get_current_session_key = lambda: 'conversation-route'
    monkeypatch.setitem(sys.modules, 'gateway.session_api_turn', module)
    monkeypatch.setitem(sys.modules, 'tools.approval_context', approval)
    assert run_identity_readiness() == {
        'available': False,
        'missing': ['gateway.session_api_turn.current_api_request_id'],
    }


def test_readiness_inspects_public_accessor_without_calling_it(monkeypatch):
    module = ModuleType('gateway.session_api_turn')
    module.current_api_request_id = lambda: pytest.fail('readiness must not read execution state')
    monkeypatch.setitem(sys.modules, 'gateway.session_api_turn', module)
    assert run_identity_readiness() == {'available': True, 'missing': []}


def test_readiness_recognizes_existing_exact_repair(execution):
    assert run_identity_readiness()['available'] is True
    del execution.current_api_run_id
    assert run_identity_readiness()['available'] is False


def test_exact_reader_tracks_legacy_context_without_approval_fallback(execution):
    execution.current_api_run_id = lambda: 'run_inside'
    reader = exact_run_reader()
    assert reader() is None
    token = execution.api_execution.set({})
    assert reader() == current_run_id() == 'run_inside'
    execution.api_execution.reset(token)
    assert reader() is None


def test_public_accessor_with_optional_arguments_takes_precedence(execution):
    execution.api_execution.set({'run_id': 'run_legacy'})
    execution.current_api_request_id = lambda default='run_public', *, strict=True: default
    assert run_identity_readiness()['available']
    assert exact_run_reader()() == current_run_id() == 'run_public'


async def async_getter():
    return 'run_wrong'


def generator_getter():
    yield 'run_wrong'


@pytest.mark.parametrize('getter', [
    None, 'run_wrong', lambda arg: arg, lambda *, arg: arg, async_getter, generator_getter,
])
def test_invalid_preferred_accessor_cannot_enable_fallbacks(execution, getter):
    execution.api_execution.set({'run_id': 'run_legacy'})
    execution.current_api_request_id = getter
    assert not run_identity_readiness()['available']
    with pytest.raises(RunIdentityUnavailable):
        current_run_id()


@pytest.mark.parametrize('context', [None, {}, SimpleNamespace(get=async_getter)])
def test_legacy_accessor_requires_synchronous_zero_argument_context(execution, context):
    execution.api_execution = context
    assert not run_identity_readiness()['available']
    with pytest.raises(RunIdentityUnavailable):
        current_run_id()
