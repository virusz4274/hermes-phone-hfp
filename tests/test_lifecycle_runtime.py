"""Disabled and retired phone work cannot create or deliver new actions."""
import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from hfp_mcp import management_gate, phone_workflow_runner
from hfp_mcp.management_gate import ManagementDisabled
from tests.test_phone_workflows import manager, schedule
from tests.test_native_lifecycle import phone_native, prepared
from setup import native_lifecycle


@pytest.fixture
async def idle_phone_controller():
    from hfp_mcp.phone_controller import PhoneController
    from hfp_mcp.routing import RoutingConfig
    from tests.test_phone_routing import routing_data
    observed = asyncio.Event()
    def snapshot():
        observed.set()
        return {'connection': {'state': 'disconnected'}, 'call': {'id': None, 'state': 'idle'}}
    controller = PhoneController(RoutingConfig.parse(routing_data()), snapshot=snapshot,
                                 answer=None, end=None, make_voice=None)
    controller.task = asyncio.create_task(controller.watch())
    try:
        yield controller, observed
    finally:
        await controller.close()


@pytest.mark.parametrize('closed_mode', ['disabled', 'enabled'])
async def test_idle_controller_restores_status_after_management_reopens(idle_phone_controller, closed_mode):
    from tests.test_phone_controller import wait_for
    controller, observed = idle_phone_controller
    receipt = {'status': 'saved', 'call_id': 'previous-call'}
    controller.status = {'enabled': True, 'state': 'idle', 'memory_save': receipt}
    for _ in range(2):
        management_gate.write_state({'format': 1, 'mode': closed_mode, 'admissions_closed': True})
        await wait_for(lambda: controller.status.get('reason') == 'management_disabled')
        paused = controller.status
        await asyncio.sleep(0.25)
        assert controller.status is paused
        receipt = {'status': 'saved', 'call_id': 'completed-while-paused'}
        paused['memory_save'] = receipt
        observed.clear()
        management_gate.write_state({'format': 1, 'mode': 'enabled', 'admissions_closed': False})
        await asyncio.wait_for(observed.wait(), 1)
        assert controller.status == {'enabled': True, 'state': 'idle', 'memory_save': receipt}


async def test_controller_restores_failure_that_predated_management_pause(idle_phone_controller):
    from tests.test_phone_controller import wait_for
    controller, observed = idle_phone_controller
    previous = {'enabled': True, 'state': 'failed', 'reason': 'session_failed'}
    controller.status = dict(previous)
    management_gate.write_state({'format': 1, 'mode': 'disabled', 'admissions_closed': True})
    await wait_for(lambda: controller.status.get('reason') == 'management_disabled')
    observed.clear()
    management_gate.write_state({'format': 1, 'mode': 'enabled', 'admissions_closed': False})
    await asyncio.wait_for(observed.wait(), 1)
    assert controller.status == previous


@pytest.mark.parametrize('change', ['replacement', 'inplace_error', 'inplace_call'])
async def test_management_reopen_preserves_new_controller_status(idle_phone_controller, change):
    from tests.test_phone_controller import wait_for
    controller, observed = idle_phone_controller
    management_gate.write_state({'format': 1, 'mode': 'disabled', 'admissions_closed': True})
    await wait_for(lambda: controller.status.get('reason') == 'management_disabled')
    if change == 'replacement':
        controller.status = {'enabled': True, 'state': 'ready', 'call_id': 'new-call'}
    elif change == 'inplace_error':
        controller.status.update(enabled=True, state='failed', reason='caller_authority_lost')
    else:
        controller.status.update(enabled=True, state='connecting', reason='new_call', call_id='new-call')
    current, expected = controller.status, dict(controller.status)
    await asyncio.sleep(0.25)
    assert controller.status is current and controller.status == expected
    observed.clear()
    management_gate.write_state({'format': 1, 'mode': 'enabled', 'admissions_closed': False})
    await asyncio.wait_for(observed.wait(), 1)
    assert controller.status is current and controller.status == expected


@pytest.mark.parametrize('mode', ['disabled', 'not-installed', 'uninstalled'])
def test_closed_mode_rejects_new_schedules_before_writing_intent(manager, mode):
    management_gate.write_state({'format': 1, 'mode': mode, 'admissions_closed': True})
    writes = manager.store.db.total_changes
    with pytest.raises(ManagementDisabled):
        schedule(manager)
    assert manager.store.db.total_changes == writes
    assert manager.store.rows() == [] and manager.jobs.jobs == {}


