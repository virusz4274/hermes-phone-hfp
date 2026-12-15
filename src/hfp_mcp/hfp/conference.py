"""HFP three-way call control with conservative, observable outcomes."""

from __future__ import annotations

import asyncio
import logging
import re

from ..config import AT_DIAL_TIMEOUT_SECONDS
from ..state import CallState, ConnectionState, HFPState
from .protocol import ATProtocolError, CallDirection, CLCCStatus, CMD_ATD
from .session import ATCommandError, ATCommandTimeout, ATEventDispatcher

log = logging.getLogger(__name__)


class ConferenceController:
    """Add one trusted, pre-normalized number to the current physical call.

    The caller serializes this operation with other call control operations.
    Results distinguish definite failures from AT or call-state ambiguity: an
    uncertain result must never be retried automatically.
    """

    def __init__(self, state: HFPState, dispatcher: ATEventDispatcher) -> None:
        self._state = state
        self._dispatcher = dispatcher
        self._monitor_task: asyncio.Task | None = None
        self._operation_identity: tuple[int, int, str | None] | None = None
        self._merged_confirmed = False

    def _current(self, identity: tuple[int, int, str | None]) -> bool:
        with self._state._lock:
            return (self._state.connection_state == ConnectionState.CONNECTED
                    and self._state.connection_generation == identity[0]
                    and self._state.call_generation == identity[1]
                    and self._state.call_id == identity[2]
                    and self._state.call_state == CallState.ACTIVE)

    def _same_call(self, identity: tuple[int, int, str | None]) -> bool:
        with self._state._lock:
            return (self._state.connection_state == ConnectionState.CONNECTED
                    and self._state.connection_generation == identity[0]
                    and self._state.call_generation == identity[1]
                    and self._state.call_id == identity[2]
                    and self._state.call_state in {CallState.ACTIVE, CallState.ENDING})

    async def add_participant(self, number: str, timeout: float = 30.0) -> dict:
        if not re.fullmatch(r"\+?[0-9]+", number or "") or timeout <= 0:
            return {"ok": False, "status": "failed", "error": "Invalid conference destination or timeout"}
        with self._state._lock:
            identity = (self._state.connection_generation, self._state.call_generation, self._state.call_id)
            phase = self._state.conference_phase
            operations = self._state.chld_operations
        if not self._current(identity) or not identity[2]:
            return {"ok": False, "status": "failed", "error": "An active call is required"}
        if phase != "idle":
            return {"ok": False, "status": "uncertain", "error": "A conference is already active or unresolved"}
        if "3" not in operations:
            return {"ok": False, "status": "unsupported", "error": "Phone does not advertise conference merge"}
        try:
            calls = await self._dispatcher.query_current_calls(timeout=3.0, guard=lambda: self._current(identity))
        except (ATCommandError, ATProtocolError) as exc:
            return {"ok": False, "status": "unsupported", "error": f"Cannot inspect existing call: {exc}"}
        if not self._current(identity) or len(calls) != 1 or calls[0].status != CLCCStatus.ACTIVE or calls[0].multiparty:
            return {"ok": False, "status": "failed", "error": "Expected exactly one active call"}
        original = calls[0].index
        self._operation_identity = identity
        self._merged_confirmed = False
        with self._state._lock:
            self._state.conference_original_index = original
            self._state.conference_origin = "managed"
            self._state.conference_termination_reason = None
        self._state.set_conference_phase("dialing")
        sent = False
        try:
            # ATD on an established HFP call causes the AG to hold the original.
            sent = True
            await self._dispatcher.broker.execute(
                CMD_ATD.format(number=number), timeout=min(timeout, AT_DIAL_TIMEOUT_SECONDS),
                guard=lambda: self._current(identity),
            )
            deadline = asyncio.get_running_loop().time() + timeout
            seen_second = False
            while self._current(identity) and asyncio.get_running_loop().time() < deadline:
                calls = await self._dispatcher.query_current_calls(timeout=3.0, guard=lambda: self._current(identity))
                original_call = next((c for c in calls if c.index == original), None)
                others = [c for c in calls if c.index != original]
                seen_second |= bool(others)
                if original_call is None or len(others) > 1:
                    return self._uncertain("Call legs changed unexpectedly")
                if others:
                    if others[0].direction != CallDirection.OUTGOING:
                        return self._uncertain("An unexpected incoming call appeared during escalation")
                    with self._state._lock:
                        previous = self._state.conference_added_index
                    if previous is not None and previous != others[0].index:
                        return self._uncertain("The added call leg changed unexpectedly")
                    with self._state._lock:
                        self._state.conference_added_index = others[0].index
                if (len(others) == 1 and original_call.multiparty and others[0].multiparty
                        and original_call.status == others[0].status == CLCCStatus.ACTIVE):
                    return self._active()
                if len(others) == 1 and original_call.status == CLCCStatus.HELD and others[0].status == CLCCStatus.ACTIVE:
                    self._state.set_conference_phase("merging")
                    await self._dispatcher.broker.execute("AT+CHLD=3\r", timeout=5.0, guard=lambda: self._current(identity))
                    # A successful terminal is not evidence that the carrier merged.
                    while self._current(identity) and asyncio.get_running_loop().time() < deadline:
                        calls = await self._dispatcher.query_current_calls(timeout=3.0, guard=lambda: self._current(identity))
                        original_call = next((c for c in calls if c.index == original), None)
                        others = [c for c in calls if c.index != original]
                        if (original_call and len(others) == 1 and original_call.multiparty and others[0].multiparty
                                and original_call.status == others[0].status == CLCCStatus.ACTIVE
                                and others[0].index == self._state.conference_added_index):
                            return self._active()
                        await asyncio.sleep(0.5)
                    return self._uncertain("Merge was not confirmed")
                if not others and (seen_second or self._state.conference_termination_reason):
                    return await self._restore_original(identity, original_call, operations)
                await asyncio.sleep(0.5)
            return self._uncertain("Second call outcome was not confirmed")
        except asyncio.CancelledError:
            if sent:
                self._state.set_conference_phase("uncertain")
                self._start_monitor(identity)
            raise
        except ATCommandTimeout:
            return self._uncertain("Phone command timed out; call outcome is unknown")
        except (ATCommandError, ATProtocolError) as exc:
            # Even an ERROR can race with cellular call progress. Reconcile the
            # original before considering a subsequent destination.
            try:
                calls = await self._dispatcher.query_current_calls(timeout=3.0, guard=lambda: self._current(identity))
            except (ATCommandError, ATProtocolError):
                return self._uncertain(f"Could not reconcile phone command: {exc}")
            if len(calls) == 1 and calls[0].index == original:
                return await self._restore_original(identity, calls[0], operations)
            return self._uncertain(f"Phone command outcome is unclear: {exc}")

    async def _restore_original(self, identity, original, operations) -> dict:
        with self._state._lock:
            original_index = self._state.conference_original_index
        if original_index is None or original is None or original.index != original_index:
            return self._uncertain("Original call identity could not be confirmed")
        if original and original.status == CLCCStatus.HELD and "2" in operations:
            try:
                await self._dispatcher.broker.execute("AT+CHLD=2\r", timeout=5.0, guard=lambda: self._current(identity))
                calls = await self._dispatcher.query_current_calls(timeout=3.0, guard=lambda: self._current(identity))
                original = calls[0] if len(calls) == 1 and calls[0].index == original_index else None
            except (ATCommandError, ATProtocolError):
                return self._uncertain("Could not restore the original held call")
        if (original and original.index == original_index and original.status == CLCCStatus.ACTIVE
                and not original.multiparty and self._current(identity)):
            self._state.set_conference_phase("idle")
            return {"ok": False, "status": "failed", "error": "The added party did not answer or the call failed"}
        return self._uncertain("Original call recovery could not be confirmed")

    def _active(self) -> dict:
        if self._operation_identity is None or not self._current(self._operation_identity):
            return {"ok": False, "status": "uncertain", "error": "Call changed during merge"}
        self._merged_confirmed = True
        self._state.set_conference_phase("active")
        self._start_monitor(self._identity())
        return {"ok": True, "status": "active"}

    def _uncertain(self, reason: str) -> dict:
        if self._operation_identity is not None and self._current(self._operation_identity):
            self._state.set_conference_phase("uncertain")
            self._start_monitor(self._identity())
        return {"ok": False, "status": "uncertain", "error": reason}

    def _identity(self):
        with self._state._lock:
            return (self._state.connection_generation, self._state.call_generation, self._state.call_id)

    def _start_monitor(self, identity) -> None:
        if self._monitor_task is None or self._monitor_task.done():
            self._monitor_task = asyncio.create_task(self._monitor(identity), name="hfp-conference-monitor")

    async def _monitor(self, identity) -> None:
        while self._same_call(identity) and self._state.conference_phase in {"active", "uncertain"}:
            await asyncio.sleep(1.0)
            if not self._same_call(identity):
                return
            try:
                calls = await self._dispatcher.query_current_calls(timeout=3.0, guard=lambda: self._same_call(identity))
            except (ATCommandError, ATProtocolError):
                # Continue listening in the safe state until CLCC is available.
                self._state.set_conference_phase("uncertain")
                continue
            if not calls:
                return  # Dispatcher ended the call.
            if self._state.call_state == CallState.ENDING:
                continue
            original = self._state.conference_original_index
            if self._merged_confirmed and len(calls) == 1 and calls[0].index == original and calls[0].status == CLCCStatus.ACTIVE and not calls[0].multiparty:
                self._state.set_conference_phase("idle")
                return
            if (self._merged_confirmed and len(calls) == 2
                    and all(c.multiparty and c.status == CLCCStatus.ACTIVE for c in calls)
                    and {c.index for c in calls} == {original, self._state.conference_added_index}):
                self._state.set_conference_phase("active")
            else:
                self._state.set_conference_phase("uncertain")
