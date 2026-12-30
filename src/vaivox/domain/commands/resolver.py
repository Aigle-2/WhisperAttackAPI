"""Resolve reconciled text to typed command surfaces.

The resolver is deliberately pure: it knows about command surfaces and dispatch target
types, but it performs no I/O and does not dispatch anything. This keeps VAICOM/DCS and
VoiceAttack mechanics in adapters while letting the application route by typed intent.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace

from rapidfuzz import fuzz

from vaivox.domain.commands.aircraft_commands import AircraftCommands, describe_choice
from vaivox.domain.commands.dynamic_patterns import (
    PatternMatch,
    best_dynamic_match,
    is_in_aircraft_scope,
)
from vaivox.domain.commands.model import (
    CommandResolution,
    CommandResolutionDecision,
    CommandSurface,
    DispatchTargetKind,
    RadioAgency,
    VaicomF10Action,
    VoiceAttackCommand,
)
from vaivox.domain.commands.radio_intents import (
    addresses_controller,
    agency_from_text,
    parse_radio_intent,
    semantic_candidates,
)
from vaivox.domain.reconciliation.snapper import DEFAULT_HIGH, DEFAULT_LOW, DEFAULT_MARGIN

# ``\w`` keeps the underscore, but STT never produces one, so a mission menu label
# like ``FARP_ALPHA`` must tokenize as two words ("farp alpha") to be reachable by
# voice. Treat ``_`` as a separator (replaced by a space, never deleted).
_PUNCTUATION = re.compile(r"[^\w\s]|_", flags=re.UNICODE)
_KIND_PRIORITY = (DispatchTargetKind.VAICOM_F10_ACTION, DispatchTargetKind.VOICEATTACK)
_CALLSIGN_PREFIXES = (
    ("set", "call", "sign"),
    ("set", "callsign"),
    ("sets", "call", "sign"),
    ("sets", "callsign"),
)
_DIGIT_WORDS = {
    "zero": "0",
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
_COMBINED_CALLSIGN_REASON = (
    "AI_ATC exposes separate callsign-name and digit actions but no safe atomic combined "
    "action; set the name or digit separately"
)


@dataclass(frozen=True)
class _SurfaceScore:
    surface: CommandSurface
    matched_alias: str
    score: float


class CommandSurfaceResolver:
    """Resolve text against a frozen command-surface index.

    Exact matches are resolved before fuzzy matches, with active mission F10 actions
    taking priority over static VoiceAttack commands; when every F10 candidate is
    unavailable, an available VoiceAttack command sharing the phrase wins instead of a
    terminal rejection — in the exact, embedded, semantic, and fuzzy phases alike
    (rejection stays terminal only when no available alternative exists). The static
    phase order is exact → anchored callsign → embedded label → semantic intent →
    fuzzy: verbatim evidence always outranks inference. Multi-token F10 labels may also
    resolve through the anchored ``set call sign <label>`` grammar or when embedded
    contiguously in a longer radio call; the most specific unique label wins. Fuzzy matches
    use the same conservative high/low/margin thresholds as phrase snap, and abstain when
    the best match is too close to the runner-up.

    When the aircraft is known, commands of other aircraft are left out of every phase, and a
    general command the aircraft replaces resolves to the aircraft's own one (ADR-0015).
    """

    def __init__(
        self,
        surfaces: Iterable[CommandSurface],
        high: float = DEFAULT_HIGH,
        low: float = DEFAULT_LOW,
        margin: float = DEFAULT_MARGIN,
        intent_matching: bool = True,
        aircraft_commands: AircraftCommands | None = None,
    ) -> None:
        """Freeze the surface index, resolution thresholds and aircraft policy."""
        self._surfaces = tuple(surfaces)
        self._high = high
        self._low = low
        self._margin = margin
        self._intent_matching = intent_matching
        self._aircraft_commands = aircraft_commands or AircraftCommands()
        self._by_aircraft: dict[str, CommandSurfaceResolver] = {}

    @property
    def surfaces(self) -> tuple[CommandSurface, ...]:
        """The frozen command-surface index."""
        return self._surfaces

    def resolve(self, text: str, current_aircraft: str | None = None) -> CommandResolution:
        """Resolve ``text`` to a command surface or abstain/raw.

        Args:
            text: The reconciled command text before typed dispatch.
            current_aircraft: The aircraft being flown (ADR-0012, ADR-0015), or ``None``
                when unknown. Runtime state is supplied by the caller so the resolver
                itself stays pure.

        Returns:
            A command resolution. Only ``RESOLVED`` should trigger typed dispatch.
            ``ABSTAINED`` carries the best candidate for diagnostics; ``RAW`` means no
            useful surface was found and callers may use their legacy fallback.
        """
        query = _normalize(text)
        if not query:
            return CommandResolution(CommandResolutionDecision.RAW)
        if not current_aircraft:
            return self._resolve_in_scope(text, query, None)

        scoped = self._scoped_to(current_aircraft)
        # A live mission item keeps its priority over any static command of the same name.
        exact = scoped._resolve_exact_class(query)
        if exact is None or not _is_live_mission_action(exact):
            command = self._aircraft_commands.find(text)
            if command is not None and not is_in_aircraft_scope(command.aircraft, current_aircraft):
                # Said word for word, so it is not guessed into something else: VoiceAttack
                # decides, as the pilot may have a command of their own with that name.
                return CommandResolution(
                    CommandResolutionDecision.RESOLVED,
                    surface=_static_surface(command.phrase),
                    matched_alias=command.phrase,
                    score=100.0,
                    reason_code="other_aircraft",
                    reason=(
                        f"'{command.phrase}' is a {'/'.join(command.aircraft)} command, "
                        f"and you are flying the {current_aircraft}"
                    ),
                )
            if command is not None:
                own = self._in_own_words(command.phrase, command.phrase, 100.0, current_aircraft)
                if own is not None:
                    return own
        resolution = scoped._resolve_in_scope(text, query, current_aircraft)
        surface = resolution.surface
        if (
            resolution.decision is CommandResolutionDecision.RESOLVED
            and surface is not None
            and isinstance(surface.dispatch_target, VoiceAttackCommand)
        ):
            own = self._in_own_words(
                surface.dispatch_target.command_name,
                resolution.matched_alias,
                resolution.score,
                current_aircraft,
            )
            if own is not None:
                return own
        return resolution

    def _scoped_to(self, aircraft: str) -> CommandSurfaceResolver:
        """Return this resolver without the static commands of other aircraft."""
        scoped = self._by_aircraft.get(aircraft)
        if scoped is None:
            scoped = CommandSurfaceResolver(
                [
                    surface
                    for surface in self._surfaces
                    if not isinstance(surface.dispatch_target, VoiceAttackCommand)
                    or is_in_aircraft_scope(surface.scope.split(","), aircraft)
                ],
                high=self._high,
                low=self._low,
                margin=self._margin,
                intent_matching=self._intent_matching,
            )
            self._by_aircraft[aircraft] = scoped
        return scoped

    def _in_own_words(
        self, phrase: str, matched_alias: str | None, score: float, aircraft: str
    ) -> CommandResolution | None:
        """Resolve a general command the aircraft replaces to the aircraft's own command."""
        own = self._aircraft_commands.replacements(phrase, aircraft)
        if not own:
            return None
        if len(own) == 1:
            return CommandResolution(
                CommandResolutionDecision.RESOLVED,
                surface=_static_surface(own[0]),
                matched_alias=matched_alias,
                score=score,
            )
        return CommandResolution(
            CommandResolutionDecision.REJECTED,
            surface=replace(_static_surface(phrase), available=False),
            matched_alias=matched_alias,
            score=score,
            reason_code="aircraft_command_choice",
            reason=f"in the {aircraft}, say {describe_choice(own)}",
        )

    def _resolve_in_scope(
        self, text: str, query: str, current_aircraft: str | None
    ) -> CommandResolution:
        """Run every phase over this resolver's own surfaces."""
        if not self._surfaces:
            return CommandResolution(CommandResolutionDecision.RAW)

        # Structural phase (ADR-0012): a complete, ordered instantiation of a bracketed
        # profile pattern dispatches the concretized VoiceAttack command (a true
        # structural exact match, score 100 — never synthetic confidence). The single
        # kind-priority rule: it outranks every static resolution EXCEPT an utterance
        # the static phases resolve to a live, available mission-F10 action at score
        # 100 — the mission ``doAction`` dispatch wins and is never silently rewritten
        # onto the VoiceAttack transport. Partial/garbled evidence yields no structural
        # match and falls through to the static phases below (their conservative
        # abstain bands stay in charge).
        structural = best_dynamic_match(text, self._surfaces, current_aircraft)
        if structural is None:
            return self._resolve_static(query)
        if any(
            surface.available and isinstance(surface.dispatch_target, VaicomF10Action)
            for surface in self._surfaces
        ):
            # Only the exact-class phases (whole-query exact or the anchored callsign
            # grammar) may preempt a complete structural pattern match. The inference
            # phases (embedded, semantic, fuzzy) stamp synthetic 100.0 scores and must
            # never hijack a structurally exact VoiceAttack instantiation (ADR-0012).
            exact = self._resolve_exact_class(query)
            if exact is not None and _is_live_mission_action(exact):
                return exact
        return _structural_resolution(structural)

    def _resolve_static(self, query: str) -> CommandResolution:
        """Run the static phases: exact-class, embedded, semantic, fuzzy — in that order.

        Verbatim evidence always outranks inference: a live label spoken contiguously
        (embedded phase) wins before any semantic intent parse, and the fuzzy phase runs
        last. A semantic ``REJECTED`` (every compatible surface unavailable) is held as
        pending while the fuzzy phase looks for an available alternative — the rejection
        stays terminal only when no alternative exists (ADR-0012 fail-closed).
        """
        exact_class = self._resolve_exact_class(query)
        if exact_class is not None:
            return exact_class

        embedded = self._embedded_label_matches(query)
        if embedded:
            return self._resolve_embedded(embedded, query)

        semantic = self._semantic_match(query)
        if semantic is not None and semantic.decision is not CommandResolutionDecision.REJECTED:
            return semantic

        fuzzy = self._resolve_fuzzy(query)
        if semantic is not None and fuzzy.decision is not CommandResolutionDecision.RESOLVED:
            # Every semantic candidate was unavailable and no later phase found an
            # available alternative: keep the terminal fail-closed rejection.
            return semantic
        return fuzzy

    def _resolve_exact_class(self, query: str) -> CommandResolution | None:
        """Run the exact-class phases: combined-callsign guard, exact, anchored callsign.

        These resolutions rest on the whole utterance matching verbatim (never a
        synthetic confidence), so they are the only ones allowed to preempt a
        structural dynamic-pattern match in :meth:`resolve`.
        """
        combined = self._combined_callsign_rejection(query)
        if combined is not None:
            return combined

        exact = self._exact_matches(query)
        if exact:
            return self._resolve_exact(exact)

        callsign = self._anchored_callsign_matches(query)
        if callsign:
            return self._resolve_exact(callsign)
        return None

    def _resolve_fuzzy(self, query: str) -> CommandResolution:
        """Run the conservative fuzzy phase (three-band thresholds + runner-up margin)."""
        scored = self._score_surfaces(query)
        if not scored:
            return CommandResolution(CommandResolutionDecision.RAW)

        for position, kind in enumerate(_KIND_PRIORITY):
            best = _best_for_kind(scored, kind)
            if best is None or best.score < self._high:
                continue
            if not best.surface.available and _available_fallthrough(
                scored, _normalize(best.matched_alias), _KIND_PRIORITY[position + 1 :]
            ):
                # A stale unavailable mission action must not mask a live
                # lower-priority candidate answering to the same phrase (same
                # fall-through as the exact phase). Without such an alternative,
                # the unavailable surface still rejects below (fail-closed for F10).
                continue
            runner_up = _runner_up_score(scored, best)
            if best.score - runner_up < self._margin:
                return CommandResolution(
                    CommandResolutionDecision.ABSTAINED,
                    surface=best.surface,
                    matched_alias=best.matched_alias,
                    score=best.score,
                )
            return _resolved_or_rejected(best)

        best_overall = scored[0]
        if (
            _target_kind(best_overall.surface) is DispatchTargetKind.VAICOM_F10_ACTION
            and self._low <= best_overall.score < self._high
            and not addresses_controller(query)
        ):
            # Abstaining on a mission item sends nothing at all. That protects radio calls
            # from being answered by a static command, but "switch waypoint four" is not one
            # just because it faintly looks like "Check in".
            return CommandResolution(
                CommandResolutionDecision.RAW,
                surface=best_overall.surface,
                matched_alias=best_overall.matched_alias,
                score=best_overall.score,
                reason_code="weak_mission_match",
            )
        if best_overall.score >= self._low:
            return CommandResolution(
                CommandResolutionDecision.ABSTAINED,
                surface=best_overall.surface,
                matched_alias=best_overall.matched_alias,
                score=best_overall.score,
            )
        return CommandResolution(
            CommandResolutionDecision.RAW,
            surface=best_overall.surface,
            matched_alias=best_overall.matched_alias,
            score=best_overall.score,
        )

    def _semantic_match(self, query: str) -> CommandResolution | None:
        """Resolve a deterministic ATC intent against compatible live F10 surfaces.

        Returns ``None`` when no intent parses or no surface relates to it. A
        ``REJECTED`` result means every compatible surface is unavailable — the caller
        holds it as pending so the fuzzy phase can still find an available alternative
        (an unavailable F10 surface must never shadow a live static command, ADR-0012).
        """
        if not self._intent_matching:
            return None
        intent = parse_radio_intent(query)
        if intent is None:
            return None
        candidates = semantic_candidates(intent, self._surfaces)
        if candidates:
            best = _SurfaceScore(candidates[0], intent.matched_pattern, 100.0)
            if len({surface.id for surface in candidates}) > 1:
                return CommandResolution(
                    CommandResolutionDecision.ABSTAINED,
                    surface=best.surface,
                    matched_alias=best.matched_alias,
                    score=best.score,
                    reason_code="ambiguous_radio_intent",
                    reason="multiple live F10 actions match the parsed radio intent",
                )
            return _resolved_or_rejected(best)
        unavailable = [
            surface
            for surface in self._surfaces
            if isinstance(surface.dispatch_target, VaicomF10Action)
            and not surface.available
            and surface.semantics is not None
            and surface.semantics.intent is intent.intent
            and (
                intent.agency is None
                or surface.semantics.agency is None
                or surface.semantics.agency is intent.agency
            )
        ]
        if unavailable:
            # Pending rejection: terminal only if no later phase resolves an
            # available alternative (see _resolve_static).
            return _resolved_or_rejected(
                _SurfaceScore(unavailable[0], intent.matched_pattern, 100.0)
            )
        same_intent = [
            surface
            for surface in self._surfaces
            if isinstance(surface.dispatch_target, VaicomF10Action)
            and surface.semantics is not None
            and surface.semantics.intent is intent.intent
        ]
        if same_intent:
            return CommandResolution(
                CommandResolutionDecision.ABSTAINED,
                surface=same_intent[0],
                matched_alias=intent.matched_pattern,
                score=100.0,
                reason_code="radio_intent_context_mismatch",
                reason=("the parsed radio agency does not match a compatible live F10 action"),
            )
        return None

    def _exact_matches(self, query: str) -> list[_SurfaceScore]:
        matches: list[_SurfaceScore] = []
        for surface in self._surfaces:
            for alias in surface.all_phrases():
                if _normalize(alias) == query:
                    matches.append(_SurfaceScore(surface, alias, 100.0))
                    break
        return matches

    def _resolve_exact(self, matches: Sequence[_SurfaceScore]) -> CommandResolution:
        for position, kind in enumerate(_KIND_PRIORITY):
            same_kind = [match for match in matches if _target_kind(match.surface) is kind]
            if not same_kind:
                continue
            available = [match for match in same_kind if match.surface.available]
            if not available and _available_fallthrough(
                matches,
                _normalize(same_kind[0].matched_alias),
                _KIND_PRIORITY[position + 1 :],
            ):
                # A stale unavailable mission action must not shadow a live exact
                # match of a lower-priority kind (e.g. a static VoiceAttack command
                # sharing the same alias). Without such an alternative, the
                # unavailable surface still rejects below (fail-closed for F10).
                continue
            if available:
                same_kind = available
            ids = {match.surface.id for match in same_kind}
            if len(ids) > 1:
                best = same_kind[0]
                return CommandResolution(
                    CommandResolutionDecision.ABSTAINED,
                    surface=best.surface,
                    matched_alias=best.matched_alias,
                    score=100.0,
                )
            best = same_kind[0]
            return _resolved_or_rejected(best)
        return CommandResolution(CommandResolutionDecision.RAW)

    def _combined_callsign_rejection(self, query: str) -> CommandResolution | None:
        """Reject ``set callsign <name> <digits>`` before any legacy fallback.

        Spoken digit words are normalized first so "set callsign chaos two" compares
        against a live combined label like "Chaos 2" (and is then resolved by the
        anchored grammar rather than terminally rejected).
        """
        remainder = _callsign_remainder(query)
        if remainder is None or len(remainder) < 2:
            return None
        remainder = _digit_normalized(remainder)
        whole = " ".join(remainder)
        if any(
            isinstance(candidate.dispatch_target, VaicomF10Action)
            and _normalize(candidate.label) == whole
            for candidate in self._surfaces
        ):
            # The full remainder IS a live F10 label (e.g. a mission exposing both
            # "CHAOS" and "CHAOS 2"): the anchored grammar resolves it exactly, so the
            # combined-callsign rejection must not shadow it.
            return None
        for split in range(1, len(remainder)):
            name = " ".join(remainder[:split])
            digits = remainder[split:]
            if not all(_is_callsign_number_token(token) for token in digits):
                continue
            surface = next(
                (
                    candidate
                    for candidate in self._surfaces
                    if isinstance(candidate.dispatch_target, VaicomF10Action)
                    and any(character.isalpha() for character in candidate.label)
                    and _normalize(candidate.label) == name
                ),
                None,
            )
            if surface is not None:
                return CommandResolution(
                    CommandResolutionDecision.REJECTED,
                    surface=surface,
                    matched_alias=surface.label,
                    score=100.0,
                    reason_code="combined_callsign_unsupported",
                    reason=_COMBINED_CALLSIGN_REASON,
                )
        return None

    def _anchored_callsign_matches(self, query: str) -> list[_SurfaceScore]:
        """Match ``set call sign|callsign <label>`` to an exact F10 label."""
        remainder = _callsign_remainder(query)
        if remainder is None:
            return []
        requested = _callsign_requested_label(_digit_normalized(remainder))
        if requested is None:
            return []
        requested_label, requires_digit_surface = requested
        return [
            _SurfaceScore(surface, surface.label, 100.0)
            for surface in self._surfaces
            if isinstance(surface.dispatch_target, VaicomF10Action)
            and _normalize(surface.label) == requested_label
            and (not requires_digit_surface or _is_callsign_digit_surface(surface))
        ]

    def _embedded_label_matches(self, query: str) -> list[_SurfaceScore]:
        """Find multi-token F10 labels embedded contiguously in ``query``.

        When intent matching is enabled and the utterance names a radio agency, a
        surface whose semantics carry a *different* agency is excluded — a verbatim
        alias must not cross-dispatch against an explicitly addressed controller
        (the semantic phase then reports the context mismatch).
        """
        query_tokens = tuple(query.split())
        query_agency = agency_from_text(query) if self._intent_matching else None
        matches: list[_SurfaceScore] = []
        for surface in self._surfaces:
            if not isinstance(surface.dispatch_target, VaicomF10Action):
                continue
            if not _agency_compatible(query_agency, surface):
                continue
            for phrase in surface.embedded_phrases():
                phrase_tokens = tuple(_normalize(phrase).split())
                if len(phrase_tokens) < 2:
                    continue
                if _contains_contiguous_tokens(query_tokens, phrase_tokens):
                    matches.append(_SurfaceScore(surface, phrase, 100.0))
        return matches

    def _resolve_embedded(self, matches: Sequence[_SurfaceScore], query: str) -> CommandResolution:
        """Resolve the unique most-specific embedded label, or fail closed.

        Availability is filtered *before* the specificity cut: a longer but stale
        unavailable label must not shadow a shorter live one. When nothing available
        remains, the unavailable pool keeps the fail-closed rejection (with the static
        homonym fall-through below).
        """
        available_matches = [match for match in matches if match.surface.available]
        pool = available_matches or list(matches)
        specificity = max(_embedded_specificity(match) for match in pool)
        most_specific = [match for match in pool if _embedded_specificity(match) == specificity]
        if len({match.surface.id for match in most_specific}) > 1:
            context_scores = {
                match.surface.id: _path_context_score(query, match.surface)
                for match in most_specific
            }
            best_context = max(context_scores.values())
            if best_context > 0:
                most_specific = [
                    match
                    for match in most_specific
                    if context_scores[match.surface.id] == best_context
                ]
        best = most_specific[0]
        if len({match.surface.id for match in most_specific}) > 1:
            return CommandResolution(
                CommandResolutionDecision.ABSTAINED,
                surface=best.surface,
                matched_alias=best.matched_alias,
                score=100.0,
            )
        if not best.surface.available:
            fallthrough = _static_homonym_fallthrough(self._surfaces, best)
            if fallthrough is not None:
                return fallthrough
        return _resolved_or_rejected(best)

    def _score_surfaces(self, query: str) -> tuple[_SurfaceScore, ...]:
        best_by_surface: dict[str, _SurfaceScore] = {}
        for surface in self._surfaces:
            if (
                isinstance(surface.dispatch_target, VaicomF10Action)
                and len(_normalize(surface.label).split()) < 2
            ):
                # Single-token live menu entries (especially callsigns and digits) are
                # too weak to infer from surrounding speech. They remain available via
                # the whole-query exact phase above.
                continue
            for alias in surface.all_phrases():
                score = _score(query, _normalize(alias), surface)
                current = best_by_surface.get(surface.id)
                if current is None or score > current.score:
                    best_by_surface[surface.id] = _SurfaceScore(surface, alias, score)
        return tuple(
            sorted(
                best_by_surface.values(),
                key=lambda item: (item.score, _priority(item.surface)),
                reverse=True,
            )
        )


