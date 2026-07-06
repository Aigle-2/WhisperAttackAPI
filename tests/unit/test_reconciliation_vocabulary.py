"""Tests for the structured-vocabulary projection used by reconciliation."""

from __future__ import annotations

from datetime import datetime

from vaivox.application.vocabulary_commands import AddWordMapping, ForgetWordMapping
from vaivox.domain.vocabulary.model import VocabularyEntry, VocabularyKind, VocabularyOrigin
from vaivox.infrastructure.vocabulary.jsonl_repository import JsonlVocabularyRepository
from vaivox.infrastructure.vocabulary.reconciliation_vocabulary import (
    RepositoryReconciliationVocabulary,
)


class FakeClock:
    def now(self):
        return datetime(2026, 6, 19, 12, 0, 0)


def test_projection_reads_structured_fuzzy_words_and_mappings(tmp_path) -> None:
    repo = JsonlVocabularyRepository(str(tmp_path))
    repo.add(
        VocabularyEntry(id="kobuleti", kind=VocabularyKind.FUZZY_WORD, term="Kobuleti"),
        FakeClock().now(),
    )
    repo.add(
        VocabularyEntry(
            id="tower",
            kind=VocabularyKind.WORD_MAPPING,
            term="Tower",
            aliases=("tawa", "tower"),
        ),
        FakeClock().now(),
    )
    vocabulary = RepositoryReconciliationVocabulary(repo)

    assert vocabulary.get_fuzzy_words() == ["Kobuleti"]
    assert vocabulary.get_word_mappings() == {"tawa": "Tower", "tower": "Tower"}


def _learned(entry_id: str, term: str, aliases: tuple[str, ...]) -> VocabularyEntry:
    return VocabularyEntry(
        id=entry_id,
        kind=VocabularyKind.WORD_MAPPING,
        term=term,
        aliases=aliases,
        origin=VocabularyOrigin.LEARNED,
    )


def test_learned_mappings_are_projected_separately_from_curated(tmp_path) -> None:
    repo = JsonlVocabularyRepository(str(tmp_path))
    repo.add(
        VocabularyEntry(
            id="tower", kind=VocabularyKind.WORD_MAPPING, term="Tower", aliases=("tawa",)
        ),
        FakeClock().now(),
    )
    repo.add(
        _learned("learned-rejoin", "Texaco request rejoin", ("texaco rejon",)), FakeClock().now()
    )
    vocabulary = RepositoryReconciliationVocabulary(repo)

    # Curated and learned mappings apply at different pipeline stages; neither leaks
    # into the other's projection.
    assert vocabulary.get_word_mappings() == {"tawa": "Tower"}
    assert vocabulary.get_learned_word_mappings() == {"texaco rejon": "Texaco request rejoin"}


def test_learned_alias_colliding_with_a_curated_alias_is_dropped(tmp_path) -> None:
    repo = JsonlVocabularyRepository(str(tmp_path))
    repo.add(
        VocabularyEntry(
            id="tower", kind=VocabularyKind.WORD_MAPPING, term="Tower", aliases=("tawa",)
        ),
        FakeClock().now(),
    )
    repo.add(
        _learned("learned-hijack", "Something else", ("Tawa", "safe alias")), FakeClock().now()
    )
    vocabulary = RepositoryReconciliationVocabulary(repo)

    # Auto-learning can never override curated vocabulary: the colliding alias is
    # dropped (case-insensitively); the non-colliding one survives.
    assert vocabulary.get_word_mappings() == {"tawa": "Tower"}
    assert vocabulary.get_learned_word_mappings() == {"safe alias": "Something else"}


def test_forget_word_mapping_removes_only_learned_entries(tmp_path) -> None:
    repo = JsonlVocabularyRepository(str(tmp_path))
    repo.add(
        VocabularyEntry(
            id="tower", kind=VocabularyKind.WORD_MAPPING, term="Tower", aliases=("tawa",)
        ),
        FakeClock().now(),
    )
    repo.add(
        _learned("learned-rejoin", "Texaco request rejoin", ("texaco rejon",)), FakeClock().now()
    )
    forget = ForgetWordMapping(repo)

    assert forget.execute("learned-rejoin") is True  # un-learn removes the LEARNED entry
    assert forget.execute("tower") is False  # curated entries are protected
    assert forget.execute("unknown-id") is False

    vocabulary = RepositoryReconciliationVocabulary(repo)
    assert vocabulary.get_learned_word_mappings() == {}
    assert vocabulary.get_word_mappings() == {"tawa": "Tower"}


def test_add_word_mapping_extends_existing_default_entry(tmp_path) -> None:
    defaults = tmp_path / "defaults"
    data = tmp_path / "data"
    defaults.mkdir()
    data.mkdir()
    (defaults / "word_mapping.jsonl").write_text(
        '{"id": "tower", "term": "Tower", "aliases": ["tawa"], "origin": "default"}\n',
        encoding="utf-8",
    )
    repo = JsonlVocabularyRepository(str(data), default_source_dir=str(defaults))

    entry = AddWordMapping(repo, FakeClock()).execute("towah", "Tower")

    assert entry is not None
    assert entry.aliases == ("tawa", "towah")
    vocabulary = RepositoryReconciliationVocabulary(repo)
    assert vocabulary.get_word_mappings() == {"tawa": "Tower", "towah": "Tower"}
    assert (data / "word_mapping.jsonl").is_file()
