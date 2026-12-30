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
    VoiceAttackCommand,
)
from vaivox.domain.commands.radio_intents import (
    addresses_controller,
    agency_from_text,
    classify_live_surface,
    normalize,
    parse_radio_intent,
)
from vaivox.domain.commands.resolver import CommandSurfaceResolver


def _voiceattack(label: str) -> CommandSurface:
    return CommandSurface(
        id=f"voiceattack:{label.casefold().replace(' ', '-')}",
        label=label,
        aliases=(),
        source="voiceattack",
        scope="global",
        dispatch_target=VoiceAttackCommand(label),
    )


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
        # "request clearance to cross <runway>" is a runway crossing, never an IFR
        # route request (the "request clearance" alternative must not shadow it).
        (
            "Tower Lion 5 request clearance to cross runway 21",
            CommandIntent.RUNWAY_CROSSING,
            RadioAgency.TOWER,
        ),
        ("Request clearance", CommandIntent.CLEARANCE_ROUTE, None),
        # "number one" is landing sequencing here, not a takeoff request.
        (
            "Tower Lion 5 number one full stop",
            CommandIntent.LANDING_OPTION,
            RadioAgency.TOWER,
        ),
        # Explicit exit phrasing still checks out (range agency -> RANGE_EXIT).
        (
            "Blackjack Lion 5 departing the area",
            CommandIntent.RANGE_EXIT,
            RadioAgency.RANGE,
        ),
        ("Lion 5 squawk ident", CommandIntent.FLASH, None),
        # Optional articles in the parking direction ("to the parking", "back to").
        (
            "Nellis Ground Lion 5 request taxi to the parking",
            CommandIntent.TAXI_PARKING,
            RadioAgency.GROUND,
        ),
        ("Ground Lion 5 taxi back to parking", CommandIntent.TAXI_PARKING, RadioAgency.GROUND),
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


@pytest.mark.parametrize(
    "text",
    [
        # A bare "departing <fix>" position call is not a check-out.
        "Departure Lion 5 departing JUNNO",
        # "flash" mid-sentence must not fire the transponder leaf.
        "flash the lights",
    ],
)
def test_over_broad_triggers_no_longer_parse_an_intent(text: str) -> None:
    assert parse_radio_intent(text) is None


def test_unavailable_semantic_surface_falls_through_to_an_available_static_command() -> None:
    # Mirror of test_unavailable_fuzzy_f10_falls_through_to_an_available_static_command
    # for the semantic path, with semantics SET (production always sets them): the
    # unavailable F10 taxi leaf must not terminally reject before the fuzzy phase can
    # resolve the available VoiceAttack command.
    f10 = _surface("Request Taxi Clearance", ("AI_ATC", "Nellis AFB", "Ground"), available=False)
    assert f10.semantics is not None  # the production-realistic precondition
    resolver = CommandSurfaceResolver([_voiceattack("Request Taxi Clearance"), f10])

    resolution = resolver.resolve("Requesting taxi clearance")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert isinstance(resolution.surface.dispatch_target, VoiceAttackCommand)
    assert resolution.surface.dispatch_target.command_name == "Request Taxi Clearance"


def test_unavailable_semantic_surface_without_alternative_stays_terminally_rejected() -> None:
    f10 = _surface("Request Taxi Clearance", ("AI_ATC", "Nellis AFB", "Ground"), available=False)
    assert f10.semantics is not None
    resolver = CommandSurfaceResolver([f10])

    resolution = resolver.resolve("Requesting taxi clearance")

    assert resolution.decision is CommandResolutionDecision.REJECTED
    assert resolution.reason_code == "mission_action_inactive"


def test_own_callsign_digit_does_not_tie_break_embedded_gates() -> None:
    # "Lion 5" shares the digit 5 with the "Gate 5" leaf: the semantic entity-token
    # tie-break would abstain, but the verbatim contiguous "Gate 3" label must win
    # (embedded phase runs before intent inference).
    resolver = CommandSurfaceResolver(
        [
            _surface("Gate 3", ("AI_ATC", "Blackjack", "Check in"), action_index=3),
            _surface("Gate 5", ("AI_ATC", "Blackjack", "Check in"), action_index=5),
        ]
    )

    resolution = resolver.resolve("Blackjack Lion 5 checking in Gate 3")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.label == "Gate 3"


