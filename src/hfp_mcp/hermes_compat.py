"""Read-only checks for the Hermes interfaces used by the phone plugin."""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar
import importlib
import inspect
import shutil


class RunIdentityUnavailable(PermissionError):
    """An exact accessor failed, rather than reporting no active API request."""


def _require_sync_getter(getter):
    """Inspect the call contract without reading the active execution."""
    # CPython cannot introspect ContextVar.get's optional sentinel argument.
    if isinstance(getattr(getter, "__self__", None), ContextVar) and getter.__name__ == "get":
        return
    for fn in (getter, getattr(getter, "__call__", None)):
        if inspect.iscoroutinefunction(fn) or inspect.isasyncgenfunction(fn) or inspect.isgeneratorfunction(fn):
            raise TypeError("Expected a synchronous identity getter")
    inspect.signature(getter).bind()


def exact_run_reader() -> Callable[[], str | None] | None:
    """Select the same exact accessor for native verification and runtime hooks.

    Only a missing accessor permits the historical direct Runs path. A broken
    accessor must never transfer authority to a fallback or an approval route.
    """
    try:
        execution = importlib.import_module("gateway.session_api_turn")
    except ModuleNotFoundError as exc:
        if exc.name in ("gateway", "gateway.session_api_turn"):
            return None
        raise RunIdentityUnavailable("API execution identity is unavailable") from exc
    except ImportError as exc:
        raise RunIdentityUnavailable("API execution identity is unavailable") from exc

    context = None
    try:
        if hasattr(execution, "current_api_request_id"):
            getter = execution.current_api_request_id
        elif hasattr(execution, "current_api_run_id"):
            getter = execution.current_api_run_id
            context = execution.api_execution.get
            _require_sync_getter(context)
        else:
            return None
        _require_sync_getter(getter)
    except (AttributeError, TypeError, ValueError) as exc:
        raise RunIdentityUnavailable("Invalid API execution identity accessor") from exc

    def read():
        try:
            if context is not None and context() is None:
                return None
            value = getter()
        except Exception as exc:
            raise RunIdentityUnavailable("API execution identity is unavailable") from exc
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise RunIdentityUnavailable("API execution has malformed admitted run identity")
        return value

    return read


def run_identity_readiness() -> dict:
    """Check accessor availability without starting or observing an execution."""
    try:
        available = exact_run_reader() is not None
    except RunIdentityUnavailable:
        available = False
    return {
        "available": available,
        "missing": [] if available else ["gateway.session_api_turn.current_api_request_id"],
    }


def current_run_id() -> str:
    """Read execution identity, never the latest run for a conversation route."""
    reader = exact_run_reader()
    if reader is None:
        # Older direct Runs execution used its run ID as the approval key.
        from tools.approval_context import get_current_session_key
        return get_current_session_key()
    identity = reader()
    if identity is None:
        raise PermissionError("API execution has no admitted run identity")
    return identity


def gateway_destination() -> dict:
    """Resolve Hermes's default home, without inheriting the phone/API origin."""
    try:
        from cron.scheduler_delivery import _resolve_delivery_target, cron_delivery_targets
        target = _resolve_delivery_target({'deliver': 'origin', 'origin': None})
        eligible = {t['id'] for t in cron_delivery_targets() if t.get('home_target_set')}
        if not target or target.get('platform') not in eligible:
            raise ValueError('Hermes has no available default gateway home destination')
        platform, chat = target['platform'], str(target['chat_id'])
        thread = target.get('thread_id')
        return {'platform': platform, 'chat_id': chat,
                'thread_id': str(thread) if thread is not None else None,
                'deliver': platform + ':' + chat + (':' + str(thread) if thread is not None else '')}
    except (ImportError, AttributeError) as exc:
        raise RuntimeError('Hermes gateway destination resolution is unavailable; upgrade Hermes') from exc


def validate_gateway_destination(destination: dict) -> None:
    """Check transport availability without changing a pinned recipient."""
    from cron.scheduler_delivery import cron_delivery_targets
    if not any(t['id'] == destination['platform'] for t in cron_delivery_targets()):
        raise ValueError('The scheduled Hermes gateway is no longer configured or enabled')


