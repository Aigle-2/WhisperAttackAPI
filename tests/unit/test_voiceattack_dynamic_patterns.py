"""Tests for generic VoiceAttack dynamic command-pattern resolution."""

from __future__ import annotations

from vaivox.domain.commands.dynamic_patterns import best_dynamic_match
from vaivox.domain.commands.model import (
    CommandResolutionDecision,
    CommandSurface,
    VaicomF10Action,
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


def _f10_surface(label: str, *, available: bool = True) -> CommandSurface:
    return CommandSurface(
        id=f"mission_f10:{label.casefold()}",
        label=label,
        aliases=(),
        source="mission_f10",
        scope="mission",
        dispatch_target=VaicomF10Action(identifier=f"Action {label}", label=label, action_index=3),
        available=available,
        unavailable_reason=None if available else "DCS menu link lost",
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


def test_all_slot_pattern_requires_textual_evidence_before_defaulting() -> None:
    matcher = VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver(
            [
                _surface(
                    "[WSO; Wizzo; Boots;] [Push; Select] [Comm; Radio] [Channel] [1..18]",
                    scope="F-4E",
                )
            ]
        ),
        lambda: "F-4E-45MC",
    )

    resolution = matcher.resolve("Nellis Ground, Chaos Three. Request engine start")

    assert resolution.decision is not CommandResolutionDecision.RESOLVED


def test_all_slot_pattern_never_defaults_an_unspoken_required_slot() -> None:
    # The structural phase requires every slot value to be spoken (never defaulted):
    # "radio channel three" omits the required [Push; Select] slot, so it must fall
    # through instead of fabricating "Push Radio Channel 3".
    matcher = VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver(
            [
                _surface(
                    "[WSO; Wizzo; Boots;] [Push; Select] [Comm; Radio] [Channel] [1..18]",
                    scope="F-4E",
                )
            ]
        ),
        lambda: "F-4E-45MC",
    )

    resolution = matcher.resolve("radio channel three")

    assert resolution.decision is not CommandResolutionDecision.RESOLVED


def test_all_slot_pattern_resolves_when_every_slot_is_spoken() -> None:
    matcher = VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver(
            [
                _surface(
                    "[WSO; Wizzo; Boots;] [Push; Select] [Comm; Radio] [Channel] [1..18]",
                    scope="F-4E",
                )
            ]
        ),
        lambda: "F-4E-45MC",
    )

    resolution = matcher.resolve("push radio channel three")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.dispatch_target.command_name == "Push Radio Channel 3"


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


def test_scope_list_containing_global_stays_dispatchable_for_other_aircraft() -> None:
    # Scope tags must be stripped BEFORE the "global" comparison: a profile scope like
    # "F-4E, global" keeps its global applicability instead of excluding every other
    # airframe (the raw " global" tag used to survive as a bogus aircraft tag).
    matcher = VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver(
            [_surface("[Set;Select] TACAN [channel] [0..9] [0..9]", scope="F-4E, global")]
        ),
        lambda: "FA-18C_hornet",
    )

    resolution = matcher.resolve("set TACAN channel nine six")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.dispatch_target.command_name == "Set TACAN channel 9 6"


def test_scope_list_containing_global_still_prefers_the_matching_aircraft() -> None:
    matcher = VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver(
            [
                _surface("Set TACAN [channel] [0..9] [0..9]"),
                _surface("[Set; Select] TACAN [channel] [0..9] [0..9]", scope="F-4E, global"),
            ]
        ),
        lambda: "F-4E-45MC",
    )

    resolution = matcher.resolve("Set TACAN channel 96")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.scope == "F-4E, global"


def test_mixed_bounds_numeric_run_fills_greedily_left_to_right() -> None:
    # A run mixing a >9-bounded slot with a single-digit slot: "one two five" fills
    # [1..20] [0..9] as 12, 5 (greedy longest prefix within each slot's bounds).
    matcher = VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver([_surface("Waypoint [1..20] [0..9]")]),
        lambda: None,
    )

    resolution = matcher.resolve("waypoint one two five")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.dispatch_target.command_name == "Waypoint 12 5"


def test_mixed_bounds_numeric_run_backtracks_to_fill_every_slot() -> None:
    # Greedy would give the wide slot "12" and starve the required second slot; the
    # fill must backtrack to 1, 2 instead of failing or defaulting.
    matcher = VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver([_surface("Waypoint [1..20] [0..9]")]),
        lambda: None,
    )

    resolution = matcher.resolve("waypoint one two")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.dispatch_target.command_name == "Waypoint 1 2"


