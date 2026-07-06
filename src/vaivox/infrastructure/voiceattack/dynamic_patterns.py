"""Resolve concrete utterances against VoiceAttack dynamic command patterns.

VoiceAttack profiles can define commands with bracketed slots, for example
``Radar Focus Target [1..20]`` or
``[WSO; Wizzo; Boots;] [Set; Select] TACAN [channel] [zero;0;1] [0..9] [0..9]``.
The generated VAICOM phrase index keeps those patterns as text, but dispatch must send a
concrete utterance that VoiceAttack can execute. This adapter decorates the normal
command-surface resolver with a generic bracket-pattern matcher.

Safety contract (ADR-0008/ADR-0011): only a *complete, ordered* utterance may resolve a
dynamic pattern — every input token must be consumed by the pattern's elements in profile
order, required slots must be spoken (a slot value is never defaulted), and no unmatched
tokens are tolerated. Anything partial or garbled falls through to the delegate resolver
so the conservative three-band abstain discipline stays in charge. Three further guards
keep the decorator honest: only surfaces whose dispatch target is a static
``VoiceAttackCommand`` are treated as profile patterns (a bracketed mission-F10 label is
never rewritten into a VoiceAttack dispatch — it falls through so the typed F10 path and
its availability fail-closed stay in charge); a strict rank tie between matches that
would dispatch *different* concrete commands abstains instead of picking the first; and
(ADR-0012 kind priority) an utterance the delegate resolves *exactly* to a live,
available mission-F10 action dispatches the mission ``doAction`` — a structural profile
match never preempts it onto the VoiceAttack transport.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from vaivox.domain.commands.model import (
    CommandResolution,
    CommandResolutionDecision,
    CommandSurface,
    VaicomF10Action,
    VoiceAttackCommand,
)

_BRACKET_RE = re.compile(r"\[([^\[\]]*)\]")
# ``\w`` keeps the underscore, but STT never produces one, so a pattern word like
# ``TACAN_CHANNEL`` must tokenize the same as the spoken "tacan channel". Treat ``_``
# as a separator (replaced by a space, never deleted) — mirrors the resolver tokenizer.
_PUNCTUATION = re.compile(r"[^\w\s]|_", flags=re.UNICODE)
_RANGE_RE = re.compile(r"^(\d+)\s*\.\.\s*(\d+)$")
_DIGIT_WORDS = {
    "zero": "0",
    "oh": "0",
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
    "niner": "9",
}
_ADDRESS_PREFIX_TOKENS = {
    "boots",
    "george",
    "gunner",
    "jester",
    "pilot",
    "rio",
    "wizzo",
    "wso",
}
_PHONETIC_ALPHABET_KEYS = {
    "alpha",
    "bravo",
    "charlie",
    "delta",
    "echo",
    "foxtrot",
    "golf",
    "hotel",
    "india",
    "juliet",
    "kilo",
    "lima",
    "mike",
    "november",
    "oscar",
    "papa",
    "quebec",
    "romeo",
    "sierra",
    "tango",
    "uniform",
    "victor",
    "whiskey",
    "x ray",
    "yankee",
    "zulu",
}


class _ResolverSnapshot(Protocol):
    """Command-surface resolver delegated to after dynamic-pattern matching."""

    @property
    def surfaces(self) -> tuple[CommandSurface, ...]:
        """The command surfaces this snapshot resolves against."""

    def resolve(self, text: str) -> CommandResolution:
        """Resolve ``text`` to a command surface, or abstain/raw."""


@dataclass(frozen=True)
class _Choice:
    text: str
    tokens: tuple[str, ...]
    range_start: int | None = None
    range_end: int | None = None

    @property
    def is_range(self) -> bool:
        """Whether this choice is a numeric ``N..M`` range."""
        return self.range_start is not None and self.range_end is not None


@dataclass(frozen=True)
class _Literal:
    text: str
    tokens: tuple[str, ...]


@dataclass(frozen=True)
class _Slot:
    choices: tuple[_Choice, ...]
    optional: bool

    @property
    def is_numeric(self) -> bool:
        """Whether every non-empty choice is a numeric range."""
        return bool(self.choices) and all(_is_numeric_choice(choice) for choice in self.choices)


type _Element = _Literal | _Slot


@dataclass(frozen=True)
class _PatternMatch:
    surface: CommandSurface
    command_text: str
    matched_tokens: int
    aircraft_priority: int

    @property
    def rank(self) -> tuple[int, int, int]:
        """Sort key; higher means a safer, more specific match."""
        return (
            self.aircraft_priority,
            self.matched_tokens,
            len(self.command_text),
        )


class VoiceAttackDynamicCommandMatcher:
    """Decorate a static resolver with generic VoiceAttack bracket-pattern matching."""

    def __init__(self, delegate: _ResolverSnapshot, get_current_aircraft: CallableAircraft) -> None:
        """Wire the delegate resolver and current-aircraft provider."""
        self._delegate = delegate
        self._get_current_aircraft = get_current_aircraft

    @property
    def surfaces(self) -> tuple[CommandSurface, ...]:
        """The delegate's command surfaces."""
        return self._delegate.surfaces

    def resolve(self, text: str) -> CommandResolution:
        """Resolve dynamic profile patterns before falling back to the regular resolver.

        Only a complete, ordered match of a pattern may resolve here (score 100 is then a
        true structural exact match, not synthetic confidence). Partial or garbled
        evidence never resolves — it falls through to the delegate resolver so the
        conservative abstain bands apply. Even a structural match yields when the
        delegate resolves the utterance *exactly* to a live, available mission-F10
        action (ADR-0012 kind priority): the mission ``doAction`` dispatch wins and is
        never silently rewritten onto the VoiceAttack transport.
        """
        match = _best_dynamic_match(text, self._delegate.surfaces, self._get_current_aircraft())
        if match is None:
            return self._delegate.resolve(text)
        delegate_f10 = self._exact_f10_resolution(text)
        if delegate_f10 is not None:
            return delegate_f10
        surface = CommandSurface(
            id=match.surface.id,
            label=match.surface.label,
            aliases=match.surface.aliases,
            source=match.surface.source,
            scope=match.surface.scope,
            dispatch_target=VoiceAttackCommand(match.command_text),
            semantic_aliases=match.surface.semantic_aliases,
            available=match.surface.available,
            unavailable_reason=match.surface.unavailable_reason,
        )
        return CommandResolution(
            CommandResolutionDecision.RESOLVED,
            surface=surface,
            matched_alias=match.surface.label,
            score=100.0,
        )

    def _exact_f10_resolution(self, text: str) -> CommandResolution | None:
        """Return the delegate resolution when a live F10 surface outranks a match.

        ADR-0012 kind priority: an utterance that is *both* an exact live mission-F10
        surface and a complete structural instantiation of a static profile pattern
        must dispatch the mission action, never the VoiceAttack command. Only an
        exact-class delegate resolution (score 100 — the whole-query exact, anchored
        callsign, and embedded-label phases) to an *available* ``VaicomF10Action``
        preempts the structural match. A fuzzy F10 resolution (score below 100), an
        abstention/raw, a static VoiceAttack resolution, or an unavailable (rejected)
        F10 surface all leave the structural exact match in charge — the dynamic
        matcher must still beat a fuzzy/snapped static delegate resolution, and an
        unavailable F10 surface must not shadow the live structural alternative. The
        delegate is consulted at most once per utterance, and only when its catalog
        holds a live F10 surface at all.

        Args:
            text: The reconciled utterance being resolved.

        Returns:
            The winning delegate resolution, or ``None`` when the dynamic structural
            match may dispatch.
        """
        if not any(
            surface.available and isinstance(surface.dispatch_target, VaicomF10Action)
            for surface in self._delegate.surfaces
        ):
            return None
        resolution = self._delegate.resolve(text)
        if (
            resolution.decision is CommandResolutionDecision.RESOLVED
            and resolution.surface is not None
            and resolution.surface.available
            and isinstance(resolution.surface.dispatch_target, VaicomF10Action)
            and resolution.score >= 100.0
        ):
            return resolution
        return None


