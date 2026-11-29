"""Native lifecycle ownership and resume rules use disposable profiles only."""
from contextlib import contextmanager
from datetime import datetime, timezone
import copy
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import time
from types import ModuleType, SimpleNamespace

import pytest

from setup import native_lifecycle as native
from hfp_mcp import management_gate


@pytest.fixture
def phone_native(tmp_path, monkeypatch):
    home = tmp_path / '.hermes'
    (home / 'hfp-phone').mkdir(parents=True)
    (home / 'scripts').mkdir()
    (home / 'cron').mkdir()
    (home / 'config.yaml').write_text('model: preserve\n')
    (home / 'state.db').write_bytes(b'preserve native chat history')
    (home / 'hfp-phone/callers.key').write_text('preserve caller key')
    due = time.time() + 600
    records, jobs, events, held = {}, {}, [], set()
    for key, paused in [('callback', False), ('manual', True)]:
        marker = 'hfp-phone-' + hashlib.sha256(key.encode()).hexdigest() + '-1.py'
        records[key] = {'id': key, 'profile': 'default', 'status': 'scheduled', 'revision': 0,
            'authority': {'kind': 'owner_chat', 'endpoint': 'owner'}, 'number': '+12025550123',
            'run_at': due, 'deadline': due+86400, 'cron_job_id': key, 'reminder_job_id': key,
            'notification_job_id': None, 'attempts': [], 'schema_version': 2}
        (home / 'scripts' / marker).write_text(
            'from hfp_mcp.phone_workflow_runner import main\nmain(' + repr(key) + ", 'owner')\n")
        jobs[key] = {'id': key, 'script': marker, 'no_agent': True, 'enabled': not paused,
            'state': 'paused' if paused else 'scheduled',
            'schedule': {'kind': 'once', 'run_at': datetime.fromtimestamp(due, timezone.utc).isoformat()},
            'paused_reason': 'manually paused' if paused else None}
    jobs['unrelated'] = {'id': 'unrelated', 'script': 'unrelated.py', 'enabled': True,
                         'state': 'scheduled', 'no_agent': True}
    (home / 'scripts/unrelated.py').write_text('print("preserve")\n')
    def save_jobs():
        (home / 'cron/jobs.json').write_text(json.dumps({'jobs': list(jobs.values())}))
    save_jobs()
    with sqlite3.connect(home / 'hfp-phone/workflows.sqlite3') as db:
        db.execute('CREATE TABLE phone_workflows(id TEXT PRIMARY KEY,profile TEXT,data TEXT)')
        for row in records.values():
            db.execute('INSERT INTO phone_workflows VALUES (?,?,?)', (row['id'], 'default', json.dumps(row)))
        db.execute('CREATE TABLE phone_workflow_operations(id TEXT,data TEXT)')
    with sqlite3.connect(home / 'hfp-phone/callers.sqlite3') as db:
        db.executescript('''
            CREATE TABLE notes(note TEXT); INSERT INTO notes VALUES ('preserve saved facts');
            CREATE TABLE bindings(session_id TEXT,active INTEGER); INSERT INTO bindings VALUES ('binding',1);
            CREATE TABLE managed_sessions(root_id TEXT); INSERT INTO managed_sessions VALUES ('chat-root');
            CREATE TABLE phone_task_sessions(root_id TEXT);
            CREATE TABLE phone_tasks(id TEXT,root_id TEXT,data TEXT);
        ''')
        db.execute('INSERT INTO phone_tasks VALUES (?,?,?)', ('task', 'chat-root', json.dumps({
            'task_id': 'task', 'status': 'completed', 'continue_after_call': True, 'delivery': 'pending'})))
    def module(name, **members):
        value = ModuleType(name)
        value.__dict__.update(members)
        monkeypatch.setitem(sys.modules, name, value)
        return value
    @contextmanager
    def use_store(selected):
        assert Path(selected) == home
        yield
    @contextmanager
    def fence(key):
        events.append(('fence', key))
        already = key in held
        held.add(key)
        try:
            yield True
        finally:
            if not already:
                held.remove(key)
    def pause(key, reason=None):
        assert key in held
        events.append(('pause', key))
        jobs[key].update(enabled=False, state='paused', paused_reason=reason, paused_at='now')
        save_jobs()
        return copy.deepcopy(jobs[key])
    def resume(key):
        assert key in held
        events.append(('resume', key))
        jobs[key].update(enabled=True, state='scheduled', paused_reason=None, paused_at=None)
        save_jobs()
        return copy.deepcopy(jobs[key])
    def remove(key):
        assert key in held
        events.append(('remove', key))
        del jobs[key]
        save_jobs()
        return True
    cron = module('cron', __path__=[])
    cron.jobs = module('cron.jobs', use_cron_store=use_store, _fire_job_lock=fence,
        _normalize_job_record=copy.deepcopy, get_job=lambda key: copy.deepcopy(jobs.get(key)),
        pause_job=pause, resume_job=resume, remove_job=remove)
    module('hermes_constants', set_hermes_home_override=lambda home: None,
           reset_hermes_home_override=lambda token: None)
    module('gateway', __path__=[])
    module('gateway.status', live_gateway_pid_for_home=lambda home: None)
    return SimpleNamespace(home=home, jobs=jobs, events=events, held=held, save=save_jobs,
                           api=cron.jobs, records=records)