# Historical test references only. Runtime eligibility follows the native API.
TESTED_HERMES_COMMITS = (
    "c925e8bbc4db34232dd8ecbe2dd31b70af6b33c0",
    "02b10d6ae4e49dca0e5063824a85240d8abe0c9b",
)
TESTED_HERMES_COMMIT = TESTED_HERMES_COMMITS[-1]
REQUIRED_RUN_FEATURES = frozenset(
    {
        "run_submission",
        "run_events_sse",
        "run_stop",
        "run_status",
        "run_approval_response",
    }
)
def require_plugin_context(ctx):
    missing = [
        name
        for name in ("register_platform_handler", "register_hook", "register_tool")
        if not callable(getattr(ctx, name, None))
    ]
    if missing or not hasattr(ctx, "profile_name"):
        raise RuntimeError(
            "Incompatible Hermes plugin API; install the revision in docs/compatibility.md"
        )


def native_readiness(adapter=None) -> dict:
    """Inspect the current storage contracts without opening any profile store."""
    missing = []
    surfaces = (
        ("persistence_assembly", None,
         ("profile_scope", "open_persistence", "open_persistence_reader", "store_exists")),
        ("persistence.conversation.sessions", "SessionRepository", ("create", "get", "delete")),
        ("persistence.conversation.sessions", None, ("NewSession",)),
        ("persistence.conversation.messages", "MessageRepository", ("read_conversation",)),
        ("persistence.conversation.messages", "ConversationMessage", ("as_openai_message",)),
        ("persistence.conversation.lineage", "LineageRepository",
         ("resolve_resume_target", "chain")),
        ("session_retention", None, ("after_sessions_removed",)),
        ("gateway.session_ingress_media", None, ("native_inputs_root",)),
    )
    for module_name, owner, methods in surfaces:
        label = f"{module_name}.{owner}" if owner else module_name
        try:
            surface = importlib.import_module(module_name)
            if owner:
                surface = getattr(surface, owner)
        except (ImportError, AttributeError):
            missing.append(label)
            continue
        missing.extend(
            f"{label}.{name}" for name in methods
            if not callable(getattr(surface, name, None))
        )
    session_ok = not missing
    adapter_ok = adapter is not None and callable(
        getattr(adapter, "_profile_scope", None)
    )
    compact_ok = False
    if session_ok and adapter_ok and callable(getattr(adapter, "_create_agent", None)):
        try:
            agent = importlib.import_module("run_agent").AIAgent
            manual = importlib.import_module("agent.conversation_compression_manual")
            compression = importlib.import_module("agent.conversation_compression")
            compact_ok = all(
                callable(getattr(agent, name, None))
                for name in ("_compress_context", "close")
            ) and all(callable(getattr(manual, name, None))
                      for name in ("CompressRequest", "compress_now")) and callable(
                getattr(compression, "finalize_context_engine_compression_notification", None))
        except (ImportError, AttributeError):
            pass
    return {
        "sessions": session_ok and adapter_ok,
        "compaction": compact_ok,
        "missing": missing + ([] if adapter_ok else ["profile adapter"]),
    }


def speech_readiness() -> dict:
    """Inspect local shims only: no synthesis, model downloads, or credential refresh."""
    result = {
        "ffmpeg": bool(shutil.which("ffmpeg")),
        "transcription": False,
        "tts": False,
        "provider_validation": "not_performed",
    }
    for key, module, function in (
        ("transcription", "tools.transcription_tools", "transcribe_audio"),
        ("tts", "tools.tts_tool", "text_to_speech_tool"),
    ):
        try:
            result[key] = callable(
                getattr(importlib.import_module(module), function, None)
            )
        except (ImportError, AttributeError):
            pass
    return result


def memory_readiness(adapter=None) -> bool:
    """Inspect the tools-disabled auxiliary path; never invoke a provider."""
    if adapter is None or not callable(getattr(adapter, "_profile_scope", None)):
        return False
    try:
        return callable(getattr(importlib.import_module("agent.auxiliary_client"), "async_call_llm", None))
    except (ImportError, AttributeError):
        return False