def _is_live_mission_action(resolution: CommandResolution) -> bool:
    surface = resolution.surface
    return (
        resolution.decision is CommandResolutionDecision.RESOLVED
        and surface is not None
        and surface.available
        and isinstance(surface.dispatch_target, VaicomF10Action)
    )


def _static_surface(phrase: str) -> CommandSurface:
    return CommandSurface(
        id=f"voiceattack:{_normalize(phrase).replace(' ', '-')}",
        label=phrase,
        aliases=(),
        source="voiceattack",
        scope="global",
        dispatch_target=VoiceAttackCommand(phrase),
    )


def _best_for_kind(
    scored: Sequence[_SurfaceScore], kind: DispatchTargetKind
) -> _SurfaceScore | None:
    for item in scored:
        if _target_kind(item.surface) is kind:
            return item
    return None


def _available_fallthrough(
    candidates: Sequence[_SurfaceScore],
    phrase: str,
    kinds: Sequence[DispatchTargetKind],
) -> list[_SurfaceScore]:
    """Return the available candidates of ``kinds`` answering to the same ``phrase``.

    This is the shared fall-through predicate of the exact, embedded, and fuzzy phases
    (ADR-0012): a stale unavailable mission action must not shadow a live surface
    sharing the spoken phrase. An empty result keeps the F10 rejection terminal
    (fail-closed).

    Args:
        candidates: Candidate scores to search (each already carries its matched alias).
        phrase: The normalized phrase the unavailable best candidate matched.
        kinds: Lower-priority dispatch kinds eligible as a fall-through target.

    Returns:
        The available candidates of one of ``kinds`` whose matched alias normalizes to
        ``phrase``, in candidate order.
    """
    return [
        candidate
        for candidate in candidates
        if candidate.surface.available
        and _target_kind(candidate.surface) in kinds
        and _normalize(candidate.matched_alias) == phrase
    ]


