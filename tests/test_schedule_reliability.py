"""Schedule reads and task acknowledgements must follow native job evidence."""
import asyncio
import copy
import json
import sys
import time
from contextlib import nullcontext
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from hfp_mcp.phone_tasks import GatewayTasks
from hfp_mcp.phone_workflows import WorkflowConflict
from hfp_mcp.routing import RoutingConfig
from tests.test_phone_routing import routing_data
from tests.test_phone_tasks import Native
from tests.test_phone_workflows import FakeJobs, manager, reminder, schedule


def iso(instant):
    return datetime.fromtimestamp(instant, timezone.utc).isoformat()


@pytest.mark.parametrize('failure', ['missing', 'unavailable', 'paused', 'edited', 'claimed', 'consumed'])
def test_schedule_reads_fail_closed_without_changing_or_recreating_jobs(manager, monkeypatch, failure):
    row = schedule(manager)
    job = manager.jobs.get(row['cron_job_id'])
    if failure == 'missing':
        manager.jobs.jobs.pop(job['id'])
    elif failure == 'unavailable':
        def unavailable(_):
            raise TimeoutError('native scheduler unavailable')
        monkeypatch.setattr(manager.jobs, 'get', unavailable)
    elif failure == 'paused':
        job['state'] = 'paused'
    elif failure == 'edited':
        job['schedule']['run_at'] = iso(row['run_at'] + 60)
    elif failure == 'claimed':
        job['fire_claim'] = 'native-execution'
    else:
        job['last_run_at'] = iso(time.time())
    persisted = manager.store.get(row['id'])
    jobs, writes = copy.deepcopy(manager.jobs.jobs), manager.store.db.total_changes
    for _ in range(2):
        public = manager.public(manager.store.get(row['id']))
        receipt = manager.receipt(manager.store.get(row['id']))
        assert public['status'] == public['workflow_status'] == 'holding'
        assert public['verification']['verified'] is False
        assert public['verification']['status'] == 'unverified'
        assert receipt['status'] == 'holding' and receipt['ok'] is False
        assert receipt['reminder']['scheduled'] is False
        assert receipt['verification'] == public['verification']
    manager.reconcile_schedules()
    assert manager.store.get(row['id']) == persisted
    assert manager.store.db.total_changes == writes
    assert manager.jobs.jobs == jobs


@pytest.mark.parametrize('consumed', [None, 'claimed', 'completed', 'error', 'last_run'])
def test_only_pending_linked_notifications_are_required(manager, consumed):
    row = reminder(manager)
    notification = manager.jobs.jobs.pop(row['notification_job_id'])
    if consumed == 'claimed':
        row = manager.store.get(row['id'])
        row['notification_claimed'] = True
        manager.store.save(row)
    elif consumed:
        if consumed == 'last_run':
            notification['last_run_at'] = iso(time.time())
        else:
            notification['state'] = consumed
        notification.pop('schedule')  # Consumed native jobs need no pending occurrence.
        manager.jobs.jobs[notification['id']] = notification
    receipt = manager.receipt(manager.store.get(row['id']))
    assert receipt['ok'] is (consumed is not None)
    assert receipt['callback']['status'] == ('scheduled' if consumed else 'holding')
    assert receipt['verification']['verified'] is (consumed is not None)


@pytest.mark.parametrize('status', ['firing', 'completed', 'cancelled', 'expired', 'exhausted', 'declined'])
def test_job_deletion_does_not_rewrite_firing_or_terminal_history(manager, status):
    row = manager.store.get(schedule(manager)['id'])
    row['status'] = status
    manager.store.save(row)
    manager.jobs.jobs.clear()
    public = manager.public(row)
    assert public['status'] == public['workflow_status'] == status
    assert public['verification'] == row['verification']
    assert manager.receipt(row)['status'] == status


