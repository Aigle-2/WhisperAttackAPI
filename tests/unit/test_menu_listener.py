"""Unit tests for the current-session F10 menu listener (ADR-0012)."""

from __future__ import annotations

import json
import socket
from pathlib import Path

import pytest

import vaivox.infrastructure.dcs.menu_listener as menu_listener_module
from vaivox.infrastructure.dcs.menu_listener import (
    MENU_PROTOCOL_VERSION,
    MENU_STALE_AFTER_SECONDS,
    MissionMenuListener,
    menu_file_path,
)


def _entry(label: object, index: object, path: object = None) -> dict[str, object]:
    return {"label": label, "action_index": index, "path": path}


def _datagram(
    entries: list[dict[str, object]],
    *,
    session: str = "dcs-session-1",
    revision: int = 1,
    phase: str = "update",
    aircraft: str | None = None,
) -> bytes:
    payload = {
        "type": "vaivox.f10menu",
        "protocol": MENU_PROTOCOL_VERSION,
        "session": session,
        "revision": revision,
        "phase": phase,
        "entries": entries,
    }
    if aircraft is not None:
        payload["aircraft"] = aircraft
    return json.dumps(payload).encode("utf-8")


def test_handle_datagram_replaces_the_settled_snapshot() -> None:
    listener = MissionMenuListener(port=0, debounce_seconds=0)

    listener._handle_datagram(
        _datagram([_entry("FLEX NORTH", 0), _entry("FLEX WEST", 1)], aircraft="F-4E-45MC")
    )
    assert listener.get_menu() == {"FLEX NORTH": 0, "FLEX WEST": 1}
    assert listener.get_health().current_aircraft == "F-4E-45MC"

    listener._handle_datagram(_datagram([_entry("Repeat last transmission", 0)], revision=2))
    assert listener.get_menu() == {"Repeat last transmission": 0}


def test_snapshot_is_not_exposed_until_the_build_settles() -> None:
    listener = MissionMenuListener(port=0, debounce_seconds=60)

    listener._handle_datagram(_datagram([_entry("FLEX NORTH", 0)]))
    assert listener.get_menu() == {}

    listener._commit_pending()
    assert listener.get_menu() == {"FLEX NORTH": 0}
    listener.stop()


def test_new_menu_mutation_invalidates_committed_handles_immediately() -> None:
    listener = MissionMenuListener(port=0, debounce_seconds=60)
    listener._handle_datagram(_datagram([_entry("OLD", 0)]))
    listener._commit_pending()
    assert listener.get_menu() == {"OLD": 0}

    listener._handle_datagram(_datagram([_entry("NEW", 1)], revision=2))

    assert listener.get_menu() == {}
    listener._commit_pending()
    assert listener.get_menu() == {"NEW": 1}
    listener.stop()


def test_heartbeat_reconnects_a_restarted_listener_without_invalidating_an_active_one() -> None:
    entries = [_entry("DREAM 7", 3)]
    active_updates: list[int] = []
    active = MissionMenuListener(port=0, debounce_seconds=0, on_update=active_updates.append)
    active._handle_datagram(_datagram(entries, revision=7, phase="scan"))

    heartbeat = _datagram(entries, revision=7, phase="heartbeat")
    active._handle_datagram(heartbeat)

    assert active.get_menu() == {"DREAM 7": 3}
    assert active_updates == [1]

    restarted = MissionMenuListener(port=0, debounce_seconds=0)
    restarted._handle_datagram(heartbeat)

    assert restarted.get_menu() == {"DREAM 7": 3}
    assert restarted.get_health().runtime_confirmed is True
    assert restarted.get_health().revision == 7


def test_handle_datagram_drops_malformed_entries() -> None:
    listener = MissionMenuListener(port=0, debounce_seconds=0)

    listener._handle_datagram(
        _datagram(
            [
                _entry("good", 3),
                _entry("bad", "x"),
                _entry("truthy", True),
                _entry("negative", -1),
                _entry(7, 4),
            ]
        )
    )

    assert listener.get_menu() == {"good": 3}


def test_duplicate_labels_on_different_paths_remain_available_path_aware() -> None:
    listener = MissionMenuListener(port=0, debounce_seconds=0)

    listener._handle_datagram(
        _datagram(
            [
                _entry("CHECK IN", 2, ["ATC"]),
                _entry("check in", 9, ["Support"]),
            ]
        )
    )

    assert listener.get_menu() == {}
    assert [(entry.label, entry.action_index, entry.path) for entry in listener.get_entries()] == [
        ("CHECK IN", 2, ("ATC",)),
        ("CHECK IN", 9, ("Support",)),
    ]
    assert listener.get_health().ambiguous_labels == ("CHECK IN",)