def _static_homonym_fallthrough(
    surfaces: Sequence[CommandSurface], match: _SurfaceScore
) -> CommandResolution | None:
    """Resolve an unavailable F10 match to an available static homonym, if any.

    Mirrors the exact-phase fall-through for the embedded phase: the embedded candidate
    pool only ever contains F10 surfaces, so the available static VoiceAttack homonyms
    are looked up in the full surface index instead.

    Args:
        surfaces: The frozen command-surface index.
        match: The unique most-specific embedded match, known to be unavailable.

    Returns:
        The fall-through resolution (resolved, or abstained on ambiguous homonyms), or
        ``None`` when no available alternative exists so the caller keeps the
        fail-closed terminal rejection.
    """
    phrase = _normalize(match.matched_alias)
    candidates = [
        _SurfaceScore(surface, alias, 100.0)
        for surface in surfaces
        for alias in surface.all_phrases()
    ]
    homonyms = _available_fallthrough(candidates, phrase, (DispatchTargetKind.VOICEATTACK,))
    if not homonyms:
        return None
    best = homonyms[0]
    if len({homonym.surface.id for homonym in homonyms}) > 1:
        return CommandResolution(
            CommandResolutionDecision.ABSTAINED,
            surface=best.surface,
            matched_alias=best.matched_alias,
            score=100.0,
        )
    return _resolved_or_rejected(best)


