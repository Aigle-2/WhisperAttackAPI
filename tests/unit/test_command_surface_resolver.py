"""Unit tests for typed command-surface resolution."""

from __future__ import annotations

import pytest

from vaivox.domain.commands.model import (
    CommandResolutionDecision,
    CommandSurface,
    VaicomF10Action,
    VoiceAttackCommand,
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


def _f10(
    label: str,
    identifier: str | None = None,
    menu_path: tuple[str, ...] = (),
    available: bool = True,
) -> CommandSurface:
    identifier = identifier or f"Action {label}"
    return CommandSurface(
        id=f"mission_f10:{identifier.casefold().replace(' ', '-')}",
        label=label,
        aliases=(identifier, f"Request a {label}"),
        source="mission_f10",
        scope="mission",
        dispatch_target=VaicomF10Action(
            identifier=identifier,
            label=label,
            command_id=20042,
            action_index=3 if available else None,
            menu_path=menu_path,
        ),
        available=available,
        unavailable_reason=None if available else "no live F10 handshake",
    )


def _live_like_f10_menu() -> list[CommandSurface]:
    labels = [
        "DREAM 7",
        "FYTTR 7",
        "MORMON MESA 8",
        "FLEX NORTH",
        "FLEX WEST",
        "Request Engine Start",
        "Lion",
        "Chaos",
        *(str(digit) for digit in range(10)),
    ]
    return [_f10(label) for label in labels]


def test_flex_north_resolves_to_f10_not_voiceattack() -> None:
    resolver = CommandSurfaceResolver([_voiceattack("FLEX NORTH"), _f10("FLEX NORTH")])

    resolution = resolver.resolve("FLEX NORTH")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert isinstance(resolution.surface.dispatch_target, VaicomF10Action)
    assert resolution.surface.dispatch_target.identifier == "Action FLEX NORTH"


def test_action_identifier_is_a_diagnostic_alias_not_a_voiceattack_command() -> None:
    resolver = CommandSurfaceResolver([_voiceattack("Action FLEX NORTH"), _f10("FLEX NORTH")])

    resolution = resolver.resolve("Action FLEX NORTH")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert isinstance(resolution.surface.dispatch_target, VaicomF10Action)
    assert resolution.matched_alias == "Action FLEX NORTH"


def test_request_alias_resolves_to_f10_action() -> None:
    resolver = CommandSurfaceResolver([_f10("FLEX NORTH")])

    resolution = resolver.resolve("Request a FLEX NORTH")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert isinstance(resolution.surface.dispatch_target, VaicomF10Action)


def test_long_ai_atc_prompt_resolves_to_embedded_f10_action_with_numeric_distractors() -> None:
    resolver = CommandSurfaceResolver(_live_like_f10_menu())

    resolution = resolver.resolve("Clearance delivery Uzi61 Clearance on Request VFR FLEX NORTH")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert isinstance(resolution.surface.dispatch_target, VaicomF10Action)
    assert resolution.surface.dispatch_target.identifier == "Action FLEX NORTH"


@pytest.mark.parametrize(
    "transcript",
    [
        "Clearance Lion 6-1 Clearance on request IFR DREAM 7",
        "Clearance delivery Lion 61 Clearance on request IFR DREAM 7",
    ],
)
def test_real_clearance_calls_resolve_dream_7_with_numeric_distractors(
    transcript: str,
) -> None:
    resolver = CommandSurfaceResolver(_live_like_f10_menu())

    resolution = resolver.resolve(transcript)

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.label == "DREAM 7"
    assert resolution.matched_alias == "DREAM 7"


def test_long_engine_start_call_resolves_with_numeric_distractors() -> None:
    resolver = CommandSurfaceResolver(_live_like_f10_menu())

    resolution = resolver.resolve("Ground Lion 6 1 request engine start")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.label == "Request Engine Start"


def test_bare_digit_still_resolves_as_an_exact_f10_command() -> None:
    resolver = CommandSurfaceResolver(_live_like_f10_menu())

    resolution = resolver.resolve("7")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.label == "7"


@pytest.mark.parametrize(
    "query",
    [
        "Set call sign Chaos",
        "Set callsign Chaos",
        "Sets call sign Chaos",
        "Sets callsign Chaos",
    ],
)
def test_anchored_callsign_phrase_resolves_a_single_token_f10_label(query: str) -> None:
    resolver = CommandSurfaceResolver(_live_like_f10_menu())

    resolution = resolver.resolve(query)

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.label == "Chaos"
    assert resolution.matched_alias == "Chaos"


@pytest.mark.parametrize(
    "query",
    [
        "Approach report callsign Chaos",
    ],
)
def test_callsign_grammar_rejects_unanchored_phrases(query: str) -> None:
    resolver = CommandSurfaceResolver(_live_like_f10_menu())

    resolution = resolver.resolve(query)

    assert resolution.decision is not CommandResolutionDecision.RESOLVED


@pytest.mark.parametrize("query", ["Set callsign 7", "Set callsign digit seven"])
def test_callsign_digit_grammar_resolves_an_exact_numeric_leaf(query: str) -> None:
    resolver = CommandSurfaceResolver(_live_like_f10_menu())

    resolution = resolver.resolve(query)

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.label == "7"


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("Set call sign 13", "1"),
        ("Set callsign 1 3", "1"),
        ("Set callsign one three", "1"),
        ("Set callsign 61", "6"),
    ],
)
def test_callsign_number_uses_the_ai_atc_set_integer_leaf(
    query: str,
    expected: str,
) -> None:
    resolver = CommandSurfaceResolver(_live_like_f10_menu())

    resolution = resolver.resolve(query)

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.label == expected