def test_identical_duplicate_entry_is_harmless() -> None:
    listener = MissionMenuListener(port=0, debounce_seconds=0)
    entry = _entry("CHECK IN", 2, ["ATC"])

    listener._handle_datagram(_datagram([entry, entry]))

    assert listener.get_menu() == {"CHECK IN": 2}
    assert listener.get_health().ambiguous_labels == ()


def test_older_revision_is_ignored_but_a_new_session_resets_revision() -> None:
    listener = MissionMenuListener(port=0, debounce_seconds=0)
    listener._handle_datagram(_datagram([_entry("NEW", 5)], revision=5))

    listener._handle_datagram(_datagram([_entry("OLD", 1)], revision=4))
    assert listener.get_menu() == {"NEW": 5}

    listener._handle_datagram(
        _datagram([_entry("NEXT SESSION", 0)], session="dcs-session-2", revision=1)
    )
    assert listener.get_menu() == {"NEXT SESSION": 0}


def test_new_session_can_accumulate_revisions_before_its_first_commit() -> None:
    listener = MissionMenuListener(port=0, debounce_seconds=60)
    listener._handle_datagram(_datagram([_entry("OLD", 0)], revision=50))
    listener._commit_pending()

    listener._handle_datagram(_datagram([_entry("FIRST", 1)], session="dcs-session-2", revision=1))
    listener._handle_datagram(_datagram([_entry("SECOND", 2)], session="dcs-session-2", revision=2))
    listener._commit_pending()

    assert listener.get_menu() == {"SECOND": 2}
    assert listener.get_health().revision == 2
    listener.stop()


def test_legacy_unstamped_and_foreign_messages_are_rejected() -> None:
    listener = MissionMenuListener(port=0, debounce_seconds=0)

    listener._handle_datagram(b"not json at all")
    listener._handle_datagram(json.dumps({"type": "something.else", "menu": {"x": 1}}).encode())
    listener._handle_datagram(json.dumps({"type": "vaivox.f10menu", "menu": {"stale": 7}}).encode())

    assert listener.get_menu() == {}
    assert listener.get_health().runtime_confirmed is False


def test_persisted_snapshot_is_diagnostic_only_and_never_restored(tmp_path: Path) -> None:
    path = tmp_path / "f10_menu.json"
    listener = MissionMenuListener(port=0, persist_path=path, debounce_seconds=0)

    listener._handle_datagram(
        _datagram([_entry("FLEX NORTH", 2)], revision=7, aircraft="F-4E-45MC")
    )
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["protocol"] == MENU_PROTOCOL_VERSION
    assert record["session"] == "dcs-session-1"
    assert record["revision"] == 7
    assert record["aircraft"] == "F-4E-45MC"
    assert record["menu"] == {"FLEX NORTH": 2}

    restored = MissionMenuListener(port=0, persist_path=path, debounce_seconds=0)
    assert restored.get_menu() == {}
    assert restored.get_health().runtime_confirmed is False


def test_empty_loaded_snapshot_confirms_the_runtime_without_commands() -> None:
    listener = MissionMenuListener(port=0, debounce_seconds=0)

    listener._handle_datagram(_datagram([], phase="loaded"))

    health = listener.get_health()
    assert health.runtime_confirmed is True
    assert health.session_id == "dcs-session-1"
    assert health.command_count == 0


def test_lua_empty_table_encoding_is_accepted_as_an_empty_entry_list() -> None:
    listener = MissionMenuListener(port=0, debounce_seconds=0)
    payload = json.loads(_datagram([]))
    payload["entries"] = {}

    listener._handle_datagram(json.dumps(payload).encode("utf-8"))

    assert listener.get_health().runtime_confirmed is True
    assert listener.get_menu() == {}