def _runner_up_score(scored: Sequence[_SurfaceScore], best: _SurfaceScore) -> float:
    best_phrase = _normalize(best.matched_alias)
    for item in scored:
        if item.surface.id == best.surface.id:
            continue
        if not item.surface.available and _normalize(item.matched_alias) == best_phrase:
            # An unavailable homonym cannot dispatch; it must not force an abstention
            # against the live surface carrying the same phrase.
            continue
        return item.score
    return 0.0


def _priority(surface: CommandSurface) -> int:
    kind = _target_kind(surface)
    if kind is DispatchTargetKind.VAICOM_F10_ACTION:
        return 2
    return 1


def _target_kind(surface: CommandSurface) -> DispatchTargetKind:
    return surface.dispatch_target.target_kind


def _embedded_specificity(match: _SurfaceScore) -> tuple[int, int]:
    phrase = _normalize(match.matched_alias)
    return len(phrase.split()), len(phrase)


_CONTEXT_STOP_WORDS = frozenset(
    {"a", "an", "and", "at", "for", "in", "of", "on", "or", "the", "to", "with"}
)


def _path_context_score(query: str, surface: CommandSurface) -> int:
    """Count the meaningful menu-path tokens the utterance also mentions.

    Tie-break for equally specific embedded labels: when the same label lives under
    two different menus, the surface whose menu path shares the most *meaningful*
    tokens with the spoken call wins. Stop words and very short tokens (two characters
    or fewer) never count — they carry no disambiguating signal — and an equal count
    keeps the ambiguity, so the caller abstains rather than picking by index order.
    """
    target = surface.dispatch_target
    if not isinstance(target, VaicomF10Action):
        return 0
    query_tokens = _meaningful_tokens(query)
    path_tokens = _meaningful_tokens(_normalize(" ".join(target.menu_path or ())))
    return len(query_tokens & path_tokens)


