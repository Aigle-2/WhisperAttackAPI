"""Vocabulary mutation use cases.

These commands keep UI/API drivers away from storage details: callers express a
vocabulary change, while the use case updates the structured repository through the port.
Every read-modify-write runs through ``VocabularyRepository.mutate`` so a concurrent
writer (the API server, the PTT thread, the UI thread) can never be silently reverted.
"""

from __future__ import annotations

import logging
import re
from dataclasses import replace

from vaivox.application.ports import Clock, VocabularyRepository
from vaivox.domain.vocabulary.model import (
    GovernedEntry,
    UsageStats,
    VocabularyEntry,
    VocabularyKind,
    VocabularyOrigin,
    VocabularyPersistenceError,
)

_LOGGER = logging.getLogger(__name__)

_SLUG_RE = re.compile(r"[^a-z0-9]+")


class AddWordMapping:
    """Add or extend an alias-to-replacement word mapping.

    A human-driven, curated edit (ADR-0004): a brand-new mapping is created with
    ``DEFAULT`` origin, and extending an existing ``LEARNED`` entry **promotes it to
    ``DEFAULT``** — a human touched it, so it becomes curated: protected from LRU
    eviction and from :class:`ForgetWordMapping`, with its aliases applied at the
    curated (raw-text) pipeline stage rather than the learned (cleaned-text) stage
    (ADR-0006). The promoted entry keeps its id and every existing alias.

    The whole read-modify-write is atomic through ``VocabularyRepository.mutate``.
    """

    def __init__(self, repository: VocabularyRepository, clock: Clock) -> None:
        """Wire the repository and clock ports.

        Args:
            repository: The structured vocabulary repository.
            clock: The clock used for usage seeding on new entries.
        """
        self._repository = repository
        self._clock = clock

    def execute(self, aliases: str, replacement: str) -> VocabularyEntry | None:
        """Add aliases that resolve to ``replacement``.

        Args:
            aliases: One or more semicolon-separated aliases.
            replacement: The canonical replacement term.

        Returns:
            The added or updated source entry, or ``None`` when the input is blank.

        Raises:
            VocabularyPersistenceError: When the repository could not persist the
                write — the mapping was **not** saved, and the driver (UI/API) must
                report the failure instead of confirming success.
        """
        alias_terms = _parse_aliases(aliases)
        term = replacement.strip()
        if not alias_terms or not term:
            return None

        now = self._clock.now()
        result: VocabularyEntry | None = None

        def _apply(governed: list[GovernedEntry]) -> list[GovernedEntry] | None:
            nonlocal result
            existing_index = _matching_entry_index(governed, term)
            if existing_index is None:
                entry = VocabularyEntry(
                    id=_unique_id(_slug(term), {governed_entry.id for governed_entry in governed}),
                    kind=VocabularyKind.WORD_MAPPING,
                    term=term,
                    aliases=tuple(alias_terms),
                    origin=VocabularyOrigin.DEFAULT,
                )
                result = entry
                return [*governed, GovernedEntry(entry=entry, usage=UsageStats(last_used=now))]

            current = governed[existing_index]
            merged_aliases = tuple(sorted({*current.entry.aliases, *alias_terms}, key=str.casefold))
            # A human touched this entry, so it is curated from now on: promote a
            # LEARNED entry to DEFAULT (protected from eviction and un-learn, and
            # projected at the curated raw-text stage) instead of leaving the
            # human's alias evictable and forgettable.
            origin = (
                VocabularyOrigin.DEFAULT
                if current.entry.origin is VocabularyOrigin.LEARNED
                else current.entry.origin
            )
            updated_entry = replace(current.entry, aliases=merged_aliases, origin=origin)
            result = updated_entry
            if updated_entry == current.entry:
                return None  # nothing new to persist
            kept = [*governed]
            kept[existing_index] = GovernedEntry(entry=updated_entry, usage=current.usage)
            return kept

        self._repository.mutate(VocabularyKind.WORD_MAPPING, _apply)
        return result


class ForgetWordMapping:
    """Remove a ``LEARNED`` word mapping — the un-learn path (ADR-0006).

    Only ``LEARNED``-origin entries can be forgotten: the curated vocabulary (shipped
    defaults, human-added mappings, and ``LEARNED`` entries promoted by
    :class:`AddWordMapping`) is never removable through this command, so a mistaken
    auto-learned mapping can be rolled back without risking the seed data. The lookup
    and removal are atomic through ``VocabularyRepository.mutate``, so a concurrent
    auto-learn write can never be erased by the forget.
    """

    def __init__(self, repository: VocabularyRepository) -> None:
        """Wire the repository port.

        Args:
            repository: The structured vocabulary repository.
        """
        self._repository = repository

    def execute(self, entry_id: str) -> bool:
        """Remove the ``LEARNED`` mapping with ``entry_id``.

        Args:
            entry_id: The id of the entry to forget.

        Returns:
            ``True`` when the entry existed, was ``LEARNED``, and was removed **and
            persisted**; ``False`` otherwise (unknown id, a protected curated entry,
            or a persistence failure — the entry is still in place).
        """
        wanted = entry_id.strip()
        if not wanted:
            return False

        removed = False

        def _apply(governed: list[GovernedEntry]) -> list[GovernedEntry] | None:
            nonlocal removed
            target = next((entry for entry in governed if entry.id == wanted), None)
            if target is None or target.entry.origin is not VocabularyOrigin.LEARNED:
                return None
            removed = True
            return [entry for entry in governed if entry.id != wanted]

        try:
            self._repository.mutate(VocabularyKind.WORD_MAPPING, _apply)
        except VocabularyPersistenceError as error:
            _LOGGER.warning("Could not persist forgetting mapping '%s': %s", wanted, error)
            return False
        return removed


def _parse_aliases(aliases: str) -> list[str]:
    """Parse semicolon-separated aliases, preserving first-seen order."""
    seen: set[str] = set()
    parsed: list[str] = []
    for raw_alias in aliases.split(";"):
        alias = raw_alias.strip()
        key = alias.casefold()
        if not alias or key in seen:
            continue
        seen.add(key)
        parsed.append(alias)
    return parsed


def _matching_entry_index(entries: list[GovernedEntry], term: str) -> int | None:
    """Return the index of the mapping entry for ``term``, if present."""
    normalized = term.casefold()
    for index, governed in enumerate(entries):
        if governed.entry.term.casefold() == normalized:
            return index
    return None


def _slug(text: str) -> str:
    """Slugify ``text`` into a stable id fragment."""
    slug = _SLUG_RE.sub("-", text.strip().lower()).strip("-")
    return slug or "entry"


def _unique_id(base: str, seen: set[str]) -> str:
    """Return ``base`` or a suffixed id not already present in ``seen``."""
    candidate = base
    counter = 2
    while candidate in seen:
        candidate = f"{base}-{counter}"
        counter += 1
    return candidate