def test_mixed_bounds_numeric_run_still_abstains_when_digits_cannot_fit() -> None:
    # "two five five" cannot fill [1..20] [0..9] (25 overflows, and 2|5 leaves a
    # digit unconsumed): abstain, never drop or default a spoken digit.
    matcher = VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver([_surface("Waypoint [1..20] [0..9]")]),
        lambda: None,
    )

    resolution = matcher.resolve("waypoint two five five")

    assert resolution.decision is not CommandResolutionDecision.RESOLVED


def test_bracketed_f10_label_is_never_captured_by_the_dynamic_matcher() -> None:
    # A mission-F10 menu item whose DCS label contains brackets (e.g. "SMOKE [RED]")
    # must never be treated as a VoiceAttack profile pattern — even when the current
    # aircraft is unknown. The typed F10 path stays in charge: the resolution keeps
    # the VaicomF10Action target, never a structural VoiceAttack rewrite.
    for current_aircraft in (None, "F-4E-45MC"):
        matcher = VoiceAttackDynamicCommandMatcher(
            CommandSurfaceResolver([_f10_surface("SMOKE [RED]"), _f10_surface("[ADMIN] Options")]),
            lambda aircraft=current_aircraft: aircraft,
        )

        resolution = matcher.resolve("smoke red")

        assert resolution.surface is not None
        assert isinstance(resolution.surface.dispatch_target, VaicomF10Action)


def test_bracketed_f10_label_resolves_through_the_delegate_with_typed_target() -> None:
    matcher = VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver([_f10_surface("SMOKE [RED]")]),
        lambda: None,
    )

    resolution = matcher.resolve("smoke red")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    # The typed F10 target is preserved — never rewritten into a VoiceAttack dispatch.
    assert isinstance(resolution.surface.dispatch_target, VaicomF10Action)
    assert resolution.surface.dispatch_target.label == "SMOKE [RED]"


def test_unavailable_bracketed_f10_label_stays_fail_closed() -> None:
    # Before the fix the matcher rewrote "SMOKE [RED]" into a VoiceAttack dispatch and
    # returned RESOLVED, bypassing the F10 availability fail-closed entirely.
    matcher = VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver([_f10_surface("SMOKE [RED]", available=False)]),
        lambda: None,
    )

    resolution = matcher.resolve("smoke red")

    assert resolution.decision is not CommandResolutionDecision.RESOLVED


def test_exact_available_f10_label_wins_over_a_structural_dynamic_match() -> None:
    # Bug E2 (priority inversion): "RADAR FOCUS TARGET 5" is both a live mission-F10
    # menu item and a complete structural instantiation of the static
    # "Radar Focus Target [1..20]" profile pattern. ADR-0012 kind priority: the mission
    # doAction must win — the dynamic matcher must not silently rewrite the utterance
    # onto the VoiceAttack transport.
    matcher = VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver(
            [_surface("Radar Focus Target [1..20]"), _f10_surface("RADAR FOCUS TARGET 5")]
        ),
        lambda: None,
    )

    resolution = matcher.resolve("radar focus target 5")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert isinstance(resolution.surface.dispatch_target, VaicomF10Action)
    assert resolution.surface.dispatch_target.label == "RADAR FOCUS TARGET 5"


def test_exact_available_f10_label_wins_for_multi_digit_slot_patterns() -> None:
    # Same inversion through a multi-digit numeric run: F10 "SET TACAN 59" vs the
    # profile pattern "[Set;Select] TACAN [0..9] [0..9]".
    matcher = VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver(
            [_surface("[Set;Select] TACAN [0..9] [0..9]"), _f10_surface("SET TACAN 59")]
        ),
        lambda: None,
    )

    resolution = matcher.resolve("set tacan 59")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert isinstance(resolution.surface.dispatch_target, VaicomF10Action)
    assert resolution.surface.dispatch_target.label == "SET TACAN 59"


def test_unavailable_f10_label_lets_the_dynamic_structural_match_dispatch() -> None:
    # When the same-label F10 surface is unavailable the delegate would reject it, and
    # the structural exact profile match is the live alternative: it dispatches the
    # VoiceAttack command, mirroring the resolver's availability fall-through
    # discipline (rejection stays terminal only when no alternative exists).
    matcher = VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver(
            [
                _surface("Radar Focus Target [1..20]"),
                _f10_surface("RADAR FOCUS TARGET 5", available=False),
            ]
        ),
        lambda: None,
    )

    resolution = matcher.resolve("radar focus target 5")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert isinstance(resolution.surface.dispatch_target, VoiceAttackCommand)
    assert resolution.surface.dispatch_target.command_name == "Radar Focus Target 5"