def _meaningful_tokens(text: str) -> set[str]:
    return {token for token in text.split() if len(token) > 2 and token not in _CONTEXT_STOP_WORDS}


def _agency_compatible(query_agency: RadioAgency | None, surface: CommandSurface) -> bool:
    if query_agency is None or surface.semantics is None or surface.semantics.agency is None:
        return True
    return surface.semantics.agency is query_agency


def _digit_normalized(tokens: tuple[str, ...]) -> tuple[str, ...]:
    """Map spoken digit words ("two") to their digit form ("2"), other tokens as-is."""
    return tuple(_DIGIT_WORDS.get(token, token) for token in tokens)


def _resolved_or_rejected(match: _SurfaceScore) -> CommandResolution:
    surface = match.surface
    if not surface.available:
        return CommandResolution(
            CommandResolutionDecision.REJECTED,
            surface=surface,
            matched_alias=match.matched_alias,
            score=match.score,
            reason_code="mission_action_inactive",
            reason=surface.unavailable_reason or "mission action is not currently available",
        )
    return CommandResolution(
        CommandResolutionDecision.RESOLVED,
        surface=surface,
        matched_alias=match.matched_alias,
        score=match.score,
    )


def _structural_resolution(match: PatternMatch) -> CommandResolution:
    """Freeze a structural pattern match into a resolved command resolution.

    The matched surface is re-issued with the **concretized** command text as its
    dispatch target (slots filled with the spoken values) — the profile pattern is the
    label users see; the concrete utterance is what VoiceAttack can execute.
    """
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


