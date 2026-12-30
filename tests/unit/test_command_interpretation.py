"""Unit tests for the shortlist and the guards around the language model (ADR-0013)."""

from __future__ import annotations

import pytest

from vaivox.domain.commands.dynamic_patterns import instantiate_pattern
from vaivox.domain.commands.interpretation import (
    Candidate,
    StaticCommand,
    is_consistent,
    is_interpretable,
    shortlist,
)

WAYPOINT = "[Go to; Divert to] [Flight plan 1; Flight plan 2] waypoint [1..9]"


def _labels(text, commands, aircraft=None, limit=30):
    return [
        candidate.label
        for candidate in shortlist(text, [StaticCommand(c) for c in commands], aircraft, limit)
    ]


# -- patterns ---------------------------------------------------------------------------


def test_a_pattern_is_filled_with_the_spoken_number():
    instances = instantiate_pattern("Radar Focus Target [1..20]", "focus target 7")
    assert [instance.command for instance in instances] == ["Radar Focus Target 7"]


def test_a_pattern_is_not_offered_without_its_number():
    assert instantiate_pattern("Radar Focus Target [1..20]", "focus target") == ()


def test_a_pattern_is_not_offered_for_a_number_outside_its_range():
    assert instantiate_pattern("Radar Focus Target [1..20]", "focus target 42") == ()


def test_a_pattern_is_not_offered_when_a_spoken_number_has_no_slot():
    assert instantiate_pattern("Radar Focus Target [1..20]", "focus target 7 8") == ()


def test_flight_plan_1_is_implied_and_hidden_from_the_label():
    instances = instantiate_pattern(WAYPOINT, "switch waypoint 4")
    assert [(i.command, i.label) for i in instances] == [
        ("Go to Flight plan 1 waypoint 4", "Go to waypoint 4"),
        ("Divert to Flight plan 1 waypoint 4", "Divert to waypoint 4"),
    ]


# -- shortlist --------------------------------------------------------------------------


@pytest.mark.parametrize("first_word", ["Eject", "Transmit", "Action"])
def test_commands_that_must_be_spoken_exactly_are_never_offered(first_word):
    assert _labels(f"{first_word} now please", [f"{first_word} Now"]) == []


def test_crew_commands_are_offered_only_when_the_crew_member_is_named():
    assert _labels("hold your fire", ["Gunner Hold Fire"]) == []
    assert _labels("gunner hold your fire", ["Gunner Hold Fire"]) == ["Gunner Hold Fire"]


def test_commands_of_another_aircraft_are_left_out():
    commands = [
        StaticCommand("Ground Air Connect", ("F-4E",)),
        StaticCommand("Ground Air Connect Hind", ("Mi-24P",)),
    ]
    labels = [c.label for c in shortlist("ground air connect", commands, "F-4E-45MC")]
    assert labels == ["Ground Air Connect"]


def test_the_shortlist_is_bounded_ranked_and_without_duplicates():
    commands = [f"Filler Command {letter}" for letter in "ABCDEFGH"]
    commands += ["Place the Wheelchocks", "Place the wheel chocks"]
    labels = _labels("place wheel chocks", commands, limit=3)
    assert labels[0] == "Place the Wheelchocks"
    assert len(labels) == 3
    assert "Place the wheel chocks" not in labels


def test_an_empty_vocabulary_gives_no_candidates():
    assert _labels("place wheel chocks", []) == []


# -- guards -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "interpretable"),
    [("chocks", False), ("", False), ("place chocks", True), ("word " * 26, False)],
)
def test_only_command_sized_utterances_are_interpreted(text, interpretable):
    assert is_interpretable(text) is interpretable


@pytest.mark.parametrize(
    ("text", "command", "consistent"),
    [
        ("Switch waypoint 5", "Go to waypoint 5", True),
        ("Switch waypoint five", "Go to waypoint 5", True),
        ("Switch waypoint 5", "Go to waypoint 6", False),
        ("Switch waypoint", "Go to waypoint 5", False),
        ("Tanker 2", "Rejoin With Tanker", False),
        ("Request a Dream 7", "Request a Dream Seven", True),
        ("Don't remove the chocks", "Remove the Wheelchocks", False),
        ("Do not transmit", "No Radio", True),
    ],
)
def test_the_choice_must_carry_the_spoken_digits_and_negation(text, command, consistent):
    assert is_consistent(text, Candidate(command, command)) is consistent