type CallableAircraft = Callable[[], str | None]


def format_voiceattack_pattern(pattern: str) -> str:
    """Return a player-readable rendering of a VoiceAttack command pattern.

    The raw pattern remains the execution contract, but the Commands window should not
    force users to mentally parse VoiceAttack slots. This keeps the transformation generic:
    alternatives become slash-separated options and adjacent numeric ranges become compact
    placeholders.
    """
    if not _is_dynamic_pattern(pattern):
        return " ".join(pattern.split())
    elements = _drop_leading_address_slot(_parse_pattern(pattern))
    numeric_runs = _numeric_runs(elements)
    parts: list[str] = []
    index = 0
    while index < len(elements):
        element = elements[index]
        if isinstance(element, _Literal):
            parts.append(element.text)
            index += 1
            continue

        letter_run = _phonetic_letter_run(elements, index)
        if letter_run:
            parts.append(_format_phonetic_letter_run(letter_run))
            index += letter_run
            continue

        run = numeric_runs.get(index)
        if run is not None:
            parts.append(_format_numeric_run(run))
            index += len(run)
            continue

        rendered = _format_slot(element)
        if rendered:
            parts.append(rendered)
        index += 1
    return " ".join(parts) or " ".join(pattern.split())


def voiceattack_pattern_matches(pattern: str, query: str) -> bool:
    """Return whether ``query`` plausibly refers to ``pattern``.

    This is a deliberately lenient affinity check used only by the Commands-window
    search filter: every query token must be speakable somewhere in the pattern (a
    literal token, a slot-choice token, or a digit string that fits the pattern's
    numeric slots). It must never gate dispatch —
    ``VoiceAttackDynamicCommandMatcher.resolve`` only resolves complete ordered matches.
    """
    if not _is_dynamic_pattern(pattern):
        return False
    query_tokens = _tokens(query)
    if not query_tokens:
        return False
    elements = _parse_pattern(pattern)
    if not elements:
        return False
    word_tokens, ranges = _pattern_vocabulary(elements)
    return all(_token_is_speakable(token, word_tokens, ranges) for token in query_tokens)


