"""Aggregate recorded telemetry into an offline near-miss review report (ADR-0006 §3).

The propose-only learning loop needs a human review surface: which utterances keep
failing, what the snapper almost chose, and whether the same utterance eventually
matched anyway. This module is the pure aggregation over recorded
:class:`~vaivox.domain.telemetry.model.ReconciliationOutcome` events — no I/O; the
telemetry reader adapter supplies the events and the API/CLI adapters present the result.

An event is **review-worthy** when it went down the VoiceAttack path and either the
snapper abstained (a held-back near-miss) or the plugin confirmed no command matched.
Events are grouped by the reconciled utterance; candidates are collected from the snap
candidate and the recorded near-misses so the reviewer sees what the vocabulary *almost*
covered. An utterance whose **most recent failure is followed by a positive match** in
the window is flagged (``later_matched``) — usually a transient mis-hearing rather than
a vocabulary gap. A match that happened *before* the last failure does not set the flag:
an utterance that matched early and then persistently regressed (menu rebuilt, entry
evicted) is a real current gap, not a transient one.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from vaivox.domain.telemetry.model import ReconciliationOutcome

#: Cap on report entries; the report is a review queue, not an archive.
DEFAULT_MAX_ENTRIES = 50
#: Cap on distinct candidates kept per utterance.
DEFAULT_MAX_CANDIDATES = 3

_ABSTAINED = "abstained"
_VOICEATTACK = "voiceattack"


@dataclass(frozen=True)
class CandidateStats:
    """One candidate phrase the snapper considered for a failing utterance.

    Attributes:
        phrase: The candidate command phrase.
        count: How many review-worthy events surfaced this candidate.
        best_score: The highest snap score the candidate reached.
    """

    phrase: str
    count: int
    best_score: float


@dataclass(frozen=True)
class NearMissEntry:
    """One failing utterance aggregated across the scanned window.

    Attributes:
        utterance: The reconciled command text (most recent original casing).
        occurrences: How many review-worthy events the utterance produced.
        abstained: How many of those were snapper abstains.
        not_matched: How many were confirmed VoiceAttack not-matched replies.
        later_matched: Whether the same utterance produced a positive match *after* its
            last failure in the window (suggesting a transient mis-hearing, not a
            vocabulary gap). A match preceding the last failure does not set the flag.
        best_candidate: The strongest candidate phrase seen, or ``None``.
        best_score: The score of ``best_candidate`` (0.0 when none).
        candidates: The top distinct candidates, most frequent first.
        last_raw_text: The raw transcript of the most recent occurrence.
    """

    utterance: str
    occurrences: int
    abstained: int
    not_matched: int
    later_matched: bool
    best_candidate: str | None
    best_score: float
    candidates: tuple[CandidateStats, ...]
    last_raw_text: str


@dataclass(frozen=True)
class NearMissReport:
    """The aggregated review queue over a telemetry window.

    Attributes:
        scanned: How many telemetry events were scanned.
        review_worthy: How many of those were review-worthy.
        entries: The aggregated utterances, most frequent first (capped).
    """

    scanned: int = 0
    review_worthy: int = 0
    entries: tuple[NearMissEntry, ...] = ()


@dataclass
class _Accumulator:
    utterance: str = ""
    occurrences: int = 0
    abstained: int = 0
    not_matched: int = 0
    last_raw_text: str = ""
    #: Event index of the most recent review-worthy failure (events are scanned in
    #: recording order, oldest first).
    last_failure_index: int = -1
    #: Keyed on the *normalized* candidate phrase so casing/whitespace variants merge.
    candidate_counts: dict[str, int] = field(default_factory=dict)
    candidate_scores: dict[str, float] = field(default_factory=dict)
    #: normalized key -> first-seen raw phrase, for display.
    candidate_display: dict[str, str] = field(default_factory=dict)


def build_near_miss_report(
    events: Iterable[ReconciliationOutcome],
    max_entries: int = DEFAULT_MAX_ENTRIES,
    max_candidates: int = DEFAULT_MAX_CANDIDATES,
) -> NearMissReport:
    """Aggregate ``events`` into a :class:`NearMissReport`.

    Args:
        events: Recorded reconciliation outcomes, oldest first.
        max_entries: Maximum aggregated utterances to keep (most frequent first).
        max_candidates: Maximum distinct candidates to keep per utterance.

    Returns:
        The aggregated report; empty when no event is review-worthy.
    """
    accumulators: dict[str, _Accumulator] = {}
    last_matched_index: dict[str, int] = {}
    scanned = 0
    review_worthy = 0

    for index, event in enumerate(events):
        scanned += 1
        key = _normalize(event.command_text)
        if not key:
            continue
        if event.match is not None and event.match.matched:
            last_matched_index[key] = index
            continue
        if event.destination != _VOICEATTACK:
            continue
        is_abstain = event.snap is not None and event.snap.decision == _ABSTAINED
        is_not_matched = event.match is not None and not event.match.matched
        if not (is_abstain or is_not_matched):
            continue
        review_worthy += 1
        accumulator = accumulators.setdefault(key, _Accumulator())
        accumulator.utterance = event.command_text
        accumulator.last_raw_text = event.raw_text
        accumulator.last_failure_index = index
        # One event counts once, even when it is both an abstain AND a confirmed
        # not-matched reply (the abstained command was sent raw and still missed).
        accumulator.occurrences += 1
        if is_abstain:
            accumulator.abstained += 1
        if is_not_matched:
            accumulator.not_matched += 1
        _collect_candidates(accumulator, event)

    entries = sorted(
        (
            _entry(key, accumulator, last_matched_index, max_candidates)
            for key, accumulator in accumulators.items()
        ),
        key=lambda entry: (-entry.occurrences, -entry.best_score, entry.utterance),
    )
    return NearMissReport(
        scanned=scanned,
        review_worthy=review_worthy,
        entries=tuple(entries[:max_entries]),
    )


def _collect_candidates(accumulator: _Accumulator, event: ReconciliationOutcome) -> None:
    """Fold the event's snap candidate and near-misses into the accumulator."""
    snap = event.snap
    if snap is None:
        return
    seen_this_event: set[str] = set()
    pairs: list[tuple[str, float]] = []
    if snap.candidate is not None:
        pairs.append((snap.candidate, snap.score))
    pairs.extend(snap.near_misses)
    for phrase, score in pairs:
        key = _normalize(phrase)
        if not key or key in seen_this_event:
            continue
        seen_this_event.add(key)
        # Aggregate on the normalized key so casing variants of the same candidate merge
        # into one row; the first-seen raw form is kept for display.
        accumulator.candidate_display.setdefault(key, phrase)
        accumulator.candidate_counts[key] = accumulator.candidate_counts.get(key, 0) + 1
        accumulator.candidate_scores[key] = max(accumulator.candidate_scores.get(key, 0.0), score)


