"""Commands that depend on the aircraft being flown (ADR-0015)."""

from __future__ import annotations

import pytest

from vaivox.domain.commands.aircraft_commands import (
    AircraftCommands,
    AircraftPhraseSnapper,
    KnownCommand,
)
from vaivox.domain.commands.interpretation import StaticCommand, shortlist
from vaivox.domain.commands.model import (
    CommandResolutionDecision,
    CommandSurface,
    VaicomF10Action,
    VoiceAttackCommand,
)
from vaivox.domain.commands.resolver import CommandSurfaceResolver
from vaivox.domain.reconciliation.snapper import PhraseSnapper, SnapDecision

F4 = "F-4E-45MC"
VIPER = "F-16C_50"

COMMANDS = (
    KnownCommand("Place the Wheelchocks"),
    KnownCommand("Chocks In"),
    KnownCommand("Remove the Wheelchocks"),
    KnownCommand("Connect Ground Air"),
    KnownCommand("Pull the Ground Air"),
    KnownCommand("Request Rearming"),
    KnownCommand("Ground Chocks Place", ("F-4E",)),
    KnownCommand("Ground Chocks Remove", ("F-4E",)),
    KnownCommand("Ground Air Connect Left", ("F-4E",)),
    KnownCommand("Ground Air Connect Right", ("F-4E",)),
    KnownCommand("Ground Air Disconnect", ("F-4E",)),
    KnownCommand("Radar Standby", ("F-14",)),
)


def _surface(command: KnownCommand) -> CommandSurface:
    return CommandSurface(
        id=command.phrase,
        label=command.phrase,
        aliases=(),
        source="voiceattack",
        scope=",".join(command.aircraft) or "global",
        dispatch_target=VoiceAttackCommand(command.phrase),
    )


def _resolver(*extra: CommandSurface, commands=COMMANDS) -> CommandSurfaceResolver:
    return CommandSurfaceResolver(
        [*map(_surface, commands), *extra],
        high=88,
        low=60,
        margin=5,
        aircraft_commands=AircraftCommands(commands),
    )


def _snapper(commands=COMMANDS) -> AircraftPhraseSnapper:
    thresholds = {"high": 88, "low": 60, "margin": 5}
    return AircraftPhraseSnapper(
        PhraseSnapper([command.phrase for command in commands], **thresholds),
        AircraftCommands(commands),
        **thresholds,
    )


def _sent(resolution):
    assert resolution.decision is CommandResolutionDecision.RESOLVED
    return resolution.surface.dispatch_target.command_name


@pytest.mark.parametrize("said", ["Place the Wheelchocks", "Place that Wheelchocks", "chocks in"])
def test_the_f4e_gets_its_own_chocks_command(said):
    assert _sent(_resolver().resolve(said, F4)) == "Ground Chocks Place"
    assert _snapper().snap(said, F4).text == "Ground Chocks Place"


def test_a_split_word_still_reaches_the_own_command():
    assert _snapper().snap("Place the wheel chocks", F4).text == "Ground Chocks Place"


@pytest.mark.parametrize("aircraft", [None, VIPER])
def test_other_aircraft_and_an_unknown_one_keep_the_general_command(aircraft):
    assert _sent(_resolver().resolve("Place the Wheelchocks", aircraft)) == "Place the Wheelchocks"
    assert _snapper().snap("Place the Wheelchocks", aircraft).text == "Place the Wheelchocks"


def test_a_request_with_several_answers_asks_instead_of_guessing():
    resolution = _resolver().resolve("Connect ground air", F4)

    assert resolution.decision is CommandResolutionDecision.REJECTED
    assert resolution.reason_code == "aircraft_command_choice"
    assert "'Ground Air Connect Left' or 'Ground Air Connect Right'" in resolution.reason
    snap = _snapper().snap("Connect ground air", F4)
    assert (snap.decision, snap.text) == (SnapDecision.ABSTAINED, "Connect ground air")


def test_a_command_of_another_aircraft_never_wins_by_resemblance():
    assert _snapper().snap("radar stand by", None).text == "Radar Standby"
    assert _snapper().snap("radar stand by", VIPER).text == "radar stand by"
    resolution = _resolver().resolve("radar stand by", VIPER)
    assert resolution.decision is not CommandResolutionDecision.RESOLVED


def test_a_command_of_another_aircraft_said_word_for_word_is_sent_with_a_warning():
    """Not turned into 'Connect Ground Air', the opposite, which is what remains closest."""
    resolution = _resolver().resolve("Ground air disconnect", VIPER)

    assert _sent(resolution) == "Ground Air Disconnect"
    assert resolution.reason_code == "other_aircraft"
    assert "F-4E" in resolution.reason
    assert VIPER in resolution.reason


def test_a_live_mission_item_keeps_priority_over_both_rules():
    def mission(label):
        return CommandSurface(
            id=f"mission:{label}",
            label=label,
            aliases=(),
            source="mission_f10",
            scope="mission",
            dispatch_target=VaicomF10Action(f"Action {label}", label, action_index=3),
        )

    resolver = _resolver(mission("Radar Standby"), mission("Chocks In"))
    for said, aircraft in (("Radar Standby", VIPER), ("Chocks in", F4)):
        target = resolver.resolve(said, aircraft).surface.dispatch_target
        assert isinstance(target, VaicomF10Action)


def test_nothing_is_replaced_when_vaicom_lacks_the_aircraft_command():
    general_only = COMMANDS[:6]

    resolver = _resolver(commands=general_only)
    assert _sent(resolver.resolve("Place the Wheelchocks", F4)) == "Place the Wheelchocks"
    snapped = _snapper(general_only).snap("Place the Wheelchocks", F4)
    assert snapped.text == "Place the Wheelchocks"


def test_the_shortlist_finds_the_own_command_through_the_general_wordings():
    commands = [
        StaticCommand("Place the Wheelchocks", translations=("mettre les cales",)),
        StaticCommand("Request Rearming"),
        StaticCommand("Ground Air Connect Left", ("F-4E",)),
        StaticCommand("Ground Chocks Place", ("F-4E",)),
    ]

    in_f4 = [candidate.command for candidate in shortlist("mets les cales", commands, F4)]
    assert in_f4[0] == "Ground Chocks Place"
    assert "Place the Wheelchocks" not in in_f4
    in_viper = [candidate.command for candidate in shortlist("mets les cales", commands, VIPER)]
    assert in_viper[0] == "Place the Wheelchocks"
    assert "Ground Chocks Place" not in in_viper
