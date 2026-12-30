"""Idle-gated hot reload of the matching pair: phrase index + command surfaces (ADR-0009).

ADR-0011's phrase snapper and ADR-0012's command-surface resolver are both rebuilt from
the regenerated vocabulary (ADR-0005), and both must swap in **as one unit**: staging them
in two independent holders lets an utterance resolve against one vocabulary generation and
snap against another (the pair can diverge whenever the two swaps apply at different
checkpoints). :class:`ReloadableMatching` therefore holds a single
:class:`~vaivox.infrastructure.reload.idle_gated.IdleGatedSwap` over a frozen
:class:`MatchingGeneration` — the (snapper, resolver) pair — so a reload either applies
both or neither.

It satisfies the application's :class:`~vaivox.application.ports.PhraseMatcher` and
:class:`~vaivox.application.ports.CommandSurfaceMatcher` ports, so the use cases never
know the matching state is hot-reloadable. The swap applies only at an idle checkpoint —
in production, "not recording **and no utterance in flight**"
(:class:`~vaivox.application.utterance_activity.UtteranceActivity`), so matching state
never changes between the resolve and snap of one utterance.

The eval (ADR-0008) deliberately does **not** use this adapter — it constructs plain
frozen domain objects — so hot-reload can never leak non-determinism into the metrics.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from threading import Lock
from typing import Protocol

from vaivox.domain.commands.model import CommandResolution, CommandSurface
from vaivox.domain.reconciliation.snapper import SnapResult
from vaivox.infrastructure.reload.idle_gated import IdleGatedSwap


class ResolverSnapshot(Protocol):
    """Frozen command-surface resolver snapshot."""

    @property
    def surfaces(self) -> tuple[CommandSurface, ...]:
        """The command surfaces this snapshot resolves against."""

    def resolve(self, text: str) -> CommandResolution:
        """Resolve ``text`` to a command surface, or abstain/raw."""


class SnapperSnapshot(Protocol):
    """Frozen phrase-snapper snapshot."""

    @property
    def phrase_index(self) -> tuple[str, ...]:
        """The phrases this snapshot snaps to."""

    def snap(self, text: str) -> SnapResult:
        """Snap ``text`` to a phrase, or abstain/raw."""


@dataclass(frozen=True)
class MatchingGeneration:
    """One immutable vocabulary generation: the snapper/resolver pair built together."""

    snapper: SnapperSnapshot
    resolver: ResolverSnapshot


class ReloadableMatching:
    """The hot-reloadable matching pair behind the two matcher ports.

    Satisfies both ``PhraseMatcher`` and ``CommandSurfaceMatcher``.

    Args:
        initial_phrases: The phrase index live until the first reload.
        initial_surfaces: The command surfaces live until the first reload.
        build: How to build a :class:`MatchingGeneration` from a (phrases, surfaces)
            pair. Called for the initial generation, every :meth:`reload`, and every
            :meth:`rebuild_current` — the composition root's builder re-reads the
            settings thresholds, so a hot-reload keeps the current calibration
            (ADR-0011) and a settings save re-applies it via :meth:`rebuild_current`.
        is_idle: Predicate reporting whether a swap is safe now; see
            :class:`~vaivox.infrastructure.reload.idle_gated.IdleGatedSwap`. Production
            wires "not recording and no utterance in flight".
        on_reload: Optional observer invoked with the new phrase count each time a
            reload actually swaps in (ADR-0009 surfaces "Vocabulary refreshed: N
            phrases"); a :meth:`rebuild_current` swap is silent.
    """

    def __init__(
        self,
        initial_phrases: Sequence[str],
        initial_surfaces: Sequence[CommandSurface],
        build: Callable[[Sequence[str], Sequence[CommandSurface]], MatchingGeneration],
        is_idle: Callable[[], bool],
        on_reload: Callable[[int], None] | None = None,
    ) -> None:
        """Build the initial generation and wire the idle/observer callbacks."""
        self._build = build
        self._on_reload = on_reload
        # Guards the (phrases, surfaces) inputs *and* the build-then-stage sequence, so a
        # concurrent rebuild_current can never stage a generation built from inputs a
        # racing reload has already superseded (the stale generation would win the
        # latest-wins pending slot and silently revert the fresh vocabulary).
        self._state_lock = Lock()
        self._phrases = tuple(initial_phrases)
        self._surfaces = tuple(initial_surfaces)
        self._swap: IdleGatedSwap[MatchingGeneration] = IdleGatedSwap(
            build(self._phrases, self._surfaces), is_idle, self._announce
        )

    def snap(self, text: str) -> SnapResult:
        """Snap ``text`` with the live generation's phrase index.

        Args:
            text: The reconciled command text to consider snapping.

        Returns:
            The live snapper's :class:`~vaivox.domain.reconciliation.snapper.SnapResult`.
        """
        return self._swap.current().snapper.snap(text)

    def resolve(self, text: str) -> CommandResolution:
        """Resolve ``text`` against the live generation's command surfaces.

        Args:
            text: The reconciled command text to resolve.

        Returns:
            The live resolver's :class:`~vaivox.domain.commands.model.CommandResolution`.
        """
        return self._swap.current().resolver.resolve(text)

    @property
    def phrase_index(self) -> tuple[str, ...]:
        """The live phrase index (applies a staged reload first if idle)."""
        return self._swap.current().snapper.phrase_index

    @property
    def surfaces(self) -> tuple[CommandSurface, ...]:
        """The live command surfaces (applies a staged reload first if idle)."""
        return self._swap.current().resolver.surfaces

    def reload(self, phrases: Sequence[str], surfaces: Sequence[CommandSurface]) -> bool:
        """Stage a generation built from the new inputs; apply at the next idle checkpoint.

        Args:
            phrases: The regenerated valid command phrases (ADR-0005). An empty sequence
                installs a no-op snapper (every command is sent raw).
            surfaces: The regenerated command surfaces (static + mission overlay).

        Returns:
            ``True`` if the new generation was applied immediately (idle), ``False`` if it
            was staged for the next idle checkpoint.
        """
        with self._state_lock:
            self._phrases = tuple(phrases)
            self._surfaces = tuple(surfaces)
            generation = self._build(self._phrases, self._surfaces)
            self._swap.stage(generation)
        # Checkpoint (and therefore the announce observer) runs outside the state lock, so
        # a reporting observer can never deadlock a concurrent reload/rebuild.
        return self._swap.checkpoint()

    def rebuild_current(self) -> bool:
        """Rebuild the live generation with the current builder, without reload notice.

        Settings changes such as ``snap_high`` affect the builder rather than the inputs.
        This reapplies those settings — to the snapper *and* the resolver — through the
        same idle gate as a vocabulary reload, but suppresses the vocabulary-refresh
        observer because the vocabulary itself did not change.

        Returns:
            ``True`` if the rebuilt generation was applied immediately, ``False`` if it
            was staged for the next idle checkpoint.
        """
        with self._state_lock:
            generation = self._build(self._phrases, self._surfaces)
            # Sticky announce inside the swap keeps a pending reload's "Vocabulary
            # refreshed" notice alive if this silent rebuild supersedes it (the rebuilt
            # generation is built from the post-reload inputs, so the notice stays true).
            self._swap.stage(generation, announce=False)
        return self._swap.checkpoint()

    def checkpoint(self) -> bool:
        """Apply a staged generation now if the idle gate is open.

        The composition root wires this to the utterance tracker's all-clear moment, so
        a generation staged mid-utterance goes live the instant routing finishes instead
        of waiting for a read that the routing path only performs while busy.

        Returns:
            ``True`` if a staged generation was applied by this call.
        """
        return self._swap.checkpoint()

    def _announce(self, generation: MatchingGeneration) -> None:
        """Report a freshly-applied swap as a phrase count (ADR-0009 signalling)."""
        if self._on_reload is not None:
            self._on_reload(len(generation.snapper.phrase_index))
