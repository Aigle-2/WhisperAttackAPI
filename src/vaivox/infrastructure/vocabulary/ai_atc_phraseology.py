"""Open AI_ATC phraseology enrichment for live mission command surfaces.

The entries are linguistic metadata only.  They never contain action indices and are
bound to a live surface by normalized label plus controller semantics.  Source corpus:
the CC0 AI_ATC Nellis kneeboards and VoiceAttack reference (version 2.9.27).
"""

from __future__ import annotations

from collections.abc import Iterable

from vaivox.domain.commands.model import CommandIntent, CommandSemantics

_LABEL_ALIASES: dict[str, tuple[str, ...]] = {
    "request engine start": (
        "Engine Start",
        "Request To Start Engines",
        "Requesting Start",
        "Start",
    ),
    "request taxi to runway": (
        "Request Taxi",
        "Taxi",
        "Taxi Takeoff",
        "Taxi for Takeoff",
        "Request Taxi for Takeoff",
        "Request Taxi for Departure",
        "Request Taxi Clearance",
        "Requesting Taxi Clearance",
        "Requesting Taxi to Active",
        "Taxi to Active",
        "Taxi with the numbers",
    ),
    "request taxi clearance": (
        "Request Taxi",
        "Taxi",
        "Taxi for Takeoff",
        "Request Taxi for Takeoff",
        "Requesting Taxi Clearance",
        "Taxi to Active",
    ),
    "request taxi to parking": (
        "Request Taxi to Park",
        "Taxi to Park",
        "Taxi Park",
        "Taxi to Parking",
        "Clear of Runway",
        "Ground with you",
    ),
    "request takeoff": (
        "Ready",
        "Takeoff",
        "Ready for Takeoff",
        "Ready for Departure",
        "Ready at the Hold",
        "Ready in turn",
        "Requesting Takeoff Clearance",
        "Number One",
        "In sequence",
    ),
    "check in": (
        "Checking In",
        "With you",
        "Departure with you",
        "Airborne Passing",
        "On Frequency",
        "Up on Frequency",
    ),
    "repeat last transmission": (
        "Say Again",
        "Say Again last",
        "Repeat",
    ),
    "traffic in sight": (
        "In Sight",
        "Has Traffic",
        "Tally Ho",
        "Tally Traffic",
        "Visual Contact",
    ),
    "no joy": (
        "Nothing Seen",
        "No Joy Traffic",
        "Negative Traffic",
        "Negative Contact",
    ),
    "missed approach": (
        "Going Missed Approach",
        "Executing the Missed Approach",
        "Making Missed Approach",
    ),
    "say winds": ("Wind Check",),
    "straight in": ("Request Straight In",),
    "overhead": ("Request Overhead", "Request Initial", "Initial"),
    "request approach": ("Request Back to Approach", "Back to Approach", "Request RTB"),
    "request back to radar": ("Back to Radar", "Request Back to Approach"),
    "full stop": ("To Land", "Five Miles To Land", "Base To Land"),
    "touch and go": ("Five Miles Touch and Go", "Base Touch and Go"),
    "low approach": ("Request Low Approach", "Five Miles Request Low Approach"),
}

_INTENT_TEMPLATES: dict[CommandIntent, tuple[str, ...]] = {
    CommandIntent.CLEARANCE_ROUTE: (
        "clearance on request <IFR/VFR> <route>",
        "request clearance <IFR/VFR> <route>",
    ),
    CommandIntent.SQUAWK: ("squawk <code>",),
    CommandIntent.ENGINE_START: ("request engine start", "request to start engines"),
    CommandIntent.TAXI_RUNWAY: (
        "request taxi",
        "request taxi to runway",
        "request taxi for takeoff",
    ),
    CommandIntent.TAXI_PARKING: ("request taxi to parking", "clear of runway"),
    CommandIntent.HOLD_SHORT: ("holding short <runway>",),
    CommandIntent.TAKEOFF: ("request takeoff", "ready for takeoff", "number one"),
    CommandIntent.RUNWAY_CROSSING: ("request clearance to cross <runway>",),
    CommandIntent.CLIMB: ("request <unrestricted/quick> climb <altitude>",),
    CommandIntent.CHECK_IN: (
        "checking in",
        "with you",
        "airborne passing <altitude>",
    ),
    CommandIntent.CHECK_OUT: ("checking out <location>",),
    CommandIntent.REPORT_POSITION: ("reporting <location>", "passing <location>"),
    CommandIntent.VECTOR: ("request vector to <location>",),
    CommandIntent.APPROACH_RECOVERY: ("request <approach/recovery>",),
    CommandIntent.PATTERN_ENTRY: ("request <straight-in/overhead/initial/SFO>",),
    CommandIntent.LANDING_OPTION: ("<position> gear down <landing option>",),
    CommandIntent.TRAFFIC_VISUAL: ("traffic in sight", "visual contact"),
    CommandIntent.RUNWAY_VISUAL: ("runway in sight",),
    CommandIntent.NO_JOY: ("no joy", "negative contact"),
    CommandIntent.MISSED_APPROACH: ("missed approach", "going missed"),
    CommandIntent.REPEAT: ("say again", "repeat last transmission"),
    CommandIntent.IFR_STATUS: ("<request/cancel> IFR",),
    CommandIntent.RTB: ("RTB <IFR/VFR> <route>",),
    CommandIntent.RANGE_ENTRY: ("checking in <gate/location>",),
    CommandIntent.RANGE_EXIT: ("checking out <gate/location>",),
    CommandIntent.WINDS: ("say winds", "wind check"),
    CommandIntent.FLASH: ("flash", "ident"),
}


def ai_atc_aliases(label: str, existing: Iterable[str] = ()) -> tuple[str, ...]:
    """Merge local aliases with open AI_ATC aliases for ``label``."""
    return _unique((*existing, *_LABEL_ALIASES.get(_normalize(label), ())))


def spoken_templates(semantics: CommandSemantics | None) -> tuple[str, ...]:
    """Return player-readable dynamic templates for a classified surface."""
    if semantics is None:
        return ()
    return _INTENT_TEMPLATES.get(semantics.intent, ())


def _normalize(value: str) -> str:
    return " ".join(value.split()).casefold()


def _unique(values: Iterable[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    output: list[str] = []
    for value in values:
        normalized = " ".join(value.split())
        key = normalized.casefold()
        if normalized and key not in seen:
            seen.add(key)
            output.append(normalized)
    return tuple(output)


__all__ = ["ai_atc_aliases", "spoken_templates"]
