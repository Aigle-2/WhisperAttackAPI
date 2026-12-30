"""Unit tests for the one-time command translation and its store (ADR-0014)."""

from __future__ import annotations

import threading

import pytest

from vaivox.application.ports import CommandTranslationStore, LanguageModelError, StatusLevel
from vaivox.application.translate_commands import BATCH_SIZE, TranslateCommands
from vaivox.domain.commands.interpretation import StaticCommand
from vaivox.domain.commands.languages import LANGUAGES
from vaivox.infrastructure.vocabulary.command_translations import (
    JsonCommandTranslationStore,
    translations_file,
)

FRENCH = LANGUAGES["fr"]


class FakeModel:
    """Translates ``X`` as ``fr X / dire X``; ``fail`` decides which calls raise."""

    name = "fake/model"

    def __init__(self, fail=lambda call: False, transform=lambda lines: lines):
        self._fail = fail
        self._transform = transform
        self._lock = threading.Lock()
        self.calls = []

    def generate(self, system, user, schema, timeout):
        with self._lock:
            self.calls.append(user)
            call = len(self.calls)
        if self._fail(call):
            raise LanguageModelError("HTTP 429: slow down")
        lines = []
        for line in user.splitlines():
            number, _, phrase = line.partition(". ")
            lines.append(f"{number}. fr {phrase} / dire {phrase}")
        return {"lines": self._transform(lines)}


class FakeReporter:
    def __init__(self):
        self.lines = []

    def report(self, message, level=StatusLevel.INFO):
        self.lines.append((message, level))


def _use_case(tmp_path, model, phrases, languages=(FRENCH,)):
    store = JsonCommandTranslationStore(str(tmp_path))
    reporter = FakeReporter()
    use_case = TranslateCommands(
        lambda: model,
        store,
        lambda: [StaticCommand(phrase) for phrase in phrases],
        lambda: languages,
        reporter,
        wait=lambda seconds: None,
    )
    return use_case, store, reporter


def test_every_command_is_translated_once_and_kept_on_disk(tmp_path):
    model = FakeModel()
    phrases = [f"Command {number}" for number in range(BATCH_SIZE * 2 + 1)]
    use_case, store, reporter = _use_case(tmp_path, model, phrases)

    use_case.execute()
    use_case.execute()

    assert len(model.calls) == 3
    assert isinstance(store, CommandTranslationStore)
    reopened = JsonCommandTranslationStore(str(tmp_path))
    assert len(reopened.load("fr")) == len(phrases)
    assert reopened.load("fr")["Command 7"] == ("fr Command 7", "dire Command 7")
    assert reporter.lines[-1] == (
        "French is ready: 61 commands translated.",
        StatusLevel.SUCCESS,
    )


def test_only_new_commands_are_sent_after_an_update(tmp_path):
    model = FakeModel()
    phrases = ["Radar On"]
    use_case, _store, _reporter = _use_case(tmp_path, model, phrases)
    use_case.execute()
    phrases.append("Radar Off")
    use_case.execute()
    assert model.calls == ["1. Radar On", "1. Radar Off"]


def test_nothing_is_sent_without_a_language_or_a_model(tmp_path):
    model = FakeModel()
    _use_case(tmp_path, model, ["Radar On"], languages=())[0].execute()
    _use_case(tmp_path, None, ["Radar On"])[0].execute()
    assert model.calls == []


def test_a_passing_error_is_retried(tmp_path):
    model = FakeModel(fail=lambda call: call == 1)
    use_case, store, _reporter = _use_case(tmp_path, model, ["Radar On"])
    use_case.execute()
    assert "Radar On" in store.load("fr")


def test_a_lasting_error_stops_keeps_the_progress_and_can_resume(tmp_path):
    model = FakeModel(fail=lambda call: call > 1)
    phrases = [f"Command {number}" for number in range(BATCH_SIZE * 20)]
    use_case, store, reporter = _use_case(tmp_path, model, phrases)

    use_case.execute()

    assert len(store.load("fr")) == BATCH_SIZE
    assert len(model.calls) < 20  # stopped early instead of failing on every batch
    message, level = reporter.lines[-1]
    assert "HTTP 429" in message
    assert level is StatusLevel.WARNING

    model._fail = lambda call: False
    use_case.execute()
    assert len(store.load("fr")) == len(phrases)


def test_misnumbered_and_missing_lines_never_shift_the_others(tmp_path):
    model = FakeModel(transform=lambda lines: ["99. nonsense", "no number", *lines[1:]])
    use_case, store, _reporter = _use_case(tmp_path, model, ["Radar Off", "Radar On"])
    use_case.execute()
    assert dict(store.load("fr")) == {"Radar On": ("fr Radar On", "dire Radar On")}


def test_a_name_kept_in_english_is_not_asked_again(tmp_path):
    model = FakeModel(transform=lambda lines: ["1. Abu Dhabi / abu dhabi"])
    use_case, store, _reporter = _use_case(tmp_path, model, ["Abu Dhabi"])
    use_case.execute()
    use_case.execute()
    assert store.load("fr")["Abu Dhabi"] == ()
    assert len(model.calls) == 1


def test_a_request_during_a_run_extends_it(tmp_path):
    phrases = ["Radar On"]
    model = FakeModel()
    use_case, store, _reporter = _use_case(tmp_path, model, phrases)
    generate = model.generate

    def generate_and_ask_again(*args):
        if "Radar Off" not in phrases:
            phrases.append("Radar Off")
            use_case.execute()  # returns at once: a run is in progress
        return generate(*args)

    model.generate = generate_and_ask_again
    use_case.execute()
    assert set(store.load("fr")) == {"Radar On", "Radar Off"}


@pytest.mark.parametrize("content", ["{", "[]", '{"version": 99, "commands": {"A": ["b"]}}'])
def test_an_unreadable_file_counts_as_empty(tmp_path, content):
    (tmp_path / translations_file("fr")).write_text(content, encoding="utf-8")
    assert dict(JsonCommandTranslationStore(str(tmp_path)).load("fr")) == {}