def _callsign_remainder(query: str) -> tuple[str, ...] | None:
    tokens = tuple(query.split())
    for prefix in _CALLSIGN_PREFIXES:
        if tokens[: len(prefix)] == prefix:
            remainder = tokens[len(prefix) :]
            return remainder or None
    return None


def _callsign_requested_label(remainder: tuple[str, ...]) -> tuple[str, bool] | None:
    """Return the live F10 label requested by an anchored callsign phrase.

    AI_ATC's ``Set Integer`` menu exposes only one digit leaf per flight number. Operators
    still naturally say their full DCS callsign number (for example ``13``); route that to
    the leading digit leaf while keeping generic embedded digit matching disabled.
    """
    if remainder[:1] in (("digit",), ("digits",)):
        remainder = remainder[1:]
    if not remainder:
        return None

    number = _callsign_number_digits(remainder)
    if number is not None:
        return number[0], True

    if not any(token.isalpha() for token in remainder):
        return None
    return " ".join(remainder), False


def _callsign_number_digits(tokens: tuple[str, ...]) -> str | None:
    digits: list[str] = []
    for token in tokens:
        normalized = _normalize(token)
        if normalized.isdigit() and len(normalized) <= 2:
            digits.append(normalized)
            continue
        digit = _DIGIT_WORDS.get(normalized)
        if digit is None:
            return None
        digits.append(digit)
    joined = "".join(digits)
    if 1 <= len(joined) <= 2:
        return joined
    return None


