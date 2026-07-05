"""Unit tests for typed dispatch: static commands vs live VAICOM F10 actions (ADR-0012)."""

from __future__ import annotations

import socket

import pytest

from vaivox.application.ports import CommandDelivery, StatusLevel
from vaivox.domain.commands.model import (
    DispatchOutcome,
    DispatchTargetKind,
    VaicomF10Action,
    VoiceAttackCommand,
)
from vaivox.domain.telemetry.model import MatchOutcome
from vaivox.infrastructure.voiceattack.dispatcher import TypedCommandDispatcher
from vaivox.infrastructure.voiceattack.sink import VoiceAttackCommandSink


class FakeCommandSink:
    def __init__(self, delivery: CommandDelivery) -> None:
        self.delivery = delivery
        self.sent: list[str] = []

    def send(self, command: str) -> CommandDelivery:
        self.sent.append(command)
        return self.delivery


def _delivered(match: MatchOutcome | None) -> CommandDelivery:
    return CommandDelivery(delivered=True, match=match)


class FakeF10Sink:
    def __init__(self, outcome: DispatchOutcome) -> None:
        self.outcome = outcome
        self.dispatched: list[VaicomF10Action] = []

    def dispatch(self, action: VaicomF10Action) -> DispatchOutcome:
        self.dispatched.append(action)
        return self.outcome


def _f10_action(action_index: int | None = 0) -> VaicomF10Action:
    return VaicomF10Action(
        identifier="Action FLEX NORTH",
        label="FLEX NORTH",
        command_id=20086,
        action_index=action_index,
    )


def _accepted_f10_outcome() -> DispatchOutcome:
    return DispatchOutcome(
        target_kind=DispatchTargetKind.VAICOM_F10_ACTION.value,
        accepted=True,
        resolved_target="Action FLEX NORTH",
        detail="DCS doAction actionIndex 0 via mission.player.actionsequence",
    )


def test_static_command_sends_its_exact_name_to_voiceattack() -> None:
    match = MatchOutcome(matched=True, resolved_command="Kobuleti tower")
    voiceattack = FakeCommandSink(_delivered(match))
    f10 = FakeF10Sink(_accepted_f10_outcome())

    result = TypedCommandDispatcher(voiceattack, f10).dispatch(VoiceAttackCommand("Kobuleti tower"))

    assert voiceattack.sent == ["Kobuleti tower"]
    assert f10.dispatched == []
    assert result.match == match
    assert result.dispatch.target_kind == DispatchTargetKind.VOICEATTACK.value
    assert result.dispatch.accepted is True


def test_static_command_with_unknown_match_keeps_parity_accepted() -> None:
    # Delivered but no readable reply (un-rebuilt plugin, fire-and-forget): the command DID
    # fire, so the dispatch stays accepted with an unknown match — parity with today.
    voiceattack = FakeCommandSink(_delivered(None))
    f10 = FakeF10Sink(_accepted_f10_outcome())

    result = TypedCommandDispatcher(voiceattack, f10).dispatch(VoiceAttackCommand("Kobuleti tower"))

    assert result.dispatch.accepted is True
    assert result.match is None


def test_static_command_undelivered_is_not_an_accepted_dispatch() -> None:
    # Task 04: VoiceAttack unreachable — the command never fired, so telemetry must not
    # record an accepted dispatch (and there is no match outcome to report).
    voiceattack = FakeCommandSink(CommandDelivery(delivered=False))
    f10 = FakeF10Sink(_accepted_f10_outcome())

    result = TypedCommandDispatcher(voiceattack, f10).dispatch(VoiceAttackCommand("Kobuleti tower"))

    assert voiceattack.sent == ["Kobuleti tower"]
    assert result.dispatch.target_kind == DispatchTargetKind.VOICEATTACK.value
    assert result.dispatch.accepted is False
    assert result.match is None
    assert "not delivered" in (result.dispatch.detail or "")


def test_dispatch_on_connection_refused_records_not_accepted() -> None:
    # End to end through the REAL sink: nothing listens on the port, so the connect is
    # refused — the dispatcher must map the failed delivery to accepted=False, while the
    # sink still surfaces the user-facing error report.
    reports: list[tuple[str, StatusLevel]] = []

    class Reporter:
        def report(self, message: str, level: StatusLevel = StatusLevel.INFO) -> None:
            reports.append((message, level))

    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    _host, dead_port = probe.getsockname()
    probe.close()

    sink = VoiceAttackCommandSink("127.0.0.1", dead_port, Reporter())
    dispatcher = TypedCommandDispatcher(sink, FakeF10Sink(_accepted_f10_outcome()))
    result = dispatcher.dispatch(VoiceAttackCommand("Kobuleti tower"))

    assert result.dispatch.accepted is False
    assert result.match is None
    assert any(level is StatusLevel.ERROR for _msg, level in reports)


def test_f10_action_routes_to_the_f10_sink_not_voiceattack() -> None:
    # F10 items are not VoiceAttack commands: they must never hit the command profile.
    voiceattack = FakeCommandSink(_delivered(MatchOutcome(matched=False)))
    f10 = FakeF10Sink(_accepted_f10_outcome())
    action = _f10_action()

    result = TypedCommandDispatcher(voiceattack, f10).dispatch(action)

    assert voiceattack.sent == []
    assert f10.dispatched == [action]
    assert result.match is None  # UDP doAction is fire-and-forget: no return channel
    assert result.dispatch.target_kind == DispatchTargetKind.VAICOM_F10_ACTION.value
    assert result.dispatch.accepted is True
    assert result.dispatch.resolved_target == "Action FLEX NORTH"


def test_f10_action_propagates_sink_rejection() -> None:
    rejected = DispatchOutcome(
        target_kind=DispatchTargetKind.VAICOM_F10_ACTION.value,
        accepted=False,
        resolved_target="Action FLEX NORTH",
        detail="no live ActionIndex available",
    )
    f10 = FakeF10Sink(rejected)

    dispatcher = TypedCommandDispatcher(FakeCommandSink(_delivered(None)), f10)
    result = dispatcher.dispatch(_f10_action(action_index=None))

    assert result.dispatch.accepted is False
    assert result.match is None


def test_unsupported_target_raises() -> None:
    dispatcher = TypedCommandDispatcher(
        FakeCommandSink(_delivered(None)), FakeF10Sink(_accepted_f10_outcome())
    )
    with pytest.raises(TypeError):
        dispatcher.dispatch("not a target")  # type: ignore[arg-type]