def test_retired_rows_are_readable_but_cannot_republish_or_recover_reports(manager, monkeypatch):
    saved = schedule(manager)
    row = manager.store.get(saved['id'])
    row.update(status='cancelled', lifecycle_retired={'reason': 'uninstalled'})
    row['attempts'] = [{'id': 'old-attempt', 'status': 'decided', 'report': 'Retained old report',
                        'report_ready': True, 'report_claimed': False}]
    manager.store.save(row)
    before = manager.store.db.total_changes
    monkeypatch.setattr(manager.jobs, 'create_report', lambda *args: pytest.fail('retired report recreated'), raising=False)
    manager.reconcile_schedules()
    assert manager.recover_report(row, row['attempts'][0]) is None
    with pytest.raises(ManagementDisabled):
        manager.publish(row)
    assert manager.public(row)['status'] == 'cancelled'
    assert manager.public(row)['attempts'][0]['report'] == 'Retained old report'
    assert manager.store.db.total_changes == before


def test_native_arm_cannot_bypass_an_elapsed_lifecycle_pause(phone_native):
    site = phone_native
    native_lifecycle.pause(prepared(site))
    from hfp_mcp.phone_workflows import NativePhoneJobs
    with pytest.raises(ManagementDisabled, match='held'):
        NativePhoneJobs(site.home).arm('callback')
    assert not any(event[0] == 'resume' for event in site.events)


@pytest.mark.parametrize('kind', ['callback', 'notification', 'report', 'message'])
def test_disabled_native_runners_are_silent_before_api_or_delivery(monkeypatch, capsys, kind):
    management_gate.write_state({'format': 1, 'mode': 'disabled', 'admissions_closed': True})
    monkeypatch.setattr(phone_workflow_runner, 'HermesAPI', lambda *args: pytest.fail('API contacted while disabled'))
    functions = {'callback': lambda: phone_workflow_runner.main('old', 'owner'),
                 'notification': lambda: phone_workflow_runner.notification_main('old', 'owner'),
                 'report': lambda: phone_workflow_runner.report_main('old', 'owner', 'attempt'),
                 'message': lambda: phone_workflow_runner.message_main('Reminder: old')}
    functions[kind]()
    assert capsys.readouterr().out == ''


def test_retired_runner_is_silent_even_after_reinstallation(manager, monkeypatch, capsys):
    saved = schedule(manager)
    row = manager.store.get(saved['id'])
    row['lifecycle_retired'] = {'reason': 'uninstalled'}
    manager.store.save(row)
    manager.store.db.commit()
    home = manager.store.path.parent.parent
    monkeypatch.setitem(sys.modules, 'hermes_constants', SimpleNamespace(get_hermes_home=lambda: home))
    monkeypatch.setattr(phone_workflow_runner, 'HermesAPI', lambda *args: pytest.fail('retired API contacted'))
    phone_workflow_runner.main(row['id'], 'owner')
    assert capsys.readouterr().out == ''


def test_failed_runner_rechecks_disabled_mode_before_printing_fallback(capsys):
    async def fail_after_disable():
        management_gate.write_state({'format': 1, 'mode': 'disabled', 'admissions_closed': True})
        raise ValueError('fixture failure after lifecycle admission closed')
    phone_workflow_runner.run_script(fail_after_disable(), 'old', 'owner')
    assert capsys.readouterr().out == ''


def test_holding_intents_and_unscheduled_reports_do_not_resurrect_after_disable(phone_native):
    site = phone_native
    with native_lifecycle.reset.readonly_db(site.home / 'hfp-phone/workflows.sqlite3') as db:
        rows = [json.loads(raw[0]) for raw in db.execute('SELECT data FROM phone_workflows')]
    row = rows[0]
    row['status'] = 'holding'
    row['attempts'] = [{'id': 'history', 'decision_session': 'history-session', 'report': 'Old result',
                        'report_claimed': False, 'status': 'decided'}]
    import sqlite3
    with sqlite3.connect(site.home / 'hfp-phone/workflows.sqlite3') as db:
        db.execute('UPDATE phone_workflows SET data=? WHERE id=?', (json.dumps(row), row['id']))
    request = prepared(site)
    paused = native_lifecycle.pause(request)
    assert paused['held_workflows'] == paused['held_report_attempts'] == 1
    retried = native_lifecycle.pause(request)
    assert retried['held_workflows'] == retried['held_report_attempts'] == 1
    rows = native_lifecycle._workflow_rows(site.home)
    changed = next(value for value in rows if value['id'] == row['id'])
    assert changed['lifecycle_scheduling_held'] == 'disable-one'
    assert changed['attempts'][0]['lifecycle_delivery_held'] == 'disable-one'