def _pattern_vocabulary(
    elements: Sequence[_Element],
) -> tuple[frozenset[str], tuple[tuple[int, int], ...]]:
    words: set[str] = set()
    ranges: list[tuple[int, int]] = []
    for element in elements:
        if isinstance(element, _Literal):
            words.update(element.tokens)
            continue
        for choice in element.choices:
            if choice.is_range:
                if choice.range_start is not None and choice.range_end is not None:
                    ranges.append((choice.range_start, choice.range_end))
                continue
            words.update(choice.tokens)
    return frozenset(words), tuple(ranges)


def _token_is_speakable(
    token: str,
    word_tokens: frozenset[str],
    ranges: tuple[tuple[int, int], ...],
) -> bool:
    if token in word_tokens:
        return True
    if not token.isdigit():
        return False
    value = int(token)
    if any(start <= value <= end for start, end in ranges):
        return True
    single_digit_ranges = [(start, end) for start, end in ranges if start <= 9 and end <= 9]
    return bool(single_digit_ranges) and all(
        any(start <= int(digit) <= end for start, end in single_digit_ranges) for digit in token
    )


def _best_dynamic_match(
    text: str,
    surfaces: Sequence[CommandSurface],
    current_aircraft: str | None,
) -> _PatternMatch | None:
    matches = [
        match
        for surface in surfaces
        if isinstance(surface.dispatch_target, VoiceAttackCommand)
        and _is_dynamic_pattern(surface.label)
        for match in [_match_pattern(text, surface, current_aircraft)]
        if match is not None
    ]
    if not matches:
        return None
    best = max(matches, key=lambda match: match.rank)
    tied_commands = {match.command_text for match in matches if match.rank == best.rank}
    if len(tied_commands) > 1:
        # Two structurally complete matches of strictly equal rank would dispatch
        # different concrete commands: abstain (fall through to the delegate) rather
        # than picking the first by index order (runner-up-margin discipline, ADR-0011).
        return None
    return best


