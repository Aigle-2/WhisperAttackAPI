"""Unit tests for the VoiceAttack command sink return channel (ADR-0006).

The sink is **pure transport**: it opens the socket, sends the command, reads the plugin's
reply (when ``await_result`` is on), and **surfaces the outcome to the user**. Parsing is
delegated to :func:`~vaivox.infrastructure.voiceattack.protocol.parse_match_outcome` (the
single source of truth, exercised against the golden vectors in
``tests/unit/test_match_protocol.py``), so these tests focus on the adapter end to end over a
real one-shot localhost TCP server plus the **v1 UI surfacing** the merged sink must keep:
"VoiceAttack matched: …", "VoiceAttack has no command for: …", and the legacy
"Sent text to VoiceAttack: …".

The decisive property is **backward compatibility**: anything but a well-formed reply
(EOF, garbage, timeout, fire-and-forget) degrades to an *unknown* match (``match=None``)
without raising, so an un-rebuilt plugin behaves exactly as before. A transport failure
(connection refused) is different: the command never fired, so the sink returns
``delivered=False`` (Task 04) while still reporting the error to the user.

Task 08 adds the socket deadlines: an explicit connect timeout (a breach is a transport
failure, ``delivered=False``) and an overall monotonic deadline over the reply recv loop
(a slow-drip peer cannot hold the loop open; a breach degrades to ``delivered=True,
match=None`` like a plain timeout).
"""

from __future__ import annotations

import socket
import threading
import time
from contextlib import suppress

from vaivox.application.ports import CommandDelivery, StatusLevel
from vaivox.domain.telemetry.model import MatchOutcome
from vaivox.infrastructure.voiceattack import protocol
from vaivox.infrastructure.voiceattack.sink import VoiceAttackCommandSink


class FakeReporter:
    def __init__(self):
        self.lines = []

    def report(self, message, level=StatusLevel.INFO):
        self.lines.append((message, level))

    def levels(self):
        return [level for _message, level in self.lines]

    def messages(self):
        return [message for message, _level in self.lines]


class _OneShotServer:
    """Accept one connection, capture the command, then respond via ``handler``.

    Runs the accept loop on a daemon thread so the sink under test drives the client side
    synchronously. ``handler(conn, received_bytes)`` decides the reply (or lack of one).
    """

    def __init__(self, handler):
        self._handler = handler
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(1)
        self.host, self.port = self._sock.getsockname()
        self.received = None
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        try:
            conn, _ = self._sock.accept()
            with conn:
                self.received = conn.recv(4096)
                self._handler(conn, self.received)
        except OSError:
            pass

    def close(self):
        # Join the serve thread BEFORE closing the listener: the sink's connect() can
        # complete via the kernel backlog before accept() runs, so closing the listener
        # first would abort a connection the handler never saw (a real observed flake —
        # ``received`` stayed None). The thread exits after handling its one connection,
        # so the join makes the handoff deterministic; the timeout only guards a test
        # where no client ever connected.
        self._thread.join(timeout=2)
        self._sock.close()


# -- adapter over a real socket ------------------------------------------------------


def test_send_returns_parsed_outcome_and_reports_success():
    # The fake plugin emits the contract bytes via build_reply so it matches the parser.
    def handler(conn, _received):
        conn.sendall(protocol.build_reply(True, "go"))

    server = _OneShotServer(handler)
    reporter = FakeReporter()
    sink = VoiceAttackCommandSink(server.host, server.port, reporter)
    try:
        outcome = sink.send("go")
    finally:
        server.close()

    assert outcome == CommandDelivery(
        delivered=True, match=MatchOutcome(matched=True, resolved_command="go")
    )
    assert server.received == b"go"  # the command actually reached the plugin
    assert StatusLevel.SUCCESS in reporter.levels()  # existing status reporting preserved


def test_send_surfaces_resolved_command_when_it_differs():
    # v1 UI surfacing: "VoiceAttack matched: <spoken> → <resolved>" when the plugin
    # resolved a different command than the one we sent.
    def handler(conn, _received):
        conn.sendall(protocol.build_reply(True, "Kobuleti tower"))

    server = _OneShotServer(handler)
    reporter = FakeReporter()
    sink = VoiceAttackCommandSink(server.host, server.port, reporter)
    try:
        outcome = sink.send("kobuleti")
    finally:
        server.close()

    assert outcome == CommandDelivery(
        delivered=True, match=MatchOutcome(matched=True, resolved_command="Kobuleti tower")
    )
    assert StatusLevel.SUCCESS in reporter.levels()
    assert any(
        "VoiceAttack matched: kobuleti → Kobuleti tower" in message
        for message in reporter.messages()
    )


