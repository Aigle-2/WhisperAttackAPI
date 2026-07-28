"""Unit tests for the vocabulary mutation use cases (AddWordMapping / ForgetWordMapping).

Pins the human-touch promotion rule (a LEARNED entry a human extends becomes DEFAULT —
curated, eviction-proof, un-forgettable, projected at the raw-text stage), and the
persistence-failure surfacing: a write that never reached disk must never be reported
as a success.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from vaivox.application.learn_from_outcome import ApplyPolicy, LearnFromOutcome
from vaivox.application.vocabulary_commands import AddWordMapping, ForgetWordMapping
from vaivox.domain.reconciliation.snapper import NearMiss, SnapDecision, SnapResult
from vaivox.domain.telemetry.model import MatchOutcome
from vaivox.domain.vocabulary.model import (
    EvictionPolicy,
    VocabularyEntry,
    VocabularyKind,
    VocabularyOrigin,
    VocabularyPersistenceError,
)
from vaivox.infrastructure.vocabulary.jsonl_repository import JsonlVocabularyRepository
from vaivox.infrastructure.vocabulary.reconciliation_vocabulary import (
    RepositoryReconciliationVocabulary,
)

_NOW = datetime(2026, 6, 22, 12, 0, 0)


class FakeClock:
    def now(self) -> datetime:
        return _NOW


def _learned_entry(entry_id: str, term: str, aliases: tuple[str, ...]) -> VocabularyEntry:
    return VocabularyEntry(
        id=entry_id,
        kind=VocabularyKind.WORD_MAPPING,
        term=term,
        aliases=aliases,
        origin=VocabularyOrigin.LEARNED,
    )


def _repo_with_learned(tmp_path) -> JsonlVocabularyRepository:
    repo = JsonlVocabularyRepository(str(tmp_path))
    repo.add(_learned_entry("learned-rejoin", "Texaco request rejoin", ("texaco rejon",)), _NOW)
    return repo


# -- human touch promotes a LEARNED entry to DEFAULT ----------------------------------


def test_add_alias_to_learned_entry_promotes_it_to_default(tmp_path) -> None:
    repo = _repo_with_learned(tmp_path)

    entry = AddWordMapping(repo, FakeClock()).execute("texaco rejjon", "Texaco request rejoin")

    assert entry is not None
    assert entry.origin is VocabularyOrigin.DEFAULT  # human touched it -> curated
    assert entry.id == "learned-rejoin"  # keeps its id
    assert entry.aliases == ("texaco rejjon", "texaco rejon")  # keeps its aliases
    stored = repo.load(VocabularyKind.WORD_MAPPING)[0]
    assert stored.entry.origin is VocabularyOrigin.DEFAULT
    assert stored.entry.is_evictable is False


def test_promoted_entry_is_refused_by_forget(tmp_path) -> None:
    repo = _repo_with_learned(tmp_path)
    AddWordMapping(repo, FakeClock()).execute("texaco rejjon", "Texaco request rejoin")

    # The un-learn path only removes LEARNED entries; the promoted entry is curated now.
    assert ForgetWordMapping(repo).execute("learned-rejoin") is False
    assert [g.id for g in repo.load(VocabularyKind.WORD_MAPPING)] == ["learned-rejoin"]


def test_promoted_entry_survives_the_learned_governance_pass(tmp_path) -> None:
    repo = _repo_with_learned(tmp_path)
    AddWordMapping(repo, FakeClock()).execute("texaco rejjon", "Texaco request rejoin")

    # A zero-cap, zero-grace learned policy evicts every evictable entry on the next
    # auto-apply. The promoted entry no longer counts as evictable and must survive.
    learner = LearnFromOutcome(
        repo,
        FakeClock(),
        policy=ApplyPolicy.AUTO_APPLY,
        learned_policy=EvictionPolicy(max_entries=0, grace_window=None),
    )
    snap = SnapResult(
        decision=SnapDecision.ABSTAINED,
        text="magic bogey dop",
        candidate="Magic declare bogey dope",
        score=75.0,
        near_misses=(NearMiss(phrase="Magic declare bogey dope", score=75.0),),
    )
    from vaivox.domain.reconciliation.model import ReconciliationResult

    learner.execute(
        ReconciliationResult(
            raw_text="magic bogey dop",
            cleaned_text="magic bogey dop",
            command_text="magic bogey dop",
        ),
        snap,
        MatchOutcome(matched=False),
    )

    remaining = {g.id: g.entry.origin for g in repo.load(VocabularyKind.WORD_MAPPING)}
    # The freshly learned entry was evicted by the zero-cap policy; the promoted
    # (now DEFAULT) entry was protected.
    assert remaining == {"learned-rejoin": VocabularyOrigin.DEFAULT}


def test_promoted_alias_projects_as_curated_not_learned(tmp_path) -> None:
    repo = _repo_with_learned(tmp_path)
    AddWordMapping(repo, FakeClock()).execute("texaco rejjon", "Texaco request rejoin")

    vocabulary = RepositoryReconciliationVocabulary(repo)

    # The whole entry moved to the curated (raw-text stage) projection.
    assert vocabulary.get_word_mappings() == {
        "texaco rejon": "Texaco request rejoin",
        "texaco rejjon": "Texaco request rejoin",
    }
    assert vocabulary.get_learned_word_mappings() == {}


def test_add_to_default_entry_keeps_default_origin(tmp_path) -> None:
    repo = JsonlVocabularyRepository(str(tmp_path))
    repo.add(
        VocabularyEntry(
            id="tower", kind=VocabularyKind.WORD_MAPPING, term="Tower", aliases=("tawa",)
        ),
        _NOW,
    )

    entry = AddWordMapping(repo, FakeClock()).execute("towah", "Tower")

    assert entry is not None
    assert entry.origin is VocabularyOrigin.DEFAULT
    assert entry.aliases == ("tawa", "towah")


# -- persistence failures are surfaced, never reported as success ---------------------


def _failing_replace(monkeypatch) -> None:
    def boom(self, target):
        raise OSError("disk full")

    monkeypatch.setattr(Path, "replace", boom)


def test_add_word_mapping_raises_on_persistence_failure(tmp_path, monkeypatch) -> None:
    repo = JsonlVocabularyRepository(str(tmp_path))
    _failing_replace(monkeypatch)

    with pytest.raises(VocabularyPersistenceError):
        AddWordMapping(repo, FakeClock()).execute("tawa", "Tower")


def test_forget_returns_false_on_persistence_failure(tmp_path, monkeypatch) -> None:
    repo = _repo_with_learned(tmp_path)
    _failing_replace(monkeypatch)

    # The entry was found and is LEARNED, but the write never reached disk: the forget
    # must NOT report success.
    assert ForgetWordMapping(repo).execute("learned-rejoin") is False
    assert [g.id for g in repo.load(VocabularyKind.WORD_MAPPING)] == ["learned-rejoin"]
