"""Unit tests for the pure near-miss proposal function (ADR-0006, domain).

:func:`~vaivox.domain.vocabulary.learning.propose_from_near_miss` is a pure domain function:
no I/O, no clock, no repository. These tests pin its deterministic shaping of a learned
``WORD_MAPPING`` proposal from a near-miss, and its "nothing to learn" guards.
"""

from __future__ import annotations

from vaivox.domain.vocabulary.learning import propose_from_near_miss
from vaivox.domain.vocabulary.model import VocabularyEntry, VocabularyKind, VocabularyOrigin


def _mapping(entry_id: str, term: str, aliases: tuple[str, ...], origin=VocabularyOrigin.LEARNED):
    return VocabularyEntry(
        id=entry_id,
        kind=VocabularyKind.WORD_MAPPING,
        term=term,
        aliases=aliases,
        origin=origin,
    )


def test_proposes_learned_word_mapping_from_best_candidate() -> None:
    proposal = propose_from_near_miss(
        "texaco request rejon",
        [("Texaco request rejoin", 92.0), ("Texaco request fuel", 55.0)],
    )

    assert proposal is not None
    assert proposal.utterance == "texaco request rejon"
    assert proposal.nearest_phrase == "Texaco request rejoin"
    assert proposal.score == 92.0
    entry = proposal.entry
    assert entry.kind is VocabularyKind.WORD_MAPPING
    assert entry.origin is VocabularyOrigin.LEARNED  # only learned entries are evictable
    assert entry.term == "Texaco request rejoin"  # the canonical replacement
    assert entry.aliases == ("texaco request rejon",)  # the spoken near-miss


def test_blank_utterance_proposes_nothing() -> None:
    assert propose_from_near_miss("   ", [("Texaco request rejoin", 90.0)]) is None


def test_no_candidates_proposes_nothing() -> None:
    assert propose_from_near_miss("texaco rejon", []) is None


def test_utterance_equal_to_best_candidate_proposes_nothing() -> None:
    # Already the valid phrase (case/space-insensitive) -> nothing to correct toward.
    proposal = propose_from_near_miss("texaco  request  rejoin", [("Texaco request rejoin", 100.0)])
    assert proposal is None


def test_score_gate_drops_a_low_confidence_candidate() -> None:
    # A "nearest" phrase at similarity 25 is noise: writing a mapping toward it could
    # rewrite future utterances to an unrelated command that then self-reinforces.
    assert propose_from_near_miss("texaco rejon", [("Unrelated command", 25.0)]) is None


def test_dissimilar_cleaned_alias_is_rejected_despite_high_snap_score() -> None:
    # The caller's snap score is measured on the POST-fuzzy text, but the alias learned
    # here is the PRE-fuzzy cleaned text. A high snap score must not let a dissimilar
    # raw alias through: the alias itself is rescored against the term and gated too.
    proposal = propose_from_near_miss("utterance zero", [("Alpha Command", 80.0)])

    assert proposal is None


def test_similar_cleaned_alias_still_passes_both_gates() -> None:
    # Sanity companion: an alias that genuinely resembles the term passes both gates.
    proposal = propose_from_near_miss("alpha comand", [("Alpha Command", 80.0)])

    assert proposal is not None
    assert proposal.nearest_phrase == "Alpha Command"


def test_same_term_learned_entry_is_merged_not_duplicated() -> None:
    # A recurring near-miss toward an already-learned term reuses the entry's id, so the
    # repository merges the new alias in instead of accumulating -2/-3 duplicates.
    existing = _mapping("learned-texaco-request-rejoin", "Texaco request rejoin", ("texaco rejon",))

    proposal = propose_from_near_miss(
        "texaco rejjon",
        [("Texaco request rejoin", 90.0)],
        existing_entries=[existing],
    )

    assert proposal is not None
    assert proposal.merges_existing is True
    assert proposal.entry.id == "learned-texaco-request-rejoin"
    assert proposal.entry.aliases == ("texaco rejjon",)  # the repository unions aliases


def test_already_covered_alias_proposes_nothing() -> None:
    existing = _mapping("learned-texaco-request-rejoin", "Texaco request rejoin", ("texaco rejon",))

    proposal = propose_from_near_miss(
        "Texaco  Rejon",  # case/space variant of the covered alias
        [("Texaco request rejoin", 90.0)],
        existing_entries=[existing],
    )

    assert proposal is None


def test_curated_entry_owning_the_term_is_never_auto_grown() -> None:
    # A DEFAULT-origin entry for the term makes this a human decision: merging an alias
    # into curated vocabulary would make it un-forgettable (un-learn is LEARNED-only).
    curated = _mapping(
        "texaco-request-rejoin",
        "Texaco request rejoin",
        ("texaco rejoin please",),
        origin=VocabularyOrigin.DEFAULT,
    )

    proposal = propose_from_near_miss(
        "texaco rejon",
        [("Texaco request rejoin", 90.0)],
        existing_entries=[curated],
    )

    assert proposal is None


def test_generated_id_avoids_collision_with_existing_entries() -> None:
    # A different term whose slug collides (id already taken) gets a -N suffix.
    other = _mapping("learned-texaco-request-rejoin", "Other term entirely", ("something",))

    proposal = propose_from_near_miss(
        "texaco rejon",
        [("Texaco request rejoin", 90.0)],
        existing_entries=[other],
    )

    assert proposal is not None
    assert proposal.merges_existing is False
    assert proposal.entry.id == "learned-texaco-request-rejoin-2"


def test_is_pure_default_existing_entries_not_shared_across_calls() -> None:
    # The default () must not accumulate state between calls (mutable-default trap).
    a = propose_from_near_miss("texaco rejon", [("Texaco request rejoin", 90.0)])
    b = propose_from_near_miss("texaco rejon", [("Texaco request rejoin", 90.0)])
    assert a is not None and b is not None
    assert a.entry.id == b.entry.id  # identical inputs -> identical id (no leaked state)