def test_heartbeat_silence_invalidates_the_settled_map() -> None:
    updates: list[int] = []
    errors: list[str] = []
    listener = MissionMenuListener(
        port=0, debounce_seconds=0, on_update=updates.append, on_error=errors.append
    )
    listener._handle_datagram(_datagram([_entry("FLEX NORTH", 0)], aircraft="F-4E-45MC"))
    assert listener.get_menu() == {"FLEX NORTH": 0}
    base = listener._last_datagram_monotonic
    assert base is not None

    listener._check_staleness(now=base + MENU_STALE_AFTER_SECONDS + 0.1)

    assert listener.get_menu() == {}
    assert listener.get_entries() == ()
    health = listener.get_health()
    assert health.runtime_confirmed is False
    assert health.session_id is None
    assert health.revision is None
    assert health.current_aircraft is None
    assert health.error is not None and "DCS menu link lost" in health.error
    assert updates == [1, 0]
    assert len(errors) == 1 and "DCS menu link lost" in errors[0]


def test_heartbeat_silence_warns_only_once() -> None:
    errors: list[str] = []
    updates: list[int] = []
    listener = MissionMenuListener(
        port=0, debounce_seconds=0, on_update=updates.append, on_error=errors.append
    )
    listener._handle_datagram(_datagram([_entry("FLEX NORTH", 0)]))
    base = listener._last_datagram_monotonic
    assert base is not None

    listener._check_staleness(now=base + MENU_STALE_AFTER_SECONDS + 1)
    listener._check_staleness(now=base + MENU_STALE_AFTER_SECONDS + 60)

    assert len(errors) == 1
    assert updates == [1, 0]


def test_staleness_tick_within_ttl_keeps_the_map() -> None:
    listener = MissionMenuListener(port=0, debounce_seconds=0)
    listener._handle_datagram(_datagram([_entry("FLEX NORTH", 0)]))
    base = listener._last_datagram_monotonic
    assert base is not None

    listener._check_staleness(now=base + MENU_STALE_AFTER_SECONDS - 1.0)

    assert listener.get_menu() == {"FLEX NORTH": 0}
    assert listener.get_health().runtime_confirmed is True


def test_staleness_before_any_snapshot_is_a_no_op() -> None:
    errors: list[str] = []
    listener = MissionMenuListener(port=0, debounce_seconds=0, on_error=errors.append)

    listener._check_staleness(now=1e9)

    assert errors == []
    assert listener.get_health().error is None


def test_resumed_same_revision_heartbeat_is_reaccepted_after_ttl_invalidation() -> None:
    # Protocol v7: the same DCS session re-sends the settled snapshot at the same revision
    # every heartbeat, so recovery must not be blocked by the old revision floor.
    listener = MissionMenuListener(port=0, debounce_seconds=0)
    listener._handle_datagram(_datagram([_entry("DREAM 7", 3)], revision=7, phase="scan"))
    base = listener._last_datagram_monotonic
    assert base is not None
    listener._check_staleness(now=base + MENU_STALE_AFTER_SECONDS + 1)
    assert listener.get_menu() == {}

    listener._handle_datagram(_datagram([_entry("DREAM 7", 3)], revision=7, phase="heartbeat"))

    assert listener.get_menu() == {"DREAM 7": 3}
    health = listener.get_health()
    assert health.runtime_confirmed is True
    assert health.revision == 7
    assert health.error is None


def test_duplicate_revision_heartbeat_refreshes_the_staleness_clock() -> None:
    listener = MissionMenuListener(port=0, debounce_seconds=0)
    heartbeat = _datagram([_entry("DREAM 7", 3)], revision=7, phase="heartbeat")
    listener._handle_datagram(heartbeat)
    listener._last_datagram_monotonic = 0.0

    # Ignored for state (same revision), but it still proves the DCS link is alive.
    listener._handle_datagram(heartbeat)

    assert listener._last_datagram_monotonic is not None
    assert listener._last_datagram_monotonic > 0.0
    assert listener.get_menu() == {"DREAM 7": 3}


def test_colliding_session_id_with_a_lower_revision_does_not_refresh_liveness() -> None:
    # Bug E3: the hook's session id derives from a Lua table address, which can collide
    # across a DCS restart. The new process restarts revision at 1, so its datagrams are
    # rejected by the revision floor — stamping liveness for them would keep the PREVIOUS
    # process's ActionIndex map dispatchable forever. The TTL must still expire.
    errors: list[str] = []
    listener = MissionMenuListener(port=0, debounce_seconds=0, on_error=errors.append)
    listener._handle_datagram(_datagram([_entry("OLD MISSION", 0)], revision=7))
    assert listener.get_menu() == {"OLD MISSION": 0}
    listener._last_datagram_monotonic = 0.0

    # The colliding new DCS process broadcasts its first snapshot at revision 1.
    listener._handle_datagram(_datagram([_entry("NEW MISSION", 3)], revision=1))

    assert listener._last_datagram_monotonic == 0.0  # rejected: no liveness stamp
    assert listener.get_menu() == {"OLD MISSION": 0}  # floor semantics unchanged

    listener._check_staleness(now=MENU_STALE_AFTER_SECONDS + 1.0)

    assert listener.get_menu() == {}
    assert listener.get_health().runtime_confirmed is False
    assert len(errors) == 1 and "DCS menu link lost" in errors[0]

    # The invalidation reset the session/revision floor, so the colliding process's next
    # snapshot re-establishes the map without any restart.
    listener._handle_datagram(_datagram([_entry("NEW MISSION", 3)], revision=1))
    assert listener.get_menu() == {"NEW MISSION": 3}


