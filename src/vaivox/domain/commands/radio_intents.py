"""Deterministic English ATC intent parsing over live command surfaces.

The parser deliberately recognizes a bounded radio ontology rather than guessing with a
language model.  Live DCS menu entries remain the only executable authority; this module
only joins a spoken intent to a unique compatible surface.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from vaivox.domain.commands.model import (
    CommandIntent,
    CommandSemantics,
    CommandSurface,
    RadioAgency,
    VaicomF10Action,
)

# ``\w`` keeps the underscore, but STT never produces one, so an underscored menu
# label like ``FARP_ALPHA`` must tokenize as separate words to gain semantics and
# entity tokens — treat ``_`` as a separator (mirrors the resolver tokenizer).
_PUNCTUATION = re.compile(r"[^\w\s]|_", flags=re.UNICODE)
#: A radio call names the controller first, after the airfield if any.
_CALL_OPENING_WORDS = 4
_CONTROLLER_WORDS = frozenset({"tower", "departure", "approach", "clearance", "gca"})
_RANGE_AGENCIES = {RadioAgency.RANGE, RadioAgency.NATCF_SALLY, RadioAgency.NATCF_LEE}
_APPROACH_LABEL_TOKENS = re.compile(r"\b(?:approach|recovery|ils|tacan|gca|par)\b")
_CLIMB_PATH_CONTEXT = re.compile(r"\b(?:climb|altitude|level)\b")
_DIGIT_WORDS = frozenset(
    {"zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "niner"}
)
_ENTITY_STOP_WORDS = {
    "action",
    "ai",
    "atc",
    "nellis",
    "afb",
    "request",
    "requesting",
    "report",
    "reporting",
    "vector",
    "vectors",
    "to",
    "for",
    "at",
    "from",
    "is",
    "the",
    "a",
    "an",
    "with",
    "you",
    "check",
    "checking",
    "in",
    "out",
    "approach",
    "recovery",
    "clearance",
    "departure",
    "ground",
    "tower",
    "gca",
    "natcf",
    "sally",
    "lee",
    "blackjack",
    "hammerhead",
}


@dataclass(frozen=True)
class RadioIntentMatch:
    """One deterministic interpretation of an English radio call."""

    intent: CommandIntent
    agency: RadioAgency | None
    matched_pattern: str
    entity_tokens: frozenset[str]


def classify_live_surface(label: str, menu_path: Sequence[str]) -> CommandSemantics | None:
    """Classify a live F10 leaf from its human label and authoritative menu path."""
    normalized_label = normalize(label)
    normalized_path = normalize(" ".join(menu_path))
    full = f"{normalized_path} {normalized_label}".strip()
    agency = _agency_from_path(menu_path)

    intent: CommandIntent | None = None
    if "repeat" in full and "transmission" in full:
        intent = CommandIntent.REPEAT
    elif "squawk" in normalized_label or "readback" in normalized_path:
        intent = CommandIntent.SQUAWK
    elif agency is RadioAgency.CLEARANCE and "departure" in normalized_path:
        intent = CommandIntent.CLEARANCE_ROUTE
    elif "engine start" in normalized_label or "start engine" in normalized_label:
        intent = CommandIntent.ENGINE_START
    elif "taxi" in normalized_label and any(
        token in normalized_label for token in ("park", "parking")
    ):
        intent = CommandIntent.TAXI_PARKING
    elif "taxi" in normalized_label:
        intent = CommandIntent.TAXI_RUNWAY
    elif "hold short" in normalized_label or "holding short" in normalized_label:
        intent = CommandIntent.HOLD_SHORT
    elif "cross" in normalized_label and any(
        token in normalized_label for token in ("runway", "03", "21", "06", "24")
    ):
        intent = CommandIntent.RUNWAY_CROSSING
    elif "takeoff" in normalized_label or "take off" in normalized_label:
        intent = CommandIntent.TAKEOFF
    elif (
        "climb" in normalized_label
        or re.fullmatch(r"fl\d{3,5}", normalized_label)
        or (
            # A bare 3-5 digit leaf is only a climb altitude when the menu path says
            # so — a squawk readback leaf like "2001" must not classify as CLIMB.
            re.fullmatch(r"\d{3,5}", normalized_label)
            and _CLIMB_PATH_CONTEXT.search(normalized_path) is not None
        )
    ):
        intent = CommandIntent.CLIMB
    elif "runway in sight" in normalized_label:
        intent = CommandIntent.RUNWAY_VISUAL
    elif "traffic in sight" in normalized_label or "visual contact" in normalized_label:
        intent = CommandIntent.TRAFFIC_VISUAL
    elif "no joy" in normalized_label or "negative contact" in normalized_label:
        intent = CommandIntent.NO_JOY
    elif "missed" in normalized_label or "missed approach" in full:
        intent = CommandIntent.MISSED_APPROACH
    elif "say winds" in normalized_label or "wind check" in normalized_label:
        intent = CommandIntent.WINDS
    elif normalized_label == "flash" or " ident" in f" {normalized_label}":
        intent = CommandIntent.FLASH
    elif "closed traffic" in normalized_label or any(
        token in normalized_label
        for token in ("full stop", "touch and go", "low approach", "option")
    ):
        intent = CommandIntent.LANDING_OPTION
    elif any(
        token in normalized_label
        for token in (
            "straight in",
            "overhead",
            "initial",
            "high tactical",
            "sfo",
            "high key",
            "low key",
            "base key",
        )
    ):
        intent = CommandIntent.PATTERN_ENTRY
    elif any(
        token in normalized_label
        for token in ("back to radar", "back to tower", "stay with tower", "request departure")
    ):
        intent = CommandIntent.APPROACH_RECOVERY
    elif "vector" in full:
        intent = CommandIntent.VECTOR
    elif "report" in full:
        intent = CommandIntent.REPORT_POSITION
    elif any(token in full for token in ("check out", "checkout", "request egress")):
        intent = CommandIntent.RANGE_EXIT if agency in _RANGE_AGENCIES else CommandIntent.CHECK_OUT
    elif "check in" in full or "checkin" in full:
        intent = CommandIntent.RANGE_ENTRY if agency in _RANGE_AGENCIES else CommandIntent.CHECK_IN
    elif (
        agency in _RANGE_AGENCIES
        and any(token in normalized_path for token in ("vfr", "ifr"))
        and re.search(r"\b(?:gate\s+\d|nixon|sarah|silverbow)\b", normalized_label)
    ):
        intent = CommandIntent.RTB
    elif any(
        token in normalized_label for token in ("cancel ifr", "request ifr", "request vfr")
    ) or (agency in {RadioAgency.APPROACH, RadioAgency.GCA} and normalized_label in {"ifr", "vfr"}):
        intent = CommandIntent.IFR_STATUS
    elif "rtb" in normalized_label:
        intent = CommandIntent.RTB
    elif _APPROACH_LABEL_TOKENS.search(normalized_label) is not None:
        # Word-boundary matching: "par" must not fire on "parking"/"depart" and "ils"
        # must not fire on "details" — a "Request Parking" leaf is not an approach.
        intent = CommandIntent.APPROACH_RECOVERY
    elif agency in _RANGE_AGENCIES and "check in" in normalized_path:
        intent = CommandIntent.RANGE_ENTRY
    elif agency in _RANGE_AGENCIES and "check out" in normalized_path:
        intent = CommandIntent.RANGE_EXIT

    return None if intent is None else CommandSemantics(intent, agency)


def parse_radio_intent(text: str) -> RadioIntentMatch | None:
    """Parse a bounded English ATC intent from reconciled text."""
    query = normalize(text)
    if not query:
        return None
    agency = agency_from_text(query)

    patterns: tuple[tuple[CommandIntent, str, str], ...] = (
        (CommandIntent.REPEAT, r"\b(?:say again|repeat(?: last transmission)?)\b", "say again"),
        (CommandIntent.SQUAWK, r"\bsquawk\s+\d", "squawk <code>"),
        (
            # "request clearance to cross ..." is a runway crossing, never an IFR
            # route request — the lookahead lets RUNWAY_CROSSING claim it below.
            CommandIntent.CLEARANCE_ROUTE,
            r"\b(?:clearance on request|request clearance(?!\s+to\s+cross))\b",
            "clearance on request <route>",
        ),
        (
            CommandIntent.ENGINE_START,
            r"\b(?:request(?:ing)?(?: to)? )?(?:engine start|start engines?)\b",
            "request engine start",
        ),
        (
            CommandIntent.TAXI_PARKING,
            r"\b(?:request(?:ing)? )?taxi(?: back)?(?: to)?(?: the)? (?:park|parking)\b",
            "request taxi to parking",
        ),
        (
            CommandIntent.RUNWAY_CROSSING,
            r"\b(?:request(?:ing)? )?(?:clearance to )?cross(?: runway)?\b",
            "request clearance to cross <runway>",
        ),
        (
            # Takeoff requires actual takeoff/departure vocabulary: bare sequencing
            # phraseology ("number one", "in sequence") also describes a landing
            # sequence and must never fire a takeoff request.
            CommandIntent.TAKEOFF,
            r"\b(?:request(?:ing)? (?:takeoff|take off)(?: clearance)?|"
            r"ready for (?:takeoff|take off|departure)|ready at the hold)\b",
            "ready for takeoff",
        ),
        (
            CommandIntent.TAXI_RUNWAY,
            r"\b(?:request(?:ing)? )?taxi(?: clearance| to (?:the )?"
            r"(?:active|runway)| for (?:takeoff|departure))?\b",
            "request taxi",
        ),
        (CommandIntent.HOLD_SHORT, r"\b(?:hold|holding) short\b", "holding short <runway>"),
        (
            CommandIntent.CLIMB,
            r"\b(?:request(?:ing)? )?(?:unrestricted |quick )?climb\b",
            "request climb <altitude>",
        ),
        (CommandIntent.RUNWAY_VISUAL, r"\brunway in sight\b", "runway in sight"),
        (
            CommandIntent.TRAFFIC_VISUAL,
            r"\b(?:traffic in sight|tally ho|tally traffic|visual contact|has traffic|in sight)\b",
            "traffic in sight",
        ),
        (
            CommandIntent.NO_JOY,
            r"\b(?:no joy|nothing seen|negative (?:contact|traffic))\b",
            "no joy",
        ),
        (
            CommandIntent.MISSED_APPROACH,
            r"\b(?:missed approach|going missed|executing the missed|is missed|making missed)\b",
            "missed approach",
        ),
        (CommandIntent.WINDS, r"\b(?:say winds|wind check)\b", "say winds"),
        (
            # "flash"/"ident" fire only with transponder context or as the final
            # (anchored) word of the call — never mid-sentence ("flash the lights").
            CommandIntent.FLASH,
            r"\b(?:squawk|transponder) (?:flash|ident)\b|\b(?:flash|ident)$",
            "flash",
        ),
        (
            CommandIntent.LANDING_OPTION,
            r"\b(?:full stop|touch and go|low approach|the option|request option)\b",
            "<landing option>",
        ),
        (
            CommandIntent.PATTERN_ENTRY,
            r"\b(?:request(?:ing)? )?(?:straight in|the overhead|overhead|initial|"
            r"high tactical(?: initial| overhead)?|s ?f ?o|high key|low key|base key)\b",
            "<pattern request>",
        ),
        (
            CommandIntent.VECTOR,
            r"\b(?:request(?:ing)? )?vectors?(?: to| for)?\b",
            "request vector to <location>",
        ),
        (
            CommandIntent.APPROACH_RECOVERY,
            r"\b(?:request(?:ing)? (?:an? )?(?:(?:ils|localizer|tacan|par|gca|"
            r"instrument|high|ifr|vfr) )?(?:approach|recovery|final)|"
            r"(?:ils|localizer|tacan|par|gca) (?:approach|final))\b",
            "request <approach>",
        ),
        (
            CommandIntent.IFR_STATUS,
            r"\b(?:cancel ifr|request ifr(?: pickup)?|request vfr|is ifr|is vfr)\b",
            "<IFR/VFR status>",
        ),
        (CommandIntent.RTB, r"\brtb\b", "RTB <route>"),
        (
            # Bare "departing"/"exiting" is ordinary position phraseology ("departing
            # JUNNO"); a check-out needs explicit exit wording.
            CommandIntent.CHECK_OUT,
            r"\b(?:checking out|check out|"
            r"(?:departing|exiting) (?:the )?(?:area|field|pattern|zone|airspace|range))\b",
            "checking out",
        ),
        (
            CommandIntent.CHECK_IN,
            r"\b(?:airborne passing|with you(?: passing)?|checking in|check in|"
            r"on freq(?:uency)?|up on freq(?:uency)?)\b",
            "airborne passing <altitude>",
        ),
        (CommandIntent.REPORT_POSITION, r"\b(?:reporting|passing)\b", "reporting <location>"),
    )
    for intent, pattern, display in patterns:
        if re.search(pattern, query) is None:
            continue
        if intent is CommandIntent.CHECK_IN and agency in _RANGE_AGENCIES:
            intent = CommandIntent.RANGE_ENTRY
        elif intent is CommandIntent.CHECK_OUT and agency in _RANGE_AGENCIES:
            intent = CommandIntent.RANGE_EXIT
        return RadioIntentMatch(intent, agency, display, _entity_tokens(query))
    if agency is RadioAgency.GROUND and re.search(r"\bstart\b", query):
        return RadioIntentMatch(
            CommandIntent.ENGINE_START,
            agency,
            "start",
            _entity_tokens(query),
        )
    return None


def semantic_candidates(
    match: RadioIntentMatch, surfaces: Iterable[CommandSurface]
) -> tuple[CommandSurface, ...]:
    """Return the unique best *available* semantic surface or tied candidates.

    Only available surfaces qualify: an unavailable F10 action can never dispatch, so
    it must not terminate resolution here — the resolver falls through to its later
    phases, which carry the fail-closed availability discipline (ADR-0012).
    """
    candidates = [
        surface
        for surface in surfaces
        if isinstance(surface.dispatch_target, VaicomF10Action)
        and surface.available
        and surface.semantics is not None
        and surface.semantics.intent is match.intent
        and (
            match.agency is None
            or surface.semantics.agency is None
            or surface.semantics.agency is match.agency
        )
    ]
    if not candidates:
        return ()
    if len(candidates) == 1:
        return tuple(candidates)

    scores = {
        surface.id: len(match.entity_tokens & _surface_entity_tokens(surface))
        for surface in candidates
    }
    best_score = max(scores.values())
    if best_score <= 0:
        return tuple(candidates)
    return tuple(surface for surface in candidates if scores[surface.id] == best_score)


def addresses_controller(text: str) -> bool:
    """Return whether ``text`` sounds like a call to a controller, at any airfield.

    "Ground" alone proves nothing, as ground crew commands use it too ("Ground Power
    Connect"), so it only counts along with a request a controller handles.
    """
    agency = agency_from_text(text)
    if agency is not None and agency is not RadioAgency.GROUND:
        return True
    opening = normalize(text).split()[:_CALL_OPENING_WORDS]
    if _CONTROLLER_WORDS.intersection(opening):
        return True
    return "ground" in opening and parse_radio_intent(text) is not None


def agency_from_text(text: str) -> RadioAgency | None:
    """Extract a controller named at the start of a normalized radio call.

    An agency alias immediately followed by a digit token ("Sally 51 ...") is the
    speaker's own flight callsign, not the controller being addressed, and never
    matches.
    """
    normalized = normalize(text)
    if normalized.startswith("nellis "):
        normalized = normalized[7:]
    checks: tuple[tuple[RadioAgency, tuple[str, ...]], ...] = (
        (RadioAgency.NATCF_SALLY, ("natcf sally", "sally")),
        (RadioAgency.NATCF_LEE, ("natcf lee", "lee")),
        (RadioAgency.RANGE, ("blackjack", "hammerhead", "range control")),
        (RadioAgency.CLEARANCE, ("clearance delivery", "clearance")),
        (RadioAgency.GROUND, ("ground",)),
        (RadioAgency.TOWER, ("tower",)),
        (RadioAgency.DEPARTURE, ("departure",)),
        (RadioAgency.GCA, ("gca",)),
        (RadioAgency.APPROACH, ("approach",)),
    )
    for agency, aliases in checks:
        for alias in aliases:
            if normalized == alias:
                return agency
            prefix = f"{alias} "
            if not normalized.startswith(prefix):
                continue
            following = normalized[len(prefix) :].split(maxsplit=1)[0]
            if following.isdigit() or following in _DIGIT_WORDS:
                continue
            return agency
    return None


def _agency_from_path(menu_path: Sequence[str]) -> RadioAgency | None:
    for part in menu_path:
        normalized = normalize(part)
        checks: tuple[tuple[RadioAgency, tuple[str, ...]], ...] = (
            (RadioAgency.NATCF_SALLY, ("natcf sally", "sally")),
            (RadioAgency.NATCF_LEE, ("natcf lee", "lee")),
            (RadioAgency.RANGE, ("blackjack", "hammerhead", "range control")),
            (RadioAgency.CLEARANCE, ("clearance", "clearance delivery")),
            (RadioAgency.GROUND, ("ground", "ground control")),
            (RadioAgency.TOWER, ("tower",)),
            (RadioAgency.DEPARTURE, ("departure",)),
            (RadioAgency.GCA, ("gca",)),
            (RadioAgency.APPROACH, ("approach",)),
        )
        for agency, aliases in checks:
            if normalized in aliases:
                return agency
    return None


def normalize(text: str) -> str:
    """Normalize punctuation, casing, and whitespace for deterministic matching."""
    return " ".join(_PUNCTUATION.sub(" ", text.casefold()).split())


def _entity_tokens(text: str) -> frozenset[str]:
    return frozenset(token for token in normalize(text).split() if token not in _ENTITY_STOP_WORDS)


def _surface_entity_tokens(surface: CommandSurface) -> frozenset[str]:
    target = surface.dispatch_target
    assert isinstance(target, VaicomF10Action)
    return _entity_tokens(" ".join((*(target.menu_path or ()), surface.label)))


__all__ = [
    "RadioIntentMatch",
    "agency_from_text",
    "classify_live_surface",
    "normalize",
    "parse_radio_intent",
    "semantic_candidates",
]
