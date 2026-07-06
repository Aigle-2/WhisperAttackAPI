"""Unit tests for the idle-gated swap primitive and the reloadable matching pair.

Covers the ADR-0009 contract: a staged value swaps in only at an idle checkpoint (now if
idle, else deferred to the next read), the latest staged value wins, an already-captured
reference is unaffected by a later swap, and the observer fires once per applied swap. The
``ReloadableMatching`` layer adds: it satisfies the ``PhraseMatcher`` and
``CommandSurfaceMatcher`` ports, delegates ``snap``/``resolve`` to the live generation
(the snapper/resolver pair always swaps as one unit), and reports the new phrase count
when a generation swaps in.
"""

from __future__ import annotations

from collections.abc import Sequence

from vaivox.application.ports import CommandSurfaceMatcher, PhraseMatcher
from vaivox.domain.commands.model import (
    CommandResolution,
    CommandResolutionDecision,
    CommandSurface,
    VoiceAttackCommand,
)
from vaivox.domain.reconciliation.snapper import PhraseSnapper, SnapDecision
from vaivox.infrastructure.reload.idle_gated import IdleGatedSwap
from vaivox.infrastructure.reload.matching import MatchingGeneration, ReloadableMatching

INDEX = ["Texaco request rejoin", "Overlord bogey dope"]
OTHER_INDEX = ["Colt request startup", "Springfield request startup"]


class FakeResolver:
    """Minimal frozen resolver snapshot: raw for everything, remembers its surfaces."""

    def __init__(self, surfaces: Sequence[CommandSurface] = ()) -> None:
        self.surfaces = tuple(surfaces)

    def resolve(self, text: str) -> CommandResolution:
        return CommandResolution(CommandResolutionDecision.RAW)


def _surface(label: str) -> CommandSurface:
    return CommandSurface(
        id=f"voiceattack:{label.casefold().replace(' ', '-')}",
        label=label,
        aliases=(),
        source="voiceattack",
        scope="global",
        dispatch_target=VoiceAttackCommand(label),
    )


def _default_build(
    phrases: Sequence[str], surfaces: Sequence[CommandSurface]
) -> MatchingGeneration:
    return MatchingGeneration(snapper=PhraseSnapper(phrases), resolver=FakeResolver(surfaces))


def _matching(
    phrases: Sequence[str] = INDEX,
    *,
    is_idle=lambda: True,
    on_reload=None,
    build=_default_build,
    surfaces: Sequence[CommandSurface] = (),
) -> ReloadableMatching:
    return ReloadableMatching(phrases, surfaces, build=build, is_idle=is_idle, on_reload=on_reload)


# --- IdleGatedSwap -----------------------------------------------------------------


def test_swap_applies_immediately_when_idle() -> None:
    swap: IdleGatedSwap[str] = IdleGatedSwap("a", is_idle=lambda: True)

    applied = swap.request_swap("b")

    assert applied is True
    assert swap.current() == "b"


def test_swap_defers_while_busy_then_applies_at_next_read_when_idle() -> None:
    idle = {"v": False}
    swap: IdleGatedSwap[str] = IdleGatedSwap("a", is_idle=lambda: idle["v"])

    applied = swap.request_swap("b")

    assert applied is False  # staged, not applied
    assert swap.current() == "a"  # still the old value while busy

    idle["v"] = True
    assert swap.current() == "b"  # the deferred swap lands at the next idle read


def test_latest_staged_value_wins_while_busy() -> None:
    idle = {"v": False}
    swap: IdleGatedSwap[str] = IdleGatedSwap("a", is_idle=lambda: idle["v"])

    swap.request_swap("b")
    swap.request_swap("c")  # supersedes the still-pending "b"

    idle["v"] = True
    assert swap.current() == "c"


def test_captured_reference_is_unaffected_by_a_later_swap() -> None:
    swap: IdleGatedSwap[list[int]] = IdleGatedSwap([1], is_idle=lambda: True)

    captured = swap.current()  # an in-flight consumer holds this reference
    swap.request_swap([2])

    assert captured == [1]  # the captured value never mutates under the caller
    assert swap.current() == [2]


def test_on_swap_fires_once_per_applied_swap_only() -> None:
    idle = {"v": False}
    seen: list[str] = []
    swap: IdleGatedSwap[str] = IdleGatedSwap("a", is_idle=lambda: idle["v"], on_swap=seen.append)

    swap.request_swap("b")  # deferred -> no callback yet
    assert seen == []

    idle["v"] = True
    swap.current()  # deferred swap lands here -> one callback
    swap.current()  # nothing pending -> no further callback

    assert seen == ["b"]