def test_previous_applied_move_does_not_override_the_current_schedule_request(manager):
    row = manager.store.get(schedule(manager)['id'])
    row['schedule_change'] = {'status': 'applied', 'requested_run_at': row['run_at'] - 60}
    manager.store.save(row)
    assert manager.public(row)['verification']['requested_run_at'] == row['run_at']


def move_args(row, key='move'):
    return {'callback_id': row['id'], 'request_id': key, 'expected_revision': row['revision'],
            'run_at': iso(row['run_at'] + 600)}


def test_known_reschedule_rejection_retains_verified_effective_schedule(manager):
    row = schedule(manager)
    args = move_args(row)
    args['expected_revision'] += 1
    with pytest.raises(WorkflowConflict):
        manager.reschedule(args)
    failed = manager.failed_reschedule(args)
    assert failed['ok'] is False and failed['status'] == 'unverified'
    assert failed['callback']['id'] == row['id']
    verification = failed['verification']
    assert verification['verified'] is False and verification['status'] == 'unverified'
    assert verification['requested_run_at'] == row['run_at'] + 600
    assert verification['callback_run_at'] == verification['reminder_run_at'] == row['run_at']
    assert verification['effective_verified'] is True
    assert failed['callback']['status'] == 'scheduled'
    assert failed['callback']['verification']['verified'] is True
    assert manager.store.get(row['id'])['run_at'] == row['run_at']


def test_partial_move_receipt_reports_observations_without_finishing_or_repeating_operation(manager, monkeypatch):
    row = reminder(manager)
    args = move_args(row)
    move, calls = manager.jobs.move, []
    def partial(job_id, when):
        calls.append(job_id)
        if job_id == row['notification_job_id']:
            raise TimeoutError('native result unavailable')
        return move(job_id, when)
    monkeypatch.setattr(manager.jobs, 'move', partial)
    with pytest.raises(TimeoutError):
        manager.reschedule(args)
    persisted = manager.store.get(row['id'])
    before = manager.store.db.total_changes
    for _ in range(2):
        receipt = manager.failed_reschedule(args)
        assert receipt['verification']['requested_run_at'] == row['run_at'] + 600
        assert receipt['verification']['callback_run_at'] == row['run_at'] + 600
        assert receipt['verification']['notification_run_at'] == row['run_at']
        assert receipt['verification']['verified'] is False
        assert receipt['verification']['effective_verified'] is False
        assert receipt['callback']['status'] == 'holding'
    with pytest.raises(WorkflowConflict, match='unresolved'):
        manager.reschedule(args)
    assert calls == [row['cron_job_id'], row['notification_job_id']]
    assert manager.store.get(row['id']) == persisted
    assert manager.store.db.total_changes == before


def test_unreadable_reschedule_effective_time_is_unknown(manager, monkeypatch):
    row = schedule(manager)
    def unavailable(_):
        raise TimeoutError('private native diagnostics')
    monkeypatch.setattr(manager.jobs, 'get', unavailable)
    receipt = manager.failed_reschedule(move_args(row))
    assert receipt['callback']['id'] == row['id']
    assert receipt['verification']['callback_run_at'] is None
    assert receipt['verification']['reminder_run_at'] is None
    assert receipt['verification']['effective_verified'] is False
    assert 'private native diagnostics' not in json.dumps(receipt)


def test_revocation_denies_cached_reschedule_and_all_failure_details(manager, monkeypatch):
    row = schedule(manager)
    args = move_args(row)
    result = manager.reschedule(args)
    assert manager.reschedule(args) == result
    data = routing_data()
    data['policies']['owner']['admin'] = False
    monkeypatch.setattr(RoutingConfig, 'load', classmethod(lambda cls: RoutingConfig.parse(data)))
    with pytest.raises(PermissionError):
        manager.reschedule(args)
    denied = manager.failed_reschedule(args)
    assert denied['ok'] is False and denied['status'] == 'unverified'
    assert set(denied) == {'ok', 'status', 'message'}
    assert row['id'] not in json.dumps(denied)
    assert row['number'] not in json.dumps(denied)
    assert row['purpose'] not in json.dumps(denied)
    assert manager.failed_reschedule({**args, 'callback_id': 'unknown'}) == denied


