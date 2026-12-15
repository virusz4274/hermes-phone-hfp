"""Three-way control retains the original identity and proves each transition."""

import asyncio

import pytest

from hfp_mcp.hfp.conference import ConferenceController
from hfp_mcp.hfp.protocol import CLCCStatus, CallDirection, CLCCEntry
from hfp_mcp.hfp.session import ATCommandTimeout, ATEventDispatcher
from hfp_mcp.state import CallState, ConnectionState, HFPState


def leg(index, status, *, multiparty=False, number=None):
    return CLCCEntry(index, CallDirection.INCOMING if index == 1 else CallDirection.OUTGOING,
                     status, 0, multiparty, number)


class Phone:
    def __init__(self, snapshots, *, timeout_dial=False):
        self.snapshots = list(snapshots)
        self.broker = self
        self.commands = []
        self.timeout_dial = timeout_dial

    async def query_current_calls(self, timeout=None, *, guard=None):
        assert guard is None or guard()
        if len(self.snapshots) > 1:
            return self.snapshots.pop(0)
        return self.snapshots[0]

    async def execute(self, command, **kwargs):
        assert kwargs['guard']()
        self.commands.append(command)
        if command.startswith('ATD') and self.timeout_dial:
            raise ATCommandTimeout(command, 'timeout')


def state():
    s = HFPState(connection_state=ConnectionState.CONNECTED, chld_operations=frozenset({'2', '3'}))
    s.set_call_state(CallState.ACTIVE, direction='incoming')
    s.set_remote_identity('+14155550001', source='clip', direction='incoming', caller_role='guest')
    return s


async def stop_monitor(controller):
    task = controller._monitor_task
    if task is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_conference_dials_then_merges_and_requires_multiparty_confirmation():
    s = state()
    call_id = s.call_id
    phone = Phone([
        (leg(1, CLCCStatus.ACTIVE),),
        (leg(1, CLCCStatus.HELD), leg(2, CLCCStatus.ACTIVE)),
        (leg(1, CLCCStatus.ACTIVE, multiparty=True), leg(2, CLCCStatus.ACTIVE, multiparty=True)),
    ])
    controller = ConferenceController(s, phone)
    try:
        result = await controller.add_participant('+14155550002')
        assert result == {'ok': True, 'status': 'active'}
        assert phone.commands == ['ATD+14155550002;\r', 'AT+CHLD=3\r']
        assert s.conference_phase == 'active'
        assert s.call_id == call_id and s.remote_number == '+14155550001'
    finally:
        await stop_monitor(controller)


@pytest.mark.asyncio
async def test_dial_timeout_is_uncertain_and_never_sends_second_dial():
    s = state()
    phone = Phone([(leg(1, CLCCStatus.ACTIVE),)], timeout_dial=True)
    controller = ConferenceController(s, phone)
    try:
        result = await controller.add_participant('+14155550002')
        assert result['status'] == 'uncertain'
        assert s.conference_phase == 'uncertain'
        assert phone.commands == ['ATD+14155550002;\r']
    finally:
        await stop_monitor(controller)


@pytest.mark.asyncio
async def test_merge_requires_advertised_support():
    s = state()
    s.chld_operations = frozenset({'2'})
    phone = Phone([])
    result = await ConferenceController(s, phone).add_participant('+14155550002')
    assert result['status'] == 'unsupported'
    assert not phone.commands


def test_second_leg_indicators_and_clcc_cannot_replace_caller_identity():
    s = state()
    s.indicators = {'call': [1, 1], 'callsetup': [2, 0]}
    d = ATEventDispatcher(s)
    d._call_info = d._call_info.__class__(generation=1, direction=CallDirection.INCOMING, number='+14155550001', was_active=True)
    s.conference_original_index = 1
    s.set_conference_phase('dialing')
    d._handle_ciev('2,2')
    d._handle_urc('NO CARRIER', '')
    d.apply_clcc_entries((leg(1, CLCCStatus.HELD), leg(2, CLCCStatus.ACTIVE, number='+14155550002')))
    assert s.call_state == CallState.ACTIVE
    assert s.remote_number == '+14155550001' and s.caller_role == 'guest'
    assert d.call_info.number == '+14155550001'
    assert s.conference_termination_reason == 'no_carrier'


