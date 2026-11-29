"""Public help, output compatibility, bounded reads and secret-safe CLI failures."""
import io
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from urllib.error import HTTPError, URLError

import pytest

from hfp_mcp import cli_parser, diagnostics, phone_cli
from hfp_mcp.cli_parser import build_parser
from hfp_mcp.settings import RuntimeConfig
from setup import cli, status


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(("arguments", "options"), [
    (["--help"], ["status", "install", "enable", "disable", "restart", "update", "reset", "uninstall", "doctor"]),
    (["doctor", "--help"], ["--json", "--offline", "--hermes-home"]),
    (["install", "--help"], ["--with-gemini", "--python", "--hermes-home", "--hermes", "--check", "--keep-config", "--patch-hermes"]),
    (["update", "--help"], ["--check", "--no-pull", "--python", "--keep-config", "--patch-hermes"]),
    (["reset", "--help"], ["--check", "--apply", "--hermes-home", "--keep-config"]),
    (["uninstall", "--help"], ["--check", "--apply", "--purge"]),
    (["phone", "--help"], ["--human", "--json", "--request-id"]),
    (["enroll", "--help"], ["--timeout"]),
    (["--version"], ["hfp-mcp"]),
])
def test_host_help_and_version_need_no_app_dependencies_or_user_state(tmp_path, arguments, options):
    home = tmp_path / "empty home"
    home.mkdir()
    source = """
import importlib.abc, runpy, sys
class NoApplication(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'hfp_mcp', 'yaml', 'starlette', 'httpx', 'dbus', 'gi', 'google'}:
            raise AssertionError('application import during help: ' + fullname)
sys.meta_path.insert(0, NoApplication())
parser = runpy.run_path(sys.argv[1])['build_parser'](managed=True)
parser.parse_args(sys.argv[2:])
"""
    result = subprocess.run([sys.executable, "-I", "-B", "-c", source,
                             str(ROOT / "src/hfp_mcp/cli_parser.py"), *arguments],
                            env={"HOME": str(home)}, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert all(option in result.stdout for option in options)
    assert not list(home.iterdir())


def test_host_launcher_version_is_standalone_and_reads_only_selected_record(tmp_path):
    repo = tmp_path / "source checkout"
    home = tmp_path / "user"
    home.mkdir()
    for name in ("setup/__init__.py", "setup/cli.py", "setup/runtime.py",
                 "src/hfp_mcp/cli_parser.py", "src/hfp_mcp/build_identity.py"):
        destination = repo / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes((ROOT / name).read_bytes())
    environment = repo / ".venv-selected"
    environment.mkdir()
    record = {"format": 1, "base_python": "/missing/python", "python_version": "3.13.5", "extras": ["daemon"],
              "wheel_sha256": "a" * 64, "hermes_home": None, "hermes_launcher": None,
              "package_version": "0.1.1rc3", "git_commit": "e" * 40, "git_dirty": False}
    (environment / "hfp-install.json").write_text(json.dumps(record))
    (repo / ".venv").symlink_to(environment.name)
    source = """
import importlib.abc, runpy, subprocess, sys
class NoApplication(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if (fullname.split('.')[0] in {'hfp_mcp', 'yaml', 'starlette', 'httpx', 'dbus', 'gi', 'google'}
                or fullname in {'setup.management', 'setup.lifecycle', 'setup.host_lifecycle'}):
            raise AssertionError('application/state import during version: ' + fullname)
sys.meta_path.insert(0, NoApplication())
def unavailable(*args, **kwargs):
    raise AssertionError('version started a process')
subprocess.run = unavailable
sys.argv = [sys.argv[1], '--version']
runpy.run_path(sys.argv[0], run_name='__main__')
"""
    result = subprocess.run([sys.executable, "-I", "-B", "-c", source, str(repo / "setup/cli.py")],
                            cwd=tmp_path, env={"HOME": str(home)}, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "hfp-mcp commit " + "e" * 12 + " [installed]\n"
    assert not list(home.iterdir()) and not (environment / "bin").exists()


def test_portable_cli_does_not_advertise_host_management(capsys):
    with pytest.raises(SystemExit) as stopped:
        build_parser().parse_args(["--help"])
    assert stopped.value.code == 0
    help_text = capsys.readouterr().out
    for command in ("enable", "disable", "restart", "uninstall"):
        assert command not in help_text
    with pytest.raises(SystemExit) as rejected:
        build_parser().parse_args(["enable"])
    assert rejected.value.code == 2


def test_version_provider_is_lazy_and_help_does_not_inspect_identity(capsys):
    parser = build_parser(version_provider=lambda: pytest.fail("help inspected installed/source identity"))
    with pytest.raises(SystemExit) as stopped:
        parser.parse_args(["--help"])
    assert stopped.value.code == 0
    assert "--version" in capsys.readouterr().out


def test_portable_version_uses_frozen_installed_identity_without_source_head(monkeypatch, capsys):
    helpers = cli_parser._identity_helpers()
    frozen = {"version": "0.1.1rc3", "commit": "a" * 40, "dirty": False}
    monkeypatch.setattr(cli_parser, "_identity_helpers", lambda: {**helpers,
        "installed_identity": lambda: frozen,
        "source_identity": lambda *a: pytest.fail("portable version consulted source HEAD")})
    monkeypatch.setattr(RuntimeConfig, "load", lambda: pytest.fail("version loaded private configuration"))
    with pytest.raises(SystemExit) as stopped:
        build_parser().parse_args(["--version"])
    output = capsys.readouterr().out
    assert stopped.value.code == 0
    assert output == "hfp-mcp commit " + "a" * 12 + " [installed package]\n"


def test_destructive_modes_are_explicit_and_mutually_exclusive():
    for command in ("reset", "uninstall"):
        args = build_parser(managed=True).parse_args([command])
        assert not args.check and not args.apply
        with pytest.raises(SystemExit) as rejected:
            build_parser(managed=True).parse_args([command, "--check", "--apply"])
        assert rejected.value.code == 2


@pytest.mark.parametrize("arguments", [["reset"], ["reset", "--check"], ["uninstall"],
                                     ["uninstall", "--purge"], ["uninstall", "--check", "--purge"]])
def test_public_cleanup_dispatch_stays_preview_without_explicit_apply(monkeypatch, arguments):
    import setup
    calls = []
    fake = SimpleNamespace(perform=lambda repo, action, **kw: calls.append((action, kw)))
    monkeypatch.setitem(sys.modules, "setup.lifecycle", fake)
    monkeypatch.setattr(setup, "lifecycle", fake, raising=False)
    monkeypatch.setattr(cli, "management_location", lambda *a: None)
    assert cli.main(arguments) == 0
    assert len(calls) == 1 and calls[0][0] == arguments[0]
    assert calls[0][1]["check"] is True
    assert calls[0][1]["purge"] == ("--purge" in arguments)


@pytest.mark.parametrize("apply", [False, True])
def test_public_reset_threads_keep_config_without_implicit_apply(monkeypatch, apply):
    import setup
    calls = []
    fake = SimpleNamespace(perform=lambda repo, action, **kw: calls.append((action, kw)))
    monkeypatch.setitem(sys.modules, "setup.lifecycle", fake)
    monkeypatch.setattr(setup, "lifecycle", fake, raising=False)
    monkeypatch.setattr(cli, "management_location", lambda *a: None)
    assert cli.main(["reset", "--keep-config", *(["--apply"] if apply else [])]) == 0
    assert calls[0][0] == "reset" and calls[0][1]["keep_config"] is True
    assert calls[0][1]["check"] is not apply


def test_reset_script_threads_keep_config_to_guarded_lifecycle(monkeypatch):
    from setup import lifecycle, reset
    calls = []
    monkeypatch.setattr(lifecycle, "perform", lambda repo, action, **kw: calls.append((action, kw)))
    reset.main(["--keep-config", "--check"])
    assert calls[0][0] == "reset" and calls[0][1]["keep_config"] is True
    assert calls[0][1]["check"] is True


@pytest.mark.parametrize("exception", [KeyError("SECRET"), TypeError("SECRET"), AttributeError("SECRET")])
def test_host_metadata_shape_errors_are_concise_and_private(monkeypatch, capsys, exception):
    import setup
    def unavailable(*args, **kwargs):
        raise exception
    fake = SimpleNamespace(perform=unavailable)
    monkeypatch.setitem(sys.modules, "setup.lifecycle", fake)
    monkeypatch.setattr(setup, "lifecycle", fake, raising=False)
    monkeypatch.setattr(cli, "management_location", lambda *a: None)
    assert cli.main(["disable"]) == 1
    output = capsys.readouterr()
    assert "invalid installation or management metadata" in output.err
    assert "SECRET" not in output.err and "Traceback" not in output.err and output.out == ""


def test_runtime_doctor_help_has_all_flags_without_loading_configuration(monkeypatch, capsys):
    monkeypatch.setattr(RuntimeConfig, "load", lambda: pytest.fail("help loaded private configuration"))
    with pytest.raises(SystemExit) as stopped:
        diagnostics.main(["doctor", "--help"])
    assert stopped.value.code == 0
    output = capsys.readouterr().out
    assert all(option in output for option in ("--json", "--offline", "--hermes-home"))


def test_doctor_json_list_and_diagnostic_exit_are_compatible(monkeypatch, capsys):
    monkeypatch.setattr(RuntimeConfig, "load", lambda: RuntimeConfig())
    checks = [diagnostics.Check("service", "ok", "active"), diagnostics.Check("phone", "warning", "not configured")]
    monkeypatch.setattr(diagnostics, "run_doctor", lambda *a, **kw: checks)
    assert diagnostics.main(["doctor", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == [vars(check) for check in checks]
    checks.append(diagnostics.Check("configuration", "error", "invalid"))
    assert diagnostics.main(["doctor", "--json"]) == 1


def test_phone_json_is_unchanged_and_status_read_is_bounded(monkeypatch, capsys):
    result = {"enabled": True, "state": "idle", "custom_existing_field": [1, "preserve"]}
    calls = []
    monkeypatch.setattr(phone_cli, "control", lambda path, **kw: calls.append((path, kw)) or result)
    assert diagnostics.main(["phone", "status"]) == 0
    assert json.loads(capsys.readouterr().out) == result
    assert calls == [("/v1/phone", {"timeout": 5})]
    assert diagnostics.main(["phone", "status", "--human"]) == 0
    output = capsys.readouterr().out
    assert "Automatic routing: enabled" in output and "Phone assistant: idle" in output
    assert "custom_existing_field" not in output


def test_human_phone_status_treats_unexpected_state_as_unknown(monkeypatch, capsys):
    monkeypatch.setattr(phone_cli, "control", lambda *a, **kw: {"enabled": True, "state": {"private": "SECRET"}})
    assert diagnostics.main(["phone", "status", "--human"]) == 0
    assert "Phone assistant: unknown" in capsys.readouterr().out


@pytest.mark.parametrize("state", ["idle", "disabled", "declined", "connecting", "ready", "failed"])
def test_human_phone_status_recognizes_controller_states_without_remote_details(monkeypatch, capsys, state):
    monkeypatch.setattr(phone_cli, "control", lambda *a, **kw: {
        "enabled": state != "disabled", "state": state, "reason": "SECRET remote reason", "call_id": "SECRET call"})
    assert diagnostics.main(["phone", "status", "--human"]) == 0
    output = capsys.readouterr().out
    assert "Phone assistant: " + state in output and "SECRET" not in output


def test_management_disabled_human_status_points_to_mode_and_enable(monkeypatch, capsys):
    monkeypatch.setattr(phone_cli, "control", lambda *a, **kw: {
        "enabled": False, "state": "disabled", "reason": "management_disabled", "body": "SECRET"})
    assert diagnostics.main(["phone", "status", "--human"]) == 0
    output = capsys.readouterr().out
    assert "Phone assistant: disabled" in output
    assert "hfp-mcp status" in output and "if disabled, run hfp-mcp enable" in output
    assert "route validate" not in output and "SECRET" not in output


def test_malformed_status_object_is_not_printed_as_success(monkeypatch, capsys):
    monkeypatch.setattr(phone_cli, "control", lambda *a, **kw: {"error": "SECRET"})
    assert diagnostics.main(["phone", "status"]) == 1
    output = capsys.readouterr()
    assert not output.out and "SECRET" not in output.err
    assert "invalid response" in output.err


def test_control_default_mutation_timeout_and_single_attempt_are_preserved(monkeypatch, capsys):
    monkeypatch.setattr(RuntimeConfig, "load", lambda: SimpleNamespace(
        bearer_token="synthetic-control-token", daemon_url="http://127.0.0.1:8000/mcp", port=8000))
    calls = []
    def open_request(request, timeout):
        calls.append((request.get_method(), timeout))
        return io.StringIO('{"ok":true}')
    monkeypatch.setattr(phone_cli, "urlopen", open_request)
    assert phone_cli.control("/v1/state") == {"ok": True}
    assert diagnostics.main(["phone", "approve", "--request-id", "request-one"]) == 0
    assert calls == [("GET", 100), ("POST", 100)]
    calls.clear()
    def timeout_once(request, timeout):
        calls.append((request.get_method(), timeout))
        raise TimeoutError("SECRET")
    monkeypatch.setattr(phone_cli, "urlopen", timeout_once)
    assert diagnostics.main(["phone", "approve", "--request-id", "request-two"]) == 1
    assert calls == [("POST", 100)]
    assert "SECRET" not in capsys.readouterr().err


@pytest.mark.parametrize("suffix", ["/mcp", "/mcp/", "/mcp//"])
@pytest.mark.parametrize("origin", ["http://127.0.0.1:8000", "https://localhost:8443"])
def test_control_uses_origin_paths_for_valid_trailing_slash_urls(monkeypatch, origin, suffix):
    monkeypatch.setattr(RuntimeConfig, "load", lambda: SimpleNamespace(
        bearer_token="synthetic-token", daemon_url=origin + suffix, port=8000))
    calls = []
    def response(request, timeout):
        calls.append((request.full_url, request.get_header("Authorization")))
        return io.StringIO('{"ok":true}')
    monkeypatch.setattr(phone_cli, "urlopen", response)
    assert phone_cli.control("/v1/state") == {"ok": True}
    assert calls == [(origin + "/v1/state", "Bearer synthetic-token")]


@pytest.mark.parametrize(("exception", "expected"), [
    (HTTPError("http://127.0.0.1/SECRET", 401, "SECRET", {}, io.BytesIO(b"SECRET")), 1),
    (HTTPError("http://127.0.0.1/SECRET", 403, "SECRET", {}, io.BytesIO(b"SECRET")), 1),
    (HTTPError("http://127.0.0.1/SECRET", 500, "SECRET", {}, io.BytesIO(b"SECRET")), 1),
    (URLError("SECRET"), 1), (TimeoutError("SECRET"), 1),
    (json.JSONDecodeError("SECRET", "SECRET", 0), 1),
    (PermissionError("SECRET"), 1), (FileNotFoundError("SECRET"), 1),
    (phone_cli.ControlResponseError("SECRET"), 1),
    (KeyError("SECRET"), 1), (ValueError("SECRET"), 2),
])
def test_expected_failures_have_safe_errors_and_no_success_json(monkeypatch, capsys, exception, expected):
    def fail(*args, **kwargs):
        raise exception
    monkeypatch.setattr(phone_cli, "control", fail)
    assert diagnostics.main(["phone", "status"]) == expected
    output = capsys.readouterr()
    assert not output.out
    assert "SECRET" not in output.err and "Traceback" not in output.err
    assert "hfp-mcp:" in output.err


def test_public_export_refuses_overwrite_without_traceback(monkeypatch, tmp_path, capsys):
    output = tmp_path / "call.json"
    output.write_text("preserve")
    monkeypatch.setattr(phone_cli, "control", lambda *a, **kw: {"ok": True, "events": [], "has_more": False})
    assert diagnostics.main(["transcript", "show", "--output", str(output)]) == 1
    assert output.read_text() == "preserve"
    assert "output already exists" in capsys.readouterr().err


@pytest.mark.parametrize("timeout", ["nan", "inf", "0", "301"])
def test_wait_live_rejects_unbounded_or_invalid_timeout(timeout):
    with pytest.raises(SystemExit) as rejected:
        diagnostics.main(["wait-live", "--timeout", timeout])
    assert rejected.value.code == 2


def test_wait_live_probes_use_only_the_remaining_deadline(monkeypatch, capsys):
    clock = SimpleNamespace(now=0.0)
    observed = []
    monkeypatch.setattr(RuntimeConfig, "load", lambda: RuntimeConfig())
    monkeypatch.setattr(diagnostics.time, "monotonic", lambda: clock.now)
    monkeypatch.setattr(diagnostics.time, "sleep", lambda *_: pytest.fail("deadline already elapsed"))
    def service(*args, timeout):
        observed.append(("service", timeout))
        clock.now += 0.75
        return True, "SECRET"
    def health(config, *, timeout):
        observed.append(("health", timeout))
        clock.now += 0.25
        return False, "SECRET"
    monkeypatch.setattr(diagnostics, "_command_ok", service)
    monkeypatch.setattr(diagnostics, "_fetch_daemon_health", health)
    assert diagnostics.main(["wait-live", "--timeout", "1"]) == 1
    assert observed == [("service", 1.0), ("health", 0.25)]
    assert "SECRET" not in capsys.readouterr().err


@pytest.fixture
def status_installation(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    environment = repo / ".venv-selected"
    (environment / "bin").mkdir(parents=True)
    (environment / "bin/python").symlink_to(sys.executable)
    record = {"format": 1, "base_python": sys.executable, "python_version": "3.13.5", "extras": ["daemon"],
              "wheel_sha256": "a" * 64, "hermes_home": None, "hermes_launcher": None}
    (environment / "hfp-install.json").write_text(json.dumps(record))
    (repo / ".venv").symlink_to(environment.name)
    mode = {"format": 1, "mode": "enabled", "admissions_closed": False}
    monkeypatch.setattr(status, "_read_mode", lambda: mode)
    monkeypatch.setattr(status, "_inspect_audio", lambda: {"state": "owned", "ownership_record": True})
    monkeypatch.setattr(status, "_service_status", lambda remaining: {"state": "active", "enabled": True})
    observations = {"configuration": {"state": "valid", "phone_configured": False,
                    "caller_routes": 0, "gemini_credentials_configured": False, "provider_access": "unverified"},
                    "package": {"version": "test-version"}, "daemon": {"state": "live"},
                    "phone": {"state": "disconnected", "call": "idle"},
                    "work": {"state": "observed", "active_tasks": 0, "scheduled_requests": 0}}
    monkeypatch.setattr(status, "_runtime_observations", lambda *a, **kw: (observations, False))
    return repo, environment, mode, observations


def test_unconfigured_status_is_observed_and_has_concrete_next_actions(status_installation, capsys):
    repo, _, _, _ = status_installation
    report, code = status.collect_status(repo)
    assert code == 0
    assert report["installation"] == {"state": "installed", "python": "3.13.5", "version": "test-version",
                                      "commit": None, "dirty": None}
    assert report["phone"] == {"state": "disconnected", "call": "idle"}
    assert any("hfp-mcp enroll" in action for action in report["next_actions"])
    assert any("Gemini key" in action for action in report["next_actions"])
    assert status.main(["--json"], repo=repo) == 0
    assert json.loads(capsys.readouterr().out) == report
    status.render_status(report)
    assert "Provider access: unverified" in capsys.readouterr().out


def test_disabled_status_does_not_query_daemon_and_is_not_failure(status_installation, monkeypatch):
    repo, _, mode, observations = status_installation
    mode.update(mode="disabled", admissions_closed=True)
    monkeypatch.setattr(status, "_inspect_audio", lambda: {"state": "released", "ownership_record": True})
    monkeypatch.setattr(status, "_service_status", lambda remaining: {"state": "inactive", "enabled": False})
    def observe(python, remaining, *, query_daemon):
        assert query_daemon is False
        return {"configuration": observations["configuration"], "package": observations["package"]}, False
    monkeypatch.setattr(status, "_runtime_observations", observe)
    report, code = status.collect_status(repo)
    assert code == 0 and report["daemon"]["state"] == "stopped"
    assert any("hfp-mcp enable" in action for action in report["next_actions"])


def test_disabled_mode_with_live_service_and_owned_audio_is_not_reported_as_complete(status_installation):
    repo, _, mode, _ = status_installation
    mode.update(mode="disabled", admissions_closed=True)
    report, code = status.collect_status(repo)
    assert code == 1
    assert {"service_running_while_disabled", "audio_not_released"} <= set(report["problems"])


def test_unfinished_management_operation_is_reported(status_installation):
    repo, _, mode, _ = status_installation
    mode["operation"] = {"action": "enable", "phase": "failed"}
    report, code = status.collect_status(repo)
    assert code == 1 and "management_operation_incomplete" in report["problems"]


def test_missing_installation_is_known_without_any_runtime_probe(status_installation, monkeypatch):
    repo, _, _, _ = status_installation
    (repo / ".venv").unlink()
    monkeypatch.setattr(status, "_read_mode", lambda: None)
    monkeypatch.setattr(status, "_inspect_audio", lambda: {"state": "released"})
    monkeypatch.setattr(status, "_service_status", lambda remaining: {"state": "not-installed", "enabled": False})
    monkeypatch.setattr(status, "_runtime_observations", lambda *a, **kw: pytest.fail("missing interpreter invoked"))
    report, code = status.collect_status(repo)
    assert code == 0
    assert report["installation"]["state"] == report["mode"]["state"] == "not-installed"


def test_broken_environment_and_corrupt_management_state_remain_unknown(status_installation, monkeypatch):
    repo, environment, _, _ = status_installation
    (environment / "bin/python").unlink()
    def invalid_mode():
        raise ValueError("SECRET")
    monkeypatch.setattr(status, "_read_mode", invalid_mode)
    report, code = status.collect_status(repo)
    assert code == 1
    assert report["mode"]["state"] == "unknown" and report["installation"]["state"] == "broken"
    assert "SECRET" not in json.dumps(report)


def save_install_identity(environment, **fields):
    path = environment / "hfp-install.json"
    record = json.loads(path.read_text())
    record.update(fields)
    path.write_text(json.dumps(record))


def test_host_version_prefers_selected_record_even_with_broken_python(status_installation, monkeypatch, capsys):
    repo, environment, _, _ = status_installation
    grammar = repo / "src/hfp_mcp/cli_parser.py"
    grammar.parent.mkdir(parents=True)
    grammar.write_bytes((ROOT / "src/hfp_mcp/cli_parser.py").read_bytes())
    save_install_identity(environment, package_version="0.1.1rc3", build_identity={
        "format": 1, "version": "0.1.1rc3", "commit": "a" * 40, "dirty": True, "source": "installed"})
    (environment / "bin/python").unlink()
    (repo / "pyproject.toml").write_text('[project]\nversion="9.9.9"\n')
    helpers = cli._identity_helpers()
    monkeypatch.setattr(cli, "_identity_helpers", lambda: {**helpers,
        "source_identity": lambda *a: pytest.fail("installed version inspected current checkout")})
    monkeypatch.setattr(cli, "REPO", repo)
    monkeypatch.setattr(cli, "management_location", lambda *a: pytest.fail("version loaded management/config"))
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("version executed broken environment/git"))
    with pytest.raises(SystemExit) as stopped:
        cli.main(["--version"])
    assert stopped.value.code == 0
    output = capsys.readouterr().out
    assert output == "hfp-mcp commit " + "a" * 12 + " dirty [installed]\n"
    assert "9.9.9" not in output


def test_host_legacy_record_uses_recorded_commit_without_current_checkout(status_installation, monkeypatch):
    repo, environment, _, _ = status_installation
    save_install_identity(environment, git_commit="b" * 40, git_dirty=False)
    helpers = cli._identity_helpers()
    monkeypatch.setattr(cli, "_identity_helpers", lambda: {**helpers,
        "source_identity": lambda *a: pytest.fail("legacy installed record consulted source HEAD")})
    text = cli.version_text(repo)
    assert "b" * 7 in text and "[installed]" in text


@pytest.mark.parametrize("nested", [
    {"format": 1, "version": "0.1.2.dev0", "commit": None, "dirty": None, "source": "unknown"},
    {"format": 2, "version": "9.9.9", "commit": "a" * 40, "dirty": False},
    {"commit": "a" * 40, "dirty": False},
    "malformed",
])
def test_nested_identity_never_borrows_legacy_commit(status_installation, nested):
    repo, environment, _, _ = status_installation
    save_install_identity(environment, package_version="9.9.9", git_commit="f" * 40, git_dirty=False,
                          build_identity=nested)
    text = cli.version_text(repo)
    assert "commit unknown" in text and "f" * 12 not in text and "a" * 12 not in text
    assert "9.9.9" not in text
    report, code = status.collect_status(repo)
    assert code == 0
    assert report["installation"]["commit"] is None and report["installation"]["dirty"] is None


@pytest.mark.parametrize("record", [None, "malformed"])
def test_host_present_environment_never_falls_back_to_source_identity(status_installation, monkeypatch, record):
    repo, environment, _, _ = status_installation
    path = environment / "hfp-install.json"
    if record is None:
        path.unlink()
    else:
        path.write_text(record)
    helpers = cli._identity_helpers()
    monkeypatch.setattr(cli, "_identity_helpers", lambda: {**helpers,
        "source_identity": lambda *a: pytest.fail("broken installation was mislabeled as source")})
    text = cli.version_text(repo)
    assert "[installed]" in text and "commit unknown" in text


def test_host_uninstalled_source_is_explicit_and_gitless_identity_is_unknown(tmp_path, monkeypatch):
    helpers = cli._identity_helpers()
    seen = []
    def source(repo):
        seen.append(repo)
        return {"version": "0.1.2.dev0", "commit": None, "dirty": None}
    monkeypatch.setattr(cli, "_identity_helpers", lambda: {**helpers, "source_identity": source})
    text = cli.version_text(tmp_path)
    assert seen == [tmp_path]
    assert "0.1.2.dev0" in text and "commit unknown" in text and "[source checkout]" in text


@pytest.mark.parametrize("damage", ["invalid-toml-shape", "symlink-source-input"])
def test_host_source_version_survives_uninspectable_checkout(tmp_path, monkeypatch, capsys, damage):
    repo = tmp_path / "source"
    grammar = repo / "src/hfp_mcp/cli_parser.py"
    grammar.parent.mkdir(parents=True)
    grammar.write_bytes((ROOT / "src/hfp_mcp/cli_parser.py").read_bytes())
    if damage == "invalid-toml-shape":
        (repo / "pyproject.toml").write_text("[tool]\nhatch=[]\n")
    else:
        outside = tmp_path / "outside.py"
        outside.write_text("# outside the source distribution\n")
        (grammar.parent / "external.py").symlink_to(outside)
    monkeypatch.setattr(cli, "REPO", repo)
    monkeypatch.setattr(cli, "management_location", lambda *a: pytest.fail("version loaded management state"))
    with pytest.raises(SystemExit) as stopped:
        cli.main(["--version"])
    assert stopped.value.code == 0
    output = capsys.readouterr()
    assert output.out == "hfp-mcp package unknown (commit unknown) [source checkout]\n"
    assert output.err == ""


def test_status_recorded_identity_wins_over_checkout_and_runtime_package(status_installation, capsys):
    repo, environment, _, _ = status_installation
    internal_version = "0.1.2.dev1795744000+g" + "c" * 40 + ".d" + "d" * 64
    save_install_identity(environment, package_version=internal_version, build_identity={
        "format": 1, "version": internal_version, "commit": "c" * 40, "dirty": True, "source": "installed"})
    report, code = status.collect_status(repo)
    assert code == 0
    assert report["installation"]["version"] == internal_version
    assert report["installation"]["commit"] == "c" * 40 and report["installation"]["dirty"] is True
    status.render_status(report)
    output = capsys.readouterr().out
    assert "installed commit " + "c" * 12 in output and "dirty" in output
    assert internal_version not in output
    status.render_status(report, json_output=True)
    assert json.loads(capsys.readouterr().out)["installation"]["version"] == internal_version


def test_status_retains_recorded_commit_when_interpreter_is_missing(status_installation):
    repo, environment, _, _ = status_installation
    save_install_identity(environment, git_commit="d" * 40, git_dirty=False)
    (environment / "bin/python").unlink()
    report, code = status.collect_status(repo)
    assert code == 1 and report["installation"]["state"] == "broken"
    assert report["installation"]["commit"] == "d" * 40 and report["installation"]["dirty"] is False


def test_status_rejects_control_characters_and_unproven_commit_fields(status_installation, capsys):
    repo, environment, _, observations = status_installation
    save_install_identity(environment, package_version="SECRET\nversion", git_commit="SECRET\ncommit", git_dirty="yes",
                          build_identity={"version": "SECRET\nversion", "commit": "HEAD", "dirty": 1})
    observations["package"]["version"] = "SECRET\nprobe"
    report, code = status.collect_status(repo)
    assert code == 0
    assert report["installation"]["commit"] is None and report["installation"]["dirty"] is None
    assert "version" not in report["installation"]
    status.render_status(report)
    assert "SECRET" not in json.dumps(report) + capsys.readouterr().out


def test_slow_work_lookup_does_not_erase_other_observations(status_installation, monkeypatch):
    repo, _, _, observations = status_installation
    partial = {key: value for key, value in observations.items() if key != "work"}
    monkeypatch.setattr(status, "_runtime_observations", lambda *a, **kw: (partial, True))
    report, code = status.collect_status(repo)
    assert code == 1 and report["deadline_reached"] is True
    assert report["phone"]["state"] == "disconnected" and report["daemon"]["state"] == "live"
    assert report["work"]["state"] == "unknown"


def test_runtime_deadline_retains_flushed_observations_and_discards_private_stderr(monkeypatch):
    import time
    probe = """import json,sys,time
print(json.dumps({'component':'configuration','data':{'state':'valid'}}), flush=True)
print(json.dumps({'component':'daemon','data':{'state':'live'}}), flush=True)
print('SECRET',file=sys.stderr,flush=True)
time.sleep(10)
"""
    monkeypatch.setattr(status, "RUNTIME_PROBE", probe)
    before = time.monotonic()
    observations, expired = status._runtime_observations(sys.executable, 0.25)
    assert time.monotonic() - before < 1
    assert expired and observations == {"configuration": {"state": "valid"}, "daemon": {"state": "live"}}
    assert "SECRET" not in json.dumps(observations)


@pytest.mark.parametrize("suffix", ["/mcp", "/mcp/"])
def test_status_retains_phone_observation_when_last_response_keeps_streaming(status_installation, monkeypatch, tmp_path, suffix):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading
    import time
    repo, _, _, _ = status_installation
    paths = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_GET(self):
            paths.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            if self.path == "/v1/phone":
                # A socket-only timeout would reset on every received byte.
                try:
                    for _ in range(200):
                        self.wfile.write(b" ")
                        self.wfile.flush()
                        time.sleep(0.025)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                return
            value = ({"ok": True, "health": {"bluez": "profile_ready"}} if self.path == "/healthz"
                     else {"connection": {"state": "disconnected"}, "call": {"state": "idle"}})
            self.wfile.write(json.dumps(value).encode())
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.02), daemon=True)
    thread.start()
    config = tmp_path / "phone.yaml"
    config.write_text("phone: {version: 1}\n")
    env = tmp_path / "daemon.env"
    env.write_text("")
    env.chmod(0o600)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HFP_MCP_CONFIG", str(config))
    monkeypatch.setenv("HFP_MCP_ENV_FILE", str(env))
    monkeypatch.setenv("HFP_MCP_DAEMON_URL", f"http://127.0.0.1:{server.server_port}" + suffix)
    monkeypatch.setenv("HFP_MCP_BEARER_TOKEN", "synthetic-control-token-" + "x" * 40)
    monkeypatch.setattr(status.runtime, "read_installation", lambda path: (
        Path(sys.prefix), {"python_version": "test"}))
    # Restore the actual subprocess collector, rather than the fixture's fake.
    import importlib.util
    spec = importlib.util.spec_from_file_location("_bounded_status_probe", ROOT / "setup/status.py")
    actual = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(actual)
    monkeypatch.setattr(status, "_runtime_observations", actual._runtime_observations)
    try:
        before = time.monotonic()
        report, code = status.collect_status(repo, budget=2)
        assert time.monotonic() - before < 3
        assert code == 1 and report.get("deadline_reached")
        assert report["configuration"]["state"] == "valid"
        assert report["daemon"]["state"] == "live" and report["phone"]["state"] == "disconnected"
        assert report["work"]["state"] == "unknown"
        assert paths == ["/healthz", "/v1/state", "/v1/phone"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=1)