def test_accepted_datagrams_stamp_liveness_for_new_revision_and_new_session() -> None:
    listener = MissionMenuListener(port=0, debounce_seconds=0)
    listener._handle_datagram(_datagram([_entry("A", 0)], revision=1))

    # A newer same-session revision is accepted and refreshes the staleness clock.
    listener._last_datagram_monotonic = 0.0
    listener._handle_datagram(_datagram([_entry("B", 1)], revision=2))
    assert listener._last_datagram_monotonic is not None
    assert listener._last_datagram_monotonic > 0.0

    # A genuinely new session id resets the revision floor and also stamps liveness.
    listener._last_datagram_monotonic = 0.0
    listener._handle_datagram(_datagram([_entry("C", 2)], session="dcs-session-2", revision=1))
    assert listener._last_datagram_monotonic is not None
    assert listener._last_datagram_monotonic > 0.0
    assert listener.get_menu() == {"C": 2}


def _overflow_marker(
    *,
    session: str = "dcs-session-1",
    revision: int = 2,
    payload_bytes: object = 70000,
    entry_count: object = 900,
) -> bytes:
    return json.dumps(
        {
            "type": "vaivox.f10menu",
            "protocol": MENU_PROTOCOL_VERSION,
            "kind": "overflow",
            "session": session,
            "revision": revision,
            "payload_bytes": payload_bytes,
            "entry_count": entry_count,
        }
    ).encode("utf-8")


def test_overflow_marker_invalidates_the_map_and_warns() -> None:
    updates: list[int] = []
    errors: list[str] = []
    listener = MissionMenuListener(
        port=0, debounce_seconds=0, on_update=updates.append, on_error=errors.append
    )
    listener._handle_datagram(_datagram([_entry("FLEX NORTH", 0)], aircraft="F-4E-45MC"))
    assert listener.get_menu() == {"FLEX NORTH": 0}

    listener._handle_datagram(_overflow_marker(revision=2))

    assert listener.get_menu() == {}
    assert listener.get_entries() == ()
    health = listener.get_health()
    assert health.runtime_confirmed is True  # the hook is alive, just undeliverable
    assert health.revision == 2
    assert health.current_aircraft is None
    assert health.error is not None
    assert "too large" in health.error
    assert "70000 bytes" in health.error and "900 entries" in health.error
    assert updates == [1, 0]
    assert len(errors) == 1 and "too large" in errors[0]


def test_overflow_marker_is_never_committed_as_a_snapshot() -> None:
    listener = MissionMenuListener(port=0, debounce_seconds=0)

    listener._handle_datagram(_overflow_marker())

    assert listener.get_menu() == {}
    assert listener.get_entries() == ()


def test_overflow_marker_heartbeat_warns_once_per_revision() -> None:
    errors: list[str] = []
    updates: list[int] = []
    listener = MissionMenuListener(
        port=0, debounce_seconds=0, on_update=updates.append, on_error=errors.append
    )

    listener._handle_datagram(_overflow_marker(revision=2))
    listener._handle_datagram(_overflow_marker(revision=2))  # 5s heartbeat re-send
    listener._handle_datagram(_overflow_marker(revision=2))
    assert len(errors) == 1
    assert updates == [0]

    listener._handle_datagram(_overflow_marker(revision=3))  # a new oversized mutation
    assert len(errors) == 2