def _is_callsign_number_token(token: str) -> bool:
    normalized = _normalize(token)
    return (normalized.isdigit() and len(normalized) <= 2) or normalized in _DIGIT_WORDS


def _is_callsign_digit_surface(surface: CommandSurface) -> bool:
    target = surface.dispatch_target
    if not isinstance(target, VaicomF10Action):
        return False
    if not target.menu_path:
        return True
    path = _normalize(" ".join(target.menu_path))
    return "set integer" in path or "set callsign" in path or "set call sign" in path


def _contains_contiguous_tokens(query_tokens: Sequence[str], label_tokens: Sequence[str]) -> bool:
    width = len(label_tokens)
    return any(
        tuple(query_tokens[start : start + width]) == tuple(label_tokens)
        for start in range(len(query_tokens) - width + 1)
    )


def _normalize(text: str) -> str:
    """Normalize a surface phrase for matching."""
    return " ".join(_PUNCTUATION.sub(" ", text.casefold()).split())


def _score(query: str, choice: str, surface: CommandSurface) -> float:
    score = fuzz.token_sort_ratio(query, choice)
    if isinstance(surface.dispatch_target, VaicomF10Action):
        # VAICOM-compatible missions often display full radio prompts where the live F10
        # label is embedded near the end. Token-set scoring lets "Clearance ... FLEX NORTH"
        # resolve to the active "FLEX NORTH" action while the runner-up margin still
        # protects against similarly named menu items.
        score = max(score, fuzz.token_set_ratio(query, choice))
    return float(score)
