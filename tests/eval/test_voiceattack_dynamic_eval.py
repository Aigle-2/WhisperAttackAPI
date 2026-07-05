"""Eval gate for the VoiceAttack dynamic-pattern matcher (ADR-0008).

Runs each fixture utterance through reconcile and the ``VoiceAttackDynamicCommandMatcher``
decorating a plain ``CommandSurfaceResolver`` — the same seam ``composition`` wires. The
decisive guard mirrors the reconciliation eval: **wrong_match == 0**. A complete, ordered
utterance must resolve to exactly the expected concrete command; partial or garbled
evidence (``expected_command == null``) must abstain and fall through, never resolve.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.eval.harness import load_vocab
from vaivox.domain.commands.model import (
    CommandResolution,
    CommandResolutionDecision,
    CommandSurface,
    VoiceAttackCommand,
)
from vaivox.domain.commands.resolver import CommandSurfaceResolver
from vaivox.domain.reconciliation.pipeline import reconcile
from vaivox.infrastructure.voiceattack.dynamic_patterns import (
    VoiceAttackDynamicCommandMatcher,
)

_FIXTURES = Path(__file__).parent / "fixtures"


def _load_cases() -> list[dict[str, object]]:
    return [
        json.loads(line)
        for line in (_FIXTURES / "voiceattack_dynamic_cases.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def _load_patterns() -> list[str]:
    return [
        line.strip()
        for line in (_FIXTURES / "voiceattack_dynamic_patterns.txt")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def _build_matcher() -> VoiceAttackDynamicCommandMatcher:
    surfaces = [
        CommandSurface(
            id=f"voiceattack:{pattern.casefold()}",
            label=pattern,
            aliases=(),
            source="voiceattack",
            scope="global",
            dispatch_target=VoiceAttackCommand(pattern),
        )
        for pattern in _load_patterns()
    ]
    return VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver(surfaces),
        lambda: None,
    )


def _resolve(raw_stt: str) -> CommandResolution:
    vocab = load_vocab()
    result = reconcile(
        raw_stt,
        vocab["word_mappings"],
        vocab["fuzzy_words"],
        vocab["phonetic_alphabet"],
    )
    return _build_matcher().resolve(result.command_text)


@pytest.mark.parametrize("case", _load_cases(), ids=lambda case: str(case["raw_stt"]))
def test_dynamic_pattern_cases_resolve_or_abstain_as_expected(
    case: dict[str, object],
) -> None:
    resolution = _resolve(str(case["raw_stt"]))
    expected = case["expected_command"]

    if expected is None:
        assert resolution.decision is not CommandResolutionDecision.RESOLVED
        return
    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert isinstance(resolution.surface.dispatch_target, VoiceAttackCommand)
    assert resolution.surface.dispatch_target.command_name == expected


def test_no_wrong_matches_through_the_dynamic_matcher() -> None:
    # The dangerous failure mode: a partial/garbled utterance that resolves anyway, or a
    # complete one that resolves to a *different* concrete command. Must stay zero.
    wrong_match = 0
    for case in _load_cases():
        resolution = _resolve(str(case["raw_stt"]))
        expected = case["expected_command"]
        if resolution.decision is not CommandResolutionDecision.RESOLVED:
            continue
        assert resolution.surface is not None
        target = resolution.surface.dispatch_target
        resolved = target.command_name if isinstance(target, VoiceAttackCommand) else None
        if expected is None or resolved != expected:
            wrong_match += 1
    assert wrong_match == 0
