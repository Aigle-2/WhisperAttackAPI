"""Unit tests for the UDP VAICOM F10 ``doAction`` sink (ADR-0012).

The socket is monkeypatched so no real datagram leaves the test — we assert on exactly what
*would* be sent (type, actionsequence, address).
"""

from __future__ import annotations

import json

import pytest

from vaivox.domain.commands.model import DispatchTargetKind, MissionMenuEntry, VaicomF10Action
from vaivox.infrastructure.voiceattack.vaicom_f10_sink import (
    DEFAULT_VAICOM_F10_PORT,
    UdpVaicomF10ActionSink,
)

_SOCKET_TARGET = "vaivox.infrastructure.voiceattack.vaicom_f10_sink.socket.socket"


@pytest.fixture
def sent_datagrams(monkeypatch: pytest.MonkeyPatch) -> list[tuple[bytes, tuple[str, int]]]:
    """Patch the UDP socket and capture every ``(datagram, address)`` that would be sent."""
    sent: list[tuple[bytes, tuple[str, int]]] = []

    class _FakeUdpSocket:
        def __enter__(self) -> _FakeUdpSocket:
            return self

        def __exit__(self, *exc: object) -> bool:
            return False

        def sendto(self, data: bytes, address: tuple[str, int]) -> None:
            sent.append((data, address))

    monkeypatch.setattr(_SOCKET_TARGET, lambda *args, **kwargs: _FakeUdpSocket())
    return sent


def _action(action_index: int | None) -> VaicomF10Action:
    return VaicomF10Action(
        identifier="Action FLEX NORTH",
        label="FLEX NORTH",
        command_id=20086,
        action_index=action_index,
    )


def test_dispatch_sends_actionsequence_datagram(
    sent_datagrams: list[tuple[bytes, tuple[str, int]]],
) -> None:
    sink = UdpVaicomF10ActionSink(
        "127.0.0.1",
        33491,
        live_index=lambda: {"FLEX NORTH": 0},
    )
    outcome = sink.dispatch(_action(99))

    assert len(sent_datagrams) == 1
    data, address = sent_datagrams[0]
    assert address == ("127.0.0.1", 33491)
    assert json.loads(data.decode("utf-8")) == {
        "type": "mission.player.actionsequence",
        "actionsequence": [0],
    }
    assert outcome.accepted is True
    assert outcome.target_kind == DispatchTargetKind.VAICOM_F10_ACTION.value
    assert outcome.resolved_target == "Action FLEX NORTH"
    assert "actionIndex 0" in (outcome.detail or "")


def test_dispatch_without_current_live_label_does_not_send(
    sent_datagrams: list[tuple[bytes, tuple[str, int]]],
) -> None:
    outcome = UdpVaicomF10ActionSink(live_index=lambda: {}).dispatch(_action(7))

    assert sent_datagrams == []  # no datagram constructed
    assert outcome.accepted is False
    assert "ActionIndex" in (outcome.detail or "")


def test_default_port_is_vaicom_client_send_port() -> None:
    assert DEFAULT_VAICOM_F10_PORT == 33491


def test_socket_error_is_reported_as_not_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: object, **kwargs: object) -> object:
        raise OSError("network down")

    monkeypatch.setattr(_SOCKET_TARGET, boom)

    outcome = UdpVaicomF10ActionSink(live_index=lambda: {"FLEX NORTH": 5}).dispatch(_action(5))

    assert outcome.accepted is False
    assert "UDP send failed" in (outcome.detail or "")


def test_dispatch_rechecks_case_insensitive_live_index_at_send_time(
    sent_datagrams: list[tuple[bytes, tuple[str, int]]],
) -> None:
    current = {"flex north": 4}
    sink = UdpVaicomF10ActionSink(live_index=lambda: current)

    first = sink.dispatch(_action(1))
    current.clear()
    second = sink.dispatch(_action(1))

    assert first.accepted is True
    assert json.loads(sent_datagrams[0][0])["actionsequence"] == [4]
    assert second.accepted is False
    assert len(sent_datagrams) == 1


def test_live_index_provider_error_fails_closed(
    sent_datagrams: list[tuple[bytes, tuple[str, int]]],
) -> None:
    def unavailable() -> dict[str, int]:
        raise OSError("listener stopped")

    outcome = UdpVaicomF10ActionSink(live_index=unavailable).dispatch(_action(3))

    assert outcome.accepted is False
    assert sent_datagrams == []


