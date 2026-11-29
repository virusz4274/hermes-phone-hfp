"""Run the real combined-install cutover with disposable files and fake services."""

import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

import pytest


@pytest.fixture
def combined_install(tmp_path):
    source = Path(__file__).resolve().parents[1]
    script = (source / "setup/install.sh").read_text()
    # Include preparation so a check placed before PM publication is exercised.
    # Exclude the privileged host-package/configuration prelude and live probes.
    preparation = 'if [ "${HFP_MCP_INSTALL_LOCK_STDIN:-}" = "1" ]; then\n    PREPARE_ARGS+=(--lock-stdin)'
    fragment = script[script.index(preparation):script.index('\nif ! runuser', script.index('CANDIDATE="$('))]
    patch_preflight = script[script.index('    PATCH_PLAN="$('):script.index('\nfi\nif [ -S "/run/user')]
    failure_handler = script[script.index("on_install_failure() {"):script.index("trap on_install_failure EXIT")]
    repo = tmp_path / "checkout with spaces"
    setup = repo / "setup"
    setup.mkdir(parents=True)
    (setup / "hfp-mcp.service").write_text((source / "setup/hfp-mcp.service").read_text())
    user_home = tmp_path / "service home"
    user_home.mkdir()
    hermes_home = tmp_path / "clean hermes home"
    hermes_home.mkdir()
    events = tmp_path / "events.jsonl"
    dependencies = hermes_home / "portable-dependencies"
    assert not dependencies.exists()
    dispatcher = tmp_path / "fake_commands.py"
    dispatcher.write_text('''
import json
import os
from pathlib import Path
import sys

mode, *args = sys.argv[1:]
def record(event):
    with Path(os.environ["INSTALL_EVENTS"]).open("a") as stream:
        stream.write(json.dumps(event) + "\\n")

def native_check():
    record(["native", "check"])
    dependencies = Path(os.environ["INSTALL_DEPENDENCIES"])
    assert (dependencies / "phonenumbers.py").is_file(), "PM dependency graph was not published"
    sys.path[:0] = [str(dependencies), os.environ["INSTALL_SOURCE"]]
    import phonenumbers
    from hfp_mcp.phone_workflows import NativePhoneJobs
    assert phonenumbers.RESET_CHECK_DEPENDENCY and NativePhoneJobs
    record(["native", "source-imported"])
    if os.environ["INSTALL_CHECK_FAILS"] == "1":
        raise SystemExit(42)

if mode == "python":
    while args and args[0] in {"-B", "-I"}:
        args.pop(0)
    program, *args = args
    name = Path(program).name
    if program == "-c":
        code, *arguments = args
        if "from setup.hermes_patch import plan" in code:
            enabled = arguments[-1] == "true"
            record(["patch", "plan", enabled])
            print(json.dumps({"verified": False} if enabled else None))
        elif "from setup.hermes_patch import apply_and_verify" in code:
            assert json.loads(arguments[-1])["verified"] is False
            record(["patch", "apply-and-verify"])
            record(["native", "require-run-identity"])
            native_check()
            print(json.dumps({"verified": True}))
        elif "from setup.hermes_patch import verify_current" in code:
            assert json.loads(arguments[-1])["verified"] is True
            record(["patch", "verify-current"])
            if os.environ["INSTALL_PATCH_DRIFT"] == "1":
                raise SystemExit(43)
        else:
            print("")  # No configured phone: never exercise pairing or enrollment.
    elif name == "runtime.py":
        record(["runtime", args[0]])
        if args[0] == "prepare":
            record(["runtime", "borrowed-lock", "--lock-stdin" in args])
            print(str(Path(os.environ["INSTALL_REPO"]) / ".venv-candidate"))
    elif name == "render_hfp_env.py":
        record(["environment", "render", "--preserve-env" in args])
        if "--sync-token-file" in args:
            Path(args[args.index("--sync-token-file") + 1]).write_text("synthetic-token")
        else:
            print("# Synthetic service environment")
    elif name == "install_hermes.py":
        record(["plugin", "publish"])
        record(["plugin", "keep-config", "--keep-config" in args])
        dependencies = Path(os.environ["INSTALL_DEPENDENCIES"])
        dependencies.mkdir()
        (dependencies / "phonenumbers.py").write_text("RESET_CHECK_DEPENDENCY = True\\n")
    elif name in {"management.py", "lifecycle.py"}:
        record(["management", name, *args])
    elif name == "check_hermes.py":
        native_check()
    else:
        raise AssertionError("Unexpected Python command: " + program)
elif mode == "systemctl":
    record(["systemctl", *args])
    if "is-active" in args:
        raise SystemExit(0 if os.environ["INSTALL_GATEWAY_ACTIVE"] == "1" else 3)
elif mode == "hermes":
    record(["hermes", *args])
else:
    raise AssertionError("Unexpected fake command: " + mode)
''')
    python = repo / ".venv/bin/python"
    python.parent.mkdir(parents=True)
    python.write_text("#!/bin/bash\nexec " + shlex.join([sys.executable, "-B", str(dispatcher), "python"]) + ' "$@"\n')
    python.chmod(0o700)
    harness = tmp_path / "combined_install.sh"
    harness.write_text('''#!/bin/bash
set -euo pipefail
umask 077
REPO_DIR="$INSTALL_REPO"
SCRIPT_DIR="$REPO_DIR/setup"
SERVICE_USER=offline-install-test
SERVICE_GROUP=offline-install-test
SERVICE_UID=987654321
USER_HOME="$INSTALL_USER_HOME"
USER_CONFIG_DIR="$USER_HOME/.config"
USER_SYSTEMD_DIR="$USER_CONFIG_DIR/systemd/user"
USER_ENV_FILE="$USER_CONFIG_DIR/hfp-mcp/.env"
USER_STATE_DIR="$USER_HOME/.local/state/hfp-mcp"
PLUGIN_HOME="$INSTALL_HERMES_HOME"
HERMES_LAUNCHER=hermes_stub
BACKUP_DIR="$USER_HOME/backup"
PREPARE_ARGS=(prepare --repo "$REPO_DIR" --hermes-home "$PLUGIN_HOME")
SERVICE_CUTOVER=false
GATEWAY_WAS_ACTIVE=false
KEEP_CONFIG="$INSTALL_KEEP_CONFIG"
PATCH_HERMES="$INSTALL_PATCH_HERMES"
PATCH_PLAN=null
test_user_run() {
    if [ "${1:-}" = env ]; then
        shift
        while [[ "${1:-}" == *=* ]]; do export "$1"; shift; done
    fi
    "$@"
}
USER_RUN=(test_user_run)
runuser() {
    while [ "$1" != -- ]; do shift; done
    shift
    test_user_run "$@"
}
python3() { "$INSTALL_PYTHON" -B "$INSTALL_DISPATCHER" python "$@"; }
systemctl() { "$INSTALL_PYTHON" -B "$INSTALL_DISPATCHER" systemctl "$@"; }
hermes_stub() { "$INSTALL_PYTHON" -B "$INSTALL_DISPATCHER" hermes "$@"; }
install() { mkdir -p "$USER_CONFIG_DIR" "$USER_CONFIG_DIR/hfp-mcp" "$USER_SYSTEMD_DIR" "$USER_STATE_DIR"; }
chown() { :; }
loginctl() { :; }
sleep() { :; }
bluetoothctl() { :; }
''' + patch_preflight + '\n' + failure_handler + "trap on_install_failure EXIT\n" + fragment)

    def run(*, gateway_active, check_fails, keep_config=False, patch_hermes=False, patch_drift=False):
        protected = []
        if keep_config:
            for path, text in ((user_home / ".config/hfp-mcp/.env", "# Keep daemon settings\nHFP_MCP_CONFIG=/configured/phone.yaml\n"),
                               (hermes_home / ".env", "# Keep provider credentials\nHFP_HERMES_API_KEY=synthetic-secret\n")):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
                path.chmod(0o600)
                protected.append((path, path.read_bytes(), path.stat().st_ino, path.stat().st_mtime_ns))
        env = {
            "PATH": os.defpath, "HOME": str(user_home), "PYTHONDONTWRITEBYTECODE": "1",
            "INSTALL_PYTHON": sys.executable, "INSTALL_DISPATCHER": str(dispatcher),
            "INSTALL_REPO": str(repo), "INSTALL_USER_HOME": str(user_home),
            "INSTALL_HERMES_HOME": str(hermes_home), "INSTALL_DEPENDENCIES": str(dependencies),
            "INSTALL_SOURCE": str(source / "src"), "INSTALL_EVENTS": str(events),
            "INSTALL_GATEWAY_ACTIVE": str(int(gateway_active)), "INSTALL_CHECK_FAILS": str(int(check_fails)),
            "INSTALL_KEEP_CONFIG": str(keep_config).lower(),
            "INSTALL_PATCH_HERMES": str(patch_hermes).lower(), "INSTALL_PATCH_DRIFT": str(int(patch_drift)),
            "HFP_MCP_INSTALL_LOCK_STDIN": "1",
        }
        result = subprocess.run(["bash", str(harness)], cwd=tmp_path, env=env,
            capture_output=True, text=True, timeout=15)
        recorded = [json.loads(line) for line in events.read_text().splitlines()]
        for path, contents, inode, mtime in protected:
            assert (path.read_bytes(), path.stat().st_ino, path.stat().st_mtime_ns) == (contents, inode, mtime)
        return result, recorded

    return run


