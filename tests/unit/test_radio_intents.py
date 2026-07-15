"""Tests for deterministic mission-agnostic ATC intent matching."""

from __future__ import annotations

from dataclasses import replace

import pytest

from vaivox.domain.commands.model import (
    CommandIntent,
    CommandResolutionDecision,
    CommandSurface,
    RadioAgency,
    VaicomF10Action,
)
from vaivox.domain.commands.radio_intents import classify_live_surface, parse_radio_intent
from vaivox.domain.commands.resolver import CommandSurfaceResolver


def _surface(
    label: str,
    path: tuple[str, ...],
    *,
    action_index: int = 1,
    available: bool = True,
) -> CommandSurface:
    return CommandSurface(
        id=f"mission:{'/'.join(path)}:{label}",
        label=label,
        aliases=(f"Action {label}",),
        source="mission_f10",
        scope="mission",
        dispatch_target=VaicomF10Action(
            identifier=f"Action {label}",
            label=label,
            action_index=action_index,
            menu_path=path,
        ),
        semantics=classify_live_surface(label, path),
        available=available,
        unavailable_reason=None if available else "not live",
    )


@pytest.mark.parametrize(
    ("text", "intent", "agency"),
    [
        (
            "Clearance Lion 5 clearance on request IFR DREAM 7",
            CommandIntent.CLEARANCE_ROUTE,
            RadioAgency.CLEARANCE,
        ),
        ("Lion 5 squawk 2001", CommandIntent.SQUAWK, None),
        (
            "Nellis Ground Lion 5 request engine start",
            CommandIntent.ENGINE_START,
            RadioAgency.GROUND,
        ),
        ("Nellis Ground Lion 5 request taxi", CommandIntent.TAXI_RUNWAY, RadioAgency.GROUND),
        (
            "Nellis Ground Lion 5 request taxi to parking",
            CommandIntent.TAXI_PARKING,
            RadioAgency.GROUND,
        ),
        (
            "Nellis Tower Lion 5 holding short runway 03 left",
            CommandIntent.HOLD_SHORT,
            RadioAgency.TOWER,
        ),
        ("Nellis Tower Lion 5 ready for takeoff", CommandIntent.TAKEOFF, RadioAgency.TOWER),
        (
            "Nellis Tower Lion 5 clearance to cross runway 03 right",
            CommandIntent.RUNWAY_CROSSING,
            RadioAgency.TOWER,
        ),
        (
            "Nellis Tower Lion 5 request unrestricted climb 12000",
            CommandIntent.CLIMB,
            RadioAgency.TOWER,
        ),
        (
            "Nellis Departure Lion 5 airborne passing 2000",
            CommandIntent.CHECK_IN,
            RadioAgency.DEPARTURE,
        ),
        ("Nellis Tower Lion 5 say again", CommandIntent.REPEAT, RadioAgency.TOWER),
        (
            "Nellis Tower Lion 5 traffic in sight",
            CommandIntent.TRAFFIC_VISUAL,
            RadioAgency.TOWER,
        ),
        (
            "Nellis Tower Lion 5 runway in sight",
            CommandIntent.RUNWAY_VISUAL,
            RadioAgency.TOWER,
        ),
        ("Nellis Tower Lion 5 no joy", CommandIntent.NO_JOY, RadioAgency.TOWER),
        (
            "Nellis Tower Lion 5 going missed approach",
            CommandIntent.MISSED_APPROACH,
            RadioAgency.TOWER,
        ),
        ("Nellis Tower Lion 5 wind check", CommandIntent.WINDS, RadioAgency.TOWER),
        ("Departure Lion 5 flash", CommandIntent.FLASH, RadioAgency.DEPARTURE),
        ("Tower Lion 5 request overhead", CommandIntent.PATTERN_ENTRY, RadioAgency.TOWER),
        (
            "Tower Lion 5 left base gear down full stop",
            CommandIntent.LANDING_OPTION,
            RadioAgency.TOWER,
        ),
        (
            "Departure Lion 5 request vector to JUNNO",
            CommandIntent.VECTOR,
            RadioAgency.DEPARTURE,
        ),
        (
            "Departure Lion 5 reporting JUNNO",
            CommandIntent.REPORT_POSITION,
            RadioAgency.DEPARTURE,
        ),
        (
            "Approach Lion 5 cancel IFR",
            CommandIntent.IFR_STATUS,
            RadioAgency.APPROACH,
        ),
        ("Sally Lion 5 RTB VFR Gate 3", CommandIntent.RTB, RadioAgency.NATCF_SALLY),
        ("Blackjack Lion 5 checking in Gate 3", CommandIntent.RANGE_ENTRY, RadioAgency.RANGE),
        (
            "Blackjack Lion 5 checking out Gate 1",
            CommandIntent.RANGE_EXIT,
            RadioAgency.RANGE,
        ),
        (
            "Approach Lion 5 request ILS approach",
            CommandIntent.APPROACH_RECOVERY,
            RadioAgency.APPROACH,
        ),
        (
            "Approach Lion 5 request VFR recovery",
            CommandIntent.APPROACH_RECOVERY,
            RadioAgency.APPROACH,
        ),
    ],
)
def test_parser_extracts_intent_and_agency(
    text: str, intent: CommandIntent, agency: RadioAgency | None
) -> None:
    match = parse_radio_intent(text)

    assert match is not None
    assert match.intent is intent
    assert match.agency is agency


