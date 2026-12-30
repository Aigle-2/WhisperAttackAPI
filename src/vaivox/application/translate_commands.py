"""Use case: translate the command list once, so other languages find the right candidates.

The shortlist compares spelling, so "Enlève les cales" never reaches "Remove the
Wheelchocks". Each command is translated once and kept on disk; the translations only help
to pick candidates, and what is dispatched stays the original command (ADR-0014).
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Mapping, Sequence
from queue import Empty, SimpleQueue
from threading import Event, Lock, Thread

from vaivox.application.ports import (
    CommandTranslationStore,
    LanguageModel,
    LanguageModelError,
    StatusLevel,
    StatusReporter,
)
from vaivox.domain.commands.interpretation import StaticCommand, is_translatable
from vaivox.domain.commands.languages import SpokenLanguage
from vaivox.domain.vocabulary.model import VocabularyPersistenceError

_LOGGER = logging.getLogger(__name__)

BATCH_SIZE = 30
_WORKERS = 4
_ATTEMPTS = 2
_RETRY_DELAY_SECONDS = 3.0
_TIMEOUT_SECONDS = 90.0

_LINE_RE = re.compile(r"\s*(\d+)\s*[.):-]\s*(.+)")
_SCHEMA = {
    "type": "object",
    "properties": {"lines": {"type": "array", "items": {"type": "string"}}},
    "required": ["lines"],
    "additionalProperties": False,
}


def _system_prompt(language: SpokenLanguage) -> str:
    return (
        "You translate the voice commands of a DCS World cockpit assistant (ground crew, radar "
        f"operator, wingmen, radio) from English into {language.name}.\n"
        f"For each numbered command, write two short ways a {language.name}-speaking pilot "
        'would give that exact order, separated by " / ".\n'
        "Keep the exact meaning: on or off, left or right, connect or disconnect, and every "
        "number. Keep names of places and callsigns, and the terms these pilots say in "
        "English.\n"
        'Reply with only a JSON object: {"lines": ["1. ... / ...", "2. ... / ..."]}, one '
        "string per command, starting with its number."
    )


class TranslateCommands:
    """Translate the commands that have no translation yet, and store them."""

    def __init__(
        self,
        get_model: Callable[[], LanguageModel | None],
        store: CommandTranslationStore,
        get_commands: Callable[[], Sequence[StaticCommand]],
        get_languages: Callable[[], Sequence[SpokenLanguage]],
        reporter: StatusReporter,
        wait: Callable[[float], None] = time.sleep,
    ) -> None:
        """Wire the model and the store.

        Args:
            get_model: The configured model; ``None`` when the AI fallback is off.
            store: Where translations are kept.
            get_commands: The commands worth translating now.
            get_languages: The selected languages; empty when the feature is off.
            reporter: Shows progress to the pilot.
            wait: Pauses before a retry.
        """
        self._get_model = get_model
        self._store = store
        self._get_commands = get_commands
        self._get_languages = get_languages
        self._reporter = reporter
        self._wait = wait
        self._lock = Lock()
        self._running = False
        self._requested = False

    def execute(self) -> None:
        """Translate what is missing. A call made during a run extends that run."""
        with self._lock:
            self._requested = True
            if self._running:
                return
            self._running = True
        try:
            while self._take_request():
                self._translate_missing()
        except BaseException:
            with self._lock:
                self._running = False
            raise

    def _take_request(self) -> bool:
        with self._lock:
            requested, self._requested = self._requested, False
            self._running = requested
            return requested

    def _translate_missing(self) -> None:
        for language in self._get_languages():
            known = self._store.load(language.code)
            missing = sorted(
                {
                    command.phrase
                    for command in self._get_commands()
                    if command.phrase not in known and is_translatable(command.phrase)
                }
            )
            if not missing:
                continue
            try:
                model = self._get_model()
            except LanguageModelError as error:
                self._reporter.report(
                    f"{language.name} commands cannot be prepared: {error}", StatusLevel.WARNING
                )
                return
            if model is None or not self._translate(model, language, missing):
                return

    def _translate(
        self, model: LanguageModel, language: SpokenLanguage, phrases: Sequence[str]
    ) -> bool:
        """Translate ``phrases`` in parallel batches; return whether all went well."""
        self._reporter.report(
            f"Translating {len(phrases)} commands into {language.name} with {model.name} "
            "(done once)...",
            StatusLevel.INFO,
        )
        batches: SimpleQueue[Sequence[str]] = SimpleQueue()
        for start in range(0, len(phrases), BATCH_SIZE):
            batches.put(phrases[start : start + BATCH_SIZE])
        stop = Event()
        errors: list[str] = []
        done: list[int] = []

        def work() -> None:
            while not stop.is_set():
                try:
                    batch = batches.get_nowait()
                except Empty:
                    return
                if language not in self._get_languages():
                    stop.set()  # switched off meanwhile: stop spending
                    return
                try:
                    translated = self._translate_batch(model, language, batch)
                    self._store.add(language.code, translated)
                    done.append(len(translated))
                except (LanguageModelError, VocabularyPersistenceError) as error:
                    errors.append(str(error))
                    stop.set()
                except Exception as error:
                    _LOGGER.exception("Translating commands failed.")
                    errors.append(str(error))
                    stop.set()

        # Daemon threads: closing VAIVOX must not wait for the provider.
        workers = [
            Thread(target=work, name="vaivox-translate", daemon=True) for _ in range(_WORKERS)
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()

        if errors:
            self._reporter.report(
                f"{language.name}: {sum(done)} of {len(phrases)} commands translated, then: "
                f"{errors[0]}. The rest will be tried again at the next start.",
                StatusLevel.WARNING,
            )
            return False
        if stop.is_set():
            return False
        self._reporter.report(
            f"{language.name} is ready: {sum(done)} commands translated.", StatusLevel.SUCCESS
        )
        return True

    def _translate_batch(
        self, model: LanguageModel, language: SpokenLanguage, phrases: Sequence[str]
    ) -> dict[str, tuple[str, ...]]:
        listing = "\n".join(f"{number}. {phrase}" for number, phrase in enumerate(phrases, 1))
        for attempt in range(1, _ATTEMPTS + 1):
            try:
                reply = model.generate(_system_prompt(language), listing, _SCHEMA, _TIMEOUT_SECONDS)
                return _read_translations(reply, phrases)
            except LanguageModelError:
                if attempt == _ATTEMPTS:
                    raise
                self._wait(_RETRY_DELAY_SECONDS)
        raise AssertionError("unreachable")


def _read_translations(
    reply: Mapping[str, object], phrases: Sequence[str]
) -> dict[str, tuple[str, ...]]:
    """Pair the numbered lines with their commands.

    A command the model skipped is left out, so it is asked again another time. One it kept
    in English gets an empty entry: it needs no translation.
    """
    lines = reply.get("lines")
    if not isinstance(lines, list):
        raise LanguageModelError("the translation reply has no lines")
    translations: dict[str, tuple[str, ...]] = {}
    for line in lines:
        match = _LINE_RE.fullmatch(line) if isinstance(line, str) else None
        if match is None or not 1 <= int(match[1]) <= len(phrases):
            continue
        phrase = phrases[int(match[1]) - 1]
        variants = (" ".join(variant.split()) for variant in match[2].split("/"))
        translations[phrase] = tuple(
            dict.fromkeys(v for v in variants if v and v.casefold() != phrase.casefold())
        )
    if not translations:
        raise LanguageModelError("the translation reply is empty")
    return translations
