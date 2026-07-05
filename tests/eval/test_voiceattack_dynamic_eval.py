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
    VaicomF10Action,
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


def _load_lines(name: str) -> list[str]:
    return [
        line.strip()
        for line in (_FIXTURES / name).read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def _split_scope(line: str) -> tuple[str, str]:
    """Split an optional ``SCOPE::pattern`` prefix off a patterns-fixture line."""
    scope, separator, pattern = line.partition("::")
    if separator:
        return scope.strip(), pattern.strip()
    return "global", line


def _build_matcher(aircraft: str | None) -> VoiceAttackDynamicCommandMatcher:
    surfaces = [
        CommandSurface(
            id=f"voiceattack:{pattern.casefold()}",
            label=pattern,
            aliases=(),
            source="voiceattack",
            scope=scope,
            dispatch_target=VoiceAttackCommand(pattern),
        )
        for scope, pattern in map(_split_scope, _load_lines("voiceattack_dynamic_patterns.txt"))
    ]
    surfaces += [
        CommandSurface(
            id=f"mission_f10:{label.casefold()}",
            label=label,
            aliases=(),
            source="mission_f10",
            scope="mission",
            dispatch_target=VaicomF10Action(
                identifier=f"Action {label}",
                label=label,
                action_index=index,
            ),
        )
        for index, label in enumerate(_load_lines("voiceattack_dynamic_f10_labels.txt"))
    ]
    return VoiceAttackDynamicCommandMatcher(
        CommandSurfaceResolver(surfaces),
        lambda: aircraft,
    )


def _resolve(raw_stt: str, aircraft: str | None = None) -> CommandResolution:
    vocab = load_vocab()
    result = reconcile(
        raw_stt,
        vocab["word_mappings"],
        vocab["fuzzy_words"],
        vocab["phonetic_alphabet"],
    )
    return _build_matcher(aircraft).resolve(result.command_text)


def _case_aircraft(case: dict[str, object]) -> str | None:
    aircraft = case.get("aircraft")
    return str(aircraft) if aircraft is not None else None


def _case_id(case: dict[str, object]) -> str:
    aircraft = _case_aircraft(case)
    suffix = f" [{aircraft}]" if aircraft else ""
    return f"{case['raw_stt']}{suffix}"


@pytest.mark.parametrize("case", _load_cases(), ids=_case_id)
def test_dynamic_pattern_cases_resolve_or_abstain_as_expected(
    case: dict[str, object],
) -> None:
    resolution = _resolve(str(case["raw_stt"]), _case_aircraft(case))
    expected = case["expected_command"]

    if expected is None:
        assert resolution.decision is not CommandResolutionDecision.RESOLVED
        return
    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    target = resolution.surface.dispatch_target
    if case.get("expected_target_kind") == "vaicom_f10_action":
        # A bracketed mission-F10 label must reach the delegate with its typed F10
        # target intact — never rewritten into a VoiceAttack dispatch.
        assert isinstance(target, VaicomF10Action)
        assert target.label == expected
        return
    assert isinstance(target, VoiceAttackCommand)
    assert target.command_name == expected


def test_no_wrong_matches_through_the_dynamic_matcher() -> None:
    # The dangerous failure mode: a partial/garbled utterance that resolves anyway, or a
    # complete one that resolves to a *different* concrete command. Must stay zero.
    wrong_match = 0
    for case in _load_cases():
        resolution = _resolve(str(case["raw_stt"]), _case_aircraft(case))
        expected = case["expected_command"]
        if resolution.decision is not CommandResolutionDecision.RESOLVED:
            continue
        assert resolution.surface is not None
        target = resolution.surface.dispatch_target
        if case.get("expected_target_kind") == "vaicom_f10_action":
            resolved = target.label if isinstance(target, VaicomF10Action) else None
        else:
            resolved = target.command_name if isinstance(target, VoiceAttackCommand) else None
        if expected is None or resolved != expected:
            wrong_match += 1
    assert wrong_match == 0