def test_send_with_tiny_valid_read_timeout_keeps_the_return_channel_functional():
    # Task 4 (settings guard): a tiny but strictly positive read_timeout is VALID — the
    # composition only reverts <= 0 / non-finite values. The prompt reply from the plugin
    # (sent right after the match decision) must still be read and parsed within it, so
    # calibrating the timeout down never silently disables the return channel.
    def handler(conn, _received):
        conn.sendall(protocol.build_reply(True, "go"))

    server = _OneShotServer(handler)
    reporter = FakeReporter()
    sink = VoiceAttackCommandSink(server.host, server.port, reporter, read_timeout=0.05)
    try:
        outcome = sink.send("go")
    finally:
        server.close()

    assert outcome == CommandDelivery(
        delivered=True, match=MatchOutcome(matched=True, resolved_command="go")
    )
    assert any("VoiceAttack matched: go" in message for message in reporter.messages())


def test_send_against_plugin_that_closes_without_replying_is_unknown():
    # A pre-return-channel plugin reads the command and closes -> EOF -> unknown (parity).
    server = _OneShotServer(lambda conn, received: None)
    reporter = FakeReporter()
    sink = VoiceAttackCommandSink(server.host, server.port, reporter)
    try:
        outcome = sink.send("go")
    finally:
        server.close()

    assert outcome == CommandDelivery(delivered=True, match=None)  # delivered, match unknown
    assert StatusLevel.SUCCESS in reporter.levels()  # still reported as sent
    assert StatusLevel.ERROR not in reporter.levels()  # EOF is not an error
    assert any("Sent text to VoiceAttack: go" in message for message in reporter.messages())


def test_send_reports_a_warning_when_voiceattack_has_no_matching_command():
    def handler(conn, _received):
        conn.sendall(protocol.build_reply(False, None))

    server = _OneShotServer(handler)
    reporter = FakeReporter()
    sink = VoiceAttackCommandSink(server.host, server.port, reporter)
    try:
        outcome = sink.send("Action Lion")
    finally:
        server.close()

    assert outcome == CommandDelivery(
        delivered=True, match=MatchOutcome(matched=False, resolved_command=None)
    )
    # The unrecognized command is surfaced (was silent before), so a wrong phrasing is obvious.
    assert StatusLevel.WARNING in reporter.levels()
    assert any(
        "VoiceAttack has no command for: Action Lion" in message for message in reporter.messages()
    )


def test_send_with_malformed_reply_is_unknown():
    server = _OneShotServer(lambda conn, received: conn.sendall(b"garbage\n"))
    reporter = FakeReporter()
    sink = VoiceAttackCommandSink(server.host, server.port, reporter)
    try:
        outcome = sink.send("go")
    finally:
        server.close()

    assert outcome == CommandDelivery(delivered=True, match=None)
    assert StatusLevel.SUCCESS in reporter.levels()


def test_send_with_pathologically_nested_reply_is_unknown():
    # E1-bis: a hostile deep-nested JSON reply makes json.loads raise RecursionError
    # (not JSONDecodeError). It must degrade to unknown parity like any other malformed
    # reply — never escape send() and crash the PTT route for the utterance.
    def handler(conn, _received):
        conn.sendall(b"[" * 20000 + b"\n")

    server = _OneShotServer(handler)
    reporter = FakeReporter()
    sink = VoiceAttackCommandSink(server.host, server.port, reporter)
    try:
        outcome = sink.send("go")
    finally:
        server.close()

    assert outcome == CommandDelivery(delivered=True, match=None)
    assert StatusLevel.SUCCESS in reporter.levels()  # delivered, reply just unreadable
    assert StatusLevel.ERROR not in reporter.levels()  # a parse fault is not transport


def test_send_parse_layer_fault_degrades_to_unknown_not_transport_failure(monkeypatch):
    # E1-bis defense in depth: even if a reply slips past parse_match_outcome's guards
    # and the parse layer RAISES, the sink must contain it — the command DID reach
    # VoiceAttack, so the result is delivered=True with an unknown match, never an
    # exception and never a misclassified delivered=False.
    def handler(conn, _received):
        conn.sendall(protocol.build_reply(True, "go"))

    def _exploding_parse(_data):
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(
        "vaivox.infrastructure.voiceattack.sink.protocol.parse_match_outcome",
        _exploding_parse,
    )
    server = _OneShotServer(handler)
    reporter = FakeReporter()
    sink = VoiceAttackCommandSink(server.host, server.port, reporter)
    try:
        outcome = sink.send("go")
    finally:
        server.close()

    assert outcome == CommandDelivery(delivered=True, match=None)
    assert server.received == b"go"
    assert StatusLevel.SUCCESS in reporter.levels()
    assert StatusLevel.ERROR not in reporter.levels()


