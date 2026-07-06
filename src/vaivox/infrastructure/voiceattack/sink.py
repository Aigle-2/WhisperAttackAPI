r"""VoiceAttack command sink: send recognized text over a TCP socket (ADR-0006).

The sink dispatches the reconciled command to our C# VoiceAttack plugin and then reads a
**synchronous reply on the same connection** — one JSON line
``{"v":1,"matched":...,"resolved_command":...}`` the plugin writes right after
``Command.Exists`` (before the in-game radio call finishes), so the round-trip adds
negligible latency. The reply closes the reconciliation loop: the routing use case records
the :class:`~vaivox.domain.telemetry.model.MatchOutcome` in telemetry and stamps vocabulary
usage on a match (ADR-0004). The reply is framed and parsed by the single source of truth,
:func:`~vaivox.infrastructure.voiceattack.protocol.parse_match_outcome`; this module is pure
transport (open the socket, send, read, surface the outcome) — no parsing or learning logic.

**``await_result`` kill-switch:** reading the reply is gated by ``await_result``
(``voiceattack_await_result`` in ``settings.cfg``). With it **on** (the default on this
branch) the sink reads the reply best-effort under a short ``read_timeout`` and returns the
parsed outcome; any shortfall — timeout, EOF, garbage, non-UTF-8 — degrades to an *unknown*
match (``match=None``), never an exception. With it **off** the sink is fire-and-forget: it
never reads the reply and always reports an unknown match (zero added latency), exactly the
legacy behaviour.

**Backward compatibility:** a pre-return-channel plugin sends no reply and just closes the
socket. With ``await_result`` on, the read uses a short timeout and treats EOF / timeout / a
malformed line as an *unknown* outcome (``match=None``), so behaviour is unchanged against an
un-rebuilt plugin — the command still fires, telemetry records ``unknown``, and no usage is
stamped.

**Transport failure is not "unknown":** a command that never reached VoiceAttack (connection
refused/reset, host unreachable) is a *failed delivery*, not an unknown match — the dispatch
did not happen. The sink surfaces that as ``CommandDelivery(delivered=False)`` (still never
an exception) so the dispatcher records a non-accepted dispatch in telemetry, while keeping
the existing user-facing "Error calling VoiceAttack: …" report.

**Socket deadlines (never block the PTT flow):** the connect is bounded by an explicit
``connect_timeout`` (a firewalled or non-local ``voiceattack_host`` would otherwise block for
the OS default — ~20s on Windows); a connect-timeout breach lands in the transport-failure
branch (``delivered=False``, the command never reached VoiceAttack). The reply read is
additionally bounded by an **overall monotonic deadline** across the whole recv loop
(``read_timeout * _REPLY_DEADLINE_FACTOR``), so a peer dripping bytes — each within
the per-recv timeout but never finishing the line — cannot hold the loop open; a deadline
breach degrades exactly like a plain read timeout (``delivered=True, match=None`` — the
command *did* fire, only the reply is unknown).
"""

from __future__ import annotations

import logging
import socket
import time

from vaivox.application.ports import CommandDelivery, StatusLevel, StatusReporter
from vaivox.domain.telemetry.model import MatchOutcome
from vaivox.infrastructure.voiceattack import protocol

_LOGGER = logging.getLogger(__name__)

#: Default short read timeout (seconds) for the best-effort reply read (ADR-0006). Short by
#: design: the plugin replies right after the match decision, so a real reply lands almost
#: immediately and a missing/slow reply never adds perceptible latency to dispatch. Public:
#: the composition root reverts an invalid ``voiceattack_read_timeout`` setting to this
#: value (see :func:`vaivox.composition.resolve_voiceattack_read_timeout`).
DEFAULT_READ_TIMEOUT_SECONDS = 0.5

#: Default connect timeout (seconds). Without it, ``connect()`` uses the OS default —
#: ~20 seconds on Windows for a firewalled/non-local host — which would block the PTT flow.
#: A connect-timeout breach is a transport failure (``delivered=False``): the command never
#: reached VoiceAttack.
_DEFAULT_CONNECT_TIMEOUT_SECONDS = 2.0

#: Overall reply deadline as a multiple of ``read_timeout``: the whole recv loop in
#: :meth:`VoiceAttackCommandSink._read_reply` must finish within
#: ``read_timeout * _REPLY_DEADLINE_FACTOR`` (monotonic). The per-recv timeout alone is not
#: enough — a peer dripping one byte per just-under-``read_timeout`` would otherwise hold
#: the loop until the 64 KiB cap (hours). Deriving the deadline from ``read_timeout`` keeps
#: it proportionate in production and tiny in tests.
_REPLY_DEADLINE_FACTOR = 3.0

