"""Exercise native HFP reset APIs offline in a disposable Hermes home."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import runpy
import socket
import subprocess
import sys
import tempfile
import time
import uuid


def exercise(home):
    def no_network(*args, **kwargs):
        raise AssertionError("Reset checks must not contact providers or services")

    socket.socket.connect = no_network
    socket.socket.connect_ex = no_network
    socket.socket.sendto = no_network
    socket.create_connection = no_network

    import yaml
    from cron.jobs import create_job, get_job, list_jobs
    from hermes_constants import get_hermes_home
    from persistence.conversation.sessions import NewSession, SessionLineageKind
    from persistence.conversation.messages import NewMessage
    from hfp_mcp.caller_context import CallerStore
    from hfp_mcp.hermes_sessions import create, native_db
    from hfp_mcp.phone_workflows import NativePhoneJobs, WorkflowStore
    from hfp_mcp.foreground import ForegroundRequests
    from setup.reset import (
        native_cleanup, native_inventory, native_remove_plugins, profile_inventory,
    )
    assert get_hermes_home() == home
    assert Path(sys.modules[NativePhoneJobs.__module__].__file__).resolve().parent == (
        Path(__file__).resolve().parents[1] / "src/hfp_mcp"
    )

    config = {
        "model": {"default": "test/model", "provider": "openrouter"},
        "memory": {"memory_enabled": False, "user_profile_enabled": False},
        "plugins": {
            "enabled": ["hfp-phone", "unrelated-plugin"],
            "disabled": ["hfp-call-awareness", "unrelated-disabled"],
            "entries": {"hfp-phone": {"enabled": True}, "unrelated-plugin": {"enabled": True}},
        },
        "mcp_servers": {"hfp-mcp": {"command": "never-run-hfp"}, "unrelated": {"command": "never-run-other"}},
        "platform_toolsets": {"api_server": ["hfp_phone", "hfp_caller", "unrelated_tools"]},
        "known_plugin_toolsets": ["hfp_phone", "hfp_caller", "unrelated_tools"],
    }
    config_path = home / "config.yaml"
    config_path.write_text(yaml.safe_dump(config, sort_keys=False))
    provider_env = home / ".env"
    provider_env.write_text("OPENROUTER_API_KEY=synthetic-reset-check-only\nUNRELATED_SETTING=preserve-me\n")
    original_env = provider_env.read_bytes()
    callers = CallerStore(home / "hfp-phone/callers.sqlite3")
    workflows = WorkflowStore(home / "hfp-phone/workflows.sqlite3", "default")
    native_jobs = NativePhoneJobs(home)
    try:
        row = workflows.create(
            request_id="offline-reset", number="+12025550123", purpose="Offline reset probe; never call.",
            run_at=time.time() + 3600, authority={"kind": "owner_chat", "endpoint": "reset-probe"},
            timezone_name="UTC", region="US",
            delivery_plan={"mode": "call", "gateway": None, "notify_at_due": False},
        )
        owned_job = native_jobs.create(row, 1)
        assert owned_job["state"] == "paused" and owned_job["no_agent"] is True
        row.update(cron_job_id=owned_job["id"], reminder_job_id=owned_job["id"])
        with workflows.lock, workflows.db:
            workflows.save(row)
        owned_script = home / "scripts" / owned_job["script"]
        assert owned_script.is_file()

        unrelated_script = home / "scripts/unrelated-reset-probe.py"
        unrelated_script.write_text('print("Unrelated offline fixture; never execute.")\n')
        original_script = unrelated_script.read_bytes()
        with native_jobs.scope():
            unrelated_job = create_job(
                prompt="Unrelated offline reset fixture; never execute.", name="Unrelated reset fixture",
                schedule=owned_job["schedule"]["run_at"], repeat=1, deliver="local",
                script=unrelated_script.name, no_agent=True, paused=True,
            )
        callers.bind(session_id="hfp-reset-probe", call_id="offline-reset", profile="default",
            number="+12025550123", policy={"admin": True}, ttl=60)
        root = callers.manage("offline-reset-conversation", "hfp-reset-probe")
        create(callers, root, "default")
        unrelated_session = "unrelated-reset-probe-session"
        foreground_root = "hfp-fg-" + uuid.uuid4().hex
        foreground_branch = "unobserved-branch-" + uuid.uuid4().hex
        foreground_child = "unobserved-delegate-" + uuid.uuid4().hex
        callers.bind(session_id=foreground_root, call_id="offline-reset", profile="default",
            number="+12025550123", policy={"admin": True}, ttl=60)
        ForegroundRequests(callers, "default").allocate(foreground_root, "hfp-reset-probe")
        with native_db(callers) as db:
            db.sessions.create(NewSession(unrelated_session, "cli", profile_name="default"))
            db.messages.append(unrelated_session, NewMessage("user", "Preserve unrelated native history"))
            assert db.sessions.get(root) is not None
            unrelated_before = db.sessions.get(unrelated_session)
            unrelated_messages = tuple(db.messages.read_conversation(unrelated_session))
            db.sessions.create(NewSession(foreground_root, "api_server", profile_name="default"))
            db.sessions.create(NewSession(foreground_branch, "tool", parent_session_id=foreground_root,
                lineage_kind=SessionLineageKind.BRANCH, profile_name="default"))
            db.sessions.create(NewSession(foreground_child, "subagent", parent_session_id=foreground_branch,
                lineage_kind=SessionLineageKind.DELEGATE, profile_name="default"))
            for session in (foreground_root, foreground_branch, foreground_child):
                db.messages.append(session, NewMessage("user", "Discard owned foreground history"))
            epoch = db.runtime.begin_epoch(instance_id="offline-reset-foreground")
            child_admission, _ = db.admissions.admit(epoch=epoch, principal_id="api",
                session_id=foreground_child, request_id="reset-probe-unobserved-child",
                payload={"text": "Synthetic pending child; never execute"})

        # No authorization hook observed these children: reset must prove their
        # ownership from the native graph rather than only the member cache.
        assert callers.db.execute("SELECT session_id FROM foreground_members").fetchall() == [(foreground_root,)]
        assert profile_inventory(home)["foreground_sessions"] == [foreground_root]
        try:
            native_inventory(profile_inventory(home))
        except ValueError as exc:
            assert "foreground phone execution" in str(exc)
        else:
            raise AssertionError("reset accepted a pending admission on an unobserved native child")
        assert callers.db.execute("SELECT session_id FROM foreground_members").fetchall() == [(foreground_root,)]
        assert owned_script.is_file() and provider_env.read_bytes() == original_env
        with native_db(callers) as db:
            claimed = db.admissions.claim(epoch=epoch, session_id=foreground_child)
            assert claimed and claimed.admission_id == child_admission.admission_id
        try:
            native_inventory(profile_inventory(home))
        except ValueError as exc:
            assert "foreground phone execution" in str(exc)
        else:
            raise AssertionError("reset accepted an executing unobserved native child")
        assert callers.db.execute("SELECT session_id FROM foreground_members").fetchall() == [(foreground_root,)]
        with native_db(callers) as db:
            db.admissions.settle(epoch=epoch, admission_id=claimed.admission_id,
                                 generation=claimed.generation, outcome="completed")

        info = native_inventory(profile_inventory(home))
        assert info["active"] is False and info["plugins"] == []
        assert set(info["sessions"]) == {root, foreground_root, foreground_branch, foreground_child}
        assert set(info["foreground_sessions"]) == {foreground_root, foreground_branch, foreground_child}
        assert info["job_ids"] == [owned_job["id"]]
        assert info["jobs"] == [{"id": owned_job["id"], "script": owned_job["script"]}]
        assert [item["path"] for item in info["script_paths"]] == [str(owned_script)]

        def assert_cleaned():
            with native_jobs.scope():
                assert get_job(owned_job["id"]) is None
                assert get_job(unrelated_job["id"]) == unrelated_job
                assert {job["id"] for job in list_jobs(include_disabled=True)} == {unrelated_job["id"]}
            with native_db(callers, read_only=True) as db:
                assert db.sessions.get(root) is None
                for session in (foreground_root, foreground_branch, foreground_child):
                    assert db.sessions.get(session) is None
                assert db.sessions.get(unrelated_session) == unrelated_before
                assert tuple(db.messages.read_conversation(unrelated_session)) == unrelated_messages
            assert not owned_script.exists()
            assert unrelated_script.read_bytes() == original_script
            assert provider_env.read_bytes() == original_env
            # The host phase may remove these only after every native phase succeeds.
            assert callers.path.is_file() and workflows.path.is_file()
            assert callers.managed(root) is not None
            assert workflows.get(row["id"]) == row

        assert native_cleanup(info) == {"ok": True}
        assert_cleaned()
        assert native_remove_plugins(info) == {"ok": True}
        remaining = yaml.safe_load(config_path.read_text())
        assert remaining["model"] == config["model"]
        assert remaining["memory"] == config["memory"]
        assert remaining["plugins"] == {
            "enabled": ["unrelated-plugin"], "disabled": ["unrelated-disabled"],
            "entries": {"unrelated-plugin": {"enabled": True}},
        }
        assert remaining["mcp_servers"] == {"unrelated": config["mcp_servers"]["unrelated"]}
        assert remaining["platform_toolsets"] == {"api_server": ["unrelated_tools"]}
        assert remaining["known_plugin_toolsets"] == ["unrelated_tools"]
        assert_cleaned()

        # Re-discover rather than reusing a preview whose removed files changed identity.
        again = native_inventory(profile_inventory(home))
        assert again["jobs"] == again["script_paths"] == []
        before_repeat = config_path.read_bytes()
        assert native_cleanup(again) == {"ok": True}
        assert native_remove_plugins(again) == {"ok": True}
        assert config_path.read_bytes() == before_repeat
        assert_cleaned()
    finally:
        workflows.close()
        callers.close()
    print("PASS: native reset refuses pending/executing unobserved foreground descendants, then removes "
          "their settled branch/delegate history and only owned paused jobs, sessions, and generated scripts; "
          "preserves unrelated native state, shared configuration, provider environment, and ownership ledgers; "
          "repeat cleanup is safe. No scheduler, calls, messages, or external connections.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hermes-root", type=Path)
    parser.add_argument("--hermes", help="Use the installed managed Hermes launcher")
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--child-home", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[1]
    if args.child:
        if not args.child_home:
            parser.error("--child requires --child-home")
        if args.hermes_root:
            sys.path.insert(0, str(args.hermes_root.resolve()))
        # Bootstrap the selected runtime before switching to disposable state.
        import hermes_bootstrap
        sys.path[:0] = [str(repo / "src"), str(repo)]
        home = args.child_home.resolve()
        if not home.is_dir() or any(home.iterdir()):
            parser.error("--child-home must be an empty disposable directory")
        os.environ.clear()
        os.environ.update({
            "PATH": os.defpath, "HOME": str(home), "HERMES_HOME": str(home), "HERMES_PROFILE": "default",
            "XDG_STATE_HOME": str(home / "state"), "XDG_CACHE_HOME": str(home / "cache"),
            "HFP_MCP_ENV_FILE": str(home / "missing.env"), "HF_HUB_OFFLINE": "1",
            "HERMES_DISABLE_LAZY_INSTALLS": "1", "PYTHONDONTWRITEBYTECODE": "1",
        })
        from hermes_constants import set_hermes_home_override
        set_hermes_home_override(home)
        os.chdir(home)
        exercise(home)
        return
    if not args.hermes and (not args.hermes_root or not (args.hermes_root / "persistence_assembly.py").is_file()):
        parser.error("provide --hermes launcher or --hermes-root source checkout")
    with tempfile.TemporaryDirectory(prefix="hfp-reset-check-") as directory:
        env = {
            "PATH": os.environ.get("PATH", os.defpath), "HOME": str(Path.home()),
            "HF_HUB_OFFLINE": "1", "HERMES_DISABLE_LAZY_INSTALLS": "1", "PYTHONDONTWRITEBYTECODE": "1",
        }
        if os.environ.get("HERMES_HOME"):
            env["HERMES_HOME"] = os.environ["HERMES_HOME"]
        arguments = ["--child", "--child-home", directory]
        if args.hermes_root:
            arguments += ["--hermes-root", str(args.hermes_root.resolve())]
        if args.hermes:
            installer = runpy.run_path(str(repo / "setup/install_hermes.py"))
            command = installer["managed_script_command"](args.hermes, Path(__file__).resolve(), arguments, env=env)
        else:
            command = [sys.executable, "-B", str(Path(__file__).resolve()), *arguments]
        subprocess.run(command, env=env, check=True, timeout=120)


if __name__ == "__main__":
    main()