@pytest.mark.asyncio
async def test_departure_returns_to_ordinary_call_only_for_confirmed_original():
    s = state()
    phone = Phone([(leg(1, CLCCStatus.ACTIVE),)])
    controller = ConferenceController(s, phone)
    controller._operation_identity = controller._identity()
    controller._merged_confirmed = True
    s.conference_original_index = 1
    s.set_conference_phase('active')
    controller._start_monitor(controller._identity())
    await asyncio.wait_for(controller._monitor_task, 2.0)
    assert s.conference_phase == 'idle'
    assert s.remote_number == '+14155550001'


@pytest.mark.asyncio
async def test_missing_original_remains_uncertain_and_keeps_identity():
    s = state()
    phone = Phone([(leg(2, CLCCStatus.ACTIVE),)])
    controller = ConferenceController(s, phone)
    controller._operation_identity = controller._identity()
    controller._merged_confirmed = True
    s.conference_original_index = 1
    s.set_conference_phase('active')
    controller._start_monitor(controller._identity())
    try:
        await asyncio.sleep(1.1)
        assert s.conference_phase == 'uncertain'
        assert s.remote_number == '+14155550001'
    finally:
        await stop_monitor(controller)


@pytest.mark.asyncio
async def test_uncertain_dial_cannot_be_cleared_just_because_original_is_alone():
    s = state()
    phone = Phone([(leg(1, CLCCStatus.ACTIVE),)])
    controller = ConferenceController(s, phone)
    controller._operation_identity = controller._identity()
    s.conference_original_index = 1
    s.set_conference_phase('uncertain')
    controller._start_monitor(controller._identity())
    try:
        await asyncio.sleep(1.1)
        assert s.conference_phase == 'uncertain'
    finally:
        await stop_monitor(controller)


@pytest.mark.asyncio
async def test_monitor_confirms_hangup_while_call_is_ending():
    s = state()
    ended = []
    dispatcher = ATEventDispatcher(s, lambda: ended.append(True))

    async def no_calls(timeout=None, *, guard=None):
        assert guard is None or guard()
        dispatcher.apply_clcc_entries(())
        return ()

    dispatcher.query_current_calls = no_calls
    controller = ConferenceController(s, dispatcher)
    controller._operation_identity = controller._identity()
    controller._merged_confirmed = True
    s.conference_original_index = 1
    s.set_conference_phase('active')
    s.set_call_state(CallState.ENDING)
    controller._start_monitor(controller._identity())
    await asyncio.wait_for(controller._monitor_task, 2.0)
    assert s.call_state == CallState.IDLE and ended == [True]


@pytest.mark.asyncio
async def test_split_topology_becomes_uncertain():
    s = state()
    phone = Phone([(leg(1, CLCCStatus.HELD), leg(2, CLCCStatus.ACTIVE))])
    controller = ConferenceController(s, phone)
    controller._operation_identity = controller._identity()
    controller._merged_confirmed = True
    s.conference_original_index = 1
    s.conference_added_index = 2
    s.set_conference_phase('active')
    controller._start_monitor(controller._identity())
    try:
        await asyncio.sleep(1.1)
        assert s.conference_phase == 'uncertain'
    finally:
        await stop_monitor(controller)


def test_unowned_setup_indicator_gates_and_preserves_original_caller():
    s = state()
    s.indicators = {'call': [1, 1], 'callsetup': [2, 0], 'callheld': [3, 0]}
    d = ATEventDispatcher(s)
    d.apply_clcc_entries((leg(1, CLCCStatus.ACTIVE, number='+14155550001'),))
    d._handle_ciev('2,2')
    assert s.call_state == CallState.ACTIVE
    assert s.conference_phase == 'uncertain' and s.conference_origin == 'external'
    assert s.conference_original_index == 1 and s.remote_number == '+14155550001'


