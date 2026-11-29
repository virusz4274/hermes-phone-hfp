"""Native conversation ownership and lifecycle survive the typed storage port."""
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from types import ModuleType, SimpleNamespace
import sys
import threading
import time

import pytest

from hfp_mcp import hermes_compat, hermes_sessions


@dataclass
class NewSession:
    session_id: str
    source: str
    profile_name: str


class AuthorityRefusal(ValueError):
    pass


class SessionWriteGuarded(RuntimeError):
    pass


def install_module(monkeypatch, name, **members):
    module = ModuleType(name)
    module.__dict__.update(members)
    monkeypatch.setitem(sys.modules, name, module)
    return module


@pytest.fixture
def native(monkeypatch, tmp_path):
    home = tmp_path / 'hermes' / 'profiles' / 'work'
    scope = SimpleNamespace(profile_dir=home, name='work')
    active_home = ContextVar('test_native_home', default=tmp_path / 'ambient-profile')
    events = []
    records = {}
    managed = {'root': {'profile': 'work', 'active': True}}
    store = SimpleNamespace(path=home / 'hfp-phone' / 'callers.sqlite3',
                            managed=managed.get)

    def create(spec):
        events.append(('create', spec))
        records[spec.session_id] = spec

    def delete(root, **kwargs):
        events.append(('delete', root, kwargs))
        records.clear()
        return ('root', 'compressed')

    handle = SimpleNamespace(
        scope=scope,
        sessions=SimpleNamespace(create=create, get=records.get, delete=delete),
        lineage=SimpleNamespace(resolve_resume_target=lambda root: root,
                                resume_lineage_ids=lambda sid: ('root', 'compressed'),
                                chain=lambda root: ('root', 'compressed')),
        messages=SimpleNamespace(read_conversation=lambda sid: ()),
    )

    @contextmanager
    def open_writer(target):
        events.append(('writer', target.profile_dir, active_home.get()))
        try:
            yield handle
        finally:
            events.append(('closed_writer', active_home.get()))

    @contextmanager
    def open_reader(target):
        events.append(('reader', target, active_home.get()))
        try:
            yield handle
        finally:
            events.append(('closed_reader', active_home.get()))

    def profile_scope(*, home):
        assert home == scope.profile_dir
        return scope

    assembly = install_module(
        monkeypatch, 'persistence_assembly', profile_scope=profile_scope,
        open_persistence=open_writer, open_persistence_reader=open_reader,
        store_exists=lambda target: bool(records),
    )
    install_module(monkeypatch, 'hermes_constants',
                   set_hermes_home_override=active_home.set,
                   reset_hermes_home_override=active_home.reset)
    install_module(monkeypatch, 'persistence', AuthorityRefusal=AuthorityRefusal,
                   SessionWriteGuarded=SessionWriteGuarded)
    install_module(monkeypatch, 'persistence.conversation.sessions', NewSession=NewSession)
    install_module(monkeypatch, 'gateway.session_ingress_media',
                   native_inputs_root=lambda: active_home.get() / 'cache/documents/native-inputs')

    def after_removed(db, profile_home, removed, **kwargs):
        events.append(('retention', profile_home, removed, kwargs, active_home.get()))

    install_module(monkeypatch, 'session_retention', after_sessions_removed=after_removed)
    return SimpleNamespace(home=home, scope=scope, active_home=active_home,
                           events=events, store=store, handle=handle,
                           records=records, managed=managed, assembly=assembly)


def test_native_reader_uses_own_profile_and_restores_ambient_home_after_error(native):
    ambient = native.active_home.get()
    with pytest.raises(RuntimeError, match='read failed'):
        with hermes_sessions.native_db(native.store, read_only=True) as db:
            assert db is native.handle
            assert native.active_home.get() == native.home
            raise RuntimeError('read failed')
    assert native.active_home.get() == ambient
    assert native.events == [('reader', native.home, native.home),
                             ('closed_reader', native.home)]


def test_unknown_session_does_not_initialize_a_native_store(native):
    assert hermes_sessions.managed_root(native.store, 'unknown') is None
    assert native.events == []
    assert not (native.home / 'state.db').exists()


