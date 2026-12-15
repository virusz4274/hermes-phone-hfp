"""Exercise real Hermes plugin/session APIs in a disposable, credential-free home."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import runpy
import socket
import subprocess
import sys
import tempfile


async def exercise_cron_profile_isolation(home):
    """Real job and execution stores stay scoped across threads and nesting."""
    from threading import Barrier
    from datetime import datetime, timezone
    import time
    from cron.jobs import create_job, get_job, list_jobs
    from cron.executions import (
        create_execution, get_execution, mark_execution_running, finish_execution,
    )
    from hermes_constants import get_hermes_home
    from hfp_mcp.phone_workflows import NativePhoneJobs

    profiles = [home / "profiles" / name for name in ("compat-a", "compat-b")]
    for profile in profiles:
        profile.mkdir(parents=True)
        (profile / "config.yaml").write_text("model: {default: test/model}\n")
    stores = [NativePhoneJobs(profile) for profile in profiles]
    barrier = Barrier(2, timeout=15)
    records = {}

    def worker(index):
        original_home = get_hermes_home()
        with stores[index].scope():
            assert get_hermes_home() == profiles[index]
            job = create_job(
                prompt="Synthetic isolation check; never run.",
                schedule=datetime.fromtimestamp(time.time()+3600, timezone.utc).isoformat(),
                name="Isolated profile " + str(index), deliver="local", paused=True,
            )
            execution = create_execution(job["id"], source="compatibility-probe")
            assert mark_execution_running(execution["id"])
            records[index] = (job["id"], execution["id"])
            barrier.wait()
            other_job, other_execution = records[1-index]
            assert get_job(other_job) is None
            assert get_execution(other_execution) is None
            assert {j["id"] for j in list_jobs(include_disabled=True)} == {job["id"]}
            with stores[1-index].scope():
                assert get_hermes_home() == profiles[1-index]
                assert get_job(other_job)["id"] == other_job
                assert get_execution(other_execution)["job_id"] == other_job
                assert get_job(job["id"]) is None
                assert get_execution(execution["id"]) is None
            assert get_hermes_home() == profiles[index]
            assert get_job(job["id"])["id"] == job["id"]
            assert get_execution(execution["id"])["job_id"] == job["id"]
            assert finish_execution(execution["id"], success=True)["status"] == "completed"
        assert get_hermes_home() == original_home

    await asyncio.gather(*(asyncio.to_thread(worker, i) for i in range(2)))
    assert get_hermes_home() == home


async def exercise(*, require_run_identity=False, require_classic=False):
    # All provider/network attempts must fail; this test uses only in-process HTTP.
    def no_network(*args, **kwargs):
        raise AssertionError(
            "Hermes compatibility checks must not contact external services"
        )

    socket.socket.connect = no_network
    socket.create_connection = no_network

    import yaml
    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request
    from hermes_cli.plugins import (
        PluginContext,
        PluginManager,
        PluginManifest,
        LoadedPlugin,
    )
    from gateway.config import PlatformConfig
    from gateway.platforms.api_server import APIServerAdapter
    from hfp_mcp import hermes_bridge, hermes_sessions
    from hfp_mcp.hermes_compat import (
        native_readiness, memory_readiness, run_identity_readiness, REQUIRED_RUN_FEATURES,
    )

    home = Path(os.environ["HERMES_HOME"])
    config = {
        "model": {"default": "test/model", "provider": "openrouter"},
        "memory": {"memory_enabled": False, "user_profile_enabled": False},
        "plugins": {"enabled": ["hfp-phone"]},
        "platforms": {"slack": {"enabled": True, "token": "synthetic-token",
            "home_channel": {"platform": "slack", "chat_id": "compat-home", "thread_id": "42"}}},
    }
    (home / "config.yaml").write_text(yaml.safe_dump(config))
    route = {
        "phone": {
            "version": 1,
            "default_region": "IN",
            "endpoints": {
                "personal": {
                    "profile": "default",
                    "url": "http://127.0.0.1:8642",
                    "token_env": "TEST_API",
                    "bridge_token_env": "TEST_BRIDGE",
                }
            },
            "policies": {"admin": {"admin": True}},
            "numbers": {
                "+919876543210": {
                    "endpoint": "personal",
                    "policy": "admin",
                    "voice": "classic",
                }
            },
        }
    }
    routing = home / "phone.yaml"
    routing.write_text(yaml.safe_dump(route))
    os.environ.update(
        HFP_MCP_CONFIG=str(routing), TEST_API="a" * 40, TEST_BRIDGE="b" * 40
    )
    manager = PluginManager(scope_key=str(home))
    manifest = PluginManifest(name="hfp-phone", version="0.0.0", source="user")
    manager._plugins["hfp-phone"] = LoadedPlugin(manifest=manifest, enabled=True)
    context = PluginContext(manifest, manager)
    # Current Hermes obtains delivery platforms from plugin registrations. A
    # synthetic transport keeps the real resolver test offline and independent
    # of Slack SDK installation or credentials.
    context.register_platform(
        name="slack", label="Compatibility Slack", adapter_factory=lambda config: None,
        check_fn=lambda: True, cron_deliver_env_var="SLACK_HOME_CHANNEL",
    )
    hermes_bridge.register(context)
    from hermes_cli import plugins as native_plugins
    native_plugins._plugin_manager = manager
    manager._discovered = True
    assert manager._hooks.get("pre_tool_call") and manager._hooks.get("pre_llm_call")
    assert manager._platform_handler_factories.get("api_server")
    bridge = hermes_bridge._BRIDGES[-1]
    adapter = APIServerAdapter(PlatformConfig(enabled=True, extra={"key": "a" * 40}))
    assert native_readiness(adapter)["sessions"]
    assert native_readiness(adapter)["compaction"]
    assert memory_readiness(adapter)
    request = make_mocked_request(
        "GET", "/v1/capabilities", headers={"Authorization": "Bearer " + "a" * 40}
    )
    response = await adapter._handle_capabilities(request)
    capabilities = json.loads(response.text)
    assert REQUIRED_RUN_FEATURES <= {
        k for k, v in capabilities["features"].items() if v
    }

    app = web.Application()
    factory = manager._platform_handler_factories["api_server"][0][0]
    factory(app, adapter)
    # Exercise the registered endpoint with the real native adapter and auth gate.
    handler = next(
        r.handler
        for r in app.router.routes()
        if r.method == "GET" and r.resource.canonical == "/v1/hfp/capabilities"
    )
    response = await handler(
        make_mocked_request(
            "GET", "/v1/hfp/capabilities", headers={"X-HFP-Bridge-Token": "b" * 40}
        )
    )
    bridge_capabilities = json.loads(response.text)
    assert bridge_capabilities["conversation_sessions"]
    identity = run_identity_readiness()
    if require_run_identity and not identity["available"]:
        raise AssertionError("Exact admitted-run identity was required but is unavailable")
    if require_classic:
        speech = bridge_capabilities["readiness"]["speech"]
        if not identity["available"] or not all(speech.get(key) for key in ("ffmpeg", "transcription", "tts")):
            raise AssertionError("Classic voice requires exact identity, ffmpeg and Hermes speech adapters")
        print("PASS: classic voice local speech adapters and ffmpeg available. Provider access untested.")
    assert bridge_capabilities["readiness"]["run_identity"] == identity
    assert bridge_capabilities["parallel_phone_tasks"] is identity["available"]
    assert bridge_capabilities["in_call_delegation"] is identity["available"]
    assert bridge_capabilities["automatic_followup_decisions"] is identity["available"]
    assert bridge_capabilities["reminder_delivery_modes"] == ['gateway', 'call', 'both']
    if not identity["available"]:
        submit = next(
            r.handler for r in app.router.routes()
            if r.method == "POST" and r.resource.canonical == "/v1/hfp/tasks/submit"
        )
        try:
            await submit(make_mocked_request(
                "POST", "/v1/hfp/tasks/submit", headers={"X-HFP-Bridge-Token": "b" * 40},
            ))
        except web.HTTPServiceUnavailable:
            pass
        else:
            raise AssertionError("Phone task submission accepted missing admitted-run identity")
    try:
        await handler(make_mocked_request("GET", "/v1/hfp/capabilities"))
    except web.HTTPUnauthorized:
        pass
    else:
        raise AssertionError("Bridge capability endpoint accepted missing credentials")

    # Use real native cron storage and firing fences in this disposable profile.
    from hfp_mcp import reminders
    import time
    from datetime import datetime, timezone
    from hfp_mcp.hermes_compat import gateway_destination
    selected = gateway_destination()
    assert selected['deliver'] == 'slack:compat-home:42', selected
    # The monkeypatch below applies only to the legacy persisted-job branch.
    original_destination = reminders.telegram_destination
    reminders.telegram_destination = lambda: 'local'
    try:
        created = bridge.workflows.schedule({'request_id': 'compat-workflow', 'number': '+919876543210',
            'purpose': 'Compatibility check; never place this call.',
            'run_at': datetime.fromtimestamp(time.time()+3600, timezone.utc).isoformat()}, '')
        assert created['ok'] and created['callback']['scheduler'] == 'hermes'
        job = bridge.workflows.jobs.get(created['callback']['cron_job_id'])
        assert job['no_agent'] and job['state'] == 'scheduled'
        assert (home / 'scripts' / job['script']).is_file()
        moved = bridge.workflows.reschedule({'callback_id': created['callback']['id'],
            'request_id': 'compat-move', 'expected_revision': 0,
            'run_at': datetime.fromtimestamp(time.time()+7200, timezone.utc).isoformat()})
        assert moved['ok'] and moved['callback']['cron_job_id'] == job['id']
        from cron.jobs import claim_job_for_fire
        from cron.executions import create_execution, mark_execution_running, finish_execution
        with bridge.workflows.jobs.scope():
            assert claim_job_for_fire(job['id'], force=True)
            execution = create_execution(job['id'], source='builtin', scheduled_instant=datetime.fromtimestamp(moved['callback']['run_at'], timezone.utc).isoformat())
            assert mark_execution_running(execution['id'])
        # Admission is persisted, but execute/dial is intentionally never invoked.
        request_row, attempt, admitted = bridge.workflows.admit(created['callback']['id'], job['id'], execution['id'])
        assert admitted and attempt['fire_owner']
        grant = bridge.workflows.daemon_authority(request_row['id'], attempt['id'], execution['id'])
        assert grant['authorized'] and grant['profile'] == 'default'
        # Exact admitted-run identity is an explicit backlog item. Verify the
        # restricted decision hook refuses an unauthenticated execution instead
        # of simulating authority through the obsolete approval-context key.
        request_row, attempt = bridge.workflows.store.update_attempt(
            request_row['id'], attempt['id'], status='deciding',
            decision_deadline=time.time()+120, decision_run_id='compat-decision-run',
        )
        decision = bridge.before_tool(
            session_id=attempt['decision_session'],
            tool_name='hfp_phone_apply_followup_decision', args={},
        )
        assert decision and decision['action'] == 'block', decision
        decision = bridge.before_llm(session_id=attempt['decision_session'])
        assert decision and decision['action'] == 'block', decision
        assert bridge.workflows.cancel(created['callback']['id'])['ok']
        try:
            bridge.workflows.daemon_authority(request_row['id'], attempt['id'], execution['id'])
        except PermissionError:
            pass
        else:
            raise AssertionError('Cancelled workflow retained dialing authority')
        with bridge.workflows.jobs.scope():
            finish_execution(execution['id'], success=False, error='Synthetic admission only; no call was placed')
        assert bridge.workflows.jobs.get(job['id'])['state'] == 'paused'
    finally:
        reminders.telegram_destination = original_destination

    # Real native component storage, ordered firing fences and durable notification
    # claims, without executing any script, sending a message, or dialing.
    created = bridge.workflows.schedule({'request_id': 'compat-both', 'number': '+919876543210',
        'purpose': 'Synthetic reminder; never deliver.',
        'run_at': datetime.fromtimestamp(time.time()+3600, timezone.utc).isoformat()}, '',
        delivery_plan={'mode': 'both', 'gateway': selected, 'notify_at_due': True})
    row = created['callback']
    assert bridge.workflows.jobs.get(row['cron_job_id'])['deliver'] == 'local'
    assert bridge.workflows.jobs.get(row['notification_job_id'])['deliver'] == selected['deliver']
    moved = bridge.workflows.reschedule({'callback_id': row['id'], 'request_id': 'compat-both-move',
        'expected_revision': row['revision'],
        'run_at': datetime.fromtimestamp(time.time()+7200, timezone.utc).isoformat()})['callback']
    assert moved['run_at'] == moved['notification_run_at']
    with bridge.workflows.jobs.scope():
        assert claim_job_for_fire(row['notification_job_id'], force=True)
        execution = create_execution(row['notification_job_id'], source='builtin',
            scheduled_instant=datetime.fromtimestamp(moved['notification_run_at'], timezone.utc).isoformat())
        assert mark_execution_running(execution['id'])
    notice = bridge.workflows.notification(row['id'], row['notification_job_id'], execution['id'])
    assert notice['report'] == 'Reminder: Synthetic reminder; never deliver.'
    assert bridge.workflows.notification(row['id'], row['notification_job_id'], execution['id'])['report'] == ''
    with bridge.workflows.jobs.scope():
        finish_execution(execution['id'], success=True)
    with bridge.workflows.jobs.scope():
        assert claim_job_for_fire(row['cron_job_id'], force=True)
        call_execution = create_execution(row['cron_job_id'], source='builtin',
            scheduled_instant=datetime.fromtimestamp(moved['run_at'], timezone.utc).isoformat())
        assert mark_execution_running(call_execution['id'])
    _, attempt, _ = bridge.workflows.admit(row['id'], row['cron_job_id'], call_execution['id'])
    bridge.workflows.store.update_attempt(row['id'], attempt['id'], status='decided', report='Synthetic outcome')
    assert bridge.workflows.report(row['id'], attempt['id'], call_execution['id'])['delivery'] == 'separate_report_job'
    with bridge.workflows.jobs.scope():
        finish_execution(call_execution['id'], success=True)
    current = bridge.workflows.store.get(row['id'])
    bridge.workflows.recover_report(current, current['attempts'][0])
    attempt = bridge.workflows.store.get(row['id'])['attempts'][0]
    report_job = bridge.workflows.jobs.get(attempt['report_job_id'])
    assert report_job['deliver'] == selected['deliver'] and report_job['state'] == 'scheduled'
    with bridge.workflows.jobs.scope():
        assert claim_job_for_fire(report_job['id'], force=True)
        report_execution = create_execution(report_job['id'], source='builtin',
            scheduled_instant=report_job['schedule']['run_at'])
        assert mark_execution_running(report_execution['id'])
    assert bridge.workflows.report(row['id'], attempt['id'], report_execution['id'])['report'] == 'Synthetic outcome'
    assert bridge.workflows.report(row['id'], attempt['id'], report_execution['id'])['report'] == ''
    with bridge.workflows.jobs.scope():
        finish_execution(report_execution['id'], success=True)
    assert bridge.workflows.cancel(row['id'])['ok']

    store = bridge.store
    store.bind(
        session_id="hfp-test",
        call_id="test-call",
        profile="default",
        number="+919876543210",
        policy={"admin": True, "tools": []},
        ttl=300,
    )
    root = store.manage("a" * 32, "hfp-test")
    assert hermes_sessions.create(store, root, "default") == root
    assert hermes_sessions.create(store, root, "default") == root
    store.bind_run("run-test", "hfp-test", root)
    # Native storage can be verified independently of admitted-run identity.
    # Missing identity must never grant a managed conversation tool authority.
    decision = bridge.before_tool(session_id=root, tool_name="terminal")
    assert decision and decision["action"] == "block", decision
    decision = bridge.before_llm(session_id=root)
    assert decision and decision["action"] == "block", decision
    store.revoke("hfp-test")
    assert bridge.before_tool(session_id=root, tool_name="terminal")["action"] == "block"
    if not identity["available"]:
        print("SKIP: exact admitted-run accessor for parallel/background tasks and follow-up decisions; isolated foreground requests are verified separately below")

    from persistence.conversation.messages import NewMessage
    from persistence.conversation.lineage import CompressionChild
    with hermes_sessions.native_db(store) as db:
        db.messages.append(root, NewMessage("user", "Synthetic phone dialogue"))
        db.messages.append(root, NewMessage("assistant", "Synthetic answer"))
    # Exercise the native no-op compaction path without a provider request.
    result = hermes_sessions.compact(store, root, adapter, "default")
    assert result["status"] == "ok" and "too little" in result["message"]
    child = root + "-compressed"
    with hermes_sessions.native_db(store) as db:
        # Native atomic publication validates the continuation lineage. The summary
        # is synthetic; model summarization quality is a live acceptance check.
        db.lineage.publish_compression_child(
            root,
            CompressionChild(child, "api_server", profile_name="default"),
            [NewMessage("user", "Synthetic retained context"),
             NewMessage("assistant", "Ready")],
            require_compression_lease=False,
        )
        assert hermes_sessions.lineage(db, root) == [child, root]
    assert hermes_sessions.create(store, root, "default") == child
    assert hermes_sessions.managed_root(store, child) == root
    hermes_sessions.remove(store, root)
    with hermes_sessions.native_db(store, read_only=True) as db:
        assert db.sessions.get(root) is None and db.sessions.get(child) is None
    if identity["available"]:
        await runpy.run_path(str(Path(__file__).with_name("check_run_identity.py")))["exercise"](
            home, bridge, adapter, app)
    if hasattr(bridge, "tasks"):
        bridge.tasks.capacity.db.close()
    # Real native reminder-store/firing-lock integration, with no scheduler or delivery.
    import time
    from tools.cronjob_tools import cronjob
    from hfp_mcp.reminders import read_reminder, move_reminder
    original_due = time.time() + 600
    from datetime import datetime, timezone
    due_text = datetime.fromtimestamp(original_due, timezone.utc).isoformat()
    job = json.loads(cronjob(action='create', name='Synthetic callback verification',
        schedule=due_text, prompt='Synthetic reminder\nScheduled time: ' + due_text, deliver='telegram'))
    assert job.get('success'), job
    job_id = job['job_id']
    observed = read_reminder(job_id, original_due)
    assert observed['matches'], observed
    changed_due = original_due + 600
    moved = move_reminder(job_id, changed_due)
    assert moved['verified'] and moved['matches'], moved
    assert move_reminder(job_id, changed_due)['matches']
    assert json.loads(cronjob(action='pause', job_id=job_id))['success']
    assert not move_reminder(job_id, changed_due + 600)['verified']
    await exercise_cron_profile_isolation(home)
    await runpy.run_path(str(Path(__file__).with_name("check_foreground.py")))["exercise"](
        home, bridge, adapter, app)
    store.close()
    print(
        "PASS: native plugin/auth/persistence/session APIs, unauthorized identity refusal before tools/LLM, isolated foreground requests, non-Telegram default resolution, linked reminder/callback creation/move/cancel, notification claims, separate outcome reporting, reminder read-back and concurrent/nested profile job/execution isolation; no calls or messages sent. "
        + ("Exact admitted-run identity verified on canonical execution."
           if identity["available"] else "Exact identity for parallel/background tasks remains deferred.")
    )


def _select_gateway(checkout, candidate):
    """Use the managed Hermes dependencies and substitute only the two trial files."""
    import gateway
    if Path(gateway.__file__).resolve().parent != checkout / "gateway":
        raise RuntimeError("The managed launcher selected a different Hermes checkout")
    expected = {}
    for module in ("session_api_turn", "session_ingress"):
        name = "gateway." + module
        if name in sys.modules:
            raise RuntimeError("Hermes loaded execution modules before the compatibility trial")
        expected[name] = (candidate or checkout) / "gateway" / (module + ".py")
    if candidate:
        gateway.__path__ = [str(candidate / "gateway"), *gateway.__path__]
    return expected


def _verify_gateway(expected):
    for name, path in expected.items():
        loaded = getattr(sys.modules.get(name), "__file__", None)
        if not loaded or Path(loaded).resolve() != path:
            raise RuntimeError("Hermes verification did not exercise the selected source")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hermes-root", type=Path)
    parser.add_argument("--hermes", help="Use the installed managed Hermes launcher")
    parser.add_argument("--require-run-identity", action="store_true",
                        help="Require real canonical exact-run verification instead of an unavailable-identity skip")
    parser.add_argument("--require-classic", action="store_true",
                        help="Require exact identity, local speech adapters and ffmpeg without using providers")
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--child-home", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--expected-checkout", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--identity-candidate", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.child:
        if not args.child_home or not args.child_home.is_dir() or any(args.child_home.iterdir()):
            parser.error("--child requires an empty disposable --child-home")
        if not __debug__:
            parser.error("Compatibility checks require Python assertions")
        if args.identity_candidate and not (args.expected_checkout and args.require_run_identity):
            parser.error("A patch trial requires a selected Hermes checkout and identity verification")
        if args.hermes_root:
            sys.path.insert(0, str(args.hermes_root.resolve()))
        # Select the real installation's dependencies before isolating test state.
        # Starting under a fresh HERMES_HOME would provision all Hermes extras.
        import hermes_bootstrap
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
        home = args.child_home.resolve()
        os.environ.clear()
        os.environ.update({
            "PATH": os.defpath,
            "HOME": str(home), "HERMES_HOME": str(home), "HERMES_PROFILE": "default",
            "XDG_STATE_HOME": str(home / "state"), "XDG_CACHE_HOME": str(home / "cache"),
            "HFP_MCP_ENV_FILE": str(home / "missing.env"), "HF_HUB_OFFLINE": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        from hermes_constants import set_hermes_home_override
        set_hermes_home_override(home)
        os.chdir(home)
        expected = {}
        if args.expected_checkout:
            sys.dont_write_bytecode = True
            sys.pycache_prefix = str(home / "probe-cache")
            expected = _select_gateway(args.expected_checkout, args.identity_candidate)
        asyncio.run(exercise(require_run_identity=args.require_run_identity, require_classic=args.require_classic))
        _verify_gateway(expected)
        if expected and args.require_run_identity:
            (home / ".hfp-identity-verified").touch(exist_ok=False)
        return
    if not args.hermes and (not args.hermes_root or not (args.hermes_root / "persistence_assembly.py").is_file()):
        parser.error("provide --hermes launcher or --hermes-root source checkout")
    with tempfile.TemporaryDirectory(prefix="hfp-hermes-compat-") as directory:
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(Path.home()),
            "HERMES_DISABLE_LAZY_INSTALLS": "1",
            "HF_HUB_OFFLINE": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        if os.environ.get("HERMES_HOME"):
            env["HERMES_HOME"] = os.environ["HERMES_HOME"]
        arguments = ["--child", "--child-home", directory]
        if args.require_run_identity:
            arguments.append("--require-run-identity")
        if args.require_classic:
            arguments.append("--require-classic")
        if args.hermes_root:
            arguments += ["--hermes-root", str(args.hermes_root.resolve())]
        if args.hermes:
            installer = runpy.run_path(str(Path(__file__).resolve().parents[1] / "setup/install_hermes.py"))
            command = installer["managed_script_command"](
                args.hermes, Path(__file__).resolve(), arguments, env=env,
            )
        else:
            command = [sys.executable, "-B", str(Path(__file__).resolve()), *arguments]
        subprocess.run(
            command,
            env=env,
            check=True,
            timeout=120,
        )


if __name__ == "__main__":
    main()