def test_callsign_number_does_not_resolve_an_unrelated_numeric_surface() -> None:
    resolver = CommandSurfaceResolver([_f10("13", menu_path=("Runway",))])

    resolution = resolver.resolve("Set callsign 13")

    assert resolution.decision is not CommandResolutionDecision.RESOLVED


@pytest.mark.parametrize("query", ["Set call sign Chaos 1-1", "Set callsign Chaos 11"])
def test_combined_callsign_is_terminally_rejected(query: str) -> None:
    resolver = CommandSurfaceResolver(_live_like_f10_menu())

    resolution = resolver.resolve(query)

    assert resolution.decision is CommandResolutionDecision.REJECTED
    assert resolution.reason_code == "combined_callsign_unsupported"


def test_combined_callsign_rejection_does_not_shadow_an_exact_live_label() -> None:
    # A mission exposing both "Chaos" and "Chaos 2" as live labels: the utterance
    # "Set call sign Chaos 2" names the second label exactly, so the anchored grammar
    # must win over the name+digits rejection (which would otherwise split it into
    # name="Chaos", digits=["2"] and terminally reject).
    resolver = CommandSurfaceResolver([_f10("Chaos"), _f10("Chaos 2")])

    resolution = resolver.resolve("Set call sign Chaos 2")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.label == "Chaos 2"


def test_anchored_callsign_phrase_abstains_on_duplicate_live_labels() -> None:
    resolver = CommandSurfaceResolver(
        [_f10("Chaos", "Action Chaos A"), _f10("Chaos", "Action Chaos B")]
    )

    resolution = resolver.resolve("Set call sign Chaos")

    assert resolution.decision is CommandResolutionDecision.ABSTAINED
    assert resolution.score == 100.0


def test_digit_embedded_in_unrelated_speech_never_resolves() -> None:
    resolver = CommandSurfaceResolver(_live_like_f10_menu())

    resolution = resolver.resolve("Lion 6 1 check radio 7")

    assert resolution.decision is not CommandResolutionDecision.RESOLVED