def test_overflow_marker_stamps_liveness_so_the_ttl_does_not_fire_on_top() -> None:
    errors: list[str] = []
    listener = MissionMenuListener(port=0, debounce_seconds=0, on_error=errors.append)
    listener._handle_datagram(_overflow_marker(revision=2))
    base = listener._last_datagram_monotonic
    assert base is not None

    # Duplicate heartbeat marker: ignored for state/warning, but refreshes the clock.
    listener._last_datagram_monotonic = 0.0
    listener._handle_datagram(_overflow_marker(revision=2))
    assert listener._last_datagram_monotonic is not None
    assert listener._last_datagram_monotonic > 0.0

    # Within the TTL no link-lost warning stacks on top of the overflow warning.
    listener._check_staleness(now=listener._last_datagram_monotonic + 1.0)
    assert len(errors) == 1 and "too large" in errors[0]


def test_fitting_snapshot_after_overflow_recovers_and_clears_the_warning() -> None:
    listener = MissionMenuListener(port=0, debounce_seconds=0)
    listener._handle_datagram(_overflow_marker(revision=2))
    assert listener.get_health().error is not None

    listener._handle_datagram(_datagram([_entry("FLEX NORTH", 0)], revision=3))

    assert listener.get_menu() == {"FLEX NORTH": 0}
    assert listener.get_health().error is None


def test_stale_overflow_marker_older_than_the_committed_revision_is_ignored() -> None:
    errors: list[str] = []
    listener = MissionMenuListener(port=0, debounce_seconds=0, on_error=errors.append)
    listener._handle_datagram(_datagram([_entry("FLEX NORTH", 0)], revision=5))
    listener._last_datagram_monotonic = 0.0

    listener._handle_datagram(_overflow_marker(revision=4))

    assert listener.get_menu() == {"FLEX NORTH": 0}
    assert errors == []
    # No liveness credit: a stale marker may come from a colliding restarted DCS
    # session, so it must not keep the TTL alive for the previous session's map.
    assert listener._last_datagram_monotonic == 0.0


def test_replayed_stale_overflow_marker_after_a_commit_earns_no_liveness() -> None:
    # BUG-3 regression: the warned-key dedup ran BEFORE the stale-revision check and the
    # warned key was never reset on commit — a replayed (S, 5) marker matched the old key
    # and stamped liveness, keeping a dead session's map alive past the TTL.
    errors: list[str] = []
    listener = MissionMenuListener(port=0, debounce_seconds=0, on_error=errors.append)
    listener._handle_datagram(_overflow_marker(revision=5))
    assert len(errors) == 1 and "too large" in errors[0]

    listener._handle_datagram(_datagram([_entry("FLEX NORTH", 0)], revision=6))
    assert listener.get_menu() == {"FLEX NORTH": 0}
    listener._last_datagram_monotonic = 0.0

    listener._handle_datagram(_overflow_marker(revision=5))  # replayed stale marker

    assert listener._last_datagram_monotonic == 0.0  # no liveness credit
    assert listener.get_menu() == {"FLEX NORTH": 0}  # no state regression either

    listener._check_staleness(now=MENU_STALE_AFTER_SECONDS + 1.0)

    assert listener.get_menu() == {}
    assert any("link lost" in message for message in errors)


def test_current_oversized_revision_heartbeat_still_refreshes_liveness_and_warns_once() -> None:
    # The legitimate same-revision overflow heartbeat keeps working after the BUG-3
    # reorder: dedup of the warning plus liveness credit for a CURRENT oversized revision.
    errors: list[str] = []
    listener = MissionMenuListener(port=0, debounce_seconds=0, on_error=errors.append)
    listener._handle_datagram(_overflow_marker(revision=2))
    listener._last_datagram_monotonic = 0.0

    listener._handle_datagram(_overflow_marker(revision=2))  # 5s heartbeat re-send

    assert listener._last_datagram_monotonic is not None
    assert listener._last_datagram_monotonic > 0.0
    assert len(errors) == 1 and "too large" in errors[0]


def test_reordered_late_overflow_marker_keeps_the_newer_pending_snapshot() -> None:
    # BUG-5 regression: a late marker with a revision between the committed and the
    # pending snapshot's discarded the newer pending snapshot and regressed to overflow.
    errors: list[str] = []
    listener = MissionMenuListener(port=0, debounce_seconds=60, on_error=errors.append)
    listener._handle_datagram(_datagram([_entry("OLD", 0)], revision=5))
    listener._commit_pending()
    assert listener.get_menu() == {"OLD": 0}
    listener._handle_datagram(_datagram([_entry("NEW", 1)], revision=7))  # pending

    listener._handle_datagram(_overflow_marker(revision=6))  # late, reordered

    assert errors == []  # no overflow regression reported
    listener._commit_pending()
    assert listener.get_menu() == {"NEW": 1}  # the pending snapshot survived and committed
    assert listener.get_health().error is None
    listener.stop()