def test_dispatch_rechecks_exact_path_when_labels_are_duplicated(
    sent_datagrams: list[tuple[bytes, tuple[str, int]]],
) -> None:
    entries = (
        MissionMenuEntry("CHECK IN", 2, ("ATC",)),
        MissionMenuEntry("CHECK IN", 9, ("Support",)),
    )
    action = VaicomF10Action(
        identifier="Action CHECK IN",
        label="CHECK IN",
        action_index=2,
        menu_path=("ATC",),
    )

    outcome = UdpVaicomF10ActionSink(live_entries=lambda: entries).dispatch(action)

    assert outcome.accepted is True
    assert json.loads(sent_datagrams[0][0])["actionsequence"] == [2]


_ROOT_AND_SUBMENU_TWINS = (
    MissionMenuEntry("CHECK IN", 1, ()),
    MissionMenuEntry("CHECK IN", 9, ("Support",)),
)


def test_root_item_with_a_same_label_submenu_twin_dispatches_the_root_index(
    sent_datagrams: list[tuple[bytes, tuple[str, int]]],
) -> None:
    # BUG-1 regression: menu_path=() is a REAL root path, not "no constraint". Treating
    # it as unconstrained made a root item match both twins -> refused forever.
    action = VaicomF10Action(
        identifier="Action CHECK IN",
        label="CHECK IN",
        action_index=1,
        menu_path=(),
    )

    outcome = UdpVaicomF10ActionSink(live_entries=lambda: _ROOT_AND_SUBMENU_TWINS).dispatch(action)

    assert outcome.accepted is True
    assert json.loads(sent_datagrams[0][0])["actionsequence"] == [1]


def test_submenu_twin_of_a_root_item_dispatches_its_own_index(
    sent_datagrams: list[tuple[bytes, tuple[str, int]]],
) -> None:
    action = VaicomF10Action(
        identifier="Action CHECK IN",
        label="CHECK IN",
        action_index=9,
        menu_path=("Support",),
    )

    outcome = UdpVaicomF10ActionSink(live_entries=lambda: _ROOT_AND_SUBMENU_TWINS).dispatch(action)

    assert outcome.accepted is True
    assert json.loads(sent_datagrams[0][0])["actionsequence"] == [9]


def test_pathless_action_keeps_unconstrained_matching_for_a_unique_label(
    sent_datagrams: list[tuple[bytes, tuple[str, int]]],
) -> None:
    # menu_path=None (legacy/log-derived surface, no live path info) still matches the
    # unique live label wherever it sits in the menu tree.
    entries = (MissionMenuEntry("FLEX NORTH", 4, ("ATC", "Flights")),)
    action = VaicomF10Action(identifier="Action FLEX NORTH", label="FLEX NORTH")
    assert action.menu_path is None  # the default carries no path constraint

    outcome = UdpVaicomF10ActionSink(live_entries=lambda: entries).dispatch(action)

    assert outcome.accepted is True
    assert json.loads(sent_datagrams[0][0])["actionsequence"] == [4]


def test_pathless_action_with_duplicate_live_labels_still_refuses(
    sent_datagrams: list[tuple[bytes, tuple[str, int]]],
) -> None:
    # Without path information the ambiguity is unresolvable: fail closed, never guess.
    action = VaicomF10Action(identifier="Action CHECK IN", label="CHECK IN")

    outcome = UdpVaicomF10ActionSink(live_entries=lambda: _ROOT_AND_SUBMENU_TWINS).dispatch(action)

    assert outcome.accepted is False
    assert sent_datagrams == []


def test_root_surface_built_by_the_mission_adapter_remains_dispatchable(
    sent_datagrams: list[tuple[bytes, tuple[str, int]]],
    tmp_path,
) -> None:
    # End-to-end BUG-1 scenario: the adapter copies the hook's root path () verbatim and
    # the sink must resolve it by exact path match despite the submenu twin.
    from vaivox.infrastructure.vocabulary.mission_f10 import VaicomF10MissionVocabulary

    snapshot = VaicomF10MissionVocabulary(
        str(tmp_path / "missing.log"), live_entries=lambda: _ROOT_AND_SUBMENU_TWINS
    ).load()
    targets = [surface.dispatch_target for surface in snapshot.surfaces]
    root_target = next(
        target
        for target in targets
        if isinstance(target, VaicomF10Action) and target.menu_path == ()
    )

    outcome = UdpVaicomF10ActionSink(live_entries=lambda: _ROOT_AND_SUBMENU_TWINS).dispatch(
        root_target
    )

    assert outcome.accepted is True
    assert json.loads(sent_datagrams[0][0])["actionsequence"] == [1]
