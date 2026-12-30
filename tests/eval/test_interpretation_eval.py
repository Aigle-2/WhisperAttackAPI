"""Eval gate for the deterministic half of the language-model fallback (ADR-0013).

The gate needs no provider. It pins what VAIVOX controls: the right command is among the
candidates, and even a model that always answers wrongly cannot fire another number.
``tools/evaluate_language_model.py`` measures a real provider on the same cases.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from vaivox.domain.commands.interpretation import (
    StaticCommand,
    add_translations,
    is_consistent,
    is_interpretable,
    shortlist,
)
from vaivox.domain.commands.languages import LANGUAGES, normalize_utterance

FIXTURES = Path(__file__).parent / "fixtures"
CASES = [
    json.loads(line)
    for line in (FIXTURES / "interpretation_cases.jsonl").read_text(encoding="utf-8").splitlines()
]
COMMANDS = [
    StaticCommand(line)
    for line in (FIXTURES / "interpretation_commands.txt").read_text(encoding="utf-8").splitlines()
    if line and not line.startswith("#")
]

FRENCH = (LANGUAGES["fr"],)
FRENCH_CASES = [
    json.loads(line)
    for line in (FIXTURES / "interpretation_cases_fr.jsonl")
    .read_text(encoding="utf-8")
    .splitlines()
]
# What a translation run returned for these commands, one wording each (ADR-0014).
FRENCH_COMMANDS = add_translations(
    COMMANDS,
    FRENCH,
    [
        {
            "Remove the Wheelchocks": ("Retirer les cales",),
            "Place the Wheelchocks": ("Mettre les cales",),
            "Request Startup": ("Demande démarrage",),
            "Lock Target": ("Verrouiller la cible",),
            "Ground Power Off": ("Alimentation au sol coupée",),
            "Ground Power On": ("Alimentation au sol activée",),
            "Ground Remove the Ladder": ("Enlever l'échelle",),
            "Ready for Takeoff": ("Prêt pour le décollage",),
        }
    ],
)


def _case_id(case):
    return case["raw_stt"]


@pytest.mark.parametrize("case", [c for c in CASES if c["expected"]], ids=_case_id)
def test_the_right_command_is_offered_near_the_top_and_passes_the_guards(case):
    text = case["raw_stt"]
    assert is_interpretable(text)
    top = shortlist(text, COMMANDS, None, limit=15)
    assert any(c.command in case["expected"] and is_consistent(text, c) for c in top)


@pytest.mark.parametrize("case", CASES, ids=_case_id)
def test_no_choice_can_fire_a_number_the_pilot_did_not_say(case):
    text = case["raw_stt"]
    spoken = [character for character in text if character.isdigit()]
    for candidate in shortlist(text, COMMANDS, None):
        if is_consistent(text, candidate):
            assert [c for c in candidate.label if c.isdigit()] == spoken


@pytest.mark.parametrize("case", [c for c in FRENCH_CASES if c["expected"]], ids=_case_id)
def test_a_french_or_mixed_request_offers_the_right_english_command(case):
    text = normalize_utterance(case["raw_stt"], FRENCH)
    assert is_interpretable(text)
    top = shortlist(text, FRENCH_COMMANDS, None, limit=15)
    assert any(c.command in case["expected"] and is_consistent(text, c) for c in top)


@pytest.mark.parametrize("case", [c for c in FRENCH_CASES if "negation" in c["tags"]], ids=_case_id)
def test_no_choice_can_fire_a_command_the_pilot_negated_in_french(case):
    text = normalize_utterance(case["raw_stt"], FRENCH)
    assert not any(is_consistent(text, c) for c in shortlist(text, FRENCH_COMMANDS, None))