def test_overflow_marker_newer_than_the_pending_snapshot_still_wins() -> None:
    errors: list[str] = []
    listener = MissionMenuListener(port=0, debounce_seconds=60, on_error=errors.append)
    listener._handle_datagram(_datagram([_entry("OLD", 0)], revision=5))
    listener._commit_pending()
    listener._handle_datagram(_datagram([_entry("NEW", 1)], revision=7))  # pending

    listener._handle_datagram(_overflow_marker(revision=8))

    listener._commit_pending()  # the pending snapshot was discarded by the newer marker
    assert listener.get_menu() == {}
    assert listener.get_entries() == ()
    assert len(errors) == 1 and "too large" in errors[0]
    listener.stop()


def test_colliding_session_stale_overflow_marker_lets_the_ttl_expire() -> None:
    errors: list[str] = []
    listener = MissionMenuListener(port=0, debounce_seconds=0, on_error=errors.append)
    listener._handle_datagram(_datagram([_entry("FLEX NORTH", 0)], revision=5))
    base = listener._last_datagram_monotonic
    assert base is not None

    # A restarted DCS whose session id collides re-sends an old-revision overflow
    # marker with every heartbeat; none of them may refresh the staleness clock.
    listener._handle_datagram(_overflow_marker(revision=1))
    listener._check_staleness(now=base + MENU_STALE_AFTER_SECONDS + 1)

    assert listener.get_menu() == {}
    assert any("link lost" in message for message in errors)


def test_overflow_marker_rewarns_after_a_ttl_invalidation() -> None:
    errors: list[str] = []
    listener = MissionMenuListener(port=0, debounce_seconds=0, on_error=errors.append)
    listener._handle_datagram(_overflow_marker(revision=2))
    base = listener._last_datagram_monotonic
    assert base is not None
    listener._check_staleness(now=base + MENU_STALE_AFTER_SECONDS + 1)
    assert len(errors) == 2  # overflow, then link lost

    listener._handle_datagram(_overflow_marker(revision=2))

    assert len(errors) == 3
    health = listener.get_health()
    assert health.error is not None and "too large" in health.error


def test_immediate_snapshot_exposes_ambiguous_labels_in_health() -> None:
    # BUG-4 regression: immediate ("loaded"/"reset") commits never copied the snapshot's
    # ambiguous labels, so get_health() lied for them.
    listener = MissionMenuListener(port=0, debounce_seconds=60)

    listener._handle_datagram(
        _datagram(
            [_entry("CHECK IN", 2, ["ATC"]), _entry("CHECK IN", 9, ["Support"])],
            phase="loaded",
        )
    )

    assert listener.get_menu() == {}  # the ambiguous label stays out of the dispatch map
    assert [(entry.label, entry.action_index) for entry in listener.get_entries()] == [
        ("CHECK IN", 2),
        ("CHECK IN", 9),
    ]
    assert listener.get_health().ambiguous_labels == ("CHECK IN",)
    listener.stop()


def _scanner_marker(session: str = "dcs-session-1") -> bytes:
    return json.dumps(
        {
            "type": "vaivox.f10menu",
            "protocol": MENU_PROTOCOL_VERSION,
            "kind": "scanner_unavailable",
            "session": session,
        }
    ).encode("utf-8")


def test_scanner_unavailable_marker_warns_once_per_session() -> None:
    # BUG-6: the v11 hook reports a scanner it could never install (VAICOM absent), so
    # the dead menu link is loud instead of silent for the whole DCS run.
    errors: list[str] = []
    updates: list[int] = []
    listener = MissionMenuListener(
        port=0, debounce_seconds=0, on_update=updates.append, on_error=errors.append
    )

    listener._handle_datagram(_scanner_marker())
    listener._handle_datagram(_scanner_marker())

    assert len(errors) == 1 and "scanner inactive" in errors[0]
    health = listener.get_health()
    assert health.error is not None and "VAICOM not detected" in health.error
    assert health.runtime_confirmed is False
    assert listener.get_menu() == {}
    assert updates == []  # diagnostic only: no map mutation is signalled
    assert listener._last_datagram_monotonic is None  # never earns liveness credit

    listener._handle_datagram(_scanner_marker(session="dcs-session-2"))
    assert len(errors) == 2  # a new hook session may warn again