def test_revocation_during_native_read_hides_failure_details(manager, monkeypatch):
    row = schedule(manager)
    original = manager.jobs.get
    data = routing_data()
    data['policies']['owner']['admin'] = False
    def revoke_and_read(job_id):
        monkeypatch.setattr(RoutingConfig, 'load', classmethod(lambda cls: RoutingConfig.parse(data)))
        return original(job_id)
    monkeypatch.setattr(manager.jobs, 'get', revoke_and_read)
    result = manager.failed_reschedule(move_args(row))
    assert set(result) == {'ok', 'status', 'message'}
    assert row['id'] not in json.dumps(result)


@pytest.fixture
def registered_system(tmp_path, monkeypatch):
    from hfp_mcp import hermes_bridge, phone_cli
    data = routing_data()
    data['policies']['owner']['background_tasks'] = True
    config = RoutingConfig.parse(data)
    monkeypatch.setitem(sys.modules, 'hermes_constants', SimpleNamespace(get_hermes_home=lambda: tmp_path))
    (tmp_path / 'config.yaml').write_text('{}')
    monkeypatch.setattr(RoutingConfig, 'load', classmethod(lambda cls: config))
    monkeypatch.setattr(hermes_bridge, '_BRIDGES', [])
    monkeypatch.setattr(phone_cli, 'control', lambda *a, **kw: {'ok': True})
    monkeypatch.setattr('hfp_mcp.hermes_sessions.create', lambda *a: None)
    monkeypatch.setattr('hfp_mcp.hermes_compat.gateway_destination', lambda: {
        'platform': 'slack', 'chat_id': 'home', 'thread_id': '42', 'deliver': 'slack:home:42'})
    monkeypatch.setattr('hfp_mcp.hermes_compat.validate_gateway_destination', lambda _: None)
    tools = {}
    ctx = SimpleNamespace(profile_name='default', register_platform_handler=lambda *a: None,
        register_hook=lambda *a: None, register_tool=lambda **kw: tools.update({kw['name']: kw['handler']}))
    hermes_bridge.register(ctx)
    bridge = hermes_bridge._BRIDGES[-1]
    bridge.workflows.jobs = FakeJobs()
    bridge.store.bind(session_id='parent', call_id='call', profile='default', number='+919876543210',
        policy={'admin': True, 'background_tasks': True, 'tools': [], 'remember': True}, ttl=60)
    root = bridge.store.manage('a' * 32, 'parent')
    api = Native()
    tasks = GatewayTasks(bridge, SimpleNamespace(_profile_scope=lambda _: nullcontext()), [], asyncio.Lock(), api=api)
    tasks.peers.append(tasks)
    api.manager, bridge.tasks = tasks, tasks
    active = {}
    monkeypatch.setattr(hermes_bridge, 'current_run_id', lambda: active.get('run_id'))
    yield bridge, tasks, api, root, tools, active
    tasks.capacity.db.close()
    bridge.workflows.store.close()
    bridge.store.close()


