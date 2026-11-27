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