def prepared(site, op='disable-one'):
    info = native.inventory({'home': str(site.home)})
    return {'home': str(site.home), 'inventory': info, 'jobs': info['pause_candidates'], 'operation_id': op}


def test_pause_is_owned_idempotent_and_leaves_manual_and_unrelated_jobs(phone_native):
    site = phone_native
    request = prepared(site)
    assert [job['id'] for job in request['jobs']] == ['callback']
    result = native.pause(request)
    assert [job['id'] for job in result['jobs']] == ['callback']
    assert result['held_task_reports'] == 1
    assert site.jobs['callback']['paused_reason'] == 'hfp-mcp disabled:disable-one'
    assert site.jobs['manual']['paused_reason'] == 'manually paused'
    assert site.jobs['unrelated']['enabled'] is True
    retried = native.pause(request)
    assert retried['held_task_reports'] == 1
    assert site.events.count(('pause', 'callback')) == 1


@pytest.mark.parametrize('change,reason', [
    ('elapsed', 'occurrence_elapsed_or_unsupported'), ('script', 'job_changed'),
    ('manual', 'not_paused_by_this_operation'), ('revoked', 'authority_changed_or_unavailable'),
    ('runner', 'runner_unavailable'), ('claim', 'job_claimed')])
def test_resume_holds_elapsed_changed_manual_and_revoked_jobs(phone_native, monkeypatch, change, reason):
    site = phone_native
    request = prepared(site)
    paused = native.pause(request)
    monkeypatch.setattr(native, '_authorized', lambda *args: change != 'revoked')
    if change == 'elapsed':
        monkeypatch.setattr(native, '_future', lambda job: False)
    elif change == 'script':
        (site.home / 'scripts' / site.jobs['callback']['script']).write_text('different runner')
    elif change == 'manual':
        site.jobs['callback']['paused_reason'] = 'new manual pause'
    elif change == 'runner':
        paused['jobs'][0]['script_sha256'] = None
    elif change == 'claim':
        site.jobs['callback']['fire_claim'] = {'owner': 'native'}
    result = native.resume({**request, 'jobs': paused['jobs']})
    assert result['resumed'] == [] and result['held'] == [{'id': 'callback', 'reason': reason}]
    assert not any(event[0] == 'resume' for event in site.events)


def test_resume_batch_commits_with_fences_and_prunes_only_its_snapshots(phone_native, monkeypatch):
    site = phone_native
    request = prepared(site)
    paused = native.pause(request)
    monkeypatch.setattr(native, '_authorized', lambda *args: True)
    closed = {'format': 1, 'mode': 'disabled', 'admissions_closed': True}
    management_gate.write_state(closed)
    other = {'home': '/other/profile', 'operation_id': 'other', 'jobs': [{'id': 'preserve'}]}
    commit = {'format': 1, 'mode': 'enabled', 'admissions_closed': False,
              'paused_profiles': [{**request, **paused}, other], 'last_operation': {'id': 'enable-one'}}
    original_write = management_gate.write_state
    def guarded_write(state, *args, **kwargs):
        assert 'callback' in site.held
        return original_write(state, *args, **kwargs)
    monkeypatch.setattr(management_gate, 'write_state', guarded_write)
    result = native.resume_batch({'profiles': [{**request, **paused}], 'commit_state': commit})
    assert result['committed'] is True
    assert result['profiles'][0]['resumed'] == ['callback']
    saved = management_gate.read_state()
    assert saved['mode'] == 'enabled'
    assert saved['paused_profiles'][0] == other
    assert saved['paused_profiles'][1]['jobs'] == []  # retained held task report metadata only
    assert saved['paused_profiles'][1]['held_task_reports'] == 1


def test_resume_crossing_due_boundary_is_repaused_before_mode_commit(phone_native, monkeypatch):
    site = phone_native
    request = prepared(site)
    paused = native.pause(request)
    monkeypatch.setattr(native, '_authorized', lambda *args: True)
    calls = []
    def future(job):
        calls.append(job['id'])
        return len(calls) < 3
    monkeypatch.setattr(native, '_future', future)
    management_gate.write_state({'format': 1, 'mode': 'disabled', 'admissions_closed': True})
    result = native.resume_batch({'profiles': [{**request, **paused}], 'commit_state': {
        'format': 1, 'mode': 'enabled', 'admissions_closed': False}})
    assert result['profiles'][0]['resumed'] == []
    assert result['profiles'][0]['held'][0]['reason'] == 'occurrence_elapsed_before_commit'
    assert site.jobs['callback']['state'] == 'paused'


