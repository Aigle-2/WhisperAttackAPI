"""Tests for the learned-mapping pipeline stage (ADR-0006 learning-loop fixes).

The audit's core defect: learned aliases were derived from the post-fuzzy command text
but curated mappings apply on near-raw text, so a learned alias could never re-fire and
every recurrence wrote a new duplicate. The fix derives the alias from the CLEANED-stage
text and applies learned mappings at exactly that stage (after cleanup, before fuzzy).
These tests pin that round trip.
"""

from __future__ import annotations

from vaivox.domain.reconciliation.pipeline import reconcile
from vaivox.domain.vocabulary.keyterms import PHONETIC_ALPHABET
from vaivox.domain.vocabulary.learning import propose_from_near_miss


def test_learned_alias_refires_on_the_next_identical_utterance() -> None:
    # The full loop: a raw utterance with punctuation and number words fails; the
    # proposal derives its alias from the cleaned stage; reconciling the SAME raw
    # utterance with that learned mapping now rewrites it to the valid phrase.
    raw = "Tower, request taxi two seven."
    first = reconcile(raw, {}, [], PHONETIC_ALPHABET)

    proposal = propose_from_near_miss(
        first.cleaned_text,
        [("Request Taxi Two Seven", 90.0)],
    )
    assert proposal is not None
    learned = dict.fromkeys(proposal.entry.aliases, proposal.entry.term)

    second = reconcile(raw, {}, [], PHONETIC_ALPHABET, learned_word_mappings=learned)

    assert second.command_text == "Request Taxi Two Seven"
    # Stage provenance stays stable: cleaned_text is the pre-learned cleanup output.
    assert second.cleaned_text == first.cleaned_text


def test_without_learned_mappings_the_pipeline_is_unchanged() -> None:
    raw = "Tower, request taxi two seven."

    default = reconcile(raw, {}, [], PHONETIC_ALPHABET)
    explicit_none = reconcile(raw, {}, [], PHONETIC_ALPHABET, learned_word_mappings=None)
    explicit_empty = reconcile(raw, {}, [], PHONETIC_ALPHABET, learned_word_mappings={})

    assert default == explicit_none == explicit_empty


def test_learned_mapping_does_not_fire_inside_a_longer_command() -> None:
    # Whole-word boundaries: an alias must not rewrite a superstring utterance.
    learned = {"request taxi": "Request Taxi"}

    result = reconcile(
        "requesting taxi clearance", {}, [], PHONETIC_ALPHABET, learned_word_mappings=learned
    )

    assert result.command_text == "requesting taxi clearance"