def test_scanner_unavailable_warning_clears_when_a_snapshot_commits() -> None:
    listener = MissionMenuListener(port=0, debounce_seconds=0)
    listener._handle_datagram(_scanner_marker())
    assert listener.get_health().error is not None

    listener._handle_datagram(_datagram([_entry("FLEX NORTH", 0)]))

    assert listener.get_menu() == {"FLEX NORTH": 0}
    assert listener.get_health().error is None


def test_malformed_scanner_marker_is_ignored() -> None:
    errors: list[str] = []
    listener = MissionMenuListener(port=0, debounce_seconds=0, on_error=errors.append)

    listener._handle_datagram(
        json.dumps(
            {
                "type": "vaivox.f10menu",
                "protocol": MENU_PROTOCOL_VERSION,
                "kind": "scanner_unavailable",
                "session": "",
            }
        ).encode("utf-8")
    )

    assert errors == []
    assert listener.get_health().error is None


def test_malformed_overflow_marker_is_ignored() -> None:
    errors: list[str] = []
    listener = MissionMenuListener(port=0, debounce_seconds=0, on_error=errors.append)

    listener._handle_datagram(_overflow_marker(payload_bytes="huge"))
    listener._handle_datagram(_overflow_marker(entry_count=True))
    listener._handle_datagram(_overflow_marker(revision=-1))

    assert errors == []
    assert listener.get_health().runtime_confirmed is False


def test_menu_file_path_is_in_the_data_dir() -> None:
    assert menu_file_path("C:/data").name == "f10_menu.json"


def test_emit_callbacks_are_guarded() -> None:
    seen: list[int] = []
    errors: list[str] = []
    listener = MissionMenuListener(port=0, on_update=seen.append, on_error=errors.append)

    listener._emit_notify(12)
    listener._emit_error("bind failed")

    assert seen == [12]
    assert errors == ["bind failed"]


class _ScriptedSocket:
    """Socket double driving one deterministic ``_serve`` pass.

    Script items are datagram bytes, exceptions to raise from ``recvfrom``, or callables
    (invoked for their side effects/raise). When the last bytes item is popped, the
    owning listener's loop flag is cleared so the pass ends cleanly after handling it.
    """

    def __init__(self, listener: MissionMenuListener, script: list[object]) -> None:
        self._listener = listener
        self._script = list(script)

    def bind(self, _addr: object) -> None:
        pass

    def settimeout(self, _seconds: float) -> None:
        pass

    def close(self) -> None:
        pass

    def recvfrom(self, _bufsize: int) -> tuple[bytes, tuple[str, int]]:
        item = self._script.pop(0)
        if callable(item):
            item = item()
        if isinstance(item, BaseException):
            raise item
        assert isinstance(item, bytes)
        if not self._script:
            self._listener._running = False
        return item, ("127.0.0.1", 5)


class _SocketModuleStub:
    """Replace the listener module's ``socket`` module with a fake-socket factory."""

    AF_INET = socket.AF_INET
    SOCK_DGRAM = socket.SOCK_DGRAM

    def __init__(self, fake: _ScriptedSocket) -> None:
        self._fake = fake

    def socket(self, *_args: object, **_kwargs: object) -> _ScriptedSocket:
        return self._fake


def _run_serve(
    monkeypatch: pytest.MonkeyPatch, listener: MissionMenuListener, script: list[object]
) -> None:
    fake = _ScriptedSocket(listener, script)
    monkeypatch.setattr(menu_listener_module, "socket", _SocketModuleStub(fake))
    listener._running = True
    listener._serve()


def test_unexpected_recvfrom_error_invalidates_the_map_and_reports_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A dead receive loop can never evaluate the TTL again, so it must fail closed
    # immediately instead of leaving the last map dispatchable forever.
    updates: list[int] = []
    errors: list[str] = []
    listener = MissionMenuListener(
        port=0, debounce_seconds=0, on_update=updates.append, on_error=errors.append
    )

    _run_serve(
        monkeypatch,
        listener,
        [_datagram([_entry("FLEX NORTH", 0)]), OSError("socket died")],
    )

    assert listener.get_menu() == {}
    assert listener.get_entries() == ()
    health = listener.get_health()
    assert health.listener_bound is False
    assert health.runtime_confirmed is False
    assert health.session_id is None
    assert health.revision is None
    assert health.error is not None and "stopped unexpectedly" in health.error
    assert updates == [1, 0]
    assert len(errors) == 1 and "socket died" in errors[0]


