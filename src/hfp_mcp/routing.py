"""Explicit, immutable caller routing. No Hermes imports or Bluetooth ownership."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, fields
from difflib import get_close_matches
from pathlib import Path
from typing import Mapping
from urllib.parse import urlsplit

from .contracts import normalize_phone_number
from .settings import _bool, _load_yaml, _region, service_environment

_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PHONE_FIELDS = frozenset({
    "version", "default_region", "endpoints", "policies", "numbers", "blocked",
    "default", "auto_answer", "auto_reconnect", "max_phone_tasks",
    "background_task_minutes", "outbound_endpoint", "timezone", "owner_access",
    "reminders", "callbacks",
})
OUTBOUND_NOTES_POLICY = "outbound_notes"


def _mapping(value, path, allowed=None):
    if not isinstance(value, dict):
        raise ValueError(f"{path} must be a mapping")
    if allowed is not None:
        for key in value:
            if key not in allowed:
                if not isinstance(key, str) or not _ENV_NAME.fullmatch(key) or len(key) > 64:
                    raise ValueError(f"{path} contains an invalid field name")
                closest = get_close_matches(key, sorted(allowed), n=1, cutoff=0.65)
                suggestion = f"; did you mean {closest[0]}?" if closest else ""
                raise ValueError(f"{path}.{key} is an unknown field{suggestion}")
    return value


def _boolean(value, path, default=False):
    try:
        return _bool(value, default)
    except ValueError:
        raise ValueError(f"{path} must be a boolean (true/false, yes/no, on/off or 1/0)") from None


def _integer(value, path, minimum, maximum):
    if type(value) is not int and not (isinstance(value, str) and re.fullmatch(r"[+-]?[0-9]+", value.strip())):
        raise ValueError(f"{path} must be an integer between {minimum} and {maximum}")
    try:
        result = int(value)
    except ValueError:
        raise ValueError(f"{path} must be an integer between {minimum} and {maximum}") from None
    if not minimum <= result <= maximum:
        raise ValueError(f"{path} must be between {minimum} and {maximum}")
    return result


def _number(value, region, path):
    try:
        return normalize_phone_number(str(value), region)
    except ValueError:
        raise ValueError(f"{path} must be a valid phone number") from None


@dataclass(frozen=True)
class Endpoint:
    profile: str
    url: str
    token_env: str
    bridge_token_env: str

    def secret(self, bridge: bool = False) -> str:
        value = service_environment().get(
            self.bridge_token_env if bridge else self.token_env, ""
        )
        if len(value) < 32:
            raise ValueError(f"missing or short credential for profile {self.profile}")
        return value


@dataclass(frozen=True)
class Policy:
    admin: bool = False
    tools: frozenset[str] = frozenset()
    remember: bool = True
    max_minutes: int = 10
    background_tasks: bool = False
    notes_only: bool = False

    def allows(self, name: str) -> bool:
        return self.admin or name in self.tools


@dataclass(frozen=True)
class Route:
    endpoint: str
    policy: str
    voice: str = "gemini_live"
    fallback: str | None = None
    continuity: bool = False


@dataclass(frozen=True)
class RoutingConfig:
    enabled: bool = False
    region: str = "IN"
    endpoints: Mapping[str, Endpoint] = field(default_factory=dict)
    policies: Mapping[str, Policy] = field(default_factory=dict)
    numbers: Mapping[str, Route] = field(default_factory=dict)
    default: Route | None = None
    blocked: frozenset[str] = frozenset()
    auto_answer: bool = True
    auto_reconnect: bool = False
    max_phone_tasks: int = 2
    background_task_minutes: int = 30
    outbound: Route | None = None
    timezone: str = ""
    owner_access: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    reminder_delivery: str = "gateway"
    callback_retry_delays: tuple[int, ...] = (10, 30, 60)

    @classmethod
    def load(cls, path: Path | None = None) -> "RoutingConfig":
        explicit = path is not None
        env = service_environment()
        path = Path(path if explicit else env.get("HFP_MCP_CONFIG", "~/.config/hfp-mcp/config.yaml")).expanduser()
        root = _load_yaml(path, required=explicit)
        bluetooth = root.get("bluetooth")
        if not isinstance(bluetooth, dict):
            bluetooth = {}
        return cls.parse(
            root.get("phone"),
            region=env.get("HFP_DEFAULT_REGION", bluetooth.get("default_region", "IN")),
        )

    @classmethod
    def parse(cls, data: dict | None, *, region: str = "IN") -> "RoutingConfig":
        if data is None:
            return cls()
        _mapping(data, "phone", _PHONE_FIELDS)
        if type(data.get("version")) is not int or data["version"] != 1:
            raise ValueError("phone.version must be 1")
        region = _region(data.get("default_region", region), "phone.default_region")
        reminders = _mapping(data.get("reminders", {}), "phone.reminders", {"default_delivery"})
        reminder_delivery = reminders.get("default_delivery", "gateway")
        if reminder_delivery not in ("gateway", "call", "both"):
            raise ValueError("phone.reminders.default_delivery must be gateway, call or both")
        callbacks = _mapping(data.get('callbacks', {}), "phone.callbacks", {"retry_delays_minutes"})
        delays = callbacks.get('retry_delays_minutes', [10, 30, 60])
        if not isinstance(delays, list) or any(type(n) is not int or not 1 <= n <= 525600 for n in delays):
            raise ValueError('phone.callbacks.retry_delays_minutes must be a list of positive integer minutes (at most one year each)')
        endpoints = {}
        endpoint_fields = {item.name for item in fields(Endpoint)}
        for name, value in _mapping(data.get("endpoints", {}), "phone.endpoints").items():
            if not isinstance(name, str) or not _NAME.fullmatch(name):
                raise ValueError("phone.endpoints contains an invalid endpoint name")
            path = f"phone.endpoints.{name}"
            _mapping(value, path, endpoint_fields)
            for key in sorted(endpoint_fields):
                if not isinstance(value.get(key), str) or not value[key]:
                    raise ValueError(f"{path}.{key} must be nonempty text")
            endpoint = Endpoint(**value)
            try:
                url = urlsplit(endpoint.url)
                url.port
            except ValueError:
                raise ValueError(f"{path}.url must be a valid HTTP(S) URL") from None
            if (
                url.scheme not in {"http", "https"}
                or not url.hostname
                or url.username
                or url.password
                or url.query
                or url.fragment
                or any(character.isspace() for character in endpoint.url)
            ):
                raise ValueError(f"{path}.url must be an HTTP(S) URL without credentials, query or fragment")
            if url.scheme == "http" and url.hostname not in {
                "localhost",
                "127.0.0.1",
                "::1",
            }:
                raise ValueError(f"{path}.url requires loopback HTTP or HTTPS")
            if not _NAME.fullmatch(endpoint.profile):
                raise ValueError(f"{path}.profile must be a valid Hermes profile name")
            for key in ("token_env", "bridge_token_env"):
                if not _ENV_NAME.fullmatch(value[key]):
                    raise ValueError(f"{path}.{key} must be an environment variable name")
            if endpoint.token_env == endpoint.bridge_token_env:
                raise ValueError(f"{path}.token_env and bridge_token_env must name distinct credentials")
            endpoints[name] = endpoint
        policies = {}
        policy_fields = {item.name for item in fields(Policy)} - {"notes_only"}
        for name, value in _mapping(data.get("policies", {}), "phone.policies").items():
            if name == OUTBOUND_NOTES_POLICY:
                raise ValueError("phone.policies.outbound_notes is a reserved policy")
            if not isinstance(name, str) or not _NAME.fullmatch(name):
                raise ValueError("phone.policies contains an invalid policy name")
            path = f"phone.policies.{name}"
            _mapping(value, path, policy_fields)
            tools = value.get("tools", [])
            if not isinstance(tools, list) or any(
                not isinstance(t, str) or not t or "*" in t for t in tools
            ):
                raise ValueError(f"{path}.tools must be a list of exact registered tool identifiers")
            minutes = _integer(value.get("max_minutes", 10), f"{path}.max_minutes", 1, 240)
            policies[name] = Policy(
                _boolean(value.get("admin"), f"{path}.admin"),
                frozenset(tools),
                _boolean(value.get("remember"), f"{path}.remember", True),
                minutes,
                _boolean(value.get("background_tasks"), f"{path}.background_tasks"),
            )

        route_fields = {item.name for item in fields(Route)}

        def route(value, path):
            _mapping(value, path, route_fields)
            value = dict(value)
            for key in ("endpoint", "policy"):
                if not isinstance(value.get(key), str):
                    raise ValueError(f"{path}.{key} must name a defined {key}")
            value["continuity"] = _boolean(value.get("continuity"), f"{path}.continuity")
            result = Route(**value)
            if result.endpoint not in endpoints:
                raise ValueError(f"{path}.endpoint references an undefined endpoint")
            if result.policy not in policies:
                raise ValueError(f"{path}.policy references an undefined policy")
            if result.voice not in (
                "gemini_live",
                "classic",
            ):
                raise ValueError(f"{path}.voice must be gemini_live or classic")
            if result.fallback not in (None, "classic"):
                raise ValueError(f"{path}.fallback must be classic or null")
            return result

        numbers = {}
        for index, (raw, value) in enumerate(_mapping(data.get("numbers", {}), "phone.numbers").items()):
            path = f"phone.numbers[{index}]"
            number = _number(raw, region, path)
            if number in numbers:
                raise ValueError(f"{path} duplicates a normalized caller route")
            numbers[number] = route(value, path)
        blocked_values = data.get("blocked", [])
        if not isinstance(blocked_values, list):
            raise ValueError("phone.blocked must be a list of phone numbers")
        blocked = frozenset(
            _number(value, region, f"phone.blocked[{index}]") for index, value in enumerate(blocked_values)
        )
        if blocked.intersection(numbers):
            raise ValueError("phone.blocked: a number cannot be both routed and blocked")
        default = route(data["default"], "phone.default") if data.get("default") is not None else None
        if default and policies[default.policy].admin:
            raise ValueError("phone.default cannot grant admin access")
        max_tasks = _integer(data.get("max_phone_tasks", 2), "phone.max_phone_tasks", 1, 8)
        background_minutes = _integer(data.get("background_task_minutes", 30), "phone.background_task_minutes", 1, 240)
        for name, policy in policies.items():
            if policy.background_tasks and not policy.admin:
                raise ValueError(f"phone.policies.{name}.background_tasks requires an admin policy")
        # The automatic outbound route never runs a personal-profile agent.
        # It uses Gemini and the gateway's binding-scoped notes API only.
        policies[OUTBOUND_NOTES_POLICY] = Policy(
            tools=frozenset({"hfp_caller_read", "hfp_caller_update"}), notes_only=True)
        outbound_endpoint = data.get("outbound_endpoint")
        if outbound_endpoint is not None and not isinstance(outbound_endpoint, str):
            raise ValueError("phone.outbound_endpoint must name a defined endpoint")
        if outbound_endpoint is None and len(endpoints) == 1:
            outbound_endpoint = next(iter(endpoints))
        if outbound_endpoint is not None and outbound_endpoint not in endpoints:
            raise ValueError("phone.outbound_endpoint references an undefined endpoint")
        outbound = Route(outbound_endpoint, OUTBOUND_NOTES_POLICY) if outbound_endpoint else None
        from .call_memory import timezone_name
        configured_timezone = data.get("timezone", "")
        if not isinstance(configured_timezone, str):
            raise ValueError("phone.timezone must be a timezone name")
        try:
            timezone = timezone_name(configured_timezone)
        except (ValueError, KeyError):
            raise ValueError("phone.timezone must be a valid timezone name") from None
        owner_access = _mapping(data.get("owner_access", {}), "phone.owner_access")
        for source, targets in owner_access.items():
            if source not in endpoints or not isinstance(targets, list) or any(
                not isinstance(target, str) or target not in endpoints for target in targets
            ):
                raise ValueError("phone.owner_access references an undefined endpoint")
        owner_access = {source: tuple(dict.fromkeys(targets)) for source, targets in owner_access.items()}
        return cls(
            True,
            region,
            endpoints,
            policies,
            numbers,
            default,
            blocked,
            _boolean(data.get("auto_answer"), "phone.auto_answer", True),
            _boolean(data.get("auto_reconnect"), "phone.auto_reconnect"),
            max_tasks, background_minutes, outbound, timezone, owner_access, reminder_delivery, tuple(delays),
        )

    def resolve_outbound(self, number: str) -> tuple[Route | None, str]:
        """Select an owner-requested destination without granting incoming access."""
        if not isinstance(number, str):
            raise ValueError("outgoing number must be text")
        normalized = normalize_phone_number(number, self.region)
        selected, reason = self.resolve(normalized)
        if selected or reason in {"blocked", "routing_disabled"}:
            return selected, reason
        return (self.outbound, "outbound_notes") if self.outbound else (None, "outbound_endpoint_required")

    def resolve(
        self, number: str | None, *, presented: bool = True
    ) -> tuple[Route | None, str]:
        if not self.enabled:
            return None, "routing_disabled"
        normalized = None
        if number and presented:
            try:
                normalized = normalize_phone_number(number, self.region)
            except ValueError:
                pass
        if normalized in self.blocked:
            return None, "blocked"
        if normalized in self.numbers:
            return self.numbers[normalized], "number_match"
        return self.default, "default" if self.default else "unmapped"

    def explain(self, number: str | None, *, outbound: bool = False) -> dict:
        from dataclasses import asdict

        route, reason = self.resolve_outbound(number) if outbound else self.resolve(number)
        return {
            "reason": reason,
            "route": asdict(route) if route else None,
            "profile": self.endpoints[route.endpoint].profile if route else None,
        }
