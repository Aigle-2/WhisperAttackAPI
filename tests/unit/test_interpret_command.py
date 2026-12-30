"""Unit tests for the language-model fallback use case (ADR-0013)."""

from __future__ import annotations

from datetime import datetime, timedelta

from vaivox.application.interpret_command import InterpretCommand
from vaivox.application.ports import LanguageModelError, StatusLevel
from vaivox.domain.commands.interpretation import StaticCommand
from vaivox.domain.commands.languages import LANGUAGES

COMMANDS = [
    StaticCommand("Place the Wheelchocks"),
    StaticCommand("Remove the Wheelchocks"),
    StaticCommand("[Go to; Divert to] [Flight plan 1; Flight plan 2] waypoint [1..9]"),
]


class FakeModel:
    """Answers with the id of a given label, or raises."""

    name = "fake/model"

    def __init__(self, label=None, error=None):
        self._label = label
        self._error = error
        self.prompts = []

    def choose(self, system, user, choices):
        self.prompts.append((system, user, tuple(choices)))
        if self._error is not None:
            raise self._error
        for line in user.splitlines():
            identifier, _, label = line.partition(": ")
            if label == self._label:
                return identifier
        return "NONE"


class TickingClock:
    def __init__(self):
        self._now = datetime(2026, 1, 1)

    def now(self):
        self._now += timedelta(milliseconds=500)
        return self._now


class FakeReporter:
    def __init__(self):
        self.lines = []

    def report(self, message, level=StatusLevel.INFO):
        self.lines.append((message, level))


def _interpreter(model, commands=COMMANDS, languages=()):
    def get_model():
        if isinstance(model, Exception):
            raise model
        return model

    reporter = FakeReporter()
    use_case = InterpretCommand(
        get_model,
        lambda: commands,
        lambda: None,
        TickingClock(),
        reporter,
        get_languages=lambda: languages,
    )
    return use_case, reporter


def test_the_chosen_command_is_returned_and_recorded():
    model = FakeModel("Place the Wheelchocks")
    use_case, reporter = _interpreter(model)

    interpretation = use_case.execute("plates wheel chocks")

    assert interpretation.command == "Place the Wheelchocks"
    assert interpretation.summary.decision == "chosen"
    assert interpretation.summary.model == "fake/model"
    assert interpretation.summary.duration_ms == 500
    assert reporter.lines[-1][1] is StatusLevel.SUCCESS
    _system, user, choices = model.prompts[0]
    assert '"plates wheel chocks"' in user
    assert choices[-1] == "NONE"


def test_a_chosen_pattern_dispatches_its_full_command():
    use_case, _ = _interpreter(FakeModel("Go to waypoint 4"))
    assert use_case.execute("switch waypoint 4").command == "Go to Flight plan 1 waypoint 4"


def test_no_clear_command_returns_none_as_command():
    use_case, _ = _interpreter(FakeModel())
    interpretation = use_case.execute("nice weather today")
    assert interpretation.command is None
    assert interpretation.summary.decision == "none"


def test_a_choice_that_ignores_a_negation_is_refused():
    use_case, reporter = _interpreter(FakeModel("Remove the Wheelchocks"))
    interpretation = use_case.execute("don't remove the wheel chocks")
    assert interpretation.command is None
    assert interpretation.summary.decision == "rejected"
    assert interpretation.summary.command == "Remove the Wheelchocks"
    assert reporter.lines[-1][1] is StatusLevel.WARNING


def test_a_late_answer_is_dropped():
    use_case, reporter = _interpreter(FakeModel("Place the Wheelchocks"))
    interpretation = use_case.execute("place wheel chocks", still_wanted=lambda: False)
    assert interpretation.command is None
    assert interpretation.summary.decision == "superseded"
    assert "spoke again" in reporter.lines[-1][0]


def test_a_failing_model_is_reported_and_fires_nothing():
    use_case, reporter = _interpreter(FakeModel(error=LanguageModelError("HTTP 401: bad key")))
    interpretation = use_case.execute("place wheel chocks")
    assert interpretation.command is None
    assert interpretation.summary.decision == "error"
    assert interpretation.summary.error == "HTTP 401: bad key"
    assert "HTTP 401" in reporter.lines[-1][0]


def test_accepts_only_when_the_feature_is_on_and_the_text_is_a_sentence():
    assert _interpreter(FakeModel())[0].accepts("place wheel chocks")
    assert not _interpreter(FakeModel())[0].accepts("chocks")
    assert not _interpreter(None)[0].accepts("place wheel chocks")


def test_unusable_settings_are_reported():
    use_case, reporter = _interpreter(LanguageModelError("set llm_model"))
    assert not use_case.accepts("place wheel chocks")
    assert "set llm_model" in reporter.lines[0][0]


def test_an_empty_vocabulary_never_reaches_the_model():
    model = FakeModel()
    use_case, _ = _interpreter(model, commands=[])
    assert use_case.execute("place wheel chocks") is None
    assert model.prompts == []


def test_a_french_request_fires_the_english_command_and_the_model_reads_the_original():
    model = FakeModel("Go to waypoint 4")
    use_case, _ = _interpreter(model, languages=(LANGUAGES["fr"],))
    assert use_case.execute("va au waypoint quatre").command == "Go to Flight plan 1 waypoint 4"
    system, user, _choices = model.prompts[0]
    assert "French" in system
    assert '"va au waypoint quatre"' in user


def test_a_french_negation_is_refused_whatever_the_model_answers():
    use_case, _ = _interpreter(FakeModel("Remove the Wheelchocks"), languages=(LANGUAGES["fr"],))
    interpretation = use_case.execute("enlève pas les wheel chocks")
    assert interpretation.command is None
    assert interpretation.summary.decision == "rejected"