def test_managed_root_keeps_all_native_descendants_under_phone_hooks(native):
    native.records['root'] = object()
    for child in ['compressed', 'branch', 'delegate', 'reset']:
        native.records[child] = SimpleNamespace(parent_session_id='root')
        assert hermes_sessions.managed_root(native.store, child) == 'root'
    assert native.events[0][0] == 'reader'
    native.records['unrelated'] = SimpleNamespace(parent_session_id=None)
    assert hermes_sessions.managed_root(native.store, 'unrelated') is None
    assert hermes_sessions.managed_root(native.store, 'unknown') is None


def test_managed_root_stops_at_a_cyclic_native_parent_chain(native):
    native.records['first'] = SimpleNamespace(parent_session_id='second')
    native.records['second'] = SimpleNamespace(parent_session_id='first')
    assert hermes_sessions.managed_root(native.store, 'first') is None
    assert native.events[-1] == ('closed_reader', native.home)


def test_create_preserves_existing_session_and_resolves_current_segment(native):
    native.handle.lineage.resolve_resume_target = lambda root: 'compressed'
    assert hermes_sessions.create(native.store, 'root', 'work') == 'compressed'
    assert native.records['root'] == NewSession('root', 'api_server', 'work')
    assert hermes_sessions.create(native.store, 'root', 'work') == 'compressed'
    assert len([e for e in native.events if e[0] == 'create']) == 1


@pytest.mark.parametrize('case', ['unmanaged', 'wrong-profile', 'retired', 'wrong-home'])
def test_create_refuses_wrong_owner_and_retired_conversations_before_writing(native, case):
    if case == 'unmanaged':
        native.managed.clear()
    elif case == 'wrong-profile':
        native.managed['root']['profile'] = 'another'
    elif case == 'retired':
        native.managed['root']['active'] = False
    elif case == 'wrong-home':
        native.scope.name = 'another'
    with pytest.raises(PermissionError):
        hermes_sessions.create(native.store, 'root', 'work')
    assert not native.records
    assert not any(e[0] == 'create' for e in native.events)


@pytest.fixture
def followup(native):
    attempt = {'id': 'attempt', 'status': 'deciding',
               'decision_deadline': time.time() + 60, 'decision_session': 'hfp-followup-registered'}
    row = {'profile': 'work', 'attempts': [attempt]}
    workflow_store = SimpleNamespace(lock=threading.RLock(), get=lambda key: row)
    workflows = SimpleNamespace(store=workflow_store,
                                bridge=SimpleNamespace(store=native.store),
                                authorize=lambda row: row)
    return SimpleNamespace(workflows=workflows, attempt=attempt, row=row)


def test_registered_workflow_session_uses_typed_storage_without_caller_registration(native, followup):
    assert native.store.managed(followup.attempt['decision_session']) is None
    result = hermes_sessions.create_followup(followup.workflows, 'callback', 'attempt')
    assert result == followup.attempt['decision_session']
    assert native.records[result] == NewSession(result, 'api_server', 'work')


@pytest.mark.parametrize('case', ['unregistered', 'closed', 'expired', 'wrong-profile', 'revoked'])
def test_followup_creation_requires_current_registered_attempt_authority(native, followup, case):
    attempt_id = 'attempt'
    if case == 'unregistered':
        attempt_id = 'arbitrary'
    elif case == 'closed':
        followup.attempt['status'] = 'decided'
    elif case == 'expired':
        followup.attempt['decision_deadline'] = time.time() - 1
    elif case == 'wrong-profile':
        followup.row['profile'] = 'another'
    else:
        def revoked(row):
            raise PermissionError('workflow revoked')
        followup.workflows.authorize = revoked
    with pytest.raises(PermissionError):
        hermes_sessions.create_followup(followup.workflows, 'callback', attempt_id)
    assert not native.records


def test_remove_uses_one_guarded_native_cascade_then_profile_retention(native):
    # The HTTP layer retires the conversation before stopping its outstanding work.
    native.managed['root']['active'] = False
    hermes_sessions.remove(native.store, 'root')
    writes = [e for e in native.events if e[0] in {'delete', 'retention'}]
    assert writes[0] == ('delete', 'root', {
        'refuse_guarded': True, 'include_compression_chain': True,
        'media_root': str(native.home / 'cache/documents/native-inputs'),
    })
    assert writes[1] == ('retention', native.home, ('root', 'compressed'), {
        'reason': 'delete', 'primary': 'root', 'sessions_dir': native.home / 'sessions',
    }, native.home)


