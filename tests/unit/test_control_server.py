"""Unit tests for the inbound control socket server guard rails."""

from __future__ import annotations

import socket
import threading
from threading import Event

from vaivox.application.ports import StatusLevel
from vaivox.infrastructure.inbound.control_server import ControlSocketServer


class FakeReporter:
    def __init__(self) -> None:
        self.lines = []

    def report(self, message, level=StatusLevel.INFO) -> None:
        self.lines.append((message, level))


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _connect(port: int, deadline: float = 4.0) -> socket.socket:
    """Connect to the test server, retrying briefly until it is listening."""
    import time

    end = time.monotonic() + deadline
    while True:
        try:
            return socket.create_connection(("127.0.0.1", port), timeout=1.0)
        except OSError:
            if time.monotonic() >= end:
                raise
            time.sleep(0.02)


def test_control_server_refuses_non_local_bind() -> None:
    reporter = FakeReporter()
    server = ControlSocketServer(
        on_start=lambda: None,
        on_stop=lambda: None,
        on_shutdown=lambda: None,
        is_recording=lambda: False,
        exit_event=Event(),
        reporter=reporter,
        on_startup=lambda: True,
        host="0.0.0.0",
        port=0,
    )

    server.run()

    assert reporter.lines == [
        (
            "Refusing to bind control socket to non-local host '0.0.0.0'; use 127.0.0.1/localhost.",
            StatusLevel.ERROR,
        )
    ]


def test_silent_connection_does_not_wedge_the_accept_loop():
    # BUG regression: accepted sockets do not inherit the listener timeout, so a
    # client that connects and sends nothing used to block recv() forever, killing
    # every subsequent start/stop/shutdown. With the per-connection timeout, the
    # loop drops the silent client and still processes the next legitimate command.
    started = Event()
    exit_event = Event()
    port = _free_port()
    server = ControlSocketServer(
        on_start=started.set,
        on_stop=lambda: None,
        on_shutdown=lambda: None,
        is_recording=lambda: False,
        exit_event=exit_event,
        reporter=FakeReporter(),
        port=port,
        connection_timeout=0.3,
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    holder = None
    try:
        holder = _connect(port)  # connects, never sends anything
        with _connect(port) as client:
            client.sendall(b"start")
        assert started.wait(4.0), "the silent connection wedged the control loop"
    finally:
        exit_event.set()
        if holder is not None:
            holder.close()
        thread.join(3.0)
    assert not thread.is_alive()


def test_shutdown_command_flushes_in_flight_recording_before_shutdown_callback():
    # The in-flight recording must be stopped-and-reconciled BEFORE the shutdown
    # callback tears down the UI, or the last command is lost against destroyed widgets.
    calls = []
    server = ControlSocketServer(
        on_start=lambda: None,
        on_stop=lambda: calls.append("stop"),
        on_shutdown=lambda: calls.append("shutdown"),
        is_recording=lambda: "stop" not in calls,
        exit_event=Event(),
        reporter=FakeReporter(),
    )

    server.handle_command("shutdown")

    assert calls == ["stop", "shutdown"]


def test_shutdown_command_flush_failure_still_invokes_shutdown_callback():
    calls = []

    def failing_stop() -> None:
        calls.append("stop")
        raise RuntimeError("widget destroyed")

    server = ControlSocketServer(
        on_start=lambda: None,
        on_stop=failing_stop,
        on_shutdown=lambda: calls.append("shutdown"),
        is_recording=lambda: True,
        exit_event=Event(),
        reporter=FakeReporter(),
    )

    server.handle_command("shutdown")

    assert calls == ["stop", "shutdown"]


def test_post_loop_backstop_flush_failure_does_not_crash_the_server_thread():
    # The post-loop flush runs after the UI may already be gone; a raising on_stop
    # must be swallowed so the server thread still exits cleanly.
    reporter = FakeReporter()
    exit_event = Event()
    exit_event.set()  # the accept loop never iterates

    def raising_stop() -> None:
        raise RuntimeError("report through a destroyed widget")

    server = ControlSocketServer(
        on_start=lambda: None,
        on_stop=raising_stop,
        on_shutdown=lambda: None,
        is_recording=lambda: True,
        exit_event=exit_event,
        reporter=reporter,
        port=_free_port(),
    )

    server.run()  # must not raise

    assert reporter.lines[-1] == ("Server has shut down cleanly.", StatusLevel.INFO)
