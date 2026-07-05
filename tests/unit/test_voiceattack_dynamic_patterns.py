"""Tests for generic VoiceAttack dynamic command-pattern resolution."""

from __future__ import annotations

from vaivox.domain.commands.model import (
    CommandResolutionDecision,
    CommandSurface,
    VoiceAttackCommand,
)
from vaivox.domain.commands.resolver import CommandSurfaceResolver
from vaivox.infrastructure.voiceattack.dynamic_patterns import (
    VoiceAttackDynamicCommandMatcher,
    format_voiceattack_pattern,
    voiceattack_pattern_matches,
)


def _surface(pattern: str, *, scope: str = "global") -> CommandSurface:
    return CommandSurface(
        id=f"voiceattack:{pattern.casefold()}",
        label=pattern,
        aliases=(),
        source="voiceattack",
        scope=scope,
        dispatch_target=VoiceAttackCommand(pattern),
    )


_F4_TACAN_PATTERN = (
    "[WSO; Wizzo; Boots;] [Set; Select] TACAN [channel] [zero;0;1] [0..9] [0..9] [X-ray; Yankee]"
)


def _f4_tacan_matcher() -> VoiceAttackDynamicCommandMatcher:
    return VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver([_surface(_F4_TACAN_PATTERN, scope="F-4E")]),
        lambda: "F-4E-45MC",
    )


def test_f4_tacan_channel_complete_utterance_uses_profile_pattern() -> None:
    resolution = _f4_tacan_matcher().resolve("Set TACAN channel 96 X-ray")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.dispatch_target.command_name == "Set TACAN channel 0 9 6 X-ray"


def test_f4_tacan_channel_spoken_digits_and_address_prefix_resolve() -> None:
    resolution = _f4_tacan_matcher().resolve("Boots select TACAN channel zero nine six Yankee")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert (
        resolution.surface.dispatch_target.command_name == "Boots Select TACAN channel 0 9 6 Yankee"
    )


def test_partial_tacan_utterance_falls_through_instead_of_completing() -> None:
    # "Set TACAN 96" omits the required [channel] literal and the [X-ray;Yankee] slot;
    # the old bag-of-tokens completion defaulted both. The safety contract forbids
    # defaulting a slot that was not spoken, so this must fall through.
    resolution = _f4_tacan_matcher().resolve("Set TACAN 96")

    assert resolution.decision is not CommandResolutionDecision.RESOLVED


def test_missing_slot_value_is_never_defaulted() -> None:
    # Everything spoken except the trailing [X-ray;Yankee] mode slot: abstain rather
    # than silently picking choices[0].
    resolution = _f4_tacan_matcher().resolve("Set TACAN channel 96")

    assert resolution.decision is not CommandResolutionDecision.RESOLVED


def test_bag_of_tokens_utterance_with_unmatched_words_falls_through() -> None:
    # "Tune" is not a [Set;Select] choice; the old matcher tolerated the unmatched
    # token and defaulted the rest. It must abstain now.
    resolution = _f4_tacan_matcher().resolve("Tune TACAN one two")

    assert resolution.decision is not CommandResolutionDecision.RESOLVED


def test_garbled_utterance_sharing_tokens_does_not_resolve() -> None:
    matcher = VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver([_surface("[Set;Select] TACAN [channel] [0..9] [0..9]")]),
        lambda: None,
    )

    # Shares tokens with the pattern but is scrambled / incomplete — must not resolve.
    for garbled in (
        "TACAN set channel nine six",
        "set channel nine six",
        "channel nine",
        "set TACAN",
    ):
        resolution = matcher.resolve(garbled)
        assert resolution.decision is not CommandResolutionDecision.RESOLVED, garbled


def test_ordered_complete_utterance_still_resolves_the_simple_tacan_pattern() -> None:
    matcher = VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver([_surface("[Set;Select] TACAN [channel] [0..9] [0..9]")]),
        lambda: None,
    )

    resolution = matcher.resolve("set TACAN channel nine six")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.dispatch_target.command_name == "Set TACAN channel 9 6"