def _match_pattern(
    text: str,
    surface: CommandSurface,
    current_aircraft: str | None,
) -> _PatternMatch | None:
    aircraft_priority = _aircraft_priority(surface.scope, current_aircraft)
    if aircraft_priority < 0:
        return None
    elements = _parse_pattern(surface.label)
    if not elements:
        return None
    tokens = _tokens(text)
    if not tokens:
        return None

    complete = _ordered_match(elements, tokens)
    if complete is None:
        return None
    command_text, matched_tokens = complete
    return _PatternMatch(
        surface=surface,
        command_text=command_text,
        matched_tokens=matched_tokens,
        aircraft_priority=aircraft_priority,
    )


def _is_dynamic_pattern(pattern: str) -> bool:
    return bool(_BRACKET_RE.search(pattern))


def _parse_pattern(pattern: str) -> tuple[_Element, ...]:
    elements: list[_Element] = []
    position = 0
    for match in _BRACKET_RE.finditer(pattern):
        elements.extend(_literal_elements(pattern[position : match.start()]))
        elements.append(_slot_element(match.group(1)))
        position = match.end()
    elements.extend(_literal_elements(pattern[position:]))
    return tuple(
        element for element in elements if not isinstance(element, _Slot) or element.choices
    )


def _drop_leading_address_slot(elements: tuple[_Element, ...]) -> tuple[_Element, ...]:
    if elements and isinstance(elements[0], _Slot) and _is_address_slot(elements[0]):
        return elements[1:]
    return elements


def _is_address_slot(slot: _Slot) -> bool:
    if not slot.optional or not slot.choices:
        return False
    return all(
        choice.tokens and all(token in _ADDRESS_PREFIX_TOKENS for token in choice.tokens)
        for choice in slot.choices
    )


def _literal_elements(text: str) -> list[_Literal]:
    return [
        _Literal(" ".join(raw_token.split()), _tokens(raw_token))
        for raw_token in _PUNCTUATION.sub(" ", text).split()
    ]


def _slot_element(text: str) -> _Slot:
    choices: list[_Choice] = []
    optional = False
    for raw_choice in text.split(";"):
        choice_text = " ".join(raw_choice.split())
        if not choice_text:
            optional = True
            continue
        range_match = _RANGE_RE.match(choice_text)
        if range_match is not None:
            choices.append(
                _Choice(
                    choice_text,
                    (),
                    int(range_match.group(1)),
                    int(range_match.group(2)),
                )
            )
            continue
        choices.append(_Choice(choice_text, _tokens(choice_text)))
    return _Slot(tuple(choices), optional=optional)


def _ordered_match(
    elements: Sequence[_Element],
    input_tokens: Sequence[str],
) -> tuple[str, int] | None:
    """Match every input token against the profile elements, in order.

    This is the only path that may produce a dispatchable command: the utterance must
    cover the pattern's literal tokens ordered and contiguously, every required slot must
    be spoken (a slot value is never defaulted), and every input token must be consumed.
    The one interpretation allowed is numeric: a contiguous run of single-digit numeric
    slots may be filled by fewer spoken digit tokens (e.g. ``96`` filling
    ``[0..9] [0..9] [0..9]`` as ``0 9 6``) because the spoken number alone determines
    every digit — zero-padding only, never a nonzero default digit.
    """
    numeric_runs = _numeric_runs(elements)
    # Failure memo: whether a (element, token) state can complete depends only on those
    # two indices (the accumulated output never influences matching decisions), so a state
    # that failed once fails always. Without this, a profile pattern with many optional
    # slots sharing choices backtracks exponentially against a repetitive utterance —
    # user-authored .vap content must not be able to stall the PTT thread.
    failed: set[tuple[int, int]] = set()

    def step(
        element_index: int,
        token_index: int,
        output: tuple[str, ...],
        matched: int,
    ) -> tuple[str, int] | None:
        key = (element_index, token_index)
        if key in failed:
            return None
        result = _explore(element_index, token_index, output, matched)
        if result is None:
            failed.add(key)
        return result

    def _explore(
        element_index: int,
        token_index: int,
        output: tuple[str, ...],
        matched: int,
    ) -> tuple[str, int] | None:
        if element_index >= len(elements):
            if token_index == len(input_tokens):
                return " ".join(output), matched
            return None

        element = elements[element_index]
        if isinstance(element, _Literal):
            if _tokens_match(input_tokens, token_index, element.tokens):
                return step(
                    element_index + 1,
                    token_index + len(element.tokens),
                    (*output, element.text),
                    matched + len(element.tokens),
                )
            return None

        run = numeric_runs.get(element_index)
        if run is not None:
            spoken_digits = _leading_digit_tokens(input_tokens, token_index)
            for count in range(len(spoken_digits), 0, -1):
                filled = _fill_numeric_run(run, spoken_digits[:count])
                if filled is None:
                    continue
                run_output, used_numbers = filled
                if used_numbers != count:
                    continue
                result = step(
                    element_index + len(run),
                    token_index + used_numbers,
                    (*output, *run_output),
                    matched + used_numbers,
                )
                if result is not None:
                    return result

        for choice in element.choices:
            consumed = _match_choice(input_tokens, token_index, choice)
            if consumed is None:
                continue
            result = step(
                element_index + 1,
                token_index + len(consumed),
                (*output, _choice_output(choice, consumed)),
                matched + len(consumed),
            )
            if result is not None:
                return result
        if element.optional:
            return step(element_index + 1, token_index, output, matched)
        return None

    return step(0, 0, (), 0)