def test_unowned_multiparty_clcc_never_relabels_original_caller():
    s = state()
    d = ATEventDispatcher(s)
    d.apply_clcc_entries((leg(1, CLCCStatus.ACTIVE, number='+14155550001'),))
    d.apply_clcc_entries((leg(1, CLCCStatus.ACTIVE, multiparty=True),
                          leg(2, CLCCStatus.ACTIVE, multiparty=True, number='+14155550002')))
    assert s.conference_phase == 'uncertain' and s.conference_origin == 'external'
    assert s.conference_original_index == 1 and s.remote_number == '+14155550001'


def test_split_indicator_immediately_gates_previously_confirmed_merge():
    s = state()
    s.indicators = {'call': [1, 1], 'callsetup': [2, 0], 'callheld': [3, 0]}
    s.conference_origin = 'managed'
    s.set_conference_phase('active')
    d = ATEventDispatcher(s)
    d._handle_ciev('3,1')
    assert s.conference_phase == 'uncertain'


@pytest.mark.asyncio
async def test_unowned_conference_recovers_only_after_original_is_verified_twice():
    s = state()
    s.indicators = {'call': [1, 1], 'callsetup': [2, 0], 'callheld': [3, 0]}
    s.conference_origin = 'external'
    s.conference_original_index = 1
    s.set_conference_phase('uncertain')
    d = ATEventDispatcher(s)
    observed = 0
    async def original_only(timeout=None, *, guard=None, apply=True):
        nonlocal observed
        assert guard is None or guard()
        observed += 1
        return (leg(1, CLCCStatus.ACTIVE),)
    d.query_current_calls = original_only
    task = asyncio.create_task(d._monitor_unowned_calls())
    try:
        await asyncio.sleep(1.1)
        assert observed == 1 and s.conference_phase == 'uncertain'
        await asyncio.sleep(1.1)
        assert observed >= 2 and s.conference_phase == 'idle'
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def test_ring_on_active_call_is_treated_as_unowned_waiting_leg():
    s = state()
    d = ATEventDispatcher(s)
    d.apply_clcc_entries((leg(1, CLCCStatus.ACTIVE, number='+14155550001'),))
    d._handle_urc('RING', '')
    assert s.call_state == CallState.ACTIVE and s.conference_phase == 'uncertain'
    assert s.conference_origin == 'external' and s.conference_original_index == 1
    assert s.remote_number == '+14155550001'


def test_ring_during_confirmed_conference_immediately_gates_audio():
    s = state()
    s.conference_origin = 'managed'
    s.set_conference_phase('active')
    d = ATEventDispatcher(s)
    d._handle_urc('RING', '')
    assert s.conference_phase == 'uncertain' and s.call_state == CallState.ACTIVE


@pytest.mark.asyncio
async def test_external_monitor_confirms_physical_hangup_while_ending():
    s = state()
    s.conference_origin = 'external'
    s.conference_original_index = 1
    s.set_conference_phase('uncertain')
    s.set_call_state(CallState.ENDING)
    ended = []
    d = ATEventDispatcher(s, lambda: ended.append(True))
    async def no_calls(timeout=None, *, guard=None, apply=True):
        assert guard is None or guard()
        return ()
    d.query_current_calls = no_calls
    task = asyncio.create_task(d._monitor_unowned_calls())
    try:
        await asyncio.sleep(1.1)
        assert s.call_state == CallState.IDLE and ended == [True]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_restoring_held_original_does_not_accept_replacement_active_leg():
    s = state()
    s.conference_original_index = 1
    s.conference_origin = 'managed'
    s.set_conference_phase('dialing')
    phone = Phone([(leg(2, CLCCStatus.ACTIVE),)])
    controller = ConferenceController(s, phone)
    controller._operation_identity = controller._identity()
    try:
        result = await controller._restore_original(
            controller._identity(), leg(1, CLCCStatus.HELD), frozenset({'2', '3'}))
        assert result['status'] == 'uncertain'
        assert s.conference_phase == 'uncertain'
        assert s.remote_number == '+14155550001'
        assert phone.commands == ['AT+CHLD=2\r']
    finally:
        await stop_monitor(controller)
