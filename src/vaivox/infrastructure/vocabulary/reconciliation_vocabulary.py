"""Structured vocabulary projection for the reconciliation pipeline."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence

from vaivox.application.ports import VocabularyRepository
from vaivox.domain.vocabulary.model import (
    VocabularyEntry,
    VocabularyKind,
    VocabularyOrigin,
    normalized_key,
)

_LOGGER = logging.getLogger(__name__)


class RepositoryReconciliationVocabulary:
    """Project structured vocabulary entries into reconciliation inputs.

    The domain reconciliation pipeline still accepts the legacy-shaped data it needs:
    ``alias -> replacement`` mappings and a fuzzy-word list. This adapter builds those
    shapes from the structured repository at read time, keeping storage out of config.

    Curated and ``LEARNED`` mappings are projected **separately** (ADR-0006): curated
    aliases apply on the raw text, learned aliases on the cleaned text, and a learned
    alias colliding with a curated one is dropped with a warning — auto-learning can
    never silently override the curated vocabulary. Every collision comparison uses
    the shared :func:`~vaivox.domain.vocabulary.model.normalized_key` (casefold +
    whitespace collapse), the same key the learning loop uses. A duplicate alias
    appearing on two *different* entries is a data defect the write paths prevent;
    the projection still detects it defensively — the first entry wins and a warning
    is logged instead of a silent last-in-file-wins.
    """

    def __init__(self, repository: VocabularyRepository) -> None:
        """Bind the projection to ``repository``."""
        self._repository = repository

    def get_word_mappings(self) -> Mapping[str, str]:
        """Return curated (non-``LEARNED``) aliases from ``WORD_MAPPING`` entries."""
        curated, _ = self._load_partitioned()
        return _project(curated, origin_label="curated")

    def get_learned_word_mappings(self) -> Mapping[str, str]:
        """Return ``LEARNED`` aliases, skipping any that collide with a curated alias.

        Both origins come from a **single** repository load, so the curated set the
        collision check compares against is the same snapshot the learned entries were
        read from (no torn read between two loads).
        """
        curated, learned = self._load_partitioned()
        curated_keys = {normalized_key(alias) for entry in curated for alias in entry.aliases}
        mappings: dict[str, str] = {}
        owners: dict[str, str] = {}
        for entry in learned:
            for alias in entry.aliases:
                key = normalized_key(alias)
                if key in curated_keys:
                    _LOGGER.warning(
                        "Learned alias '%s' collides with a curated alias; ignoring it.",
                        alias,
                    )
                    continue
                owner = owners.get(key)
                if owner is not None and owner != entry.id:
                    _LOGGER.warning(
                        "Duplicate learned alias '%s' across entries '%s' and '%s'; "
                        "keeping the first.",
                        alias,
                        owner,
                        entry.id,
                    )
                    continue
                owners[key] = entry.id
                mappings[alias] = entry.term
        return mappings

    def get_fuzzy_words(self) -> Sequence[str]:
        """Return terms from structured ``FUZZY_WORD`` entries."""
        return [
            governed.entry.term
            for governed in self._repository.load(VocabularyKind.FUZZY_WORD)
            if governed.entry.term.strip()
        ]

    def _load_partitioned(self) -> tuple[list[VocabularyEntry], list[VocabularyEntry]]:
        """Load ``WORD_MAPPING`` once and split it into (curated, learned) entries."""
        curated: list[VocabularyEntry] = []
        learned: list[VocabularyEntry] = []
        for governed in self._repository.load(VocabularyKind.WORD_MAPPING):
            if governed.entry.origin is VocabularyOrigin.LEARNED:
                learned.append(governed.entry)
            else:
                curated.append(governed.entry)
        return curated, learned


def _project(entries: Sequence[VocabularyEntry], *, origin_label: str) -> dict[str, str]:
    """Build the ``alias -> term`` map, warning on cross-entry duplicate aliases."""
    mappings: dict[str, str] = {}
    owners: dict[str, str] = {}
    for entry in entries:
        for alias in entry.aliases:
            key = normalized_key(alias)
            owner = owners.get(key)
            if owner is not None and owner != entry.id:
                _LOGGER.warning(
                    "Duplicate %s alias '%s' across entries '%s' and '%s'; keeping the first.",
                    origin_label,
                    alias,
                    owner,
                    entry.id,
                )
                continue
            owners[key] = entry.id
            mappings[alias] = entry.term
    return mappings


__all__ = ["RepositoryReconciliationVocabulary"]