@pytest.mark.parametrize('failure', ['known_rejection', 'lost_response', 'unavailable'])
async def test_real_reschedule_tool_replaces_success_receipt_and_grounds_task_ack(registered_system, monkeypatch, failure):
    bridge, tasks, api, root, tools, active = registered_system
    admitted = await tasks.submit({'binding_id': 'parent', 'conversation_id': 'a' * 32,
        'request_id': 'schedule', 'text': 'Save and correct my reminder'})
    await asyncio.gather(*list(tasks.children))
    task = tasks.registry.get(admitted['task_id'])
    active['run_id'] = task['run_id']
    result = json.loads(tools['hfp_phone_schedule_reminder']({
        'request_id': 'reminder', 'purpose': 'Upload the video', 'run_at': iso(time.time() + 600),
        'delivery': 'call'}, session_id=root))
    assert result['ok'] is True
    row = result['callback']
    args = move_args(row)
    if failure == 'known_rejection':
        args['expected_revision'] += 1
    elif failure == 'lost_response':
        bridge.workflows.jobs.fail_move = True
    else:
        def unavailable(_):
            raise TimeoutError('private native diagnostics')
        monkeypatch.setattr(bridge.workflows.jobs, 'get', unavailable)
    failed = json.loads(tools['hfp_phone_reschedule_callback'](args, session_id=root))
    assert failed['ok'] is False and failed['status'] == 'unverified'
    receipts = tasks.registry.get(task['task_id'])['schedule_receipts']
    assert len(receipts) == 1
    receipt = receipts[0]
    assert receipt['callback_id'] == row['id']
    assert receipt['verified'] is False
    assert receipt['effective_verified'] is (failure == 'known_rejection')
    assert receipt['requested_run_at'] == row['run_at'] + 600
    assert receipt['callback_run_at'] == (None if failure == 'unavailable' else
        row['run_at'] + (600 if failure == 'lost_response' else 0))
    assert receipt['reminder_run_at'] == receipt['callback_run_at']
    api.runs[task['run_id']].update(status='completed', output='I definitely changed the schedule successfully')
    finished = await tasks.refresh(task)
    assert finished['status'] == 'failed'
    assert "couldn't confirm" in finished['message']
    assert 'I definitely changed' not in finished['message']
    assert 'requested_run_at' not in finished['message']
    assert ('verified schedule remains' in finished['message']) is (failure == 'known_rejection')


async def test_managed_authority_revoked_during_failure_read_hides_tool_details(registered_system, monkeypatch):
    bridge, tasks, _, root, tools, active = registered_system
    admitted = await tasks.submit({'binding_id': 'parent', 'conversation_id': 'a' * 32,
        'request_id': 'revoked', 'text': 'Correct my reminder'})
    await asyncio.gather(*list(tasks.children))
    task = tasks.registry.get(admitted['task_id'])
    active['run_id'] = task['run_id']
    row = bridge.workflows.schedule({'request_id': 'private', 'purpose': 'Private appointment',
        'run_at': iso(time.time() + 600)}, root)['callback']
    args = move_args(row)
    args['expected_revision'] += 1
    original = bridge.workflows.jobs.get
    def revoke_and_read(job_id):
        bridge.store.revoke(task['binding_id'])
        return original(job_id)
    monkeypatch.setattr(bridge.workflows.jobs, 'get', revoke_and_read)
    result = json.loads(tools['hfp_phone_reschedule_callback'](args, session_id=root))
    assert set(result) == {'ok', 'status', 'message'}
    assert result['ok'] is False and row['id'] not in json.dumps(result)
    assert tasks.registry.get(task['task_id']).get('schedule_receipts', []) == []


async def test_real_status_tool_excludes_deleted_native_schedule(registered_system):
    bridge, tasks, _, root, tools, active = registered_system
    admitted = await tasks.submit({'binding_id': 'parent', 'conversation_id': 'a' * 32,
        'request_id': 'inspect', 'text': 'Inspect my reminder'})
    await asyncio.gather(*list(tasks.children))
    active['run_id'] = tasks.registry.get(admitted['task_id'])['run_id']
    result = bridge.workflows.schedule({'request_id': 'status', 'purpose': 'Private appointment',
        'run_at': iso(time.time() + 600)}, root)
    row = result['callback']
    bridge.workflows.jobs.jobs.pop(row['cron_job_id'])
    status = json.loads(tools['hfp_phone_status']({}, session_id=root))
    assert status['scheduled_callbacks'] == []
    assert status['phone_requests'][0]['status'] == 'holding'
    assert status['phone_requests'][0]['verification']['verified'] is False
    assert bridge.workflows.store.get(row['id'])['status'] == 'scheduled'
