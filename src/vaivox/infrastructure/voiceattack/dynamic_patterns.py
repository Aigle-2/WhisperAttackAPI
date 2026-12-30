"""Runtime-state shim over the domain resolver's structural pattern phase.

The bracket-pattern machinery and every resolution-policy decision (structural matching,
rank/tie discipline, the F10-vs-VoiceAttack kind priority) live in the **domain** —
:mod:`vaivox.domain.commands.dynamic_patterns` and
:class:`~vaivox.domain.commands.resolver.CommandSurfaceResolver` (ADR-0001/0012). What
remains here is the one thing an adapter legitimately owns: supplying live runtime state.
:class:`VoiceAttackDynamicCommandMatcher` injects the *current aircraft* (read from the
DCS menu listener via a callable) into each ``resolve`` call, so the domain resolver
stays pure while pattern scoping still tracks the airframe actually being flown.

The player-readable pattern helpers used by the Commands window
(:func:`format_voiceattack_pattern`, :func:`voiceattack_pattern_matches`) are re-exported
from the domain module for existing importers.
"""

from __future__ import annotations

from collections.abc import Callable

from vaivox.domain.commands.aircraft_commands import AircraftPhraseSnapper
from vaivox.domain.commands.dynamic_patterns import (
    format_voiceattack_pattern,
    voiceattack_pattern_matches,
)
from vaivox.domain.commands.model import CommandResolution, CommandSurface
from vaivox.domain.commands.resolver import CommandSurfaceResolver
from vaivox.domain.reconciliation.snapper import SnapResult

type CallableAircraft = Callable[[], str | None]


class VoiceAttackDynamicCommandMatcher:
    """Bind the pure command-surface resolver to the live current-aircraft source.

    Args:
        delegate: The frozen domain resolver (its structural phase does the pattern
            matching; this class adds no policy).
        get_current_aircraft: Live lookup of the current aircraft, or ``None`` when
            unknown — typically the DCS menu listener's health snapshot.
    """

    def __init__(
        self, delegate: CommandSurfaceResolver, get_current_aircraft: CallableAircraft
    ) -> None:
        """Wire the domain resolver and the current-aircraft provider."""
        self._delegate = delegate
        self._get_current_aircraft = get_current_aircraft

    @property
    def surfaces(self) -> tuple[CommandSurface, ...]:
        """The delegate's command surfaces."""
        return self._delegate.surfaces

    def resolve(self, text: str) -> CommandResolution:
        """Resolve ``text``, supplying the live current aircraft to the domain resolver."""
        return self._delegate.resolve(text, current_aircraft=self._get_current_aircraft())


class LiveAircraftPhraseSnapper:
    """Bind the pure per-aircraft snapper to the live current-aircraft source.

    Args:
        delegate: The frozen domain snapper.
        get_current_aircraft: Live lookup of the current aircraft, or ``None`` when unknown.
    """

    def __init__(
        self, delegate: AircraftPhraseSnapper, get_current_aircraft: CallableAircraft
    ) -> None:
        """Wire the domain snapper and the current-aircraft provider."""
        self._delegate = delegate
        self._get_current_aircraft = get_current_aircraft

    @property
    def phrase_index(self) -> tuple[str, ...]:
        """The delegate's whole phrase index."""
        return self._delegate.phrase_index

    def snap(self, text: str) -> SnapResult:
        """Snap ``text``, supplying the live current aircraft to the domain snapper."""
        return self._delegate.snap(text, current_aircraft=self._get_current_aircraft())


__all__ = [
    "LiveAircraftPhraseSnapper",
    "VoiceAttackDynamicCommandMatcher",
    "format_voiceattack_pattern",
    "voiceattack_pattern_matches",
]