def _leading_digit_tokens(
    input_tokens: Sequence[str],
    token_index: int,
) -> tuple[str, ...]:
    digits: list[str] = []
    for token in input_tokens[token_index:]:
        if not token.isdigit():
            break
        digits.append(token)
    return tuple(digits)


def _numeric_runs(elements: Sequence[_Element]) -> dict[int, tuple[_Slot, ...]]:
    runs: dict[int, tuple[_Slot, ...]] = {}
    index = 0
    while index < len(elements):
        element = elements[index]
        if not isinstance(element, _Slot) or not element.is_numeric:
            index += 1
            continue
        run: list[_Slot] = []
        start = index
        while index < len(elements):
            item = elements[index]
            if not isinstance(item, _Slot) or not item.is_numeric:
                break
            run.append(item)
            index += 1
        runs[start] = tuple(run)
    return runs


def _fill_numeric_run(
    run: Sequence[_Slot],
    number_tokens: Sequence[str],
) -> tuple[tuple[str, ...], int] | None:
    if not number_tokens:
        return None
    ranges = tuple(_range_choice(slot) for slot in run)
    if len(run) == 1:
        start, end = ranges[0]
        best: tuple[str, int] | None = None
        digits = ""
        for index, token in enumerate(number_tokens, start=1):
            digits += token
            value = int(digits)
            if value > end:
                break
            if start <= value <= end:
                best = str(value), index
        if best is not None:
            value_text, used_numbers = best
            return (value_text,), used_numbers
        return None

    if not all(start <= 9 and end <= 9 for start, end in ranges):
        return None
    token_count = 0
    digits = ""
    for candidate in number_tokens:
        if len(digits) + len(candidate) > len(run):
            break
        digits += candidate
        token_count += 1
    if not digits:
        return None
    if len(digits) > len(run):
        return None
    if len(digits) < len(run):
        # Zero-pad only: the spoken number alone must determine every digit. A slot
        # whose range does not start at 0 would need a defaulted nonzero digit — abstain.
        if any(start != 0 for start, _end in ranges[: len(run) - len(digits)]):
            return None
        pad = "0" * (len(run) - len(digits))
        digits = f"{pad}{digits}"
    for digit, (start, end) in zip(digits, ranges, strict=True):
        value = int(digit)
        if not start <= value <= end:
            return None
    return tuple(digits), token_count


def _format_numeric_run(run: Sequence[_Slot]) -> str:
    ranges = tuple(_range_choice(slot) for slot in run)
    if len(ranges) == 1:
        start, end = ranges[0]
        return f"<{start}>" if start == end else f"<{start}-{end}>"
    if all(0 <= start <= 9 and 0 <= end <= 9 for start, end in ranges):
        start_text = "".join(str(start) for start, _end in ranges)
        end_text = "".join(str(end) for _start, end in ranges)
        return f"<{start_text}-{end_text}>"
    return " ".join(f"<{start}-{end}>" if start != end else f"<{start}>" for start, end in ranges)


