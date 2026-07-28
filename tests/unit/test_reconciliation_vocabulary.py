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


def test_whitespace_variant_of_a_curated_alias_is_a_collision(tmp_path) -> None:
    # BUG 8: the collision check must use the shared normalized key (casefold +
    # whitespace collapse). A curated alias with a double internal space collides with
    # the learned single-space variant — they are the same spoken alias.
    repo = JsonlVocabularyRepository(str(tmp_path))
    repo.add(
        VocabularyEntry(
            id="rejoin",
            kind=VocabularyKind.WORD_MAPPING,
            term="Texaco request rejoin",
            aliases=("texaco  rejon",),  # double internal space
        ),
        FakeClock().now(),
    )
    repo.add(_learned("learned-hijack", "Something else", ("texaco rejon",)), FakeClock().now())
    vocabulary = RepositoryReconciliationVocabulary(repo)

    assert vocabulary.get_learned_word_mappings() == {}  # the learned variant is dropped


def test_duplicate_learned_alias_across_entries_warns_and_keeps_first(tmp_path, caplog) -> None:
    # Defensive: the write paths prevent this, but if two LEARNED entries ever share an
    # alias, the projection must warn instead of silently letting last-in-file win.
    repo = JsonlVocabularyRepository(str(tmp_path))
    repo.add(_learned("learned-a", "Texaco request rejoin", ("texaco rejon",)), FakeClock().now())
    repo.add(_learned("learned-b", "Texaco request fuel", ("Texaco  Rejon",)), FakeClock().now())
    vocabulary = RepositoryReconciliationVocabulary(repo)

    with caplog.at_level("WARNING"):
        mappings = vocabulary.get_learned_word_mappings()

    assert mappings == {"texaco rejon": "Texaco request rejoin"}  # first entry wins
    assert any("Duplicate learned alias" in record.message for record in caplog.records)


def test_duplicate_curated_alias_across_entries_warns_and_keeps_first(tmp_path, caplog) -> None:
    repo = JsonlVocabularyRepository(str(tmp_path))
    repo.add(
        VocabularyEntry(
            id="tower", kind=VocabularyKind.WORD_MAPPING, term="Tower", aliases=("tawa",)
        ),
        FakeClock().now(),
    )
    repo.add(
        VocabularyEntry(
            id="tower-two", kind=VocabularyKind.WORD_MAPPING, term="Other", aliases=("tawa",)
        ),
        FakeClock().now(),
    )
    vocabulary = RepositoryReconciliationVocabulary(repo)

    with caplog.at_level("WARNING"):
        mappings = vocabulary.get_word_mappings()

    assert mappings == {"tawa": "Tower"}  # first entry wins, deterministically
    assert any("Duplicate curated alias" in record.message for record in caplog.records)


class _CountingRepository:
    """Wrap a repository and count ``load`` calls (the projection must load once)."""

    def __init__(self, inner) -> None:
        self._inner = inner
        self.loads = 0

    def load(self, kind):
        self.loads += 1
        return self._inner.load(kind)


def test_learned_projection_uses_a_single_load(tmp_path) -> None:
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
    counting = _CountingRepository(repo)
    vocabulary = RepositoryReconciliationVocabulary(counting)

    vocabulary.get_learned_word_mappings()

    # Curated (for the collision check) and learned entries come from ONE snapshot,
    # not two racy loads.
    assert counting.loads == 1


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
