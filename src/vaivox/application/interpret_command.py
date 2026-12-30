"""Use case: ask a language model which command an unrecognized utterance meant (ADR-0013).

Runs only after VoiceAttack has confirmed it knows no such command, so it can add a match but
never replace one. Any failure (no key, timeout, unusable answer) ends in "no command", which
is exactly what happens without it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from vaivox.application.ports import (
    Clock,
    LanguageModel,
    LanguageModelError,
    StatusLevel,
    StatusReporter,
)
from vaivox.domain.commands.interpretation import (
    DEFAULT_MAX_CANDIDATES,
    Candidate,
    StaticCommand,
    is_consistent,
    is_interpretable,
    shortlist,
)
from vaivox.domain.commands.languages import SpokenLanguage, normalize_utterance
from vaivox.domain.telemetry.model import InterpretationSummary

_LOGGER = logging.getLogger(__name__)

NO_COMMAND = "NONE"

_SYSTEM_PROMPT = """\
You map a pilot's push-to-talk utterance to one voice command of a DCS World cockpit assistant.
The utterance comes from speech recognition: words may be misheard as similar-sounding ones, \
and the wording may differ from the official command.
{spoken}Pick the id of the command that does exactly what the pilot asked for. Answer NONE when:
- the utterance is noise, chatter, a question, a negation, {other_language}, or only a fragment;
- it is a radio call to a controller (tower, ground, departure, clearance) or sets a callsign;
- two or more commands with different effects fit equally well (for example left/right not said);
- the matching command would need a number, a side or a direction the pilot did not say, or has \
a different one.
If several commands are only different wordings of the same action, pick any of them.
On and off, connect and disconnect, place and remove, are opposites: never swap them. \
A wrong command is much worse than NONE.

Examples:
"Retract these steps" with "Ground Retract Steps" listed -> its id
"Grand trim check" (misheard Ground) with "Ground Trim Check" listed -> its id
"Switch to waypoint 8" with "Go to waypoint 8" listed -> its id
"Flare mode" with several flare modes listed -> NONE
"Kobuleti tower Enfield one one inbound" -> NONE