def _phonetic_letter_run(elements: Sequence[_Element], start: int) -> int:
    count = 0
    for element in elements[start:]:
        if (
            not isinstance(element, _Slot)
            or element.optional
            or not _is_phonetic_alphabet_slot(element)
        ):
            break
        count += 1
    return count


def _is_phonetic_alphabet_slot(slot: _Slot) -> bool:
    return (
        bool(slot.choices)
        and {_choice_key(choice) for choice in slot.choices} == _PHONETIC_ALPHABET_KEYS
    )


def _choice_key(choice: _Choice) -> str:
    return " ".join(choice.tokens)


def _format_phonetic_letter_run(count: int) -> str:
    return "<letter>" if count == 1 else f"<{count} letters>"


def _range_choice(slot: _Slot) -> tuple[int, int]:
    range_choices = [choice for choice in slot.choices if choice.is_range]
    if range_choices:
        choice = range_choices[0]
        if choice.range_start is None or choice.range_end is None:
            raise ValueError("expected numeric range choice")
        return choice.range_start, choice.range_end
    numeric_values = [
        int(choice.tokens[0]) for choice in slot.choices if _is_numeric_choice(choice)
    ]
    if not numeric_values:
        raise ValueError("expected numeric choices")
    return min(numeric_values), max(numeric_values)


def _is_numeric_choice(choice: _Choice) -> bool:
    return choice.is_range or (
        len(choice.tokens) == 1 and choice.tokens[0].isdigit() and len(choice.tokens[0]) == 1
    )


def _format_slot(slot: _Slot) -> str:
    if _is_phonetic_alphabet_slot(slot):
        return "(<letter>)" if slot.optional else "<letter>"
    rendered = "/".join(_format_choice(choice) for choice in slot.choices)
    if not rendered:
        return ""
    return f"({rendered})" if slot.optional else rendered


def _format_choice(choice: _Choice) -> str:
    if choice.is_range:
        if choice.range_start is None or choice.range_end is None:
            return choice.text
        if choice.range_start == choice.range_end:
            return str(choice.range_start)
        return f"<{choice.range_start}-{choice.range_end}>"
    if choice.tokens and all(token.isdigit() for token in choice.tokens):
        return "".join(choice.tokens)
    return choice.text


def _match_choice(
    input_tokens: Sequence[str],
    token_index: int,
    choice: _Choice,
) -> tuple[str, ...] | None:
    if choice.is_range:
        if token_index >= len(input_tokens):
            return None
        token = input_tokens[token_index]
        if not token.isdigit():
            return None
        value = int(token)
        if choice.range_start is None or choice.range_end is None:
            return None
        if choice.range_start <= value <= choice.range_end:
            return (token,)
        return None
    if _tokens_match(input_tokens, token_index, choice.tokens):
        return tuple(input_tokens[token_index : token_index + len(choice.tokens)])
    return None


def _choice_output(choice: _Choice, consumed: Sequence[str]) -> str:
    if choice.is_range:
        return " ".join(consumed)
    return choice.text


def _tokens_match(
    input_tokens: Sequence[str],
    token_index: int,
    expected: Sequence[str],
) -> bool:
    return tuple(input_tokens[token_index : token_index + len(expected)]) == tuple(expected)


def _aircraft_priority(scope: str, current_aircraft: str | None) -> int:
    tags = tuple(tag.strip() for tag in scope.split(",") if tag.strip() and tag != "global")
    if not tags:
        return 1
    current = _aircraft_key(current_aircraft)
    if not current:
        return 0
    if any(_tags_match(_aircraft_key(tag), current) for tag in tags):
        return 2
    return -1


def _tags_match(tag: str, current: str) -> bool:
    return bool(
        tag and current and (tag == current or current.startswith(tag) or tag.startswith(current))
    )


def _aircraft_key(value: str | None) -> str:
    if value is None:
        return ""
    return "".join(character for character in value.casefold() if character.isalnum())


def _tokens(text: str) -> tuple[str, ...]:
    tokens: list[str] = []
    for token in _PUNCTUATION.sub(" ", text.casefold()).split():
        if token in _DIGIT_WORDS:
            tokens.append(_DIGIT_WORDS[token])
        else:
            tokens.append(token)
    return tuple(tokens)