def test_real_operator_failures_resolve_to_the_live_action() -> None:
    surfaces = [
        _surface("Request Taxi to Runway", ("AI_ATC", "Nellis AFB", "Ground")),
        _surface("Request Takeoff", ("AI_ATC", "Nellis AFB", "Tower")),
        _surface("Check in", ("AI_ATC", "Nellis AFB", "Departure")),
        _surface(
            "Repeat last transmission",
            ("AI_ATC", "Nellis AFB", "Other Agency", "Repeat transmission"),
        ),
    ]
    resolver = CommandSurfaceResolver(surfaces)

    cases = {
        "Nellis Ground Lion 5 request taxi": "Request Taxi to Runway",
        "Nellis Tower Lion 5 ready for takeoff": "Request Takeoff",
        "Nellis Departure Lion 5 airborne passing 2000": "Check in",
        "Nellis Tower Lion 5 say again": "Repeat last transmission",
    }
    for text, expected in cases.items():
        resolution = resolver.resolve(text)
        assert resolution.decision is CommandResolutionDecision.RESOLVED
        assert resolution.surface is not None
        assert resolution.surface.label == expected


def test_taxi_for_takeoff_does_not_select_takeoff() -> None:
    resolver = CommandSurfaceResolver(
        [
            _surface("Request Taxi to Runway", ("AI_ATC", "Ground")),
            _surface("Request Takeoff", ("AI_ATC", "Tower")),
        ]
    )

    resolution = resolver.resolve("Nellis Ground Lion 5 request taxi for takeoff")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.label == "Request Taxi to Runway"


def test_explicit_wrong_agency_does_not_cross_dispatch() -> None:
    surface = replace(
        _surface("Request Takeoff", ("AI_ATC", "Tower")),
        semantic_aliases=("Ready for Takeoff",),
    )
    resolver = CommandSurfaceResolver([surface])

    resolution = resolver.resolve("Nellis Ground Lion 5 ready for takeoff")

    assert resolution.decision is not CommandResolutionDecision.RESOLVED
    assert resolution.reason_code == "radio_intent_context_mismatch"


def test_duplicate_semantic_surfaces_abstain() -> None:
    resolver = CommandSurfaceResolver(
        [
            _surface("Request Takeoff", ("AI_ATC", "Tower", "One"), action_index=1),
            _surface("Request Takeoff", ("AI_ATC", "Tower", "Two"), action_index=2),
        ]
    )

    resolution = resolver.resolve("Nellis Tower Lion 5 ready for takeoff")

    assert resolution.decision is CommandResolutionDecision.ABSTAINED
    assert resolution.reason_code == "ambiguous_radio_intent"


def test_entity_tokens_choose_the_correct_range_leaf() -> None:
    resolver = CommandSurfaceResolver(
        [
            _surface("Gate 3", ("AI_ATC", "Blackjack", "Check in"), action_index=3),
            _surface("Gate 4", ("AI_ATC", "Blackjack", "Check in"), action_index=4),
        ]
    )

    resolution = resolver.resolve("Blackjack Lion 5 checking in Gate 3")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.label == "Gate 3"


def test_inactive_semantic_surface_is_terminally_rejected() -> None:
    resolver = CommandSurfaceResolver(
        [_surface("Check in", ("AI_ATC", "Departure"), available=False)]
    )

    resolution = resolver.resolve("Departure Lion 5 airborne passing 2000")

    assert resolution.decision is CommandResolutionDecision.REJECTED
    assert resolution.reason_code == "mission_action_inactive"


def test_kill_switch_skips_intent_resolution() -> None:
    resolver = CommandSurfaceResolver(
        [_surface("Check in", ("AI_ATC", "Departure"))],
        intent_matching=False,
    )

    resolution = resolver.resolve("Departure Lion 5 airborne passing 2000")

    assert resolution.decision is not CommandResolutionDecision.RESOLVED