def test_resume_commit_failure_repauses_own_jobs_and_keeps_gate_closed(phone_native, monkeypatch):
    site = phone_native
    request = prepared(site)
    paused = native.pause(request)
    monkeypatch.setattr(native, '_authorized', lambda *args: True)
    closed = {'format': 1, 'mode': 'disabled', 'admissions_closed': True}
    management_gate.write_state(closed)
    def fail_commit(*args, **kwargs):
        raise OSError('fixture disk full before replace')
    monkeypatch.setattr(management_gate, 'write_state', fail_commit)
    with pytest.raises(OSError, match='fixture disk full'):
        native.resume_batch({'profiles': [{**request, **paused}], 'commit_state': {
            'format': 1, 'mode': 'enabled', 'admissions_closed': False}})
    assert site.jobs['callback']['state'] == 'paused'
    assert site.jobs['callback']['paused_reason'] == 'hfp-mcp disabled:disable-one'
    assert management_gate.read_state() == closed


def test_resume_same_home_separate_disable_operations_preserves_their_results(phone_native, monkeypatch):
    site = phone_native
    site.jobs['manual'].update(state='scheduled', enabled=True, paused_reason=None)
    site.save()
    request = prepared(site)
    snapshots = {job['id']: job for job in request['jobs']}
    profiles = []
    for key in ('callback', 'manual'):
        part = {**request, 'jobs': [snapshots[key]], 'operation_id': 'disable-' + key}
        profiles.append({**part, **native.pause(part)})
    monkeypatch.setattr(native, '_authorized', lambda *args: True)
    counts = {}
    def future(job):
        key = job['id']
        counts[key] = counts.get(key, 0) + 1
        return key != 'manual' or counts[key] < 3
    monkeypatch.setattr(native, '_future', future)
    management_gate.write_state({'format': 1, 'mode': 'disabled', 'admissions_closed': True})
    result = native.resume_batch({'profiles': profiles, 'commit_state': {
        'format': 1, 'mode': 'enabled', 'admissions_closed': False}})
    assert result['profiles'][0]['resumed'] == ['callback']
    assert result['profiles'][1]['resumed'] == []
    assert result['profiles'][1]['held'] == [
        {'id': 'manual', 'reason': 'occurrence_elapsed_before_commit'}]


def test_empty_resume_batch_still_commits_enabled_state():
    management_gate.write_state({'format': 1, 'mode': 'disabled', 'admissions_closed': True})
    result = native.resume_batch({'profiles': [], 'commit_state': {
        'format': 1, 'mode': 'enabled', 'admissions_closed': False}})
    assert result == {'profiles': [], 'committed': True}
    assert management_gate.read_state()['mode'] == 'enabled'


def test_uninstall_retirement_preserves_history_and_never_deletes_native_chats(phone_native):
    site = phone_native
    request = prepared(site)
    old_chat = (site.home / 'state.db').read_bytes()
    old_key = (site.home / 'hfp-phone/callers.key').read_bytes()
    result = native.retire(request)
    assert result['retired_workflows'] == 2 and result['retired_tasks'] == 1
    assert result['native_sessions_preserved'] is True and set(site.jobs) == {'unrelated'}
    assert (site.home / 'state.db').read_bytes() == old_chat
    assert (site.home / 'hfp-phone/callers.key').read_bytes() == old_key
    with sqlite3.connect(site.home / 'hfp-phone/callers.sqlite3') as db:
        assert db.execute('SELECT note FROM notes').fetchone()[0] == 'preserve saved facts'
        assert db.execute('SELECT active FROM bindings').fetchone()[0] == 0
        assert db.execute('SELECT root_id FROM managed_sessions').fetchone()[0] == 'chat-root'
    rows = native._workflow_rows(site.home)
    assert all(row['status'] == 'cancelled' and row['lifecycle_retired'] for row in rows)
    assert native.retire(request)['retired_workflows'] == 0


def test_unknown_operation_blocks_before_job_or_authority_mutation(phone_native):
    site = phone_native
    with sqlite3.connect(site.home / 'hfp-phone/workflows.sqlite3') as db:
        db.execute('INSERT INTO phone_workflow_operations VALUES (?,NULL)', ('unknown-write',))
    with pytest.raises(ValueError, match='Unresolved'):
        native.pause({'home': str(site.home), 'operation_id': 'off'})
    assert site.events == []
