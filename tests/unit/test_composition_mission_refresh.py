"""BUG-2 regression: a live-map invalidation must refresh the mission overlay at once.

Without the trigger, a TTL expiry / listener death left ``available=True`` F10 surfaces
in the resolver for up to ``mission_f10_poll_interval_seconds`` (default 15s, max 3600s),
where they kept outranking same-name static VoiceAttack commands (ADR-0012 score-100
exact live F10) while every dispatch died at the sink.
"""

from __future__ import annotations

import json
import threading

from vaivox.application.ports import MissionVocabularySnapshot
from vaivox.application.refresh_vocabulary import RefreshMissionVocabulary
from vaivox.composition import build_menu_refresh_trigger
from vaivox.infrastructure.dcs.menu_listener import (
    MENU_PROTOCOL_VERSION,
    MENU_STALE_AFTER_SECONDS,
    MissionMenuListener,
)
from vaivox.infrastructure.vocabulary.mission_f10 import VaicomF10MissionVocabulary

_WAIT_SECONDS = 2.0  # upper bound only; the events fire in milliseconds


class FakeReporter:
    def __init__(self):
        self.lines = []

    def report(self, message, level=None):
        self.lines.append(message)


def _datagram(entries, *, revision=1, phase="update"):
    return json.dumps(
        {
            "type": "vaivox.f10menu",
            "protocol": MENU_PROTOCOL_VERSION,
            "session": "dcs-session-1",
            "revision": revision,
            "phase": phase,
            "entries": entries,
        }
    ).encode("utf-8")


def _wire(tmp_path):
    """Build the composition-shaped listener -> refresh wiring over fakes."""
    reporter = FakeReporter()
    applied: list[MissionVocabularySnapshot] = []
    applied_event = threading.Event()

    def apply(snapshot: MissionVocabularySnapshot) -> int:
        applied.append(snapshot)
        applied_event.set()
        return len(snapshot.phrases)

    holder = []
    trigger = build_menu_refresh_trigger(reporter, lambda: holder[0] if holder else None)
    listener = MissionMenuListener(port=0, debounce_seconds=0, on_update=trigger)
    source = VaicomF10MissionVocabulary(
        str(tmp_path / "missing.log"), live_entries=listener.get_entries
    )
    holder.append(RefreshMissionVocabulary(source, reporter, apply).execute)
    return listener, applied, applied_event, reporter


def test_listener_invalidation_triggers_an_immediate_mission_refresh(tmp_path) -> None:
    listener, applied, applied_event, _reporter = _wire(tmp_path)

    # A settled live snapshot triggers a background overlay refresh: the surface is live.
    listener._handle_datagram(
        _datagram([{"label": "CHECK IN", "action_index": 2, "path": ["ATC"]}])
    )
    assert applied_event.wait(_WAIT_SECONDS)
    applied_event.clear()
    [surface] = applied[-1].surfaces
    assert surface.available is True

    # TTL invalidation fires on_update(0) -> an immediate refresh empties the resolver's
    # mission surfaces instead of waiting for the next poll tick.
    base = listener._last_datagram_monotonic
    assert base is not None
    listener._check_staleness(now=base + MENU_STALE_AFTER_SECONDS + 1.0)

    assert applied_event.wait(_WAIT_SECONDS)
    assert applied[-1].surfaces == ()
    assert applied[-1].phrases == ()


def test_listener_failure_also_triggers_the_refresh(tmp_path) -> None:
    listener, applied, applied_event, _reporter = _wire(tmp_path)
    listener._handle_datagram(
        _datagram([{"label": "CHECK IN", "action_index": 2, "path": ["ATC"]}])
    )
    assert applied_event.wait(_WAIT_SECONDS)
    applied_event.clear()

    listener._fail_listener(OSError("socket died"))

    assert applied_event.wait(_WAIT_SECONDS)
    assert applied[-1].surfaces == ()


def test_refresh_failure_is_swallowed_and_does_not_kill_the_trigger(tmp_path) -> None:
    reporter = FakeReporter()
    calls: list[int] = []
    called = threading.Event()

    def failing_refresh():
        calls.append(1)
        called.set()
        raise RuntimeError("refresh exploded")

    trigger = build_menu_refresh_trigger(reporter, lambda: failing_refresh)

    trigger(0)  # must not raise on the caller (listener) thread

    assert called.wait(_WAIT_SECONDS)
    assert calls == [1]
    # The trigger stays usable for the next event.
    called.clear()
    trigger(3)
    assert called.wait(_WAIT_SECONDS)


def test_trigger_without_an_armed_refresh_only_reports(tmp_path) -> None:
    reporter = FakeReporter()
    trigger = build_menu_refresh_trigger(reporter, lambda: None)

    trigger(4)

    assert any("F10 live menu active: 4" in line for line in reporter.lines)