@pytest.mark.parametrize('error_type', [AuthorityRefusal, SessionWriteGuarded])
def test_guarded_delete_keeps_state_and_skips_post_commit_cleanup(native, error_type):
    native.records['root'] = object()
    original = dict(native.records)
    error = error_type('private native refusal details')

    def busy(*args, **kwargs):
        raise error

    native.handle.sessions.delete = busy
    with pytest.raises(hermes_sessions.NativeSessionBusy, match='active or unresolved') as caught:
        hermes_sessions.remove(native.store, 'root')
    assert caught.value.__cause__ is error
    assert 'private' not in str(caught.value)
    assert native.records == original
    assert not any(e[0] == 'retention' for e in native.events)


@pytest.fixture
def compaction(monkeypatch, native):
    monkeypatch.setattr(hermes_compat, 'native_readiness',
                        lambda adapter: {'sessions': True, 'compaction': True})
    notifications = []
    agent = SimpleNamespace(api_mode='chat_completions',
                            close=lambda: native.events.append(('agent_closed',)))
    adapter = SimpleNamespace(_profile_scope=lambda profile: nullcontext(),
                              _create_agent=lambda **kwargs: agent)
    manual = install_module(monkeypatch, 'agent.conversation_compression_manual',
                            CompressRequest=lambda: object(),
                            compress_now=lambda *args: SimpleNamespace(committed=False))
    install_module(monkeypatch, 'agent.conversation_compression',
                   finalize_context_engine_compression_notification=lambda agent, **kwargs:
                   notifications.append(kwargs['committed']))
    native.records['root'] = object()

    def rows(count):
        return tuple(SimpleNamespace(as_openai_message=lambda: {'role': 'user', 'content': 'durable'})
                     for _ in range(count))

    native.handle.messages.read_conversation = lambda sid: rows(4)
    return SimpleNamespace(agent=agent, adapter=adapter, manual=manual,
                           notifications=notifications, rows=rows)


def test_compaction_tiny_history_does_not_construct_an_agent(native, compaction):
    native.handle.messages.read_conversation = lambda sid: compaction.rows(2)
    compaction.adapter._create_agent = lambda **kwargs: pytest.fail('must not construct agent')
    result = hermes_sessions.compact(native.store, 'root', compaction.adapter, 'work')
    assert result['status'] == 'ok' and 'too little' in result['message']
    assert compaction.notifications == []


@pytest.mark.parametrize('committed', [False, True])
def test_compaction_reports_only_its_own_durable_commit_and_closes_agent(native, compaction, committed):
    def compact(agent, messages, request):
        assert messages == [{'role': 'user', 'content': 'durable'}] * 4
        assert agent._persist_user_message_idx == 4
        assert agent._end_session_on_close is False
        # A competing worker may rotate the root even if our own attempt skips.
        native.handle.lineage.resolve_resume_target = lambda root: 'compressed'
        return SimpleNamespace(committed=committed)

    compaction.manual.compress_now = compact
    result = hermes_sessions.compact(native.store, 'root', compaction.adapter, 'work')
    assert result['session_id'] == 'compressed'
    assert ('context compacted' in result['message']) is committed
    assert compaction.notifications == [committed]
    assert native.events[-2:] == [('agent_closed',), ('closed_writer', native.home)]


def test_compaction_failure_still_closes_agent_and_restores_home(native, compaction):
    ambient = native.active_home.get()

    def fail(*args):
        raise RuntimeError('summarizer failed')

    compaction.manual.compress_now = fail
    with pytest.raises(RuntimeError, match='summarizer failed'):
        hermes_sessions.compact(native.store, 'root', compaction.adapter, 'work')
    assert ('agent_closed',) in native.events
    assert native.active_home.get() == ambient


def test_codex_compaction_is_refused_without_starting_a_temporary_thread(native, compaction):
    compaction.agent.api_mode = 'codex_app_server'
    compaction.manual.compress_now = lambda *args: pytest.fail('must not start native thread')
    result = hermes_sessions.compact(native.store, 'root', compaction.adapter, 'work')
    assert result['status'] == 'error' and 'live native thread' in result['message']
    assert ('agent_closed',) in native.events
