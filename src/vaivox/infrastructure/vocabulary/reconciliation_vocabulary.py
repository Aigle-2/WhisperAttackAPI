"""Structured vocabulary projection for the reconciliation pipeline."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence

from vaivox.application.ports import VocabularyRepository
from vaivox.domain.vocabulary.model import VocabularyKind, VocabularyOrigin

_LOGGER = logging.getLogger(__name__)


class RepositoryReconciliationVocabulary:
    """Project structured vocabulary entries into reconciliation inputs.

    The domain reconciliation pipeline still accepts the legacy-shaped data it needs:
    ``alias -> replacement`` mappings and a fuzzy-word list. This adapter builds those
    shapes from the structured repository at read time, keeping storage out of config.

    Curated and ``LEARNED`` mappings are projected **separately** (ADR-0006): curated
    aliases apply on the raw text, learned aliases on the cleaned text, and a learned
    alias colliding with a curated one is dropped with a warning — auto-learning can
    never silently override the curated vocabulary.
    """

    def __init__(self, repository: VocabularyRepository) -> None:
        """Bind the projection to ``repository``."""
        self._repository = repository

    def get_word_mappings(self) -> Mapping[str, str]:
        """Return curated (non-``LEARNED``) aliases from ``WORD_MAPPING`` entries."""
        mappings: dict[str, str] = {}
        for governed in self._repository.load(VocabularyKind.WORD_MAPPING):
            if governed.entry.origin is VocabularyOrigin.LEARNED:
                continue
            for alias in governed.entry.aliases:
                mappings[alias] = governed.entry.term
        return mappings

    def get_learned_word_mappings(self) -> Mapping[str, str]:
        """Return ``LEARNED`` aliases, skipping any that collide with a curated alias."""
        curated_aliases = {alias.casefold() for alias in self.get_word_mappings()}
        mappings: dict[str, str] = {}
        for governed in self._repository.load(VocabularyKind.WORD_MAPPING):
            if governed.entry.origin is not VocabularyOrigin.LEARNED:
                continue
            for alias in governed.entry.aliases:
                if alias.casefold() in curated_aliases:
                    _LOGGER.warning(
                        "Learned alias '%s' collides with a curated alias; ignoring it.",
                        alias,
                    )
                    continue
                mappings[alias] = governed.entry.term
        return mappings

    def get_fuzzy_words(self) -> Sequence[str]:
        """Return terms from structured ``FUZZY_WORD`` entries."""
        return [
            governed.entry.term
            for governed in self._repository.load(VocabularyKind.FUZZY_WORD)
            if governed.entry.term.strip()
        ]


__all__ = ["RepositoryReconciliationVocabulary"]
