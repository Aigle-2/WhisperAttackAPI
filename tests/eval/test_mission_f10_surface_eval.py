"""Typed mission-F10 evaluation against realistic live-menu distractors."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from tests.eval.harness import load_vocab
from vaivox.domain.commands.model import (
    CommandResolutionDecision,
    CommandSurface,
    VaicomF10Action,
)
from vaivox.domain.commands.radio_intents import classify_live_surface
from vaivox.domain.commands.resolver import CommandSurfaceResolver
from vaivox.domain.reconciliation.pipeline import reconcile

_FIXTURES = Path(__file__).parent / "fixtures"
_SEMANTIC_ALIASES = {
    "Check in": ("Departure with you",),
    "Request Engine Start": (
        "Engine Start",
        "Request To Start Engines",
        "Requesting Start",
    ),
    "Request Takeoff": (
        "Ready at the Hold",
        "Ready in turn",
        "Requesting Takeoff Clearance",
    ),
    "Request Taxi to Runway": (
        "Request Taxi for Takeoff",
        "Request Taxi for Departure",
        "Request Taxi Clearance",
    ),
}


def _load_cases() -> list[dict[str, object]]:
    return [
        json.loads(line)
        for line in (_FIXTURES / "mission_f10_surface_cases.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def _load_live_menu() -> list[CommandSurface]:
    labels = [
        line.strip()
        for line in (_FIXTURES / "mission_f10_live_menu.txt")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    paths = {
        "Request Engine Start": ("AI_ATC", "Nellis AFB", "Ground"),
        "Request Taxi to Runway": ("AI_ATC", "Nellis AFB", "Ground"),
        "Request Takeoff": ("AI_ATC", "Nellis AFB", "Tower"),
        "Check in": ("AI_ATC", "Nellis AFB", "Departure"),
        "Repeat last transmission": ("AI_ATC", "Nellis AFB", "Other Agency"),
        "Request Runway Crossing": ("AI_ATC", "Nellis AFB", "Tower"),
        "Full Stop": ("AI_ATC", "Nellis AFB", "Tower"),
        "FORGE 4": ("AI_ATC", "Nellis AFB", "Clearance", "Departure"),
    }
    return [
        CommandSurface(
            id=f"mission_f10:{index}",
            label=label,
            aliases=(f"Action {label}",),
            source="mission_f10",
            scope="AI ATC Nellis AFB",
            dispatch_target=VaicomF10Action(
                identifier=f"Action {label}",
                label=label,
                command_id=20_000 + index,
                action_index=index,
                menu_path=paths.get(label, ()),
            ),
            semantic_aliases=_SEMANTIC_ALIASES.get(label, ()),
            semantics=classify_live_surface(label, paths.get(label, ())),
        )
        for index, label in enumerate(labels)
    ]


@pytest.mark.parametrize("case", _load_cases(), ids=lambda case: str(case["raw_stt"]))
def test_real_calls_resolve_to_the_expected_typed_f10_surface(
    case: dict[str, object],
) -> None:
    vocab = load_vocab()
    result = reconcile(
        str(case["raw_stt"]),
        vocab["word_mappings"],
        vocab["fuzzy_words"],
        vocab["phonetic_alphabet"],
    )
    resolution = CommandSurfaceResolver(_load_live_menu()).resolve(result.command_text)

    assert resolution.decision is CommandResolutionDecision.RESOLVED
    assert resolution.surface is not None
    assert resolution.surface.label == case["expected_label"]
    assert isinstance(resolution.surface.dispatch_target, VaicomF10Action)


_BLOCKING_CASES = [
    json.loads(line)
    for line in (_FIXTURES / "mission_f10_blocking_cases.jsonl")
    .read_text(encoding="utf-8")
    .splitlines()
]


@pytest.mark.parametrize("case", _BLOCKING_CASES, ids=lambda case: str(case["raw_stt"]))
def test_only_calls_to_a_controller_are_held_back_by_a_faint_resemblance(
    case: dict[str, object],
) -> None:
    """A mission abstention sends nothing, not even to the AI fallback."""
    # Without semantics, so that only the resemblance decides.
    menu = [replace(surface, semantics=None) for surface in _load_live_menu()]

    resolution = CommandSurfaceResolver(menu).resolve(str(case["raw_stt"]))

    if case["blocked"]:
        assert resolution.decision is CommandResolutionDecision.ABSTAINED
    else:
        assert resolution.decision is CommandResolutionDecision.RAW
        assert resolution.reason_code == "weak_mission_match"
