"""Aircraft eval (ADR-0015): which command an utterance sends, depending on the aircraft.

Runs the same two steps as routing, the resolver and then the snapper, over a small
hand-written command list. ``sent: null`` means that no command may be chosen.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from vaivox.domain.commands.aircraft_commands import (
    AircraftCommands,
    AircraftPhraseSnapper,
    KnownCommand,
)
from vaivox.domain.commands.model import CommandResolutionDecision, CommandSurface
from vaivox.domain.commands.model import VoiceAttackCommand as Command
from vaivox.domain.commands.resolver import CommandSurfaceResolver
from vaivox.domain.reconciliation.snapper import PhraseSnapper, SnapDecision

_CASES = [
    json.loads(line)
    for line in (Path(__file__).parent / "fixtures" / "aircraft_cases.jsonl")
    .read_text(encoding="utf-8")
    .splitlines()
]
_THRESHOLDS = {"high": 88.0, "low": 60.0, "margin": 5.0}
_GENERAL = (
    "Place the Wheelchocks",
    "Chocks In",
    "Remove the Wheelchocks",
    "Pull the Chocks",
    "Chocks Out",
    "Ground Power On",
    "Ground Power Off",
    "Connect Ground Air",
    "Pull the Ground Air",
)
_F4E = (
    "Ground Chocks Place",
    "Ground Chocks Remove",
    "Ground Power Connect",
    "Ground Power Disconnect",
    "Ground Air Connect Left",
    "Ground Air Connect Right",
    "Ground Air On",
    "Ground Air Off",
    "Ground Air Disconnect",
)
_COMMANDS = [KnownCommand(p) for p in _GENERAL] + [KnownCommand(p, ("F-4E",)) for p in _F4E]


@pytest.mark.parametrize("case", _CASES, ids=lambda c: f"{c['text']} [{c['aircraft']}]")
def test_aircraft_case(case):
    policy = AircraftCommands(_COMMANDS)
    # Only the general commands are VoiceAttack surfaces; the others are known to the
    # snapper alone, as in the real VAICOM export.
    resolver = CommandSurfaceResolver(
        [CommandSurface(p, p, (), "voiceattack", "global", Command(p)) for p in _GENERAL],
        aircraft_commands=policy,
        **_THRESHOLDS,
    )
    snapper = AircraftPhraseSnapper(
        PhraseSnapper([command.phrase for command in _COMMANDS], **_THRESHOLDS),
        policy,
        **_THRESHOLDS,
    )

    sent = None
    resolution = resolver.resolve(case["text"], case["aircraft"])
    if resolution.decision is CommandResolutionDecision.RESOLVED:
        sent = resolution.surface.dispatch_target.command_name
    elif resolution.decision is not CommandResolutionDecision.REJECTED:
        snap = snapper.snap(case["text"], case["aircraft"])
        sent = snap.text if snap.decision is SnapDecision.SNAPPED else None

    assert sent == case["sent"]
