"""Unit tests for the offline near-miss review aggregation (ADR-0006 §3)."""

from __future__ import annotations

from vaivox.domain.telemetry.model import MatchOutcome, ReconciliationOutcome, SnapSummary
from vaivox.domain.telemetry.near_miss_report import build_near_miss_report


def _event(
    command_text: str,
    *,
    raw_text: str | None = None,
    destination: str = "voiceattack",
    matched: bool | None = None,
    snap_decision: str | None = None,
    candidate: str | None = None,
    score: float = 0.0,
    near_misses: tuple[tuple[str, float], ...] = (),
) -> ReconciliationOutcome:
    return ReconciliationOutcome(
        raw_text=raw_text if raw_text is not None else command_text,
        cleaned_text=command_text,
        command_text=command_text,
        sent_text=command_text,
        destination=destination,
        match=None if matched is None else MatchOutcome(matched=matched, resolved_command=None),
        snap=(
            None
            if snap_decision is None
            else SnapSummary(
                decision=snap_decision,
                candidate=candidate,
                score=score,
                near_misses=near_misses,
            )
        ),
    )


def test_empty_events_yield_an_empty_report() -> None:
    report = build_near_miss_report([])

    assert report.scanned == 0
    assert report.review_worthy == 0
    assert report.entries == ()


def test_groups_repeated_abstains_and_counts_one_event_once() -> None:
    # An event that abstained AND came back not-matched is one occurrence, not two.
    events = [
        _event(
            "texaco request rejon",
            snap_decision="abstained",
            candidate="Texaco request rejoin",
            score=85.0,
        ),
        _event(
            "Texaco request rejon",
            matched=False,
            snap_decision="abstained",
            candidate="Texaco request rejoin",
            score=87.0,
        ),
    ]

    report = build_near_miss_report(events)

    assert report.review_worthy == 2
    assert len(report.entries) == 1
    entry = report.entries[0]
    assert entry.occurrences == 2
    assert entry.abstained == 2
    assert entry.not_matched == 1
    assert entry.best_candidate == "Texaco request rejoin"
    assert entry.best_score == 87.0
    assert entry.candidates[0].count == 2
    # Most recent original casing and raw transcript win.
    assert entry.utterance == "Texaco request rejon"


def test_confirmed_not_matched_without_snap_is_review_worthy() -> None:
    report = build_near_miss_report([_event("colt request startup", matched=False)])

    assert report.review_worthy == 1
    assert report.entries[0].not_matched == 1
    assert report.entries[0].best_candidate is None


def test_matched_and_kneeboard_events_are_not_review_worthy() -> None:
    events = [
        _event("kobuleti tower", matched=True),
        _event("note fuel state", destination="kneeboard"),
        _event("raw pass-through"),  # no abstain, no match signal -> nothing to review
    ]

    report = build_near_miss_report(events)

    assert report.scanned == 3
    assert report.review_worthy == 0
    assert report.entries == ()


def test_later_matched_flags_a_transient_mishearing() -> None:
    events = [
        _event("texaco request rejoin", snap_decision="abstained", candidate="X", score=70.0),
        _event("Texaco Request Rejoin", matched=True),
    ]

    report = build_near_miss_report(events)

    assert report.entries[0].later_matched is True


def test_match_before_persistent_regressions_is_not_later_matched() -> None:
    # Regression: an utterance that matched early and then keeps failing (menu rebuilt,
    # entry evicted) is a real current gap — the old match must not flag it transient.
    events = [
        _event("flex north", matched=True),
        _event("flex north", matched=False),
        _event("flex north", snap_decision="abstained", candidate="FLEX NORTH", score=80.0),
    ]

    report = build_near_miss_report(events)

    assert len(report.entries) == 1
    assert report.entries[0].later_matched is False


def test_regressions_then_match_is_later_matched() -> None:
    events = [
        _event("flex north", matched=False),
        _event("flex north", snap_decision="abstained"),
        _event("flex north", matched=True),
    ]

    report = build_near_miss_report(events)

    assert report.entries[0].later_matched is True


def test_interleaved_later_matched_is_judged_by_the_last_failure() -> None:
    # fail, match, fail: the last event is a failure, so the earlier match is stale.
    events = [
        _event("mormon mesa", matched=False),
        _event("mormon mesa", matched=True),
        _event("mormon mesa", matched=False),
    ]

    report = build_near_miss_report(events)

    assert report.entries[0].later_matched is False

    # fail, match, fail, match: the last failure IS followed by a match.
    events.append(_event("mormon mesa", matched=True))

    report = build_near_miss_report(events)

    assert report.entries[0].later_matched is True


def test_candidates_merge_snap_candidate_and_near_misses() -> None:
    events = [
        _event(
            "texaco request rejon",
            snap_decision="abstained",
            candidate="Texaco request rejoin",
            score=85.0,
            near_misses=(("Texaco request rejoin", 85.0), ("Texaco request fuel", 62.0)),
        ),
    ]

    report = build_near_miss_report(events)

    candidates = report.entries[0].candidates
    # The snap candidate and its near-miss duplicate collapse to one row per event.
    assert [candidate.phrase for candidate in candidates] == [
        "Texaco request rejoin",
        "Texaco request fuel",
    ]
    assert candidates[0].count == 1


def test_candidate_casing_variants_merge_into_one_row() -> None:
    # Regression: the per-event dedup normalizes, but the aggregate must too — casing
    # variants of the same candidate across events must not fork into separate rows
    # (and eat max_candidates slots).
    events = [
        _event(
            "texaco request rejon",
            snap_decision="abstained",
            candidate="Texaco request rejoin",
            score=80.0,
        ),
        _event(
            "texaco request rejon",
            snap_decision="abstained",
            candidate="TEXACO REQUEST REJOIN",
            score=86.0,
        ),
    ]

    report = build_near_miss_report(events)

    candidates = report.entries[0].candidates
    assert len(candidates) == 1
    # Counts sum across the variants; the first-seen raw form is displayed.
    assert candidates[0].phrase == "Texaco request rejoin"
    assert candidates[0].count == 2
    assert candidates[0].best_score == 86.0


def test_entries_sort_by_occurrences_then_score_and_are_capped() -> None:
    events = [
        _event("often failing", snap_decision="abstained", candidate="A", score=50.0),
        _event("often failing", snap_decision="abstained", candidate="A", score=50.0),
        _event("high scoring", snap_decision="abstained", candidate="B", score=90.0),
        _event("low scoring", snap_decision="abstained", candidate="C", score=40.0),
    ]

    report = build_near_miss_report(events, max_entries=2)

    assert [entry.utterance for entry in report.entries] == ["often failing", "high scoring"]