def test_unexpected_datagram_handling_error_invalidates_the_map_and_reports_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # E1: the port is unauthenticated, so a datagram can trigger a fault no handler
    # anticipated (e.g. a RecursionError escaping a parse helper). Letting it kill the
    # loop without invalidation would leave the settled map dispatchable forever with
    # the TTL dead and health still reporting the listener bound — silent wrong
    # dispatch after the next mission load. It must fail closed exactly like an
    # unexpected recvfrom OSError.
    updates: list[int] = []
    errors: list[str] = []
    listener = MissionMenuListener(
        port=0, debounce_seconds=0, on_update=updates.append, on_error=errors.append
    )
    listener._handle_datagram(_datagram([_entry("FLEX NORTH", 0)]))
    assert listener.get_menu() == {"FLEX NORTH": 0}

    def _explode(_data: bytes) -> None:
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(listener, "_handle_datagram", _explode)
    # Two datagrams scripted: the loop must die on the FIRST (terminal), so the second
    # is never handled and the failure is reported exactly once.
    _run_serve(monkeypatch, listener, [b"hostile", b"never handled"])

    assert listener.get_menu() == {}
    assert listener.get_entries() == ()
    health = listener.get_health()
    assert health.listener_bound is False
    assert health.runtime_confirmed is False
    assert health.session_id is None
    assert health.revision is None
    assert health.error is not None and "stopped unexpectedly" in health.error
    assert updates == [1, 0]
    assert len(errors) == 1 and "maximum recursion depth exceeded" in errors[0]


def test_deeply_nested_json_datagram_is_invalid_and_does_not_kill_the_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # E1: json.loads(b"[" * 20000) raises RecursionError, not JSONDecodeError. Such a
    # datagram is garbage like any other — it must be ignored (loop survives, no error
    # reported) and a later valid snapshot must still be handled.
    errors: list[str] = []
    listener = MissionMenuListener(port=0, debounce_seconds=0, on_error=errors.append)
    listener._handle_datagram(_datagram([_entry("FLEX NORTH", 0)]))

    _run_serve(
        monkeypatch,
        listener,
        [b"[" * 20000, _datagram([_entry("NEW", 1)], revision=2)],
    )

    assert listener.get_menu() == {"NEW": 1}
    assert errors == []
    assert listener.get_health().error is None
    assert listener.get_health().runtime_confirmed is True


def test_requested_stop_socket_close_is_not_reported_as_a_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # stop() flips _running before closing the socket; the resulting OSError is a
    # normal shutdown, not a loop death.
    errors: list[str] = []
    listener = MissionMenuListener(port=0, debounce_seconds=0, on_error=errors.append)

    def _close_during_stop() -> bytes:
        listener._running = False
        raise OSError("connection reset by stop()")

    _run_serve(monkeypatch, listener, [_datagram([_entry("FLEX NORTH", 0)]), _close_during_stop])

    assert errors == []
    assert listener.get_health().error is None
    assert listener.get_health().listener_bound is False
    # The requested stop does not retro-invalidate state; a restart begins empty anyway.
    assert listener.get_menu() == {"FLEX NORTH": 0}


def test_invalid_datagram_flood_does_not_starve_the_ttl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Invalid datagrams never stamp liveness; arriving faster than the 1s receive tick
    # they used to consume every iteration without a staleness evaluation.
    updates: list[int] = []
    errors: list[str] = []
    listener = MissionMenuListener(
        port=0, debounce_seconds=0, on_update=updates.append, on_error=errors.append
    )
    listener._handle_datagram(_datagram([_entry("FLEX NORTH", 0)]))
    assert listener.get_menu() == {"FLEX NORTH": 0}
    # Settled far in the past: time.monotonic() >= 0 guarantees the TTL has expired.
    listener._last_datagram_monotonic = -2.0 * MENU_STALE_AFTER_SECONDS

    garbage = b"not json at all"
    _run_serve(monkeypatch, listener, [garbage, garbage, garbage])

    assert listener.get_menu() == {}
    assert listener.get_entries() == ()
    assert listener.get_health().runtime_confirmed is False
    assert len(errors) == 1 and "DCS menu link lost" in errors[0]
    assert updates == [1, 0]


def test_emit_callbacks_swallow_consumer_errors() -> None:
    def boom(_value: object) -> None:
        raise RuntimeError("UI gone")

    listener = MissionMenuListener(port=0, on_update=boom, on_error=boom)

    listener._emit_notify(3)
    listener._emit_error("bind failed")
