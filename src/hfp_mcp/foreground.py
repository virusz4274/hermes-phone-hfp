"""Single-use foreground authority over native, isolated Hermes conversations.

An isolated conversation is never given a successor lease. The native admission
ledger must still prove that its one original request is executing on every
LLM/tool authorization; waiting for an HTTP response alone grants nothing.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import time

from .management_gate import require_enabled

PREFIX = "hfp-fg-"


def readiness(adapter=None):
    missing = []
    for module, owner, names in (
        ("persistence_assembly", None, ("open_persistence_reader", "profile_scope")),
        ("persistence.conversation.sessions", "SessionRepository", ("get",)),
        ("persistence.authority.admissions", "AdmissionRepository", ("list",)),
    ):
        try:
            surface = importlib.import_module(module)
            if owner:
                surface = getattr(surface, owner)
            if any(not callable(getattr(surface, name, None)) for name in names):
                missing.append(module)
        except (ImportError, AttributeError):
            missing.append(module)
    if getattr(getattr(adapter, "gateway_runner", None), "session_authority", None) is None:
        missing.append("canonical session authority")
    return {"available": not missing, "missing": missing}


class ForegroundRequests:
    def __init__(self, store, profile):
        self.store, self.profile = store, profile

    def _record(self, root):
        with self.store._lock:
            row = self.store.db.execute(
                "SELECT request_key,fingerprint,run_id,parent_binding_id FROM foreground_requests WHERE root_id=?", (root,),
            ).fetchone()
        return dict(request_key=row[0], fingerprint=row[1], run_id=row[2], parent_binding_id=row[3]) if row else None

    def _known(self, session_id):
        with self.store._lock:
            row = self.store.db.execute(
                "SELECT root_id FROM foreground_members WHERE session_id=?", (session_id,),
            ).fetchone()
        return row[0] if row else None

    def _remember(self, session_id, root):
        with self.store._lock, self.store.db:
            old = self._known(session_id)
            if old is not None and old != root:
                raise PermissionError("foreground ancestry cannot be replaced")
            self.store.db.execute("INSERT OR IGNORE INTO foreground_members VALUES (?,?)", (session_id, root))

    def _parent(self, binding, parent_id):
        if not isinstance(parent_id, str) or not parent_id or parent_id.startswith(PREFIX):
            raise PermissionError("foreground execution needs its physical call binding")
        parent = self.store.binding(parent_id)
        if any(binding[key] != parent[key] for key in ("call_id", "profile", "caller_id", "policy")):
            raise PermissionError("foreground physical call binding differs")
        return parent

    def check_binding(self, root):
        binding = self.store.binding(root)
        record = self._record(root)
        if record is None:
            raise PermissionError("foreground session was not allocated")
        self._parent(binding, record["parent_binding_id"])
        if binding["profile"] != self.profile or binding["policy"].get("notes_only"):
            raise PermissionError("foreground execution is not permitted")
        return binding

    def allocate(self, root, parent_binding_id):
        if not root.startswith(PREFIX):
            raise ValueError("invalid foreground session")
        binding = self.store.binding(root)
        self._parent(binding, parent_binding_id)
        if binding["profile"] != self.profile or binding["policy"].get("notes_only"):
            raise PermissionError("foreground execution is not permitted")
        with self.store._lock, self.store.db:
            self.store.db.execute("BEGIN IMMEDIATE")
            # Serialization is enforced at both transport ends. A lost revoke
            # must not let a caller overlap a second request on the same call.
            other = self.store.db.execute(
                "SELECT 1 FROM foreground_requests f JOIN bindings b ON b.session_id=f.root_id "
                "WHERE b.call_id=? AND b.profile=? AND b.active=1 AND b.expires>?",
                (binding["call_id"], self.profile, time.time()),
            ).fetchone()
            if other:
                raise PermissionError("a foreground request already owns this call")
            self.store.db.execute("INSERT INTO foreground_requests(root_id,parent_binding_id) VALUES (?,?)", (root, parent_binding_id))
            self.store.db.execute("INSERT INTO foreground_members VALUES (?,?)", (root, root))

    def claim(self, root, key, body):
        require_enabled()
        self.check_binding(root)
        if (not isinstance(key, str) or not key or len(key) > 200
                or any(c.isspace() for c in key)
                or not isinstance(body, dict) or body.get("session_id") != root
                or set(body) - {"input", "session_id", "conversation_history"}):
            raise PermissionError("invalid isolated foreground admission")
        fingerprint = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        with self.store._lock, self.store.db:
            self.store.db.execute("BEGIN IMMEDIATE")
            record = self._record(root)
            if record is None:
                raise PermissionError("foreground session was not allocated")
            if record["request_key"] is not None and (record["request_key"] != key or record["fingerprint"] != fingerprint):
                raise PermissionError("foreground sessions admit only one immutable request")
            self.store.db.execute(
                "UPDATE foreground_requests SET request_key=?,fingerprint=? WHERE root_id=?", (key, fingerprint, root),
            )

    def admitted(self, root, run_id):
        if not isinstance(run_id, str) or not run_id or len(run_id) > 200:
            raise PermissionError("foreground native admission identity is unavailable")
        with self.store._lock, self.store.db:
            self.store.db.execute("BEGIN IMMEDIATE")
            record = self._record(root)
            if record is None or record["request_key"] is None or record["run_id"] not in (None, run_id):
                raise PermissionError("foreground admission identity cannot be replaced")
            self.store.db.execute("UPDATE foreground_requests SET run_id=? WHERE root_id=?", (run_id, root))

    def confirmed_run_id(self, root):
        """Recover only the immutable acknowledged run, never a latest-run lookup."""
        record = self._record(root)
        return record["run_id"] if record else None

    def _ancestor(self, db, session_id, *, path=None):
        if not session_id:
            raise PermissionError("native session identity is unavailable")
        seen = set()
        while session_id and session_id not in seen and len(seen) < 128:
            seen.add(session_id)
            if path is not None:
                path.append(session_id)
            if self._record(session_id) is not None:
                if db.sessions.get(session_id) is None:
                    raise PermissionError("foreground native root is unavailable")
                return session_id
            row = db.sessions.get(session_id)
            if row is None:
                raise PermissionError("native ancestry is unavailable")
            session_id = row.parent_session_id
        if session_id:
            raise PermissionError("native ancestry is cyclic or too deep")
        return None

    def root(self, session_id, **hints):
        """Classify even revoked/deleted members; hints never grant authority."""
        known = self._known(session_id)
        if known:
            return known
        if session_id.startswith(PREFIX):
            return session_id
        with self.store._lock:
            exists = self.store.db.execute("SELECT 1 FROM foreground_requests LIMIT 1").fetchone()
        if not exists:
            return None
        try:
            from .hermes_sessions import native_db
            with native_db(self.store, read_only=True) as db:
                if db.scope.name != self.profile:
                    raise PermissionError("wrong foreground profile")
                root = self._ancestor(db, session_id)
            if root:
                self._remember(session_id, root)
                return root
        except Exception:
            # An unseen UUID may be a phone descendant. Hermes catches hook
            # exceptions, so classify uncertainty explicitly and let the hook
            # return a block directive instead of falling through as an owner.
            return PREFIX + "unverified"
        for name in ("conversation_id", "parent_session_id"):
            hint = hints.get(name)
            if isinstance(hint, str) and (hint.startswith(PREFIX) or self._known(hint)):
                return self._known(hint) or hint
        return None

    def authorize(self, session_id, **hints):
        require_enabled()
        root = self.root(session_id, **hints)
        if not root:
            raise PermissionError("foreground ancestry is unavailable")
        binding = self.check_binding(root)
        record = self._record(root)
        if not record or not record["run_id"]:
            raise PermissionError("foreground native admission is unconfirmed")
        from .hermes_sessions import native_db
        with native_db(self.store, read_only=True) as db:
            path = []
            if db.scope.name != self.profile or self._ancestor(db, session_id, path=path) != root:
                raise PermissionError("foreground native ancestry is unverified")
            admitted = db.admissions.list(session_id=root, pending_only=False)
            if (len(admitted) != 1 or admitted[0].principal_id != "api"
                    or admitted[0].request_id != record["run_id"] or admitted[0].status != "started"):
                raise PermissionError("foreground native work is settled, ambiguous, or reused")
            if any(db.admissions.list(session_id=child, pending_only=False) for child in path if child != root):
                raise PermissionError("foreground descendants cannot admit independent work")
        self._remember(session_id, root)
        return {**binding, "binding_id": root, "foreground_root": root, "run_id": record["run_id"]}