@pytest.mark.parametrize("gateway_active", [False, True])
@pytest.mark.parametrize("check_fails", [False, True])
@pytest.mark.parametrize("keep_config", [False, True])
@pytest.mark.parametrize("patch_hermes", [False, True])
def test_clean_combined_install_publishes_dependencies_before_check_and_starts_only_on_success(
    combined_install, gateway_active, check_fails, keep_config, patch_hermes,
):
    result, events = combined_install(gateway_active=gateway_active, check_fails=check_fails,
        keep_config=keep_config, patch_hermes=patch_hermes)
    assert events[0] == ["patch", "plan", patch_hermes]
    assert ["environment", "render", keep_config] in events
    assert ["plugin", "keep-config", keep_config] in events
    assert ["runtime", "borrowed-lock", True] in events
    if keep_config:
        assert not any(event[:3] == ["management", "management.py", "sync"] for event in events)
        assert not any(event[:3] == ["management", "lifecycle.py", "--restore-retained-env"] for event in events)
    assert events.index(["runtime", "prepare"]) < events.index(["plugin", "publish"])
    assert events.index(["plugin", "publish"]) < events.index(["native", "check"])
    assert events.count(["native", "check"]) == 1
    assert events.count(["native", "source-imported"]) == 1
    if patch_hermes:
        assert events.index(["plugin", "publish"]) < events.index(["patch", "apply-and-verify"])
        assert events.count(["native", "require-run-identity"]) == 1
    else:
        assert ["patch", "apply-and-verify"] not in events
        assert ["native", "require-run-identity"] not in events
    gateway_start = ["hermes", "gateway", "start"]
    daemon_start = ["systemctl", "--user", "restart", "hfp-mcp.service"]
    if check_fails:
        assert result.returncode == 42, result.stderr
        assert gateway_start not in events and daemon_start not in events
        assert ["systemctl", "--user", "stop", "hfp-mcp.service"] in events
        assert (["systemctl", "--user", "stop", "hermes-gateway.service"] in events) is gateway_active
    else:
        assert result.returncode == 0, result.stderr
        assert events.index(["native", "source-imported"]) < events.index(daemon_start)
        if patch_hermes:
            assert events.index(["native", "source-imported"]) < events.index(["patch", "verify-current"]) < events.index(daemon_start)
        assert (gateway_start in events) is gateway_active
        if gateway_active:
            assert events.index(["native", "source-imported"]) < events.index(gateway_start)
            if patch_hermes:
                assert events.index(["patch", "verify-current"]) < events.index(gateway_start)