def test_equally_specific_embedded_labels_abstain() -> None:
    resolver = CommandSurfaceResolver([_f10("DREAM 7"), _f10("FYTTR 7")])

    resolution = resolver.resolve("Clearance request DREAM 7 or FYTTR 7")

    assert resolution.decision is CommandResolutionDecision.ABSTAINED
    assert resolution.score == 100.0


def test_diagnostic_alias_is_not_used_for_embedded_matching() -> None:
    resolver = CommandSurfaceResolver([_f10("NORTH", identifier="Action FLEX NORTH")])

    resolution = resolver.resolve("Clearance request Action FLEX NORTH now")

    assert resolution.decision is CommandResolutionDecision.RAW


def test_static_command_resolves_to_voiceattack_command() -> None:
    resolver = CommandSurfaceResolver([_voiceattack("Texaco request rejoin")])

    resolution = resolver.resolve("Texaco request rejoin")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert isinstance(resolution.surface.dispatch_target, VoiceAttackCommand)
    assert resolution.surface.dispatch_target.command_name == "Texaco request rejoin"


def test_unavailable_f10_does_not_shadow_an_exact_static_command() -> None:
    resolver = CommandSurfaceResolver(
        [
            _voiceattack("Request Taxi Clearance"),
            _f10("Request Taxi Clearance", available=False),
        ]
    )

    resolution = resolver.resolve("Request Taxi Clearance")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert isinstance(resolution.surface.dispatch_target, VoiceAttackCommand)
    assert resolution.surface.dispatch_target.command_name == "Request Taxi Clearance"


def test_multiple_unavailable_f10_duplicates_still_yield_the_exact_static_command() -> None:
    resolver = CommandSurfaceResolver(
        [
            _f10("Request Taxi Clearance", "Action Request Taxi A", available=False),
            _f10("Request Taxi Clearance", "Action Request Taxi B", available=False),
            _voiceattack("Request Taxi Clearance"),
        ]
    )

    resolution = resolver.resolve("Request Taxi Clearance")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert isinstance(resolution.surface.dispatch_target, VoiceAttackCommand)


def test_unavailable_f10_without_static_alternative_stays_terminally_rejected() -> None:
    resolver = CommandSurfaceResolver([_f10("Request Takeoff", available=False)])

    resolution = resolver.resolve("Request Takeoff")

    assert resolution.decision is CommandResolutionDecision.REJECTED
    assert resolution.reason_code == "mission_action_inactive"


def test_unavailable_embedded_f10_falls_through_to_an_available_static_command() -> None:
    resolver = CommandSurfaceResolver(
        [
            _voiceattack("Request Taxi Clearance"),
            _f10("Request Taxi Clearance", available=False),
        ]
    )

    resolution = resolver.resolve("Ground, Request Taxi Clearance please")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert isinstance(resolution.surface.dispatch_target, VoiceAttackCommand)
    assert resolution.surface.dispatch_target.command_name == "Request Taxi Clearance"


def test_unavailable_embedded_f10_without_alternative_stays_terminally_rejected() -> None:
    resolver = CommandSurfaceResolver([_f10("Request Taxi Clearance", available=False)])

    resolution = resolver.resolve("Ground, Request Taxi Clearance please")

    assert resolution.decision is CommandResolutionDecision.REJECTED
    assert resolution.reason_code == "mission_action_inactive"


def test_available_embedded_f10_still_wins_over_a_static_homonym() -> None:
    resolver = CommandSurfaceResolver(
        [
            _voiceattack("Request Taxi Clearance"),
            _f10("Request Taxi Clearance", available=True),
        ]
    )

    resolution = resolver.resolve("Ground, Request Taxi Clearance please")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert isinstance(resolution.surface.dispatch_target, VaicomF10Action)


def test_unavailable_fuzzy_f10_falls_through_to_an_available_static_command() -> None:
    resolver = CommandSurfaceResolver(
        [
            _voiceattack("Request Taxi Clearance"),
            _f10("Request Taxi Clearance", available=False),
        ]
    )

    # Not exact and not contiguous ("requesting" != "request"), so only the fuzzy
    # phase can resolve this utterance.
    resolution = resolver.resolve("Requesting taxi clearance")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert isinstance(resolution.surface.dispatch_target, VoiceAttackCommand)
    assert resolution.surface.dispatch_target.command_name == "Request Taxi Clearance"