def test_swap_can_apply_without_announcing() -> None:
    seen: list[str] = []
    swap: IdleGatedSwap[str] = IdleGatedSwap("a", is_idle=lambda: True, on_swap=seen.append)

    applied = swap.request_swap("b", announce=False)

    assert applied is True
    assert swap.current() == "b"
    assert seen == []


# --- ReloadableMatching ------------------------------------------------------------


def test_reloadable_matching_satisfies_both_matcher_ports() -> None:
    matching = _matching()

    assert isinstance(matching, PhraseMatcher)
    assert isinstance(matching, CommandSurfaceMatcher)
    assert isinstance(PhraseSnapper(INDEX), PhraseMatcher)  # the frozen domain one too


def test_snap_delegates_to_the_live_index() -> None:
    matching = _matching()

    result = matching.snap("texaco request rejoin")

    assert result.decision is SnapDecision.SNAPPED
    assert result.text == "Texaco request rejoin"


def test_reload_while_idle_swaps_the_generation_and_reports_the_count() -> None:
    counts: list[int] = []
    matching = _matching(on_reload=counts.append)

    applied = matching.reload(OTHER_INDEX, [_surface("Colt request startup")])

    assert applied is True
    assert counts == [len(OTHER_INDEX)]
    # The new generation is live: a phrase from it now snaps, and the resolver carries
    # the new surfaces — both sides of the pair swapped together.
    assert matching.snap("colt request startup").decision is SnapDecision.SNAPPED
    assert matching.phrase_index == tuple(OTHER_INDEX)
    assert [surface.label for surface in matching.surfaces] == ["Colt request startup"]


def test_reload_while_recording_is_deferred_until_idle() -> None:
    recording = {"v": True}
    counts: list[int] = []
    matching = _matching(is_idle=lambda: not recording["v"], on_reload=counts.append)

    applied = matching.reload(OTHER_INDEX, ())

    assert applied is False  # never swap mid-utterance
    assert counts == []
    # Still the old index while recording.
    assert matching.snap("texaco request rejoin").decision is SnapDecision.SNAPPED
    assert matching.snap("colt request startup").decision is not SnapDecision.SNAPPED

    recording["v"] = False  # idle: the next snap applies the staged generation
    assert matching.snap("colt request startup").decision is SnapDecision.SNAPPED
    assert counts == [len(OTHER_INDEX)]


def test_reload_to_an_empty_index_makes_the_snapper_a_no_op() -> None:
    matching = _matching()

    matching.reload([], ())

    result = matching.snap("texaco request rejoin")
    assert result.decision is SnapDecision.RAW
    assert result.text == "texaco request rejoin"


def test_reload_uses_the_injected_builder_so_settings_thresholds_persist() -> None:
    # The composition injects a builder carrying the settings thresholds (ADR-0011); a
    # hot-reload must rebuild through it, not the conservative default, so a regenerated
    # index keeps the configured calibration.
    seen: list[tuple[str, ...]] = []

    def build(phrases: Sequence[str], surfaces: Sequence[CommandSurface]) -> MatchingGeneration:
        seen.append(tuple(phrases))
        return MatchingGeneration(
            snapper=PhraseSnapper(phrases, high=50.0, low=10.0, margin=5.0),
            resolver=FakeResolver(surfaces),
        )

    matching = _matching([], build=build)
    applied = matching.reload(["overlord bogey dope"], ())

    assert applied is True
    assert seen == [(), ("overlord bogey dope",)]  # initial + reload both via the injection


def test_rebuild_current_applies_changed_settings_without_reload_notice() -> None:
    counts: list[int] = []
    threshold = {"high": 90.0}

    def build(phrases: Sequence[str], surfaces: Sequence[CommandSurface]) -> MatchingGeneration:
        return MatchingGeneration(
            snapper=PhraseSnapper(phrases, high=threshold["high"], low=60.0, margin=15.0),
            resolver=FakeResolver(surfaces),
        )

    matching = _matching(["Remove the Wheelchocks"], on_reload=counts.append, build=build)
    command = "Chief remove the wheel chocks"

    assert matching.snap(command).decision is SnapDecision.ABSTAINED

    threshold["high"] = 88.0
    applied = matching.rebuild_current()

    assert applied is True
    assert counts == []
    assert matching.snap(command).decision is SnapDecision.SNAPPED


def test_rebuild_current_rebuilds_from_the_latest_reloaded_inputs() -> None:
    # A settings-save rebuild must never resurrect the inputs a racing reload replaced:
    # rebuild_current reads the stored (phrases, surfaces) under the same lock reload
    # writes them, so the rebuilt generation always reflects the newest vocabulary.
    matching = _matching()
    matching.reload(OTHER_INDEX, [_surface("Colt request startup")])

    applied = matching.rebuild_current()

    assert applied is True
    assert matching.phrase_index == tuple(OTHER_INDEX)
    assert [surface.label for surface in matching.surfaces] == ["Colt request startup"]
