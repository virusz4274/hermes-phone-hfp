import json
import re

import pytest
import yaml

from hfp_mcp import phone_cli
from hfp_mcp.routing import RoutingConfig
from hfp_mcp.settings import RuntimeConfig
from tests.test_phone_routing import routing_data


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HFP_MCP_ENV_FILE", str(tmp_path / "missing.env"))
    monkeypatch.delenv("HFP_MCP_CONFIG", raising=False)
    monkeypatch.delenv("HFP_DEFAULT_REGION", raising=False)


def replace(data, path, value):
    for key in path[:-1]:
        data = data[key]
    data[path[-1]] = value


@pytest.mark.parametrize(("path", "typo", "expected"), [
    ((), "auto_answr", "phone.auto_answr.*auto_answer"),
    (("endpoints", "owner"), "bridge_tokn_env", "phone.endpoints.owner.bridge_tokn_env.*bridge_token_env"),
    (("policies", "guest"), "max_minuts", "phone.policies.guest.max_minuts.*max_minutes"),
    (("numbers", "+919876543210"), "continuty", r"phone.numbers\[0\].continuty.*continuity"),
    (("reminders",), "default_delivry", "phone.reminders.default_delivry.*default_delivery"),
    (("callbacks",), "retry_delay_minutes", "phone.callbacks.retry_delay_minutes.*retry_delays_minutes"),
])
def test_unknown_owned_fields_fail_with_suggestion(path, typo, expected):
    data = routing_data()
    data.update(reminders={}, callbacks={})
    target = data
    for key in path:
        target = target[key]
    target[typo] = "private-value-must-not-be-reported"
    with pytest.raises(ValueError, match=expected) as error:
        RoutingConfig.parse(data)
    assert "private-value" not in str(error.value)


@pytest.mark.parametrize("path", [
    ("endpoints",), ("endpoints", "owner"), ("policies",), ("policies", "guest"),
    ("numbers",), ("numbers", "+919876543210"), ("owner_access",), ("reminders",), ("callbacks",),
])
@pytest.mark.parametrize("value", [None, [], False, "private-value"])
def test_owned_mapping_shapes_are_validated(path, value):
    data = routing_data()
    replace(data, path, value)
    with pytest.raises(ValueError, match="phone.*must be a mapping") as error:
        RoutingConfig.parse(data)
    assert "private-value" not in str(error.value)


@pytest.mark.parametrize("value", [False, [], "private-value", 1])
def test_phone_is_a_mapping_or_null(value):
    with pytest.raises(ValueError, match="phone.*mapping"):
        RoutingConfig.parse(value)


@pytest.mark.parametrize("value", [True, 1.0, "1", None])
def test_version_must_be_integer_one(value):
    with pytest.raises(ValueError, match="phone.version"):
        RoutingConfig.parse({"version": value})


def test_internal_policy_field_cannot_be_configured():
    data = routing_data()
    data["policies"]["guest"]["notes_only"] = True
    with pytest.raises(ValueError, match="phone.policies.guest.notes_only.*unknown"):
        RoutingConfig.parse(data)


@pytest.mark.parametrize("key", ["profile", "url", "token_env", "bridge_token_env"])
@pytest.mark.parametrize("value", [None, [], False, ""])
def test_endpoint_fields_require_nonempty_text(key, value):
    data = routing_data()
    data["endpoints"]["owner"][key] = value
    with pytest.raises(ValueError, match=f"phone.endpoints.owner.{key}"):
        RoutingConfig.parse(data)


def test_endpoint_required_fields_have_actionable_errors():
    data = routing_data()
    del data["endpoints"]["owner"]["bridge_token_env"]
    with pytest.raises(ValueError, match="phone.endpoints.owner.bridge_token_env"):
        RoutingConfig.parse(data)


