"""Integration tests: when the language model may, and may not, fire a command (ADR-0013)."""

from __future__ import annotations

import pytest

from tests.integration.test_record_command_flow import (
    FakeClock,
    FakeCommandDispatcher,
    FakeCommandSink,
    FakeConfig,
    FakeKneeboardSink,
    FakeRecorder,
    FakeReporter,
    FakeSpeechToText,
    FakeSurfaceMatcher,
    FakeTelemetry,
    FakeVocabularyRepository,
)
from vaivox.application.interpret_command import InterpretCommand
from vaivox.application.record_command import SimulateUtterance, StopAndReconcile
from vaivox.domain.commands.interpretation import StaticCommand
from vaivox.domain.commands.model import CommandResolution, CommandResolutionDecision
from vaivox.domain.reconciliation.snapper import PhraseSnapper
from vaivox.domain.telemetry.model import MatchOutcome

UNKNOWN = MatchOutcome(matched=False)
FOUND = MatchOutcome(matched=True, resolved_command="Place the Wheelchocks")


class FirstChoice:
    """Always picks the best-ranked candidate, and counts how often it is asked."""

    name = "fake/first"

    def __init__(self):
        self.calls = 0

    def choose(self, system, user, choices):
        self.calls += 1
        return choices[0]


class Flow:
    def __init__(self, outcomes, resolution=None, text="Plates wheel chocks"):
        self.sink = FakeCommandSink(outcomes=outcomes)
        self.model = FirstChoice()
        self.recorder = FakeRecorder()
        self.reporter = FakeReporter()
        self.telemetry = FakeTelemetry()
        self.kneeboard = FakeKneeboardSink()
        self.pending = []
        interpreter = InterpretCommand(
            lambda: self.model,
            lambda: [StaticCommand("Place the Wheelchocks")],
            lambda: None,
            FakeClock(),
            self.reporter,
        )
        self.stop = StopAndReconcile(
            self.recorder,
            FakeSpeechToText(text),
            FakeCommandDispatcher(self.sink),
            self.kneeboard,
            FakeConfig(),
            self.reporter,
            FakeClock(),
            self.telemetry,
            FakeSurfaceMatcher(resolution),
            PhraseSnapper([]),
            FakeVocabularyRepository(),
            interpret_command=interpreter,
            run_in_background=self.pending.append,
        )
        self.simulate = SimulateUtterance(
            FakeConfig(),
            FakeSurfaceMatcher(resolution),
            PhraseSnapper([]),
            FakeCommandDispatcher(self.sink),
            self.kneeboard,
            self.telemetry,
            self.reporter,
            FakeVocabularyRepository(),
            FakeClock(),
            interpret_command=interpreter,
        )


def test_an_unknown_command_is_interpreted_after_the_push_to_talk_thread_is_free():
    flow = Flow([UNKNOWN, FOUND])
    flow.stop.execute()
    assert flow.sink.sent == ["Plates wheel chocks"]
    assert flow.model.calls == 0  # nothing waited for the model
    assert flow.telemetry.outcomes == []

    flow.pending.pop()()

    assert flow.sink.sent == ["Plates wheel chocks", "Place the Wheelchocks"]
    (outcome,) = flow.telemetry.outcomes
    assert outcome.sent_text == "Place the Wheelchocks"
    assert outcome.match == FOUND
    assert outcome.interpretation.decision == "chosen"


@pytest.mark.parametrize("reply", [FOUND, None])
def test_the_model_is_not_asked_unless_voiceattack_says_it_has_no_command(reply):
    # ``None``: no reply, so the command may have fired. A second one could double it.
    flow = Flow([reply])
    flow.stop.execute()
    assert flow.pending == []
    assert flow.sink.sent == ["Plates wheel chocks"]
    assert flow.telemetry.outcomes[0].interpretation is None


def test_speaking_again_drops_the_late_answer():
    flow = Flow([UNKNOWN, UNKNOWN])
    flow.stop.execute()
    flow.recorder.start()

    flow.pending.pop()()

    assert flow.sink.sent == ["Plates wheel chocks"]
    assert flow.telemetry.outcomes[0].interpretation.decision == "superseded"


def test_a_finished_newer_utterance_also_drops_the_late_answer():
    flow = Flow([UNKNOWN, UNKNOWN, FOUND])
    flow.stop.execute()
    flow.recorder.start()
    flow.stop.execute()

    flow.pending[0]()
    flow.pending[1]()

    assert flow.sink.sent == ["Plates wheel chocks"] * 2 + ["Place the Wheelchocks"]


def test_a_rejected_mission_action_never_reaches_the_model():
    flow = Flow([], resolution=CommandResolution(CommandResolutionDecision.REJECTED))
    flow.stop.execute()
    assert flow.pending == []
    assert flow.sink.sent == []


def test_a_kneeboard_note_never_reaches_the_model():
    flow = Flow([], text="Note place wheel chocks")
    flow.stop.execute()
    assert flow.pending == []
    assert flow.model.calls == 0
    assert flow.kneeboard.sent


def test_simulate_waits_and_returns_the_final_outcome():
    flow = Flow([UNKNOWN, FOUND])
    outcome = flow.simulate.execute("Plates wheel chocks")
    assert outcome.sent_text == "Place the Wheelchocks"
    assert outcome.match == FOUND