def test_unavailable_fuzzy_f10_without_alternative_stays_terminally_rejected() -> None:
    resolver = CommandSurfaceResolver([_f10("Request Taxi Clearance", available=False)])

    resolution = resolver.resolve("Requesting taxi clearance")

    assert resolution.decision is CommandResolutionDecision.REJECTED
    assert resolution.reason_code == "mission_action_inactive"


def test_available_f10_still_wins_over_an_exact_static_command() -> None:
    resolver = CommandSurfaceResolver(
        [
            _voiceattack("Request Taxi Clearance"),
            _f10("Request Taxi Clearance", available=True),
        ]
    )

    resolution = resolver.resolve("Request Taxi Clearance")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert isinstance(resolution.surface.dispatch_target, VaicomF10Action)


def test_underscore_f10_label_resolves_exactly_from_spoken_words() -> None:
    # STT never emits an underscore: "farp alpha" must reach the FARP_ALPHA menu item.
    resolver = CommandSurfaceResolver([_f10("FARP_ALPHA")])

    resolution = resolver.resolve("farp alpha")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.label == "FARP_ALPHA"


def test_underscore_f10_label_is_matchable_embedded_in_a_long_call() -> None:
    # FARP_ALPHA must tokenize as two words so the embedded phase (>= 2 tokens) sees it.
    resolver = CommandSurfaceResolver([_f10("FARP_ALPHA")])

    resolution = resolver.resolve("Ground, farp alpha please")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert isinstance(resolution.surface.dispatch_target, VaicomF10Action)
    assert resolution.surface.label == "FARP_ALPHA"


def test_underscore_f10_label_is_matchable_by_the_fuzzy_phase() -> None:
    resolver = CommandSurfaceResolver([_f10("FARP_ALPHA")])

    # Not exact and not contiguous ("alphaa" != "alpha"), so only the fuzzy phase can
    # resolve this; a single-token "farp_alpha" label used to be skipped from fuzzy
    # scoring entirely.
    resolution = resolver.resolve("farp alphaa")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.label == "FARP_ALPHA"


def test_ambiguous_surfaces_abstain_without_typed_dispatch() -> None:
    resolver = CommandSurfaceResolver(
        [_f10("FLEX NORTH", "Action FLEX NORTH A"), _f10("FLEX NORTH", "Action FLEX NORTH B")]
    )

    resolution = resolver.resolve("FLEX NORTH")

    assert resolution.decision is CommandResolutionDecision.ABSTAINED
    assert resolution.score == 100.0


def test_embedded_f10_label_does_not_preempt_a_structural_pattern_match() -> None:
    # BUG regression (ADR-0012 priority): "radar focus target 12" is a complete
    # structural instantiation of the profile pattern while "RADAR FOCUS" is only an
    # embedded live label inside the utterance (synthetic 100). Only a WHOLE-QUERY
    # exact live F10 resolution may preempt a structural match — the embedded phase
    # must never fire the doAction instead of the VoiceAttack command.
    resolver = CommandSurfaceResolver(
        [_voiceattack("Radar Focus Target [1..20]"), _f10("RADAR FOCUS")]
    )

    resolution = resolver.resolve("Radar focus target 12")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert isinstance(resolution.surface.dispatch_target, VoiceAttackCommand)
    assert resolution.surface.dispatch_target.command_name == "Radar Focus Target 12"