Reply with only a JSON object: {"choice": "<id>"}"""


def system_prompt(languages: Sequence[SpokenLanguage] = ()) -> str:
    """Return the instructions, for a pilot who speaks English and ``languages``."""
    if not languages:
        spoken, other_language = "", "another language"
    else:
        names = ", ".join(language.name for language in languages)
        spoken = (
            f"The pilot speaks English, {names}, or a mix of them in one sentence. "
            "The commands are always in English.\n"
        )
        other_language = "a language not named above"
    return _SYSTEM_PROMPT.replace("{spoken}", spoken).replace("{other_language}", other_language)


@dataclass(frozen=True)
class Interpretation:
    """What the model made of an utterance.

    Attributes:
        command: The command to dispatch, or ``None`` when nothing should be.
        summary: The telemetry record of the attempt.
    """

    command: str | None
    summary: InterpretationSummary


class InterpretCommand:
    """Shortlist the plausible commands, let the model choose one, and check its choice."""

    def __init__(
        self,
        get_model: Callable[[], LanguageModel | None],
        get_commands: Callable[[], Sequence[StaticCommand]],
        get_current_aircraft: Callable[[], str | None],
        clock: Clock,
        reporter: StatusReporter,
        get_max_candidates: Callable[[], int] = lambda: DEFAULT_MAX_CANDIDATES,
        get_languages: Callable[[], Sequence[SpokenLanguage]] = tuple,
    ) -> None:
        """Wire the model and the live vocabulary.

        Args:
            get_model: The configured model, read per utterance so a settings change applies
                at once; ``None`` when the feature is off. May raise ``LanguageModelError``.
            get_commands: The current static commands.
            get_current_aircraft: The live aircraft, or ``None`` when unknown.
            clock: Measures how long the model took.
            reporter: Shows the outcome to the pilot.
            get_max_candidates: The shortlist size.
            get_languages: The languages the pilot speaks besides English (ADR-0014).
        """
        self._get_model = get_model
        self._get_commands = get_commands
        self._get_current_aircraft = get_current_aircraft
        self._clock = clock
        self._reporter = reporter
        self._get_max_candidates = get_max_candidates
        self._get_languages = get_languages

    def accepts(self, text: str) -> bool:
        """Return whether the feature is on and ``text`` is worth asking about.

        Unusable settings are reported here, so the pilot learns why nothing happens.
        """
        try:
            model = self._get_model()
        except LanguageModelError as error:
            self._reporter.report(f"AI fallback is not usable: {error}", StatusLevel.WARNING)
            return False
        return model is not None and is_interpretable(text)

    def execute(
        self, text: str, still_wanted: Callable[[], bool] = lambda: True
    ) -> Interpretation | None:
        """Interpret ``text``.

        Args:
            text: The reconciled utterance VoiceAttack did not recognize.
            still_wanted: Read once the model has answered. ``False`` discards the answer:
                the pilot has spoken again, most likely repeating the same request, and a
                late command could then fire twice or out of order.

        Returns:
            The interpretation, or ``None`` when the model was not consulted.
        """
        try:
            model = self._get_model()
        except LanguageModelError:
            return None  # already reported by ``accepts``
        if model is None:
            return None
        languages = self._get_languages()
        # The model reads what was said; the rules below read numbers and negations.
        normalized = normalize_utterance(text, languages)
        candidates = shortlist(
            normalized,
            self._get_commands(),
            self._get_current_aircraft(),
            self._get_max_candidates(),
        )
        if not candidates:
            return None

        started = self._clock.now()
        error_text: str | None = None
        choice: Candidate | None = None
        try:
            choice = self._ask(model, text, candidates, languages)
        except LanguageModelError as error:
            error_text = str(error)
        elapsed = (self._clock.now() - started).total_seconds()

        if error_text is not None:
            decision = "error"
        elif choice is None:
            decision = "none"
        elif not is_consistent(normalized, choice):
            decision = "rejected"
        elif not still_wanted():
            decision = "superseded"
        else:
            decision = "chosen"
        self._report(model.name, text, choice, decision, elapsed, error_text)
        return Interpretation(
            command=choice.command if choice is not None and decision == "chosen" else None,
            summary=InterpretationSummary(
                model=model.name,
                decision=decision,
                command=None if choice is None else choice.command,
                candidates=len(candidates),
                duration_ms=round(elapsed * 1000),
                error=error_text,
            ),
        )

    def _ask(
        self,
        model: LanguageModel,
        text: str,
        candidates: Sequence[Candidate],
        languages: Sequence[SpokenLanguage],
    ) -> Candidate | None:
        by_id = {f"C{number}": candidate for number, candidate in enumerate(candidates, start=1)}
        listing = "\n".join(f"{key}: {candidate.label}" for key, candidate in by_id.items())
        user = f'Commands:\n{listing}\n{NO_COMMAND}: no command\n\nUtterance: "{text}"'
        answer = model.choose(system_prompt(languages), user, (*by_id, NO_COMMAND))
        return by_id.get(answer)

    def _report(
        self,
        model: str,
        text: str,
        choice: Candidate | None,
        decision: str,
        elapsed: float,
        error: str | None,
    ) -> None:
        timing = f"{model}, {elapsed:.1f} s"
        if error is not None:
            _LOGGER.warning("AI fallback failed (%s): %s", timing, error)
            self._reporter.report(f"AI fallback failed ({timing}): {error}", StatusLevel.WARNING)
        elif choice is None:
            self._reporter.report(f"AI fallback: no clear command ({timing})", StatusLevel.DETAIL)
        elif decision == "rejected":
            self._reporter.report(
                f"AI fallback: '{choice.command}' refused, it does not match the numbers or "
                f"the negation in '{text}' ({timing})",
                StatusLevel.WARNING,
            )
        elif decision == "superseded":
            self._reporter.report(
                f"AI fallback: '{choice.command}' dropped, you spoke again before the answer "
                f"({timing})",
                StatusLevel.WARNING,
            )
        else:
            self._reporter.report(
                f"AI fallback: understood '{text}' as '{choice.command}' ({timing})",
                StatusLevel.SUCCESS,
            )