def test_dynamic_pattern_matching_is_generic_for_other_numeric_ranges() -> None:
    matcher = VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver(
            [_surface("[WSO; Wizzo; Boots;] Radar Focus Target [1..20]", scope="F-4E")]
        ),
        lambda: "F-4E-45MC",
    )

    resolution = matcher.resolve("Radar Focus Target 12")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.dispatch_target.command_name == "Radar Focus Target 12"


def test_current_aircraft_scope_wins_over_a_global_dynamic_pattern() -> None:
    matcher = VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver(
            [
                _surface("Set TACAN [channel] [0..9] [0..9]"),
                _surface("[Set; Select] TACAN [channel] [0..9] [0..9]", scope="F-4E"),
            ]
        ),
        lambda: "F-4E-45MC",
    )

    resolution = matcher.resolve("Set TACAN channel 96")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.scope == "F-4E"
    assert resolution.surface.dispatch_target.command_name == "Set TACAN channel 9 6"


def test_other_aircraft_specific_patterns_are_ignored_when_aircraft_is_known() -> None:
    matcher = VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver(
            [_surface("TACAN Tune [X-Ray;Yankee] [0..1] [0..9] [0..9]", scope="F-14")]
        ),
        lambda: "F-4E-45MC",
    )

    # A complete, ordered utterance for the pattern — blocked purely by aircraft scope.
    resolution = matcher.resolve("TACAN tune X-Ray 0 1 2")

    assert resolution.decision is not CommandResolutionDecision.RESOLVED


def test_format_voiceattack_pattern_humanizes_f4_tacan_channel() -> None:
    pattern = (
        "[WSO; Wizzo; Boots;] [Set; Select] TACAN [channel] "
        "[zero;0;1] [0..9] [0..9] [X-ray; Yankee]"
    )

    assert format_voiceattack_pattern(pattern) == "Set/Select TACAN channel <000-199> X-ray/Yankee"


def test_format_voiceattack_pattern_humanizes_generic_numeric_range() -> None:
    assert (
        format_voiceattack_pattern("[WSO; Wizzo; Boots;] Radar Focus Target [1..20]")
        == "Radar Focus Target <1-20>"
    )


def test_format_voiceattack_pattern_marks_optional_slots() -> None:
    assert (
        format_voiceattack_pattern("[Deactivate;] [Hold; Hold at] waypoint [1..9]")
        == "(Deactivate) Hold/Hold at waypoint <1-9>"
    )


def test_format_voiceattack_pattern_compresses_repeated_phonetic_letter_slots() -> None:
    alphabet = ";".join(
        (
            "Alpha",
            "Bravo",
            "Charlie",
            "Delta",
            "Echo",
            "Foxtrot",
            "Golf",
            "Hotel",
            "India",
            "Juliet",
            "Kilo",
            "Lima",
            "Mike",
            "November",
            "Oscar",
            "Papa",
            "Quebec",
            "Romeo",
            "Sierra",
            "Tango",
            "Uniform",
            "Victor",
            "Whiskey",
            "X-Ray",
            "Yankee",
            "Zulu",
        )
    )
    pattern = (
        f"[WSO; Wizzo; Boots;] [Set; Tune] TACAN station [{alphabet}] [{alphabet}] [{alphabet}]"
    )

    assert format_voiceattack_pattern(pattern) == "Set/Tune TACAN station <3 letters>"


def test_voiceattack_pattern_matches_concrete_search_query() -> None:
    pattern = (
        "[WSO; Wizzo; Boots;] [Set; Select] TACAN [channel] "
        "[zero;0;1] [0..9] [0..9] [X-ray; Yankee]"
    )

    assert voiceattack_pattern_matches(pattern, "tacan 96")
    assert voiceattack_pattern_matches(pattern, "tacan one two")
    assert not voiceattack_pattern_matches(pattern, "ground power")
