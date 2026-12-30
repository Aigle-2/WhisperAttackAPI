"""Pure policy for commands that depend on the aircraft being flown (ADR-0015).

Two different things make a command wrong for the current aircraft. It can belong to another
aircraft, and then it must not win against a command that applies. Or it can be a general
ground crew command in an aircraft that ships its own ground crew, and then the aircraft's
own command is the one to send.

Nothing here applies while the aircraft is unknown.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace

from vaivox.domain.commands.dynamic_patterns import is_in_aircraft_scope
from vaivox.domain.reconciliation.snapper import PhraseSnapper, SnapDecision, SnapResult

_SEPARATORS = re.compile(r"[^\w\s]|_", flags=re.UNICODE)

_CHOCKS_ON = ("Ground Chocks Place",)
_CHOCKS_OFF = ("Ground Chocks Remove",)
_POWER_ON = ("Ground Power Connect",)
_POWER_OFF = ("Ground Power Disconnect",)
_AIR_CONNECT = ("Ground Air Connect Left", "Ground Air Connect Right")
_AIR_DISCONNECT = ("Ground Air Disconnect",)
_AIR_ON = ("Ground Air On",)

#: Per aircraft tag: general command -> the aircraft's own command(s) for the same request.
#: Several mean that the pilot has to say which one.
_REPLACEMENTS: Mapping[str, Mapping[str, tuple[str, ...]]] = {
    "F-4E": {
        "Place the Wheelchocks": _CHOCKS_ON,
        "Chocks In": _CHOCKS_ON,
        "Remove the Wheelchocks": _CHOCKS_OFF,
        "Pull the Chocks": _CHOCKS_OFF,
        "Chocks Out": _CHOCKS_OFF,
        "Ground Power On": _POWER_ON,
        "External Power On": _POWER_ON,
        "Ground Power Off": _POWER_OFF,
        "External Power Off": _POWER_OFF,
        "Connect Air Supply": _AIR_CONNECT,
        "Connect Ground Air": _AIR_CONNECT,
        "Disconnect Air Supply": _AIR_DISCONNECT,
        "Pull the Ground Air": _AIR_DISCONNECT,
        "Apply Air": _AIR_ON,
        "Start valve Open": _AIR_ON,
        "External Air On": _AIR_ON,
    },
}


@dataclass(frozen=True)
class KnownCommand:
    """A command of the generated catalog.

    Attributes:
        phrase: What VoiceAttack knows.
        aircraft: The aircraft it belongs to; empty when it is a general command.
    """

    phrase: str
    aircraft: tuple[str, ...] = ()


class AircraftCommands:
    """Answer what a command becomes in the aircraft being flown.

    Args:
        commands: Every command of the catalog. A replacement only applies when the
            aircraft's own command is one of them, so an older VAICOM keeps working.
    """

    def __init__(self, commands: Iterable[KnownCommand] = ()) -> None:
        """Index the catalog by spoken form."""
        self._commands = {_key(command.phrase): command for command in commands}
        self._replacements = {
            tag: {
                _key(general): own
                for general, own in table.items()
                if all(_key(phrase) in self._commands for phrase in own)
            }
            for tag, table in _REPLACEMENTS.items()
        }

    def find(self, phrase: str) -> KnownCommand | None:
        """Return the catalog command spoken exactly like ``phrase``, if any."""
        return self._commands.get(_key(phrase))

    def applies(self, phrase: str, current_aircraft: str | None) -> bool:
        """Return whether ``phrase`` may be used; an unlisted phrase always may."""
        command = self.find(phrase)
        return command is None or is_in_aircraft_scope(command.aircraft, current_aircraft)

    def replacements(self, phrase: str, current_aircraft: str | None) -> tuple[str, ...]:
        """Return the aircraft's own commands to use instead of ``phrase``, if any."""
        if not current_aircraft:
            return ()
        for tag, table in self._replacements.items():
            if is_in_aircraft_scope((tag,), current_aircraft):
                return table.get(_key(phrase), ())
        return ()


class AircraftPhraseSnapper:
    """A :class:`PhraseSnapper` limited to the commands of the aircraft being flown.

    Args:
        snapper: The snapper over the whole phrase index, used while the aircraft is unknown.
        commands: The aircraft policy.
        high: Snap threshold, as for ``snapper``.
        low: Near-miss threshold, as for ``snapper``.
        margin: Runner-up margin, as for ``snapper``.
    """

    def __init__(
        self,
        snapper: PhraseSnapper,
        commands: AircraftCommands,
        high: float,
        low: float,
        margin: float,
    ) -> None:
        """Keep the full index; the index of each aircraft is built on first use."""
        self._full = snapper
        self._commands = commands
        self._thresholds = (high, low, margin)
        self._by_aircraft: dict[str, PhraseSnapper] = {}

    @property
    def phrase_index(self) -> tuple[str, ...]:
        """The whole phrase index, whichever aircraft is flown."""
        return self._full.phrase_index

    def snap(self, text: str, current_aircraft: str | None = None) -> SnapResult:
        """Snap ``text`` to a command of ``current_aircraft``.

        Args:
            text: The reconciled command text.
            current_aircraft: The aircraft being flown, or ``None`` when unknown.

        Returns:
            The snap result. A general command the aircraft replaces comes back as the
            aircraft's own command, or as an abstention when several could be meant.
        """
        if not current_aircraft:
            return self._full.snap(text)
        result = self._snapper_for(current_aircraft).snap(text)
        if result.decision is not SnapDecision.SNAPPED:
            return result
        own = self._commands.replacements(result.text, current_aircraft)
        if not own:
            return result
        if len(own) == 1:
            return replace(result, text=own[0], candidate=own[0])
        return replace(result, decision=SnapDecision.ABSTAINED, text=text)

    def _snapper_for(self, aircraft: str) -> PhraseSnapper:
        snapper = self._by_aircraft.get(aircraft)
        if snapper is None:
            high, low, margin = self._thresholds
            snapper = PhraseSnapper(
                [
                    phrase
                    for phrase in self._full.phrase_index
                    if self._commands.applies(phrase, aircraft)
                ],
                high=high,
                low=low,
                margin=margin,
            )
            self._by_aircraft[aircraft] = snapper
        return snapper


def describe_choice(phrases: Sequence[str]) -> str:
    """Return ``'A' or 'B'`` for a message to the pilot."""
    return " or ".join(f"'{phrase}'" for phrase in phrases)


def _key(phrase: str) -> str:
    return " ".join(_SEPARATORS.sub(" ", phrase.casefold()).split())


__all__ = [
    "AircraftCommands",
    "AircraftPhraseSnapper",
    "KnownCommand",
    "describe_choice",
]
