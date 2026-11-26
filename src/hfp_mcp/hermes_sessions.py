"""Phone conversations over Hermes's profile-scoped persistence contracts."""
from __future__ import annotations

from contextlib import contextmanager
import time


class NativeSessionBusy(RuntimeError):
    """Hermes refused deletion while native work remains live or unresolved."""


@contextmanager
def native_db(store, *, read_only=False):
    """Lend a typed persistence handle for the caller store's own profile.

    Readers never create or migrate a store. Bind the home as well as the
    storage scope so Hermes's media and post-delete services use that profile.
    """
    from hermes_constants import set_hermes_home_override, reset_hermes_home_override
    from persistence_assembly import (
        open_persistence, open_persistence_reader, profile_scope,
    )

    home = store.path.parent.parent
    token = set_hermes_home_override(home)
    try:
        scope = profile_scope(home=home)
        handle = (open_persistence_reader(scope.profile_dir) if read_only
                  else open_persistence(scope))
        with handle as db:
            yield db
    finally:
        reset_hermes_home_override(token)


def managed_root(store, session_id):
    if store.managed(session_id):
        return session_id
    from persistence_assembly import profile_scope, store_exists

    if not store_exists(profile_scope(home=store.path.parent.parent)):
        return None
    with native_db(store, read_only=True) as db:
        # Classification must cover every native descendant, including forks
        # and delegates, so those sessions retain the phone authorization hooks.
        # The run binding still independently grants execution authority.
        seen = set()
        while session_id and session_id not in seen:
            seen.add(session_id)
            row = db.sessions.get(session_id)
            if row is None:
                return None
            session_id = row.parent_session_id
            if session_id and store.managed(session_id):
                return session_id
    return None


def _managed_profile(store, root, profile=None):
    managed = store.managed(root)
    if not managed or (profile is not None and managed['profile'] != profile):
        raise PermissionError("native conversation is not managed by this profile")
    return managed


def create(store, root, profile):
    managed = _managed_profile(store, root, profile)
    if not managed['active']:
        raise PermissionError("native conversation is retired")
    return _create_native(store, root, profile)


def create_followup(workflows, callback_id, attempt_id):
    """Create only the decision session of a currently authorized saved attempt.

    Follow-ups belong to the workflow ledger rather than managed call sessions.
    A session-name prefix conveys no authority to create one.
    """
    with workflows.store.lock:
        row = workflows.store.get(callback_id)
        workflows.authorize(row)
        attempt = next((a for a in row['attempts'] if a['id'] == attempt_id), None)
        if (attempt is None or attempt['status'] != 'deciding'
                or not attempt.get('decision_deadline')
                or time.time() >= attempt['decision_deadline']
                or not isinstance(attempt.get('decision_session'), str)
                or not attempt['decision_session']):
            raise PermissionError("follow-up attempt is not authorized to create a session")
        return _create_native(workflows.bridge.store, attempt['decision_session'], row['profile'])


def _create_native(store, root, profile):
    from persistence.conversation.sessions import NewSession

    with native_db(store) as db:
        if db.scope.name != profile:
            raise PermissionError("native conversation belongs to another profile")
        if db.sessions.get(root) is None:
            db.sessions.create(NewSession(root, "api_server", profile_name=profile))
        return db.lineage.resolve_resume_target(root)


def lineage(db, root):
    """Return the verified compression chain, newest segment first."""
    chain = db.lineage.chain(root)
    if not chain or chain[0] != root or len(chain) != len(set(chain)):
        raise PermissionError("invalid native compression lineage")
    return list(reversed(chain))


def remove(store, root):
    _managed_profile(store, root)
    from persistence import AuthorityRefusal, SessionWriteGuarded
    from gateway.session_ingress_media import native_inputs_root
    from session_retention import after_sessions_removed

    with native_db(store) as db:
        # Hermes owns the atomic cascade, retirement and live-work guards.
        # Iterating and deleting individual rows could partially delete a chain.
        try:
            removed = db.sessions.delete(
                root, refuse_guarded=True, include_compression_chain=True,
                media_root=str(native_inputs_root()),
            )
        except (AuthorityRefusal, SessionWriteGuarded) as exc:
            # UnknownExecution is an AuthorityRefusal too. Keep native details
            # in the cause and give the HTTP boundary a portable safe refusal.
            raise NativeSessionBusy(
                "Native work is still active or unresolved; wait for it to settle before deleting."
            ) from exc
        after_sessions_removed(
            db, db.scope.profile_dir, removed, reason="delete", primary=root,
            sessions_dir=db.scope.profile_dir / 'sessions',
        )


def _conversation(db, session_id):
    return [row.as_openai_message() for row in db.messages.read_conversation(session_id)]


def compact(store, root, adapter, profile):
    from .hermes_compat import native_readiness

    _managed_profile(store, root, profile)
    if not native_readiness(adapter)['compaction']:
        return {'status': 'error', 'message': 'Native compaction is unavailable in this Hermes runtime; see docs/compatibility.md.'}
    from agent.conversation_compression_manual import CompressRequest, compress_now
    from agent.conversation_compression import finalize_context_engine_compression_notification

    with adapter._profile_scope(profile), native_db(store) as db:
        if db.scope.name != profile:
            raise PermissionError("native conversation belongs to another profile")
        if db.sessions.get(root) is None:
            raise ValueError("native conversation is unavailable")
        tip = db.lineage.resolve_resume_target(root)
        messages = _conversation(db, tip)
        if len(messages) < 4:
            return {"status": "ok", "message": "Hermes has too little task history to compact.", "session_id": tip}
        agent = adapter._create_agent(session_id=tip)
        agent._end_session_on_close = False
        try:
            if getattr(agent, "api_mode", None) == "codex_app_server":
                return {"status": "error", "message": "This runtime keeps compaction in its live native thread; temporary-agent compaction is unavailable."}
            # The transcript was loaded from the typed replay projection and is
            # already durable. Hermes's shared manual compressor owns leases,
            # guarded publication, cooldowns and prepared-summary cleanup.
            agent._persist_user_message_idx = len(messages)
            result = compress_now(agent, messages, CompressRequest())
            durable_tip = db.lineage.resolve_resume_target(root)
            changed = result.committed and (
                durable_tip != tip or _conversation(db, durable_tip) != messages)
            finalize_context_engine_compression_notification(agent, committed=changed)
            return {"status": "ok", "session_id": durable_tip,
                    "message": "Hermes task context compacted; phone dialogue is retained." if changed else
                    "Native compaction made no change. Phone dialogue is retained."}
        finally:
            agent.close()
