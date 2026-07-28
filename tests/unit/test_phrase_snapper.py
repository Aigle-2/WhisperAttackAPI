"""Unit tests for the conservative phrase snapper (Axis B, ADR-0011).

Exercises each band (snap / abstain / raw), the mandatory runner-up margin guard, the
empty-index no-op, and the structure of the near-miss output. Uses a small synthetic
phrase index so nothing VAICOM-derived is committed.
"""

from __future__ import annotations

import pytest

from vaivox.domain.reconciliation.snapper import (
    DEFAULT_HIGH,
    DEFAULT_LOW,
    DEFAULT_MARGIN,
    NearMiss,
    PhraseSnapper,
    SnapDecision,
    SnapResult,
    build_snapper,
)

INDEX = [
    "Texaco request rejoin",
    "Texaco request fuel",
    "Overlord bogey dope",
    "Springfield request startup",
    "Colt request startup",
]


def test_exact_phrase_snaps_to_itself() -> None:
    result = PhraseSnapper(INDEX).snap("texaco request rejoin")

    assert result.decision is SnapDecision.SNAPPED
    assert result.text == "Texaco request rejoin"  # original casing preserved
    assert result.candidate == "Texaco request rejoin"
    assert result.score == 100.0
    assert result.near_misses == ()


def test_high_confidence_near_miss_snaps_to_correct_phrase() -> None:
    # The eval's recoverable cases: leading filler, word split, misheard token.
    snapper = PhraseSnapper(INDEX)

    assert snapper.snap("uh Springfield request startup").text == "Springfield request startup"
    assert snapper.snap("colt request start up").text == "Colt request startup"
    for raw in ("uh Springfield request startup", "colt request start up"):
        assert snapper.snap(raw).decision is SnapDecision.SNAPPED


def test_spoken_compound_snaps_to_stored_single_token_phrase() -> None:
    snapper = PhraseSnapper(
        [
            "Place the Wheelblocks",
            "Pull the Blocks",
            "Ground Blocks Place",
            "Remove the Wheelblocks",
        ]
    )

    result = snapper.snap("place wheel blocks")

    assert result.decision is SnapDecision.SNAPPED
    assert result.text == "Place the Wheelblocks"
    assert result.score >= DEFAULT_HIGH


def test_hyphenated_transcript_snaps_to_space_separated_phrase() -> None:
    # Real operator evidence: Whisper transcribed "TACAN Air-to-Air"; the stored command is
    # "TACAN Air to Air". The hyphen used to drop token_sort_ratio to 75 (an abstain); folding
    # connector punctuation to spaces restores the exact match so it snaps cleanly.
    snapper = PhraseSnapper(["TACAN Air to Air", "TACAN Air refuel", "TACAN Oscar Alfa Lima"])

    result = snapper.snap("TACAN Air-to-Air")

    assert result.decision is SnapDecision.SNAPPED
    assert result.text == "TACAN Air to Air"  # original casing of the stored phrase
    assert result.score == 100.0


def test_mid_confidence_abstains_and_reports_near_miss() -> None:
    # A score in [LOW, HIGH): the snapper holds the text and emits a near-miss instead.
    snapper = PhraseSnapper(INDEX, high=99.0, low=50.0, margin=1.0)

    result = snapper.snap("texaco request rejon")  # ~95, below the inflated HIGH

    assert result.decision is SnapDecision.ABSTAINED
    assert result.text == "texaco request rejon"  # unchanged
    assert result.candidate == "Texaco request rejoin"
    assert result.near_misses  # populated
    assert all(isinstance(nm, NearMiss) for nm in result.near_misses)
    # Near-misses are sorted best-first and the top one is the candidate.
    assert result.near_misses[0].phrase == "Texaco request rejoin"
    scores = [nm.score for nm in result.near_misses]
    assert scores == sorted(scores, reverse=True)


def test_low_confidence_sends_raw_without_near_miss() -> None:
    result = PhraseSnapper(INDEX).snap("something completely unrelated zzz")

    assert result.decision is SnapDecision.RAW
    assert result.text == "something completely unrelated zzz"
    assert result.near_misses == ()


def test_margin_blocks_an_ambiguous_winner() -> None:
    # Two phrases share "Texaco request"; an ambiguous query scores both high. With a
    # large margin requirement the snapper must NOT snap (this is the wrong-match guard).
    snapper = PhraseSnapper(INDEX, high=50.0, low=10.0, margin=40.0)

    result = snapper.snap("texaco request")

    assert result.decision is SnapDecision.ABSTAINED
    assert result.text == "texaco request"  # never fires one of the two ambiguous phrases


def test_margin_allows_an_unambiguous_winner() -> None:
    # The same low HIGH, but an unambiguous (non-exact) query clears the margin and snaps
    # through the scored band — a leading filler keeps it off the exact-match short-circuit.
    snapper = PhraseSnapper(INDEX, high=50.0, low=10.0, margin=40.0)

    result = snapper.snap("uh overlord bogey dope")

    assert result.decision is SnapDecision.SNAPPED
    assert result.text == "Overlord bogey dope"