#: Read chunk size and an overall cap for the reply (one small JSON line); the cap guards
#: against a misbehaving peer streaming unboundedly on the response socket.
_RECV_CHUNK_BYTES = 4096
_REPLY_MAX_BYTES = 64 * 1024


class VoiceAttackCommandSink:
    """Send recognized commands to the VoiceAttack plugin over TCP and read the outcome."""

    def __init__(
        self,
        host: str,
        port: int,
        reporter: StatusReporter,
        *,
        await_result: bool = True,
        read_timeout: float = DEFAULT_READ_TIMEOUT_SECONDS,
        connect_timeout: float = _DEFAULT_CONNECT_TIMEOUT_SECONDS,
    ) -> None:
        """Configure the VoiceAttack endpoint and the best-effort reply read.

        Args:
            host: The VoiceAttack plugin host (usually localhost).
            port: The VoiceAttack plugin port.
            reporter: The user-facing status reporter port.
            await_result: The ``voiceattack_await_result`` kill-switch (ADR-0006). When
                ``True`` (the default on this branch) the sink reads the plugin's reply
                best-effort and returns the parsed :class:`MatchOutcome`. When ``False`` it
                is fire-and-forget — it never reads the reply and always returns ``None``
                (zero added latency, legacy behaviour).
            read_timeout: The short per-``recv`` timeout (seconds) for the reply, applied
                only when ``await_result`` is ``True``. The whole reply read is additionally
                bounded by ``read_timeout * _REPLY_DEADLINE_FACTOR`` overall.
            connect_timeout: The connect (and send) timeout (seconds), bounding how long a
                firewalled/unreachable host can block dispatch. A breach is a transport
                failure (``delivered=False``).
        """
        self._host = host
        self._port = port
        self._reporter = reporter
        self._await_result = await_result
        self._read_timeout = read_timeout
        self._connect_timeout = connect_timeout

    def send(self, command: str) -> CommandDelivery:
        r"""Send ``command`` to VoiceAttack and return the delivery result (ADR-0006).

        Reports success or failure to the user; surfaces whether VoiceAttack actually had a
        command for the text (the plugin return channel) so a wrong phrasing is obvious
        rather than silent. On a delivered command the match outcome is the plugin's reply,
        or ``None`` when unknown (fire-and-forget, no reply, timeout, EOF, or a malformed
        line). Every degraded reply path degrades to ``None`` via
        :func:`~vaivox.infrastructure.voiceattack.protocol.parse_match_outcome`, which never
        raises. A genuine transport failure (connection refused, reset, unreachable, or a
        connect/send timeout — before or during the send) is logged, reported, and yields
        ``delivered=False``: the command
        never fired, which the dispatcher records as a non-accepted dispatch. The error is
        never propagated and the user is never blocked.

        Args:
            command: The reconciled command text to dispatch, sent UTF-8 encoded.

        Returns:
            ``CommandDelivery(delivered=True, match=...)`` when the command reached
            VoiceAttack — ``match`` is the parsed :class:`MatchOutcome` when ``await_result``
            is enabled and the plugin sent a well-formed reply, otherwise ``None``
            ("unknown", including always when ``await_result`` is disabled).
            ``CommandDelivery(delivered=False)`` when the command could not be delivered.
        """
        reply = b""
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as client_socket:
                # Bound the connect (and the tiny sendall) explicitly: the OS default is
                # ~20s on Windows for a firewalled/non-local host, which would block the
                # PTT flow. A TimeoutError here lands in the transport-failure branch
                # below (delivered=False) — the command never reached VoiceAttack.
                client_socket.settimeout(self._connect_timeout)
                client_socket.connect((self._host, self._port))
                client_socket.sendall(command.encode())
                if self._await_result:
                    # ADR-0006: best-effort read of the plugin's reply on this same socket,
                    # before the `with` closes it. Self-contained -> never raises here.
                    reply = self._read_reply(client_socket)
        except Exception as error:
            _LOGGER.error("Error calling VoiceAttack (%s:%s): %s", self._host, self._port, error)
            self._reporter.report(f"Error calling VoiceAttack: {error}", StatusLevel.ERROR)
            return CommandDelivery(delivered=False)
        _LOGGER.info("Sent text to VoiceAttack: %s", command)
        outcome: MatchOutcome | None
        try:
            outcome = protocol.parse_match_outcome(reply)
        except Exception as error:
            # Defense in depth: ``parse_match_outcome`` is documented never to raise, but
            # a parse-layer fault of any kind (e.g. a hostile reply that slips past its
            # guards) must degrade to *unknown* parity (``match=None``) — it must never
            # crash the PTT route, and it must not be misclassified as a transport
            # failure: the command DID reach VoiceAttack, only the reply is unreadable.
            _LOGGER.warning("Could not parse VoiceAttack reply: %s; outcome unknown.", error)
            outcome = None
        self._report_outcome(command, outcome)
        return CommandDelivery(delivered=True, match=outcome)

    def _report_outcome(self, command: str, outcome: MatchOutcome | None) -> None:
        """Report what was sent and whether VoiceAttack actually had a command for it.

        ``matched`` comes from the plugin return channel (ADR-0006). Surfacing it makes an
        unrecognized command (e.g. a wrong F10 phrasing) obvious instead of silent — the
        rebuilt plugin replies, while an un-rebuilt one (or fire-and-forget) yields ``None``
        and the original "Sent text" message, preserving parity.
        """
        if outcome is None:
            self._reporter.report(f"Sent text to VoiceAttack: {command}", StatusLevel.SUCCESS)
        elif not outcome.matched:
            self._reporter.report(f"VoiceAttack has no command for: {command}", StatusLevel.WARNING)
        elif outcome.resolved_command and outcome.resolved_command != command:
            self._reporter.report(
                f"VoiceAttack matched: {command} → {outcome.resolved_command}",
                StatusLevel.SUCCESS,
            )
        else:
            self._reporter.report(f"VoiceAttack matched: {command}", StatusLevel.SUCCESS)

    def _read_reply(self, client_socket: socket.socket) -> bytes:
        r"""Read the plugin's reply line best-effort, accumulating until ``\n`` or EOF.

        Frames the reply per the wire protocol: the plugin's reply is one ``\n``-terminated
        line, but TCP may split or coalesce it, so this loops over :meth:`socket.socket.recv`
        rather than assuming a single read holds the whole line. The accumulated buffer (with
        or without the trailing newline) is handed to
        :func:`~vaivox.infrastructure.voiceattack.protocol.parse_match_outcome`, which
        tolerates a missing newline and surrounding whitespace.

        Best-effort: a read timeout or a peer that closes without sending (EOF, ``recv``
        returning ``b""``) simply ends the loop and returns whatever was accumulated so far
        (possibly empty). The parser maps empty/partial/garbage bytes to ``None``
        ("unknown"), so the caller never has to distinguish those cases here.

        **Overall deadline:** the per-``recv`` timeout alone would let a peer dripping one
        byte per just-under-``read_timeout`` hold this loop until the 64 KiB cap. The whole
        loop is therefore bounded by a monotonic deadline of
        ``read_timeout * _REPLY_DEADLINE_FACTOR``; each ``recv`` waits at most the smaller
        of ``read_timeout`` and the remaining budget. A deadline breach ends the loop like
        a plain timeout — the caller still reports a delivered command with an unknown
        match.

        Args:
            client_socket: The connected socket the command was just sent on (read on the
                same connection). Its read timeout is (re)set per ``recv`` here.

        Returns:
            The bytes read up to and including the first ``\n`` (or all bytes received before
            EOF/timeout/deadline). Empty when the peer sent nothing before closing or timing
            out.
        """
        deadline = time.monotonic() + self._read_timeout * _REPLY_DEADLINE_FACTOR
        buffer = bytearray()
        while b"\n" not in buffer and len(buffer) < _REPLY_MAX_BYTES:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                _LOGGER.debug(
                    "VoiceAttack reply exceeded the overall %ss deadline; outcome unknown.",
                    self._read_timeout * _REPLY_DEADLINE_FACTOR,
                )
                break
            client_socket.settimeout(min(self._read_timeout, remaining))
            try:
                chunk = client_socket.recv(_RECV_CHUNK_BYTES)
            except TimeoutError:
                _LOGGER.debug(
                    "VoiceAttack sent no match reply within %ss; outcome unknown.",
                    self._read_timeout,
                )
                break
            except OSError as error:
                _LOGGER.debug("Error reading VoiceAttack match reply: %s; outcome unknown.", error)
                break
            if not chunk:  # EOF: a pre-return-channel plugin closed without replying.
                break
            buffer.extend(chunk)
        # Frame to the first line: a single ``recv`` can deliver the reply line AND trailing
        # bytes together, so hand the parser only the first ``\n``-terminated line — trailing
        # data never degrades a valid reply to ``None`` (matches v1's first-line semantics).
        framed = bytes(buffer)
        newline_index = framed.find(b"\n")
        return framed if newline_index == -1 else framed[: newline_index + 1]