def test_verbatim_live_label_wins_over_a_semantic_taxi_intent() -> None:
    resolver = CommandSurfaceResolver(
        [
            _surface("Request Taxi to Runway", ("AI_ATC", "Nellis AFB", "Ground")),
            _surface("FARP ALPHA", ("AI_ATC", "Nellis AFB", "Ground")),
        ]
    )

    resolution = resolver.resolve("request taxi to farp alpha")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.label == "FARP ALPHA"


def test_semantic_intent_does_not_preempt_a_structural_pattern_match() -> None:
    # A live available F10 surface parses the same taxi intent at synthetic 100, but
    # the utterance is a complete structural instantiation of the profile pattern:
    # only a whole-query exact live F10 label may preempt it (ADR-0012).
    resolver = CommandSurfaceResolver(
        [
            _voiceattack("Request Taxi To Runway [0..9]"),
            _surface("Request Taxi to Runway", ("AI_ATC", "Nellis AFB", "Ground")),
        ]
    )

    resolution = resolver.resolve("Request taxi to runway 3")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert isinstance(resolution.surface.dispatch_target, VoiceAttackCommand)
    assert resolution.surface.dispatch_target.command_name == "Request Taxi To Runway 3"


def test_classify_word_boundaries_do_not_misfire_on_parking_or_details() -> None:
    # "par" must not substring-match "parking" and "ils" must not match "details".
    assert classify_live_surface("Request Parking", ("AI_ATC", "Nellis AFB", "Ground")) is None
    assert classify_live_surface("Flight details", ("AI_ATC", "Nellis AFB")) is None


def test_classify_genuine_approach_labels_still_classify() -> None:
    par = classify_live_surface("Request PAR approach", ("AI_ATC", "Nellis AFB", "GCA"))
    assert par is not None
    assert par.intent is CommandIntent.APPROACH_RECOVERY

    ils = classify_live_surface("ILS", ("AI_ATC", "Nellis AFB", "Approach"))
    assert ils is not None
    assert ils.intent is CommandIntent.APPROACH_RECOVERY


def test_bare_digit_leaf_only_classifies_climb_with_altitude_path_context() -> None:
    # A squawk readback leaf like "2001" must not classify as a climb altitude.
    assert classify_live_surface("2001", ("AI_ATC", "Nellis AFB", "Departure", "Squawk")) is None

    fl_leaf = classify_live_surface("FL250", ("AI_ATC", "Nellis AFB", "Departure"))
    assert fl_leaf is not None
    assert fl_leaf.intent is CommandIntent.CLIMB

    altitude_leaf = classify_live_surface("12000", ("AI_ATC", "Nellis AFB", "Climb"))
    assert altitude_leaf is not None
    assert altitude_leaf.intent is CommandIntent.CLIMB


def test_normalize_treats_underscores_as_separators() -> None:
    assert normalize("FARP_ALPHA") == "farp alpha"


def test_underscored_label_still_gains_semantics() -> None:
    semantics = classify_live_surface("REQUEST_TAXI_TO_PARKING", ("AI_ATC", "Ground"))
    assert semantics is not None
    assert semantics.intent is CommandIntent.TAXI_PARKING


def test_agency_alias_followed_by_digits_is_a_flight_callsign_not_an_agency() -> None:
    assert agency_from_text("Sally 51 checking in") is None
    assert agency_from_text("Sally Lion 5 RTB VFR Gate 3") is RadioAgency.NATCF_SALLY


def test_kill_switch_skips_intent_resolution() -> None:
    resolver = CommandSurfaceResolver(
        [_surface("Check in", ("AI_ATC", "Departure"))],
        intent_matching=False,
    )

    resolution = resolver.resolve("Departure Lion 5 airborne passing 2000")

    assert resolution.decision is not CommandResolutionDecision.RESOLVED


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Nellis Ground Lion 5 request taxi", True),
        ("Kobuleti Tower Lion 5 request takeoff", True),
        ("Ground Power Connect", False),
        ("Ground pitot check", False),
        ("Switch Waypoint quatre", False),
    ],
)
def test_ground_crew_commands_are_not_calls_to_a_controller(text: str, expected: bool) -> None:
    assert addresses_controller(text) is expected