@pytest.mark.parametrize('gateway_active', [False, True])
def test_combined_install_stops_before_restart_if_patch_changes_after_proof(combined_install, gateway_active):
    result, events = combined_install(gateway_active=gateway_active, check_fails=False,
        patch_hermes=True, patch_drift=True)
    assert result.returncode == 43, result.stderr
    assert events.index(['native', 'source-imported']) < events.index(['patch', 'verify-current'])
    assert ['hermes', 'gateway', 'start'] not in events
    assert ['systemctl', '--user', 'restart', 'hfp-mcp.service'] not in events
    assert ['systemctl', '--user', 'stop', 'hfp-mcp.service'] in events


def test_plugin_only_installer_rejects_core_patch_option_before_changes(tmp_path):
    source = Path(__file__).resolve().parents[1]
    home = tmp_path / 'existing hermes'
    home.mkdir()
    config = home / 'config.yaml'
    config.write_text('model: preserve\n')
    original = config.read_bytes(), config.stat().st_ino, config.stat().st_mtime_ns
    result = subprocess.run([sys.executable, '-B', str(source / 'setup/install_hermes.py'),
        '--home', str(home), '--patch-hermes'], capture_output=True, text=True, timeout=15)
    assert result.returncode == 2 and 'unrecognized arguments: --patch-hermes' in result.stderr
    assert (config.read_bytes(), config.stat().st_ino, config.stat().st_mtime_ns) == original
    assert list(home.iterdir()) == [config]
