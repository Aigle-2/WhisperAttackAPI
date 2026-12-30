"""Pure policy around letting a language model pick a static command (ADR-0013).

The model never writes a command. It chooses one entry of a closed list built here, and its
choice is checked here again before anything is dispatched. Both halves are deterministic and
do no I/O, so they hold whichever provider answers.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from rapidfuzz import fuzz

from vaivox.domain.commands.aircraft_commands import AircraftCommands, KnownCommand
from vaivox.domain.commands.dynamic_patterns import (
    instantiate_pattern,
    is_dynamic_pattern,
    is_in_aircraft_scope,
)
from vaivox.domain.commands.languages import SpokenLanguage, normalize_utterance

DEFAULT_MAX_CANDIDATES = 30

_WORD_RE = re.compile(r"[^\W_]+", flags=re.UNICODE)
_DIGIT_WORDS = {
    word: str(value)
    for value, word in enumerate(
        ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine")
    )
} | {"niner": "9"}

#: A one-word utterance is a fragment, noise, or already an exact command.
_MIN_WORDS = 2
#: Beyond this it is conversation, not a command.
_MAX_WORDS = 25
_NEGATIONS = frozenset({"not", "dont", "never", "cannot", "cant", "wont"})
_NEGATIVE_COMMAND_WORDS = _NEGATIONS | {"no", "negative"}

#: First words of commands that must be spoken exactly: ejecting is irreversible, a
#: transmit key is not a request, and an ``Action`` name is an F10 item VoiceAttack lacks.
_NEVER_OFFERED = frozenset({"eject", "transmit", "action"})
#: Other names VAICOM accepts for one crew member. Their commands repeat that member's own
#: ones, so they are only offered when the pilot addresses them.
_CREW_NAMES = frozenset({"gunner", "steve"})

#: Reciprocal-rank offset: keeps one signal's top hit from drowning the other signals.
_RANK_OFFSET = 10


@dataclass(frozen=True)
class StaticCommand:
    """A command or command pattern of the VoiceAttack profile.

    Attributes:
        phrase: What VoiceAttack knows.
        aircraft: The aircraft it belongs to; empty when it applies everywhere.
        translations: How it is said in the pilot's other languages (ADR-0014). They only
            help to find the command.
    """

    phrase: str
    aircraft: tuple[str, ...] = ()
    translations: tuple[str, ...] = ()


@dataclass(frozen=True)
class Candidate:
    """One command the model may choose: what it reads, and what would be dispatched."""

    command: str
    label: str


def is_interpretable(text: str) -> bool:
    """Return whether ``text`` is long enough to mean something and short enough to be a command."""
    return _MIN_WORDS <= len(_words(text)) <= _MAX_WORDS


def is_translatable(phrase: str) -> bool:
    """Return whether translating ``phrase`` can help to find it.

    Patterns are found through the number they carry, and the other exclusions are commands
    that must be spoken as they are.
    """
    words = _words(phrase)
    return (
        bool(words)
        and not is_dynamic_pattern(phrase)
        and words[0] not in _NEVER_OFFERED | _CREW_NAMES
    )


def add_translations(
    commands: Sequence[StaticCommand],
    languages: Sequence[SpokenLanguage],
    translations: Sequence[Mapping[str, tuple[str, ...]]],
) -> list[StaticCommand]:
    """Return ``commands`` with their translations, ready to compare with an utterance.

    Args:
        commands: The commands to complete.
        languages: The languages in use; their number words are rewritten as digits, as in
            the utterance.
        translations: One mapping per language, from command to translations.
    """
    return [
        replace(
            command,
            translations=tuple(
                normalize_utterance(variant, languages)
                for known in translations
                for variant in known.get(command.phrase, ())
            ),
        )
        for command in commands
    ]


def shortlist(
    text: str,
    commands: Sequence[StaticCommand],
    current_aircraft: str | None,
    limit: int = DEFAULT_MAX_CANDIDATES,
) -> tuple[Candidate, ...]:
    """Return the commands ``text`` could plausibly mean, most likely first.

    Three spelling signals are merged by rank, because each one misses what another finds:
    whole-phrase similarity, shared words, and how well every word of the command is covered
    by some word of the utterance (which tolerates a misheard word). A command scores with
    its best wording, translations included.

    Args:
        text: The reconciled utterance.
        commands: The static commands and patterns of the current vocabulary.
        current_aircraft: The live aircraft, or ``None`` when unknown.
        limit: The maximum number of candidates.

    Returns:
        At most ``limit`` distinct candidates.
    """
    query_words = _words(text)
    if not query_words or limit <= 0:
        return ()
    candidates: list[Candidate] = []
    wordings: list[list[tuple[str, ...]]] = []
    seen: set[str] = set()
    for command in _for_aircraft(commands, current_aircraft):
        for candidate in _candidates_for(command.phrase, text):
            words = _words(candidate.label)
            key = "".join(words)
            if not words or key in seen or not _may_be_offered(words, query_words):
                continue
            seen.add(key)
            candidates.append(candidate)
            wordings.append([words, *filter(None, map(_words, command.translations))])

    query = " ".join(query_words)
    phrases = [[" ".join(words) for words in variants] for variants in wordings]
    signals = (
        [max(fuzz.token_sort_ratio(query, phrase) for phrase in v) for v in phrases],
        [max(fuzz.token_set_ratio(query, phrase) for phrase in v) for v in phrases],
        [max(_word_coverage(words, query_words) for words in v) for v in wordings],
    )
    fused = [0.0] * len(candidates)
    for scores in signals:
        # Ties go to the shorter command: it adds the least the pilot did not say.
        order = sorted(range(len(scores)), key=lambda i: (-scores[i], len(phrases[i][0]), i))
        for rank, index in enumerate(order):
            fused[index] += 1.0 / (_RANK_OFFSET + rank)
    best = sorted(range(len(fused)), key=lambda i: (-fused[i], i))[:limit]
    return tuple(candidates[index] for index in best)


def is_consistent(text: str, candidate: Candidate) -> bool:
    """Return whether dispatching ``candidate`` for ``text`` respects what was said.

    Models are weakest on numbers and negations, and both are cheap to check: the command
    must carry exactly the digits that were spoken, and a negated request only matches a
    negative command.

    Args:
        text: The reconciled utterance.
        candidate: The command the model chose.
    """
    spoken = _words(text)
    label = _words(candidate.label)
    if _digits(spoken) != _digits(label):
        return False
    return not (_NEGATIONS.intersection(spoken) and not _NEGATIVE_COMMAND_WORDS.intersection(label))


def _for_aircraft(
    commands: Sequence[StaticCommand], current_aircraft: str | None
) -> list[StaticCommand]:
    """Keep the commands of the aircraft being flown, in its own words (ADR-0015).

    A general command the aircraft replaces is dropped, and its wordings help to find the
    aircraft's own command.
    """
    if not current_aircraft:
        return list(commands)
    policy = AircraftCommands(KnownCommand(item.phrase, item.aircraft) for item in commands)
    kept: list[StaticCommand] = []
    borrowed: dict[str, list[str]] = {}
    for command in commands:
        if not is_in_aircraft_scope(command.aircraft, current_aircraft):
            continue
        own = policy.replacements(command.phrase, current_aircraft)
        if not own:
            kept.append(command)
        for phrase in own:
            borrowed.setdefault(phrase, []).extend((command.phrase, *command.translations))
    return [
        replace(
            command,
            translations=(*command.translations, *borrowed.get(command.phrase, ())),
        )
        for command in kept
    ]


def _candidates_for(phrase: str, text: str) -> tuple[Candidate, ...]:
    if not is_dynamic_pattern(phrase):
        return (Candidate(phrase, phrase),)
    return tuple(
        Candidate(instance.command, instance.label)
        for instance in instantiate_pattern(phrase, text)
    )


def _may_be_offered(words: Sequence[str], query_words: Sequence[str]) -> bool:
    first = words[0]
    if first in _NEVER_OFFERED:
        return False
    return first not in _CREW_NAMES or first in query_words


def _word_coverage(words: Sequence[str], query_words: Sequence[str]) -> float:
    return sum(max(fuzz.ratio(word, spoken) for spoken in query_words) for word in words) / len(
        words
    )


def _digits(words: Sequence[str]) -> str:
    return "".join(word for word in words if word.isdigit())


def _words(text: str) -> tuple[str, ...]:
    folded = text.casefold().replace("'", "").replace("\u2019", "")
    return tuple(_DIGIT_WORDS.get(word, word) for word in _WORD_RE.findall(folded))