def test_fuzzy_f10_resolution_does_not_preempt_a_structural_exact_match() -> None:
    # An available F10 label that is only fuzzily close to the utterance (score < 100)
    # must not hijack a complete structural instantiation of the profile pattern: the
    # F10 priority rule applies to exact-class delegate resolutions only.
    matcher = VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver(
            [_surface("Radar Focus Target [1..20]"), _f10_surface("RADAR FOCUS TARGET 5")]
        ),
        lambda: None,
    )

    resolution = matcher.resolve("radar focus target 12")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert isinstance(resolution.surface.dispatch_target, VoiceAttackCommand)
    assert resolution.surface.dispatch_target.command_name == "Radar Focus Target 12"


def test_dynamic_structural_exact_still_wins_over_a_fuzzy_static_delegate() -> None:
    # The reason the dynamic matcher exists: even when the delegate would fuzzily
    # resolve (or abstain on) a nearby *static* command, a structural exact profile
    # match dispatches — only an exact available F10 resolution outranks it. The live
    # F10 surface here guarantees the delegate is actually consulted.
    matcher = VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver(
            [
                _surface("Radar Focus Target [1..20]"),
                _surface("Radar Focus Target"),
                _f10_surface("FLEX NORTH"),
            ]
        ),
        lambda: None,
    )

    resolution = matcher.resolve("radar focus target 12")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert isinstance(resolution.surface.dispatch_target, VoiceAttackCommand)
    assert resolution.surface.dispatch_target.command_name == "Radar Focus Target 12"


def test_structural_match_wins_when_the_live_f10_surface_does_not_match_exactly() -> None:
    # A live F10 surface exists in the catalog but does not exactly match the
    # utterance: the structural pattern match still dispatches (F10 priority only
    # preempts on an exact available F10 resolution).
    matcher = VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver(
            [_surface("[Set;Select] TACAN [channel] [0..9] [0..9]"), _f10_surface("FLEX NORTH")]
        ),
        lambda: None,
    )

    resolution = matcher.resolve("set TACAN channel nine six")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.dispatch_target.command_name == "Set TACAN channel 9 6"


def test_unavailable_f10_surface_never_preempts_a_structural_match() -> None:
    # An unavailable (stale) F10 surface cannot produce an available F10 resolution:
    # the structural match dispatches (exact pre-fix behavior for pure-VoiceAttack
    # catalogs, and no stale-menu shadowing).
    matcher = VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver(
            [
                _surface("[Set;Select] TACAN [channel] [0..9] [0..9]"),
                _f10_surface("FLEX NORTH", available=False),
            ]
        ),
        lambda: None,
    )

    resolution = matcher.resolve("set TACAN channel nine six")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.dispatch_target.command_name == "Set TACAN channel 9 6"


def test_equal_rank_dynamic_matches_abstain_to_the_static_phases() -> None:
    # Both patterns structurally match "deploy flaps full" completely, with equal rank
    # (same aircraft priority, matched tokens, and command length) but different concrete
    # commands. Picking the first by index order is arbitrary — the structural phase must
    # abstain, and the static fuzzy phase then abstains too (identical normalized labels,
    # zero runner-up margin): nothing dispatches.
    matcher = VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver(
            [_surface("Deploy Flaps [Full;Half]"), _surface("Deploy flaps [FULL;HALF]")]
        ),
        lambda: None,
    )

    resolution = matcher.resolve("deploy flaps full")

    assert resolution.decision is not CommandResolutionDecision.RESOLVED


def test_equal_rank_duplicates_of_the_same_concrete_command_still_resolve() -> None:
    # Two profile entries that produce the *same* concrete command are not ambiguous:
    # tie abstention only triggers when the tied matches would dispatch differently.
    matcher = VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver(
            [
                _surface("[Set;Select] TACAN [channel] [0..9] [0..9]"),
                _surface("[Select;Set] TACAN [channel] [0..9] [0..9]"),
            ]
        ),
        lambda: None,
    )

    resolution = matcher.resolve("set TACAN channel nine six")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.dispatch_target.command_name == "Set TACAN channel 9 6"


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


# --- Parser edge cases (pinned as-is, tests only; ADR-0008 wrong_match == 0) ---------
# These pin the current fail-closed parsing of malformed bracket syntax. If a future
# parser change alters any of them, that is a deliberate behavior change — update these
# tests alongside it, never silently.


def test_nested_brackets_degrade_to_the_inner_alternation() -> None:
    # "[[Chaff;Flare]]": the bracket regex is non-nesting, so the outer brackets become
    # stray punctuation-only literals (stripped) and only the inner alternation survives.
    # The slot stays REQUIRED — exactly as if the pattern were "[Chaff;Flare]".
    matcher = VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver([_surface("Countermeasure [[Chaff;Flare]] Program")]),
        lambda: None,
    )

    resolution = matcher.resolve("countermeasure flare program")
    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.dispatch_target.command_name == "Countermeasure Flare Program"

    # The inner slot is still required: omitting it must fall through, never default.
    resolution = matcher.resolve("countermeasure program")
    assert resolution.decision is not CommandResolutionDecision.RESOLVED