def test_exact_match_snaps_despite_a_runner_up_within_the_margin() -> None:
    # Operator evidence (transcript log): "Action Lion" reconciled to an exact command, but
    # the callsign "Action Cylon" (87.0) sat within DEFAULT_MARGIN of "Action Lion" (100.0),
    # so the margin guard alone abstained on a *perfect* hit and logged it as a near-miss
    # ("Near misses: Action Lion 100.0; Action Cylon 87.0; Action Stalin 83.3"). An exact
    # (verbatim) match must short-circuit the margin and snap cleanly with no near-miss.
    snapper = PhraseSnapper(["Action Lion", "Action Cylon", "Action Stalin"])

    result = snapper.snap("Action Lion")

    assert result.decision is SnapDecision.SNAPPED
    assert result.text == "Action Lion"
    assert result.candidate == "Action Lion"
    assert result.score == 100.0
    assert result.near_misses == ()


def test_transposed_digits_never_snap_in_the_high_band() -> None:
    # Regression (digit-sequence guard): token_sort_ratio scores "select waypoint 3 4"
    # vs "Select waypoint 4 3" at 100 — a *different* command. It must abstain (near-miss
    # telemetry), never snap, no matter the score or margin.
    snapper = PhraseSnapper(["Select waypoint 4 3", "Overlord bogey dope"])

    result = snapper.snap("select waypoint 3 4")

    assert result.decision is SnapDecision.ABSTAINED
    assert result.text == "select waypoint 3 4"  # unchanged
    assert result.near_misses  # lands in near-miss telemetry


def test_transposed_digits_abstain_in_the_mid_band_too() -> None:
    # The same guard with thresholds putting the score in [LOW, HIGH): still abstains.
    snapper = PhraseSnapper(["Squawk 3 2 1 0", "Overlord bogey dope"], high=101.0, low=50.0)

    result = snapper.snap("squawk 0 1 2 3")

    assert result.decision is SnapDecision.ABSTAINED
    assert result.text == "squawk 0 1 2 3"


def test_equal_digit_sequences_still_snap() -> None:
    # A leading filler keeps this off the exact short-circuit; the digit sequences are
    # identical, so the guard stays out of the way and the scored band snaps.
    snapper = PhraseSnapper(["Select waypoint 4 3", "Overlord bogey dope"])

    result = snapper.snap("uh select waypoint 4 3")

    assert result.decision is SnapDecision.SNAPPED
    assert result.text == "Select waypoint 4 3"


def test_exact_match_with_digits_still_snaps() -> None:
    result = PhraseSnapper(["Select waypoint 4 3"]).snap("select waypoint 4 3")

    assert result.decision is SnapDecision.SNAPPED
    assert result.text == "Select waypoint 4 3"
    assert result.score == 100.0


def test_digit_free_phrases_are_unaffected_by_the_guard() -> None:
    # The guard needs digit tokens on BOTH sides; the digit-free eval recoveries from
    # test_high_confidence_near_miss_snaps_to_correct_phrase keep snapping.
    result = PhraseSnapper(INDEX).snap("uh Springfield request startup")

    assert result.decision is SnapDecision.SNAPPED
    assert result.text == "Springfield request startup"


def test_digits_on_one_side_only_do_not_trigger_the_guard() -> None:
    # The guard requires digit tokens on BOTH sides: a digit-free candidate is decided
    # by the normal bands exactly as before (here a high-confidence snap).
    snapper = PhraseSnapper(["Overlord bogey dope"])

    result = snapper.snap("overlord bogey dope 5")

    assert result.decision is SnapDecision.SNAPPED
    assert result.text == "Overlord bogey dope"


def test_empty_index_is_a_no_op() -> None:
    result = PhraseSnapper([]).snap("texaco request rejoin")

    assert result == SnapResult(decision=SnapDecision.RAW, text="texaco request rejoin")
    assert result.candidate is None


@pytest.mark.parametrize("text", ["", "   ", "\t"])
def test_blank_input_is_raw(text: str) -> None:
    assert PhraseSnapper(INDEX).snap(text).decision is SnapDecision.RAW


def test_index_is_deduplicated_case_insensitively() -> None:
    snapper = PhraseSnapper(
        ["Texaco request rejoin", "texaco request rejoin", "  TEXACO REQUEST REJOIN  "]
    )

    assert snapper.phrase_index == ("Texaco request rejoin",)


def test_snap_is_deterministic() -> None:
    snapper = PhraseSnapper(INDEX)

    assert snapper.snap("colt request start up") == snapper.snap("colt request start up")


def test_build_snapper_uses_conservative_defaults() -> None:
    snapper = build_snapper(INDEX)

    # The defaults are the eval-calibrated conservative values (ADR-0011).
    assert (DEFAULT_HIGH, DEFAULT_LOW, DEFAULT_MARGIN) == (90.0, 60.0, 15.0)
    # A high-confidence near-miss snaps under the defaults; an ambiguous one does not.
    assert snapper.snap("uh Springfield request startup").decision is SnapDecision.SNAPPED
    assert snapper.snap("texaco request").decision is not SnapDecision.SNAPPED
