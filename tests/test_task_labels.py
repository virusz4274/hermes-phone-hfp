import asyncio
import json
import time
from types import SimpleNamespace

import httpx
import pytest

from hfp_mcp.caller_context import CallerStore
from hfp_mcp.gemini_live import _function_declarations
from hfp_mcp.phone_tasks import TaskRegistry
from tests.test_phone_conversations import engine
from tests.test_phone_tasks import submit, system


def control(row, **fields):
    return dict(binding_id='parent', conversation_id='a' * 32, action='steer',
                task_id=row['task_id'], text='Use the corrected destination', **fields)


def rejected(status):
    response = httpx.Response(status, request=httpx.Request('POST', 'http://test/steer'))
    return httpx.HTTPStatusError('not accepting', request=response.request, response=response)


@pytest.mark.parametrize('relationship', ['correction', 'follow_up'])
async def test_active_correction_label_ack_is_durable_and_creation_replay_stays_stable(system, tmp_path, relationship):
    m, api, store, root = system
    original = await submit(m, 'original', label='Original task', continue_after_call=True)
    result = await m.submit(dict(binding_id='parent', conversation_id='a' * 32,
        request_id='correction', text='Correct the destination', relationship=relationship,
        task_id=original['task_id'], label='  Corrected task  '))
    current = m.registry.get(original['task_id'])
    assert result['label'] == current['label'] == 'Corrected task'
    assert result['status'] == 'pending'
    assert 'not yet confirmed applied' in result['message']
    for field in ('task_id', 'request_id', 'session_id', 'run_id', 'binding_id',
                  'fingerprint', 'continue_after_call', 'expires_at'):
        assert current[field] == original[field]
    replay = await submit(m, 'original', label='Original task', continue_after_call=True)
    assert replay['label'] == 'Corrected task' and len(api.submissions) == 1
    with pytest.raises(ValueError, match='request ID reused'):
        await submit(m, 'original', label='Corrected task', continue_after_call=True)
    reopened = CallerStore(tmp_path / 'callers.sqlite3')
    try:
        assert TaskRegistry(reopened).get(original['task_id'])['label'] == 'Corrected task'
    finally:
        reopened.close()


@pytest.mark.parametrize('relationship', ['correction', 'follow_up'])
@pytest.mark.parametrize('completed', [False, True])
async def test_omitted_related_label_preserves_selected_task_label(system, relationship, completed):
    m, api, store, root = system
    original = await submit(m, 'original', label='Selected task')
    if completed:
        api.runs[original['run_id']].update(status='completed', output='Done')
        await m.refresh(original)
    related = await submit(m, 'related', relationship=relationship, task_id=original['task_id'])
    assert related['label'] == 'Selected task'
    assert len(api.submissions) == (2 if completed else 1)


async def test_new_default_and_explicit_default_replacement_are_distinct(system):
    m, api, store, root = system
    original = await submit(m, 'original', label='Selected task')
    changed = await m.control(control(original, label=' Phone task '))
    assert changed['label'] == 'Phone task'
    independent = await submit(m, 'independent', relationship='independent')
    assert independent['label'] == 'Phone task'


async def test_label_is_trimmed_then_limited_to_120_characters(system):
    m, api, store, root = system
    original = await submit(m, 'original', label='  ' + 'a' * 121 + '  ')
    assert original['label'] == 'a' * 120
    changed = await m.control(control(original, label='  ' + 'b' * 121 + '  '))
    assert changed['label'] == m.registry.get(original['task_id'])['label'] == 'b' * 120


@pytest.mark.parametrize('label', ['', ' \n\t ', None, 3, False, [], {}])
async def test_invalid_explicit_labels_fail_before_admission_or_steering(system, label):
    m, api, store, root = system
    with pytest.raises(ValueError, match='nonempty string'):
        await submit(m, 'invalid', label=label)
    assert not api.submissions and not m.registry.rows()
    original = await submit(m, 'original', label='Selected task')
    with pytest.raises(ValueError, match='nonempty string'):
        await m.control(control(original, label=label))
    with pytest.raises(ValueError, match='nonempty string'):
        await submit(m, 'invalid-related', relationship='correction',
                     task_id=original['task_id'], label=label)
    assert m.registry.get(original['task_id'])['label'] == 'Selected task'
    assert not api.corrections and len(api.submissions) == 1


@pytest.mark.parametrize('failure', ['timeout', 'rejected', 'forbidden', 'server_error'])
async def test_unconfirmed_steering_keeps_the_durable_label(system, monkeypatch, failure):
    m, api, store, root = system
    original = await submit(m, 'original', label='Selected task')
    async def fail(*args):
        if failure == 'timeout': raise TimeoutError('unknown delivery')
        if failure == 'rejected': return {'accepted': False}
        raise rejected(403 if failure == 'forbidden' else 500)
    monkeypatch.setattr(api, 'steer', fail)
    with pytest.raises((TimeoutError, ValueError, httpx.HTTPStatusError)):
        await m.control(control(original, label='Unconfirmed change'))
    assert m.registry.get(original['task_id']) == original
    assert len(api.submissions) == 1