def _entry(
    key: str,
    accumulator: _Accumulator,
    last_matched_index: dict[str, int],
    max_candidates: int,
) -> NearMissEntry:
    """Freeze one accumulator into a report entry.

    ``later_matched`` is order-sensitive: it is set only when the utterance's most
    recent positive match landed *after* its last review-worthy failure.
    """
    candidates = tuple(
        CandidateStats(
            phrase=accumulator.candidate_display[candidate_key],
            count=count,
            best_score=round(accumulator.candidate_scores[candidate_key], 1),
        )
        for candidate_key, count in sorted(
            accumulator.candidate_counts.items(),
            key=lambda item: (-item[1], -accumulator.candidate_scores[item[0]], item[0]),
        )[:max_candidates]
    )
    best = max(candidates, key=lambda candidate: candidate.best_score, default=None)
    return NearMissEntry(
        utterance=accumulator.utterance,
        occurrences=accumulator.occurrences,
        abstained=accumulator.abstained,
        not_matched=accumulator.not_matched,
        later_matched=last_matched_index.get(key, -1) > accumulator.last_failure_index,
        best_candidate=None if best is None else best.phrase,
        best_score=0.0 if best is None else best.best_score,
        candidates=candidates,
        last_raw_text=accumulator.last_raw_text,
    )


def _normalize(text: str) -> str:
    """Casefold and collapse whitespace for grouping."""
    return " ".join(text.split()).casefold()