def test_empty_alternation_slot_is_dropped_entirely() -> None:
    # "[;]" parses to an optional slot with zero choices, which the parser drops: the
    # pattern degrades to its literal words only (while still counting as dynamic).
    matcher = VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver([_surface("Test Mode [;]")]),
        lambda: None,
    )

    resolution = matcher.resolve("test mode")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.dispatch_target.command_name == "Test Mode"


def test_inverted_numeric_range_never_matches() -> None:
    # "[9..0]" parses as a real range with start 9 > end 0: no value satisfies
    # 9 <= v <= 0, so the slot — and therefore the whole pattern — is unreachable.
    # Fail-closed (every utterance falls through), never a crash or a bogus match.
    surfaces = [_surface("Set Volume [9..0]")]

    for utterance in ("set volume 5", "set volume 9", "set volume 0"):
        assert best_dynamic_match(utterance, surfaces, None) is None, utterance


def test_negative_range_becomes_literal_tokens() -> None:
    # "-5..5" fails the (unsigned-only) range regex, so the choice degrades to its
    # punctuation-stripped word tokens ("5", "5"). Pinned as-is, absurd corner included:
    # the operator must literally speak "five five" and the dispatched command text then
    # carries the raw "-5..5" choice text. Everything else fails closed — in particular
    # no numeric interpretation of "-5"/"3" ever sneaks in.
    surfaces = [_surface("Trim Elevation [-5..5]")]
    matcher = VoiceAttackDynamicCommandMatcher(CommandSurfaceResolver(surfaces), lambda: None)

    resolution = matcher.resolve("trim elevation five five")
    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.dispatch_target.command_name == "Trim Elevation -5..5"

    for utterance in ("trim elevation 3", "trim elevation minus 5", "trim elevation 5"):
        assert best_dynamic_match(utterance, surfaces, None) is None, utterance


def test_underscore_pattern_literal_matches_the_spoken_words() -> None:
    # STT never produces an underscore: a profile word like "TACAN_CHANNEL" must
    # tokenize exactly like the spoken "tacan channel" (underscore = separator),
    # mirroring the resolver tokenizer.
    matcher = VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver([_surface("[Set;Select] TACAN_CHANNEL [0..9] [0..9]")]),
        lambda: None,
    )

    resolution = matcher.resolve("set tacan channel nine six")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.dispatch_target.command_name == "Set TACAN CHANNEL 9 6"


def test_underscore_words_are_speakable_in_the_search_affinity_check() -> None:
    assert voiceattack_pattern_matches("TACAN_CHANNEL [0..9]", "tacan channel 5")


def test_voiceattack_pattern_matches_concrete_search_query() -> None:
    pattern = (
        "[WSO; Wizzo; Boots;] [Set; Select] TACAN [channel] "
        "[zero;0;1] [0..9] [0..9] [X-ray; Yankee]"
    )

    assert voiceattack_pattern_matches(pattern, "tacan 96")
    assert voiceattack_pattern_matches(pattern, "tacan one two")
    assert not voiceattack_pattern_matches(pattern, "ground power")


# --- pathological backtracking guard (failure memoization) --------------------------


def test_pathologically_ambiguous_pattern_fails_fast_instead_of_backtracking() -> None:
    # 24 optional slots sharing one choice against a repetitive utterance explores
    # 2^24 paths without the (element, token) failure memo — user-authored .vap
    # patterns must never be able to stall the PTT thread. With the memo this
    # completes instantly; without it the test times out.
    pattern = " ".join(["[alpha;]"] * 24) + " bravo"
    matcher = VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver([_surface(pattern)]),
        lambda: None,
    )

    utterance = " ".join(["alpha"] * 24) + " charlie"
    resolution = matcher.resolve(utterance)

    # The structural matcher must fall through (fast): whatever the fuzzy delegate then
    # decides, the dispatch target must not be a structural rewrite of the pattern — a
    # structural match would have replaced the bracketed label with concrete text.
    if resolution.decision is CommandResolutionDecision.RESOLVED:
        assert resolution.surface is not None
        assert "[" in resolution.surface.dispatch_target.command_name


def test_memoization_still_finds_the_complete_ambiguous_match() -> None:
    # The failure memo must not break a genuine exhaustive match of the same shape.
    pattern = " ".join(["[alpha;]"] * 24) + " bravo"
    matcher = VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver([_surface(pattern)]),
        lambda: None,
    )

    resolution = matcher.resolve(" ".join(["alpha"] * 24) + " bravo")

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.dispatch_target.command_name == " ".join(["alpha"] * 24) + " bravo"
