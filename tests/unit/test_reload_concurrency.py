"""Concurrency tests for the ADR-0009 idle gate and the atomic matching-pair swap.

These pin the invariants the reload seam exists for:

- a hot vocabulary swap never applies while an utterance is in flight — including the
  transcribe → reconcile → route phase after the recorder has already stopped (the
  original gate only covered the capture window);
- the phrase snapper and the command-surface resolver always swap as ONE generation, so
  concurrent reload triggers (startup refresh, UI button, mission poll, API actions) can
  never leave them on different vocabulary generations;
- a settings-save ``rebuild_current`` racing a vocabulary ``reload`` can never silently
  resurrect the pre-reload vocabulary.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from threading import Barrier, Thread

from vaivox.application.ports import CommandDispatchResult
from vaivox.application.record_command import StopAndReconcile
from vaivox.application.utterance_activity import UtteranceActivity
from vaivox.domain.commands.model import (
    CommandResolution,
    CommandResolutionDecision,
    CommandSurface,
    DispatchOutcome,
    DispatchTargetKind,
    VoiceAttackCommand,
)
from vaivox.domain.reconciliation.model import Transcription
from vaivox.domain.reconciliation.snapper import PhraseSnapper, SnapDecision
from vaivox.infrastructure.reload.matching import MatchingGeneration, ReloadableMatching

OLD_INDEX = ["Texaco request rejoin"]
NEW_INDEX = ["Colt request startup"]


class FakeResolver:
    def __init__(self, surfaces: Sequence[CommandSurface] = ()) -> None:
        self.surfaces = tuple(surfaces)

    def resolve(self, text: str) -> CommandResolution:
        return CommandResolution(CommandResolutionDecision.RAW)


def _build(phrases: Sequence[str], surfaces: Sequence[CommandSurface]) -> MatchingGeneration:
    return MatchingGeneration(snapper=PhraseSnapper(phrases), resolver=FakeResolver(surfaces))


def _surface(label: str) -> CommandSurface:
    return CommandSurface(
        id=f"voiceattack:{label.casefold().replace(' ', '-')}",
        label=label,
        aliases=(),
        source="voiceattack",
        scope="global",
        dispatch_target=VoiceAttackCommand(label),
    )


# --- the in-flight gate ---------------------------------------------------------------


def test_swap_defers_while_an_utterance_is_in_flight() -> None:
    activity = UtteranceActivity()
    matching = ReloadableMatching(OLD_INDEX, (), build=_build, is_idle=lambda: not activity.active)

    with activity.track():
        applied = matching.reload(NEW_INDEX, ())
        assert applied is False  # in flight: staged, not applied
        # Reads inside the window keep the old generation.
        assert matching.snap("texaco request rejoin").decision is SnapDecision.SNAPPED
        assert matching.snap("colt request startup").decision is not SnapDecision.SNAPPED

    # The window closed: the staged generation lands at the next read.
    assert matching.snap("colt request startup").decision is SnapDecision.SNAPPED


def test_overlapping_utterances_keep_the_gate_closed_until_all_finish() -> None:
    activity = UtteranceActivity()
    matching = ReloadableMatching(OLD_INDEX, (), build=_build, is_idle=lambda: not activity.active)

    with activity.track():
        with activity.track():  # e.g. PTT + API simulate overlapping
            matching.reload(NEW_INDEX, ())
        # One utterance finished, one is still in flight: still gated.
        assert matching.snap("colt request startup").decision is not SnapDecision.SNAPPED

    assert matching.snap("colt request startup").decision is SnapDecision.SNAPPED


def test_activity_is_released_when_the_tracked_block_raises() -> None:
    activity = UtteranceActivity()

    try:
        with activity.track():
            raise RuntimeError("transcription blew up")
    except RuntimeError:
        pass

    assert activity.active is False  # a failed utterance never wedges the gate shut


# --- the eager all-clear checkpoint (the production apply path) -------------------------


def test_all_clear_checkpoint_applies_a_staged_swap_without_any_read() -> None:
    # Production parity: the routing path only READS matching state while the gate is
    # closed, so without the all-clear checkpoint a swap staged mid-utterance would stay
    # pending forever. The announce observer proves the apply happened with no read.
    activity = UtteranceActivity()
    announced: list[int] = []
    matching = ReloadableMatching(
        OLD_INDEX,
        (),
        build=_build,
        is_idle=lambda: not activity.active,
        on_reload=announced.append,
    )
    activity.on_all_clear = matching.checkpoint

    with activity.track():
        assert matching.reload(NEW_INDEX, ()) is False  # in flight: staged

    # The utterance finished: the checkpoint applied and announced — no read involved.
    assert announced == [len(NEW_INDEX)]
    assert matching.phrase_index == tuple(NEW_INDEX)


def test_all_clear_fires_only_when_every_overlapping_utterance_finished() -> None:
    activity = UtteranceActivity()
    fired: list[bool] = []
    activity.on_all_clear = lambda: fired.append(True)

    with activity.track():
        with activity.track():
            pass
        assert fired == []  # one utterance still in flight: not all-clear yet

    assert fired == [True]


def test_all_clear_callback_failure_never_breaks_the_tracked_flow() -> None:
    activity = UtteranceActivity()

    def exploding() -> None:
        raise RuntimeError("checkpoint blew up")

    activity.on_all_clear = exploding

    with activity.track():
        pass  # the failing callback must be swallowed, not raised into routing

    assert activity.active is False


def test_silent_rebuild_keeps_a_pending_reload_announce() -> None:
    # A settings-save rebuild superseding a still-pending reload builds from the
    # post-reload inputs, so the "Vocabulary refreshed" notice must survive the
    # replacement instead of being silently swallowed.
    busy = True
    announced: list[int] = []
    matching = ReloadableMatching(
        OLD_INDEX,
        (),
        build=_build,
        is_idle=lambda: not busy,
        on_reload=announced.append,
    )

    assert matching.reload(NEW_INDEX, ()) is False  # staged with announce pending
    assert matching.rebuild_current() is False  # silent rebuild replaces the pending slot
    busy = False

    assert matching.checkpoint() is True
    assert announced == [len(NEW_INDEX)]  # the reload's notice still fired
    assert matching.phrase_index == tuple(NEW_INDEX)


# --- end to end: a reload landing mid-utterance ----------------------------------------


class GateRecorder:
    def __init__(self) -> None:
        self._recording = True

    @property
    def is_recording(self) -> bool:
        return self._recording

    def stop(self) -> str:
        self._recording = False
        return "audio.wav"


class ReloadingSpeechToText:
    """Fires a vocabulary reload from another thread mid-transcription."""

    def __init__(self, text: str, matching: ReloadableMatching) -> None:
        self._text = text
        self._matching = matching
        self.reload_applied_immediately: bool | None = None

    def transcribe(self, audio_path: str) -> Transcription:
        # The recorder has already stopped here — this is exactly the window the old
        # `not recorder.is_recording` gate left unprotected.
        self.reload_applied_immediately = self._matching.reload(NEW_INDEX, ())
        return Transcription(text=self._text)


class RecordingDispatcher:
    def __init__(self) -> None:
        self.sent: list[str] = []

    def dispatch(self, target: VoiceAttackCommand) -> CommandDispatchResult:
        self.sent.append(target.command_name)
        return CommandDispatchResult(
            dispatch=DispatchOutcome(
                target_kind=DispatchTargetKind.VOICEATTACK.value,
                accepted=True,
                resolved_target=target.command_name,
            )
        )


class NullKneeboard:
    def send(self, note_text: str) -> None:  # pragma: no cover - not routed to
        raise AssertionError("kneeboard should not be used")


class EmptyVocabulary:
    def get_word_mappings(self) -> dict[str, str]:
        return {}

    def get_learned_word_mappings(self) -> dict[str, str]:
        return {}

    def get_fuzzy_words(self) -> list[str]:
        return []


class NullReporter:
    def report(self, message: str, level: object = None) -> None:
        pass


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 7, 6, 12, 0, 0)


class NullTelemetry:
    def record(self, outcome: object) -> None:
        pass


class EmptyRepository:
    def load(self, kind: object) -> list[object]:
        return []

    def mark_used(self, ids: object, when: object) -> None:  # pragma: no cover
        raise AssertionError("nothing should be stamped")

    def mutate(self, kind: object, mutator) -> None:
        mutator(self.load(kind))  # nothing to persist in the empty fake


def test_stop_and_reconcile_holds_the_matching_generation_stable_mid_utterance() -> None:
    # A reload triggered between recorder.stop() and routing must not change what this
    # utterance snaps against; it applies right after the utterance completes.
    activity = UtteranceActivity()
    recorder = GateRecorder()
    announced: list[int] = []
    matching = ReloadableMatching(
        OLD_INDEX,
        (),
        build=_build,
        is_idle=lambda: not (recorder.is_recording or activity.active),
        on_reload=announced.append,
    )
    activity.on_all_clear = matching.checkpoint  # production wiring (composition root)
    stt = ReloadingSpeechToText("texaco request rejon", matching)
    dispatcher = RecordingDispatcher()
    use_case = StopAndReconcile(
        recorder,
        stt,
        dispatcher,
        NullKneeboard(),
        EmptyVocabulary(),
        NullReporter(),
        FixedClock(),
        NullTelemetry(),
        matching,  # surface matcher (raw for everything here)
        matching,  # phrase snapper
        EmptyRepository(),
        None,
        activity,
    )

    use_case.execute()

    # The reload fired mid-utterance and was deferred, so the near-miss snapped against
    # the OLD index — not sent raw against the new one.
    assert stt.reload_applied_immediately is False
    assert dispatcher.sent == ["Texaco request rejoin"]
    # The all-clear checkpoint applied the staged generation the moment routing finished
    # — proven by the announce, not by this test performing an idle read the routing
    # path never does in production.
    assert announced == [len(NEW_INDEX)]
    assert matching.phrase_index == tuple(NEW_INDEX)


# --- pair atomicity and the rebuild race under real threads ----------------------------


def test_concurrent_reloads_never_tear_the_snapper_resolver_pair() -> None:
    # Two racing reloads with generation-tagged inputs: whatever interleaving happens,
    # the live snapper and resolver must come from the SAME reload call.
    matching = ReloadableMatching(
        ["gen-0 phrase"], (_surface("gen-0 phrase"),), build=_build, is_idle=lambda: True
    )

    for round_number in range(50):
        tags = (f"gen-{round_number}-a", f"gen-{round_number}-b")
        barrier = Barrier(2)

        def reload_tagged(tag: str, barrier: Barrier = barrier) -> None:
            barrier.wait()
            matching.reload([f"{tag} phrase"], (_surface(f"{tag} phrase"),))

        threads = [Thread(target=reload_tagged, args=(tag,)) for tag in tags]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        phrases = matching.phrase_index
        surfaces = matching.surfaces
        assert len(phrases) == 1 and len(surfaces) == 1
        assert phrases[0] == surfaces[0].label  # same generation on both sides


def test_settings_rebuild_racing_a_reload_never_resurrects_the_old_vocabulary() -> None:
    # The original defect: rebuild_current read a stale phrase list and could stage a
    # snapper built from the PRE-reload vocabulary over the fresh one, silently. Whatever
    # the interleaving, the final live index must be the newest reload's.
    for _ in range(50):
        matching = ReloadableMatching(OLD_INDEX, (), build=_build, is_idle=lambda: True)
        barrier = Barrier(2)

        def do_reload(barrier: Barrier = barrier, matching: ReloadableMatching = matching) -> None:
            barrier.wait()
            matching.reload(NEW_INDEX, ())

        def do_rebuild(barrier: Barrier = barrier, matching: ReloadableMatching = matching) -> None:
            barrier.wait()
            matching.rebuild_current()

        threads = [Thread(target=do_reload), Thread(target=do_rebuild)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert matching.phrase_index == tuple(NEW_INDEX)