def test_send_times_out_when_plugin_never_replies():
    release = threading.Event()

    def handler(conn, _received):
        release.wait(timeout=2)  # hold the connection open without replying

    server = _OneShotServer(handler)
    reporter = FakeReporter()
    sink = VoiceAttackCommandSink(server.host, server.port, reporter, read_timeout=0.05)
    try:
        outcome = sink.send("go")
        assert outcome == CommandDelivery(delivered=True, match=None)
        assert StatusLevel.SUCCESS in reporter.levels()
    finally:
        release.set()
        server.close()


def test_send_slow_drip_reply_is_cut_off_by_the_overall_deadline():
    # Task 08: a peer dripping bytes — each within the per-recv timeout, never a newline —
    # must NOT hold the reply loop open (per-recv timeout alone would read up to 64 KiB).
    # The overall monotonic deadline (read_timeout * 3) cuts the loop; the command DID fire,
    # so this degrades exactly like a plain timeout: delivered=True, match=None.
    def handler(conn, _received):
        with suppress(OSError):  # the sink closes its socket at the deadline; harmless
            for _ in range(100):  # ~3s of dripping if never cut off (test asserts < 2s)
                conn.sendall(b"x")
                time.sleep(0.03)

    server = _OneShotServer(handler)
    reporter = FakeReporter()
    # read_timeout=0.15 -> overall deadline 0.45s; each 0.03s drip is well inside the
    # per-recv timeout, so only the deadline can end the loop.
    sink = VoiceAttackCommandSink(server.host, server.port, reporter, read_timeout=0.15)
    try:
        started = time.monotonic()
        outcome = sink.send("go")
        elapsed = time.monotonic() - started
    finally:
        server.close()

    assert outcome == CommandDelivery(delivered=True, match=None)  # degraded reply, not error
    assert elapsed < 2.0  # bounded: without the deadline the drip would run ~3s (or 64 KiB)
    assert StatusLevel.SUCCESS in reporter.levels()
    assert StatusLevel.ERROR not in reporter.levels()


def test_send_connect_timeout_yields_undelivered(monkeypatch):
    # Task 08: a firewalled/non-local host makes connect() hang until the OS timeout
    # (~20s on Windows); the sink must set its own connect timeout and treat a breach as a
    # TRANSPORT failure (delivered=False — the command never reached VoiceAttack), not a
    # degraded reply. A real connect timeout is not deterministically reproducible on
    # Windows (it needs a non-routable address or a saturated accept backlog, both
    # environment-dependent and slow), so a fake socket raising TimeoutError from connect()
    # pins the branch: socket.timeout is a TimeoutError/OSError subclass, and it must land
    # in send()'s transport except-branch, not be swallowed like a recv timeout.
    timeouts_set = []

    class _ConnectTimeoutSocket:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        def settimeout(self, value):
            timeouts_set.append(value)

        def connect(self, address):
            raise TimeoutError("timed out")

    monkeypatch.setattr(
        "vaivox.infrastructure.voiceattack.sink.socket.socket", _ConnectTimeoutSocket
    )
    reporter = FakeReporter()
    sink = VoiceAttackCommandSink("10.255.255.1", 55555, reporter, connect_timeout=0.05)

    outcome = sink.send("go")

    assert outcome == CommandDelivery(delivered=False, match=None)  # transport, not unknown
    assert timeouts_set == [0.05]  # the connect timeout WAS applied before connect()
    assert StatusLevel.ERROR in reporter.levels()
    assert any("Error calling VoiceAttack" in message for message in reporter.messages())


def test_send_fire_and_forget_does_not_read_reply_and_reports_success():
    # await_result=False: the plugin would reply "matched", but the sink must NOT read it,
    # must report an unknown match, and must still report success (legacy behaviour,
    # zero added latency).
    def handler(conn, _received):
        conn.sendall(protocol.build_reply(True, "go"))

    server = _OneShotServer(handler)
    reporter = FakeReporter()
    sink = VoiceAttackCommandSink(server.host, server.port, reporter, await_result=False)
    try:
        outcome = sink.send("go")
    finally:
        server.close()

    assert outcome == CommandDelivery(delivered=True, match=None)
    assert server.received == b"go"  # the command was still sent
    assert StatusLevel.SUCCESS in reporter.levels()
    assert StatusLevel.ERROR not in reporter.levels()


def test_send_reports_error_and_returns_undelivered_when_unreachable():
    # Bind then immediately release the port so the connect is refused (the failure path).
    # Task 04: transport failure is NOT an unknown match — the command never fired, so the
    # sink must say so (delivered=False) while keeping the user-facing error report.
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    _host, port = probe.getsockname()
    probe.close()

    reporter = FakeReporter()
    outcome = VoiceAttackCommandSink("127.0.0.1", port, reporter).send("go")

    assert outcome == CommandDelivery(delivered=False, match=None)
    assert StatusLevel.ERROR in reporter.levels()
    assert any("Error calling VoiceAttack" in message for message in reporter.messages())