def test_fuzzy_token_subset_f10_does_not_preempt_a_structural_pattern_match() -> None:
    # token_set_ratio scores a live label whose tokens are a subset of the utterance at
    # a flat 100 ("FOCUS RADAR" vs "radar focus target 12"): a fuzzy-inferred hit, even
    # at 100, must never hijack a complete structural pattern match.
    resolver = CommandSurfaceResolver(
        [_voiceattack("Radar Focus Target [1..20]"), _f10("FOCUS RADAR")]
    )

    resolution = resolver.resolve("Radar focus target 12")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert isinstance(resolution.surface.dispatch_target, VoiceAttackCommand)
    assert resolution.surface.dispatch_target.command_name == "Radar Focus Target 12"


def test_whole_query_exact_live_f10_still_beats_a_structural_pattern_match() -> None:
    # The one legitimate preemption: the utterance IS a live available menu label.
    resolver = CommandSurfaceResolver(
        [_voiceattack("Radar Focus Target [1..20]"), _f10("RADAR FOCUS TARGET 5")]
    )

    resolution = resolver.resolve("Radar focus target 5")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert isinstance(resolution.surface.dispatch_target, VaicomF10Action)
    assert resolution.surface.dispatch_target.label == "RADAR FOCUS TARGET 5"


def test_longer_unavailable_embedded_label_does_not_shadow_a_shorter_available_one() -> None:
    # Availability is filtered before the specificity cut: the stale three-token label
    # must not out-specificity the live two-token one.
    resolver = CommandSurfaceResolver(
        [_f10("FARP ALPHA NORTH", available=False), _f10("FARP ALPHA")]
    )

    resolution = resolver.resolve("Ground, farp alpha north please")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.label == "FARP ALPHA"


def test_unavailable_embedded_label_alone_still_fails_closed() -> None:
    resolver = CommandSurfaceResolver([_f10("FARP ALPHA NORTH", available=False)])

    resolution = resolver.resolve("Ground, farp alpha north please")

    assert resolution.decision is CommandResolutionDecision.REJECTED
    assert resolution.reason_code == "mission_action_inactive"


def test_anchored_callsign_with_digit_word_matches_the_live_combined_label() -> None:
    # Upstream reconcile usually converts "two" -> "2", but the anchored grammar must
    # not depend on it: "Set call sign Chaos two" names the live "Chaos 2" label.
    resolver = CommandSurfaceResolver([_f10("Chaos"), _f10("Chaos 2")])

    resolution = resolver.resolve("Set call sign Chaos two")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.label == "Chaos 2"


def test_combined_callsign_with_digit_word_is_still_rejected_without_a_live_label() -> None:
    resolver = CommandSurfaceResolver([_f10("Chaos")])

    resolution = resolver.resolve("Set call sign Chaos two")

    assert resolution.decision is CommandResolutionDecision.REJECTED
    assert resolution.reason_code == "combined_callsign_unsupported"


def test_duplicate_embedded_labels_pick_the_menu_with_meaningful_context() -> None:
    resolver = CommandSurfaceResolver(
        [
            _f10("FARP ALPHA", "Action FARP ALPHA A", menu_path=("Logistics", "Blue")),
            _f10("FARP ALPHA", "Action FARP ALPHA B", menu_path=("Logistics", "Red")),
        ]
    )

    resolution = resolver.resolve("Request blue farp alpha resupply")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert isinstance(resolution.surface.dispatch_target, VaicomF10Action)
    assert resolution.surface.dispatch_target.menu_path == ("Logistics", "Blue")


def test_duplicate_embedded_labels_with_stop_word_context_only_abstain() -> None:
    # "to" appears in one menu path and the utterance, but a stop word carries no
    # disambiguating signal: the tie must abstain, never pick by index order.
    resolver = CommandSurfaceResolver(
        [
            _f10("FARP ALPHA", "Action FARP ALPHA A", menu_path=("To",)),
            _f10("FARP ALPHA", "Action FARP ALPHA B", menu_path=("Red",)),
        ]
    )

    resolution = resolver.resolve("Proceed to farp alpha")

    assert resolution.decision is CommandResolutionDecision.ABSTAINED
    assert resolution.score == 100.0
