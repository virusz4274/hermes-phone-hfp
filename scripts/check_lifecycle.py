"""Exercise pause/resume and retention-safe uninstall against native Hermes offline."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import runpy
import socket
import subprocess
import sys
import tempfile
import time


def exercise(home):
    def no_network(*args, **kwargs):
        raise AssertionError('Lifecycle checks must not contact providers or services')
    socket.socket.connect = socket.socket.connect_ex = socket.socket.sendto = no_network
    socket.create_connection = no_network
    import yaml
    from cron.jobs import create_job, get_job
    from persistence.conversation.sessions import NewSession
    from hfp_mcp.caller_context import CallerStore
    from hfp_mcp.hermes_sessions import create, native_db
    from hfp_mcp.management_gate import ManagementDisabled, read_state, require_enabled, write_state
    from hfp_mcp.phone_workflows import NativePhoneJobs, WorkflowStore
    from setup import native_lifecycle

    (home / 'config.yaml').write_text('model: {default: test/model}\n')
    routing = home / 'phone.yaml'
    routing.write_text(yaml.safe_dump({'phone': {'version': 1, 'endpoints': {'owner': {
        'profile': 'default', 'url': 'http://127.0.0.1:8642', 'token_env': 'TEST_API',
        'bridge_token_env': 'TEST_BRIDGE'}}, 'policies': {'admin': {'admin': True}}, 'numbers': {}}}))
    os.environ['HFP_MCP_CONFIG'] = str(routing)
    callers = CallerStore(home / 'hfp-phone/callers.sqlite3')
    workflows = WorkflowStore(home / 'hfp-phone/workflows.sqlite3', 'default')
    native = NativePhoneJobs(home)
    try:
        callers.bind(session_id='hfp-lifecycle-test', call_id='synthetic-call', profile='default',
                     number='+12025550123', policy={'admin': True}, ttl=600)
        root = callers.manage('synthetic-conversation', 'hfp-lifecycle-test')
        create(callers, root, 'default')
        with callers.db:
            callers.db.execute('INSERT INTO notes VALUES (?,?,?,?)',
                              ('default', callers.caller_id('+12025550123'), 'Preserved synthetic note', time.time()))
        with native_db(callers) as db:
            db.sessions.create(NewSession('unrelated-lifecycle-test', 'cli', profile_name='default'))
        row = workflows.create(request_id='lifecycle', number='+12025550123', purpose='Offline test; never dial.',
            run_at=time.time()+3600, authority={'kind': 'owner_chat', 'endpoint': 'owner'}, timezone_name='UTC',
            region='US', delivery_plan={'mode': 'call', 'gateway': None, 'notify_at_due': False})
        job = native.create(row, 1)
        with workflows.lock, workflows.db:
            row.update(status='scheduled', cron_job_id=job['id'], reminder_job_id=job['id'])
            workflows.save(row)
        with native.scope():
            unrelated = create_job(prompt='Unrelated offline test; never run.', name='Unrelated',
                schedule=job['schedule']['run_at'], deliver='local', paused=True)
            native.fenced(job['id'], lambda: native.arm(job['id']))
        before = native_lifecycle.inventory({'home': str(home)})
        assert len(before['pause_candidates']) == 1
        request = {'home': str(home), 'inventory': before, 'operation_id': 'offline-disable',
                   'jobs': before['pause_candidates']}
        write_state({'format': 1, 'mode': 'disabled', 'admissions_closed': True})
        paused = native_lifecycle.pause(request)
        assert len(paused['jobs']) == 1
        assert native_lifecycle.pause(request)['jobs'] == paused['jobs']
        with native.scope():
            assert get_job(job['id'])['state'] == 'paused'
            assert get_job(unrelated['id']) == unrelated
        commit = {'format': 1, 'mode': 'enabled', 'admissions_closed': False,
                  'paused_profiles': [{**request, **paused}], 'last_operation': {'id': 'offline-enable'}}
        resumed = native_lifecycle.resume_batch({'profiles': [{**request, **paused}], 'commit_state': commit})
        assert resumed['committed'] and resumed['profiles'][0]['resumed'] == [job['id']], resumed
        assert read_state()['paused_profiles'] == []
        with native.scope():
            assert get_job(job['id'])['state'] == 'scheduled'
        write_state({'format': 1, 'mode': 'uninstalled', 'admissions_closed': True})
        retired = native_lifecycle.retire({'home': str(home), 'operation_id': 'offline-uninstall'})
        assert retired['native_sessions_preserved'] and retired['removed_jobs'] == [job['id']]
        with native.scope():
            assert get_job(job['id']) is None and get_job(unrelated['id']) == unrelated
        with native_db(callers, read_only=True) as db:
            assert db.sessions.get(root) is not None
            assert db.sessions.get('unrelated-lifecycle-test') is not None
        assert callers.read('default', callers.caller_id('+12025550123')) == 'Preserved synthetic note'
        try:
            callers.binding('hfp-lifecycle-test')
        except PermissionError:
            pass
        else:
            raise AssertionError('old binding survived uninstall')
        retained = workflows.get(row['id'])
        assert retained['status'] == 'cancelled' and retained['lifecycle_retired']
        write_state({'format': 1, 'mode': 'enabled', 'admissions_closed': False})
        try:
            require_enabled(retained)
        except ManagementDisabled:
            pass
        else:
            raise AssertionError('reinstall revived retired phone work')
        assert native_lifecycle.retire({'home': str(home), 'operation_id': 'repeat'})['retired_workflows'] == 0
    finally:
        workflows.close()
        callers.close()
    print('PASS: real native pause/resume commits under firing fences; retention-safe uninstall removes only phone work; '
          'saved notes, native chats and unrelated jobs survive; reinstall cannot revive retired actions. '
          'No scheduler, calls, messages or external connections.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hermes', required=True)
    parser.add_argument('--child-home', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[1]
    if args.child_home:
        import hermes_bootstrap
        sys.path[:0] = [str(repo / 'src'), str(repo)]
        home = args.child_home.resolve()
        if any(home.iterdir()):
            raise ValueError('Disposable lifecycle home must be empty')
        os.environ.clear()
        os.environ.update({'PATH': os.defpath, 'HOME': str(home), 'HERMES_HOME': str(home),
            'HERMES_PROFILE': 'default', 'XDG_STATE_HOME': str(home / 'state'),
            'XDG_CACHE_HOME': str(home / 'cache'), 'HFP_MCP_ENV_FILE': str(home / 'missing.env'),
            'HF_HUB_OFFLINE': '1', 'HERMES_DISABLE_LAZY_INSTALLS': '1', 'PYTHONDONTWRITEBYTECODE': '1'})
        from hermes_constants import set_hermes_home_override
        set_hermes_home_override(home)
        os.chdir(home)
        exercise(home)
        return
    installer = runpy.run_path(str(repo / 'setup/install_hermes.py'))
    env = {**os.environ, 'HERMES_DISABLE_LAZY_INSTALLS': '1', 'PYTHONDONTWRITEBYTECODE': '1'}
    with tempfile.TemporaryDirectory(prefix='hfp-lifecycle-check-') as directory:
        command = installer['managed_script_command'](args.hermes, Path(__file__).resolve(),
            ['--hermes', args.hermes, '--child-home', directory], env=env)
        subprocess.run(command, env=env, check=True, timeout=120)


if __name__ == '__main__':
    main()
