"""Pure proposal derivation for the vocabulary learning loop (ADR-0006).

When VoiceAttack does **not** match a dispatched command (or the phrase snapper abstained
on it), the utterance was *close to* a valid command but missed. That near-miss is the
learning signal: the spoken surface form should resolve to the nearest valid phrase. This
module turns one such observation into a structured *proposal* — a suggested word-mapping
alias whose replacement is the nearest valid phrase.

It is a **pure domain function** (ADR-0001): no I/O, no clock, no repository. It only shapes
a :class:`LearnedProposal`; deciding whether to *write* it (propose-only vs auto-apply) and
*when* (the clock) is the application's job — see
:class:`~vaivox.application.learn_from_outcome.LearnFromOutcome`. Keeping derivation pure is
what lets the whole learning loop be proven in memory, with no socket and no VoiceAttack.

The proposal models the near-miss as a ``WORD_MAPPING`` entry: ``term`` is the nearest valid
phrase (the canonical replacement) and ``aliases`` carries the spoken utterance, so a future
utterance of the same misheard surface form is corrected toward the valid command. Only
``LEARNED`` entries are ever proposed — they alone are evictable (the seed vocabulary is
never touched).

Safety rails (the learning-loop audit fixes):

- **Score gate** — a candidate below :data:`DEFAULT_MIN_LEARN_SCORE` is noise, not a
  near-miss; no proposal is made (a garbage mapping would self-reinforce once applied).
  The gate is applied **twice**: to the caller-supplied snap score (measured on the
  post-fuzzy command text) *and* to the utterance actually being learned — the
  cleaned-stage alias — rescored here against the target term with the snapper's
  scorer family (``rapidfuzz``). Without the second check, a dissimilar raw alias
  could ride in on a snap score the pipeline earned *after* fuzzy correction.
- **Merge-by-term** — when a ``LEARNED`` entry for the same term already exists, the
  proposal reuses its id so the repository merges the new alias into it instead of
  accumulating ``-2``/``-3`` duplicate entries; an alias the entry already covers yields
  no proposal at all.
- **Curated entries are never touched** — when a ``DEFAULT``-origin entry already owns the
  term, no proposal is made: silently growing a curated entry from auto-learning would make
  the alias un-forgettable (un-learn only removes ``LEARNED`` entries). The near-miss
  review report is the surface for that human decision.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from rapidfuzz import fuzz

from vaivox.domain.vocabulary.model import (
    VocabularyEntry,
    VocabularyKind,
    VocabularyOrigin,
    normalized_key,
)

#: Below this similarity the "nearest" phrase is noise, not a near-miss: writing a mapping
#: toward it could rewrite future utterances to an unrelated command that then matches and
#: self-reinforces. Aligned with the snapper's abstain-band floor (``DEFAULT_LOW``).
DEFAULT_MIN_LEARN_SCORE = 60.0


@dataclass(frozen=True)
class LearnedProposal:
    """A suggested vocabulary edit derived from one near-miss (ADR-0006).

    The output of :func:`propose_from_near_miss`. It is a plain value object: the
    application either records it for human review (propose-only, the default) or writes it
    as a ``LEARNED`` entry (auto-apply). It carries enough provenance to be logged and shown.

    Attributes:
        utterance: The spoken/reconciled text that failed to match — the proposed alias.
        nearest_phrase: The closest valid command phrase — the proposed replacement (``term``).
        score: The similarity (0-100) of ``utterance`` to ``nearest_phrase`` (the near-miss
            score that motivated the proposal), for ranking/observability.
        entry: The concrete ``LEARNED`` :class:`VocabularyEntry` to add on auto-apply. When
            ``merges_existing`` is true its id is an existing entry's, so the repository
            merges the alias in rather than adding a duplicate.
        merges_existing: Whether the proposal extends an existing ``LEARNED`` entry for the
            same term instead of creating a new one.
    """

    utterance: str
    nearest_phrase: str
    score: float
    entry: VocabularyEntry
    merges_existing: bool = False


def propose_from_near_miss(
    utterance: str,
    candidates: Sequence[tuple[str, float]],
    *,
    existing_entries: Sequence[VocabularyEntry] = (),
    min_score: float = DEFAULT_MIN_LEARN_SCORE,
) -> LearnedProposal | None:
    """Derive a learned word-mapping proposal from a near-miss, or ``None`` (pure).

    The single deterministic rule: map the (normalized) ``utterance`` surface form to the
    best-scoring valid candidate phrase as a ``LEARNED`` ``WORD_MAPPING`` (``term`` =
    candidate, ``aliases`` = the utterance). No proposal is made when there is no signal to
    learn from — a blank utterance, no candidates, a best candidate below ``min_score``,
    an utterance whose *own* similarity to the candidate is below ``min_score`` (the
    supplied snap score is measured on post-fuzzy text; the alias learned here is the
    pre-fuzzy cleaned text, so it must independently resemble the term), an utterance
    that already *is* the best candidate, an alias the term's entry already covers, or a
    term owned by a curated (non-``LEARNED``) entry.

    The function is pure and total: same inputs, same output; it never touches disk, the
    clock, or a repository.

    Args:
        utterance: The reconciled text that VoiceAttack did not match (or that the snapper
            abstained on), at the pipeline stage learned mappings are applied at.
        candidates: The nearest valid phrases as ``(phrase, score)`` pairs, best first (the
            snapper's near-misses, or any phrase index lookup). Only the best is used.
        existing_entries: The current ``WORD_MAPPING`` entries, used to merge by term, skip
            already-covered aliases, protect curated entries, and steer a new id away from
            collisions.
        min_score: The score gate; a best candidate below it yields no proposal.

    Returns:
        A :class:`LearnedProposal`, or ``None`` when there is nothing (safe) to learn.
    """
    spoken = utterance.strip()
    if not spoken or not candidates:
        return None

    nearest_phrase, score = candidates[0]
    nearest_phrase = nearest_phrase.strip()
    if not nearest_phrase or score < min_score:
        return None
    if normalized_key(spoken) == normalized_key(nearest_phrase):
        return None
    # The caller's score was measured on the post-fuzzy text; the alias written here is
    # the pre-fuzzy cleaned text. Gate that alias itself against the term with the
    # snapper's scorer family, so a dissimilar surface form can never be learned on the
    # strength of a score the pipeline only earned after fuzzy correction.
    alias_score = fuzz.token_sort_ratio(normalized_key(spoken), normalized_key(nearest_phrase))
    if alias_score < min_score:
        return None

    term_key = normalized_key(nearest_phrase)
    owner = next(
        (entry for entry in existing_entries if normalized_key(entry.term) == term_key),
        None,
    )
    if owner is not None:
        if any(normalized_key(alias) == normalized_key(spoken) for alias in owner.aliases):
            return None  # already covered — nothing new to learn
        if owner.origin is not VocabularyOrigin.LEARNED:
            return None  # curated entry owns the term — a human decision, never auto-grown
        entry = VocabularyEntry(
            id=owner.id,
            kind=VocabularyKind.WORD_MAPPING,
            term=owner.term,
            aliases=(spoken,),
            origin=VocabularyOrigin.LEARNED,
        )
        return LearnedProposal(
            utterance=spoken,
            nearest_phrase=owner.term,
            score=score,
            entry=entry,
            merges_existing=True,
        )

    existing_ids = frozenset(entry.id for entry in existing_entries)
    entry = VocabularyEntry(
        id=_unique_id(_slug(nearest_phrase), existing_ids),
        kind=VocabularyKind.WORD_MAPPING,
        term=nearest_phrase,
        aliases=(spoken,),
        origin=VocabularyOrigin.LEARNED,
    )
    return LearnedProposal(
        utterance=spoken,
        nearest_phrase=nearest_phrase,
        score=score,
        entry=entry,
    )


def _slug(text: str) -> str:
    """Slugify ``text`` into a stable id fragment (matches the migration / AddWordMapping)."""
    slug = "".join(char if char.isalnum() else "-" for char in text.strip().lower())
    slug = "-".join(part for part in slug.split("-") if part)
    return f"learned-{slug}" if slug else "learned-entry"


def _unique_id(base: str, seen: frozenset[str]) -> str:
    """Return ``base`` (or a ``base-N`` suffix) not already in ``seen``."""
    candidate = base
    counter = 2
    while candidate in seen:
        candidate = f"{base}-{counter}"
        counter += 1
    return candidate