async def test_label_changes_only_after_native_acceptance_and_omitted_control_keeps_it(system, monkeypatch):
    m, api, store, root = system
    original = await submit(m, 'original', label='Selected task')
    started, accepted = asyncio.Event(), asyncio.Event()
    async def delayed(*args):
        started.set()
        await accepted.wait()
        return {'accepted': True}
    monkeypatch.setattr(api, 'steer', delayed)
    pending = asyncio.create_task(m.control(control(original, label='Confirmed change')))
    try:
        await started.wait()
        assert m.registry.get(original['task_id'])['label'] == 'Selected task'
        accepted.set()
        assert (await pending)['label'] == 'Confirmed change'
        assert (await m.control(control(original)))['label'] == 'Confirmed change'
    finally:
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.parametrize('race', ['stop', 'completed', 'revoked', 'expired', 'retired', 'new_attempt'])
async def test_accepted_steering_cannot_overwrite_ended_or_changed_authority(system, monkeypatch, race):
    m, api, store, root = system
    original = await submit(m, 'original', label='Selected task', continue_after_call=race == 'expired')
    started, accepted = asyncio.Event(), asyncio.Event()
    async def delayed(*args):
        started.set()
        await accepted.wait()
        return {'accepted': True}
    monkeypatch.setattr(api, 'steer', delayed)
    pending = asyncio.create_task(m.control(control(original, label='Late change')))
    try:
        await started.wait()
        if race == 'stop': await m.stop(original)
        if race == 'completed': m.registry.update(original['task_id'], status='completed', message='Finished')
        if race == 'revoked': store.revoke('parent')
        if race == 'expired': m.registry.update(original['task_id'], expires_at=time.time() - 1)
        if race == 'retired': store.retire_managed(root)
        if race == 'new_attempt': m.registry.update(original['task_id'], run_id='new-run')
        accepted.set()
        if race in {'stop', 'completed'}:
            result = await pending
            assert result['status'] == ('stopping' if race == 'stop' else 'completed')
        else:
            with pytest.raises(PermissionError): await pending
        assert m.registry.get(original['task_id'])['label'] == 'Selected task'
        assert len(api.submissions) == 1
    finally:
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.parametrize('supply_label', [False, True])
async def test_completed_native_409_correction_retains_label_and_original_identity(system, monkeypatch, supply_label):
    m, api, store, root = system
    original = await submit(m, 'original', label='Selected task', continue_after_call=True)
    api.runs[original['run_id']].update(status='completed', output='Original result')
    async def conflict(*args): raise rejected(409)
    monkeypatch.setattr(api, 'steer', conflict)
    result = await m.control(control(original, **({'label': ' Corrected task '} if supply_label else {})))
    await asyncio.sleep(0)
    current = m.registry.get(original['task_id'])
    expected_label = 'Corrected task' if supply_label else 'Selected task'
    assert result['label'] == current['label'] == expected_label
    assert result['status'] == 'submitting' and current['run_id'] != original['run_id']
    for field in ('task_id', 'request_id', 'session_id', 'fingerprint', 'continue_after_call', 'expires_at'):
        assert current[field] == original[field]
    assert len(api.submissions) == 2
    envelope = json.loads(api.submissions[-1]['json']['input'])
    assert envelope['caller_correction'] == 'Use the corrected destination'
    assert (await m.refresh(current))['label'] == expected_label


async def test_409_with_unconfirmed_native_pending_input_never_renames_or_follows_up(system, monkeypatch):
    m, api, store, root = system
    original = await submit(m, 'original', label='Selected task')
    api.runs[original['run_id']].update(status='completed', pending_steer='Different correction')
    async def conflict(*args): raise rejected(409)
    monkeypatch.setattr(api, 'steer', conflict)
    with pytest.raises(httpx.HTTPStatusError):
        await m.control(control(original, label='Unconfirmed change'))
    assert m.registry.get(original['task_id']) == original
    assert len(api.submissions) == 1


async def test_phone_conversation_forwards_optional_labels_and_retains_them_in_acknowledgments(tmp_path, monkeypatch):
    c, e, _ = await engine(tmp_path)
    requests = []
    async def record(binding, conversation, *, submit=False, **args):
        if not submit and args.get('action', 'status') == 'status':
            return {'status': 'ok', 'tasks': []}
        requests.append(args)
        return {'task_id': 'selected', 'status': 'pending', 'label': args.get('label', 'Selected task')}
    monkeypatch.setattr(c.api, 'phone_tasks', record)
    try:
        omitted = SimpleNamespace(request_id='omitted', arguments={'relationship': 'correction', 'task_id': 'selected'})
        assert (await e.submit('Correct it', omitted))['label'] == 'Selected task'
        assert 'label' not in requests[-1]
        supplied = SimpleNamespace(request_id='supplied', arguments={'relationship': 'follow_up', 'label': 'Changed task'})
        assert (await e.submit('Correct it', supplied))['label'] == 'Changed task'
        assert requests[-1]['label'] == 'Changed task'
        result = await e.task_control({'action': 'steer', 'task_id': 'selected',
                                       'text': 'Correct it', 'label': 'Steered task'})
        assert requests[-1]['label'] == result['label'] == 'Steered task'
        assert result['status'] == result['task_status'] == 'pending'
    finally:
        await e.close()
        c.ledger.close()


def test_gemini_task_tools_expose_optional_replacement_labels():
    declarations = {item['name']: item for item in _function_declarations({'ask_hermes', 'hermes_task'})}
    for name in ('ask_hermes', 'hermes_task'):
        parameters = declarations[name]['parameters']
        assert parameters['properties']['label']['type'] == 'string'
        assert 'label' not in parameters['required']
        assert '120' in parameters['properties']['label']['description']