@pytest.mark.parametrize(("path", "value"), [
    (("endpoints", "owner", "url"), "http://[private-value"),
    (("endpoints", "owner", "url"), "http://localhost:private-value"),
    (("endpoints", "owner", "token_env"), "private value"),
    (("policies", "guest", "remember"), "private-value"),
    (("policies", "guest", "max_minutes"), "private-value"),
    (("numbers", "+919876543210", "continuity"), "private-value"),
    (("numbers", "+919876543210", "voice"), ["private-value"]),
    (("numbers", "+919876543210", "endpoint"), ["private-value"]),
    (("max_phone_tasks",), "private-value"),
    (("background_task_minutes",), "private-value"),
    (("auto_answer",), "private-value"),
    (("timezone",), "private-value"),
    (("outbound_endpoint",), ["private-value"]),
])
def test_invalid_values_report_the_field_without_the_value(path, value):
    data = routing_data()
    replace(data, path, value)
    expected = "phone.numbers[0]." + path[-1] if path[0] == "numbers" else "phone." + ".".join(path)
    with pytest.raises(ValueError, match=re.escape(expected)) as error:
        RoutingConfig.parse(data)
    assert "private-value" not in str(error.value)
    assert "private value" not in str(error.value)


@pytest.mark.parametrize("value", [True, False, 1.5, 1.0, None, [], "1.5"])
@pytest.mark.parametrize("path", [("max_phone_tasks",), ("background_task_minutes",), ("policies", "guest", "max_minutes")])
def test_integer_fields_do_not_truncate_or_accept_booleans(path, value):
    data = routing_data()
    replace(data, path, value)
    with pytest.raises(ValueError, match="phone.*integer"):
        RoutingConfig.parse(data)


@pytest.mark.parametrize(("value", "expected"), [
    (True, True), (False, False), ("true", True), (" FALSE ", False),
    ("yes", True), ("no", False), ("on", True), ("off", False),
    (1, True), (0, False), ("1", True), ("0", False),
])
def test_boolean_forms_remain_supported(value, expected):
    assert RoutingConfig.parse({"version": 1, "auto_answer": value}).auto_answer is expected


def test_integer_text_and_guest_route_remain_supported():
    data = routing_data()
    data.update(max_phone_tasks=" +3 ", background_task_minutes="45",
                default={"endpoint": "owner", "policy": "guest", "voice": "classic"})
    data["policies"]["guest"]["max_minutes"] = "20"
    config = RoutingConfig.parse(data)
    assert (config.max_phone_tasks, config.background_task_minutes) == (3, 45)
    assert config.policies["guest"].max_minutes == 20
    assert config.resolve(None)[0].policy == "guest"
    assert not config.policies["guest"].admin


@pytest.mark.parametrize("value", [None, {}, "private-value"])
def test_blocked_requires_list(value):
    with pytest.raises(ValueError, match="phone.blocked.*list"):
        RoutingConfig.parse({"version": 1, "blocked": value})


@pytest.mark.parametrize("value", [{}, False, []])
def test_explicit_default_route_is_validated(value):
    with pytest.raises(ValueError, match="phone.default"):
        RoutingConfig.parse({**routing_data(), "default": value})


@pytest.mark.parametrize("value", ["ZZ", "USA", "", None, [], 42])
def test_region_is_validated_even_without_numbers(value):
    with pytest.raises(ValueError, match="phone.default_region"):
        RoutingConfig.parse({"version": 1, "default_region": value})


def test_region_precedence_is_shared_with_runtime(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    data = {"phone": {"version": 1, "default_region": "gb"}, "bluetooth": {"default_region": "au"}}
    monkeypatch.setenv("HFP_DEFAULT_REGION", "us")

    def regions():
        path.write_text(yaml.safe_dump(data))
        return RoutingConfig.load(path).region, RuntimeConfig.load(environ={
            "HFP_MCP_CONFIG": str(path), "HFP_DEFAULT_REGION": "us",
        }).default_region

    assert regions() == ("GB", "GB")
    del data["phone"]["default_region"]
    assert regions() == ("US", "US")
    monkeypatch.delenv("HFP_DEFAULT_REGION")
    assert RoutingConfig.load(path).region == "AU"
    assert RuntimeConfig.load(environ={"HFP_MCP_CONFIG": str(path)}).default_region == "AU"


def test_runtime_phone_null_is_optional_but_scalar_is_rejected(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("phone: null\n")
    assert RuntimeConfig.load(environ={"HFP_MCP_CONFIG": str(path)}).default_region == "IN"
    path.write_text("phone: private-value\n")
    with pytest.raises(ValueError, match="phone must be a mapping or null"):
        RuntimeConfig.load(environ={"HFP_MCP_CONFIG": str(path)})


def test_runtime_region_is_validated_without_phone_numbers(tmp_path):
    with pytest.raises(ValueError, match="default_region"):
        RuntimeConfig.load(environ={"HFP_MCP_CONFIG": str(tmp_path / "missing"), "HFP_DEFAULT_REGION": "ZZ"})


def test_runtime_explicit_region_override_has_precedence(tmp_path):
    config = RuntimeConfig.load(environ={"HFP_MCP_CONFIG": str(tmp_path / "missing"), "HFP_DEFAULT_REGION": "ZZ"},
                                overrides={"default_region": "gb"})
    assert config.default_region == "GB"


def test_unrelated_root_keys_and_sections_are_not_owned(tmp_path):
    path = tmp_path / "config.yaml"
    root = {"phone": routing_data(), "bluetooth": "unrelated", "other_plugin": {"private": "value"}}
    path.write_text(yaml.safe_dump(root))
    assert RoutingConfig.load(path).resolve("+919876543210")[1] == "number_match"


def test_explicit_missing_file_fails_but_optional_missing_file_disables_routing(tmp_path, monkeypatch):
    path = tmp_path / "missing.yaml"
    with pytest.raises(ValueError, match="configuration file does not exist"):
        RoutingConfig.load(path)
    assert not RoutingConfig.load().enabled
    monkeypatch.setenv("HFP_MCP_CONFIG", str(path))
    assert not RoutingConfig.load().enabled


@pytest.mark.parametrize("content", [
    "phone:\n  version: [private-value\n",
    "? [private-value]\n: value\n",
    "private-value\n",
])
def test_yaml_errors_are_safe(tmp_path, content):
    path = tmp_path / "config.yaml"
    path.write_text(content)
    with pytest.raises(ValueError) as error:
        RoutingConfig.load(path)
    assert "private-value" not in str(error.value)


@pytest.mark.parametrize("content", [
    "phone:\n  version: 1\n  auto_answr: private-value\n",
    "phone:\n  version: 1\n  auto_answer: private-value\n",
    "phone:\n  version: [private-value\n",
    "phone: private-value\n",
])
def test_route_cli_reports_validation_exit_two_without_success_or_traceback(tmp_path, capsys, content):
    path = tmp_path / "config.yaml"
    path.write_text(content)
    with pytest.raises(SystemExit) as error:
        phone_cli.main(["route", "validate", "--config", str(path)])
    assert error.value.code == 2
    output = capsys.readouterr()
    assert not output.out
    assert "error:" in output.err
    assert "Traceback" not in output.err
    assert "private-value" not in output.err


def test_route_cli_missing_explicit_config_is_exit_two(tmp_path, capsys):
    with pytest.raises(SystemExit) as error:
        phone_cli.main(["route", "validate", "--config", str(tmp_path / "missing")])
    assert error.value.code == 2
    assert "does not exist" in capsys.readouterr().err


def test_route_cli_io_failure_is_exit_one_without_traceback(monkeypatch, capsys):
    def unreadable(*args, **kwargs):
        raise PermissionError("private-value")

    monkeypatch.setattr("hfp_mcp.routing._load_yaml", unreadable)
    assert phone_cli.main(["route", "validate"]) == 1
    output = capsys.readouterr()
    assert not output.out
    assert "permissions" in output.err
    assert "private-value" not in output.err


def test_route_cli_default_missing_config_remains_optional(capsys):
    assert phone_cli.main(["route", "validate"]) == 0
    assert json.loads(capsys.readouterr().out) == {"valid": True, "enabled": False}
