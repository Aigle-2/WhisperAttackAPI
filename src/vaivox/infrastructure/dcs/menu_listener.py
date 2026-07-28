"""Receive fresh DCS F10 menu snapshots from the VAIVOX panel hook (ADR-0012).

``ActionIndex`` values are process- and menu-generation-specific. This listener therefore
starts empty on every VAIVOX run and exposes a dispatchable map only after a protocol-v2
snapshot arrives from the currently running DCS process. A disk mirror is retained for
diagnostics, never restored for dispatch.

The hook sends a cumulative entry list after every menu mutation and periodically re-sends
the settled snapshot at the same revision. The heartbeat lets a VAIVOX process started after
DCS establish a fresh live handshake; an already-synchronized listener ignores the duplicate
revision without invalidating its handles. The listener debounces changed snapshots and
commits only the settled menu. Duplicate labels on distinct menu paths are omitted from the
label-only dispatch map so speech resolution fails closed rather than choosing arbitrarily.

The heartbeat doubles as a liveness signal: when no valid hook datagram arrives for longer
than :data:`MENU_STALE_AFTER_SECONDS` the listener invalidates the settled map (same effect
as a session change), warns that the DCS menu link is lost, and waits for the next snapshot.
Because invalidation resets the session/revision floor, a resumed heartbeat at the same
session and revision re-establishes the map without a DCS restart.

A snapshot larger than one UDP datagram cannot be delivered at all, so a v9 hook sends a
small **overflow marker** (``kind: "overflow"``) instead of a truncated snapshot. The
listener treats the marker as a menu mutation whose content never arrived: it invalidates
the settled map (fail closed — the old handles are stale) and warns once per revision
("mission menu too large"), while still stamping liveness so the heartbeat TTL does not
fire on top. An older hook simply never sends the marker.

A v11 hook that cannot find VAICOM's ``vaicom.init.start`` seam within its bounded retry
window sends a ``kind: "scanner_unavailable"`` marker instead of dying silently; the
listener reports it once per hook session ("DCS hook scanner inactive") without touching
dispatch state or liveness.

The TTL itself is only as alive as the receive loop, so the loop fails closed too: any
unexpected error — a socket failure *or* an exception escaping datagram handling or the
staleness evaluation — kills the loop **and** invalidates the settled map immediately
(same effects as a TTL expiry), reporting once through ``on_error``. Staleness is also
evaluated on the datagram-received path — not just the silent receive tick — so a flood
of invalid datagrams (which never stamp liveness) cannot starve the TTL. Malformed
datagrams (including pathologically deep-nested JSON, which raises ``RecursionError``
rather than ``JSONDecodeError``) are classified as invalid and ignored without killing
the loop; only an error the listener cannot classify is terminal. Listener death is
terminal but noisy and fail-closed: no re-bind is attempted; restarting VAIVOX
re-establishes the link.
"""

from __future__ import annotations

import contextlib
import json
import logging
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from vaivox.domain.commands.model import MissionMenuEntry

_LOGGER = logging.getLogger(__name__)

#: VAIVOX-owned port the DCS hook broadcasts the live F10 menu to. Distinct from VAICOM's
#: 33491/33492 so VAIVOX never contends for a VAICOM-bound socket.
DEFAULT_MENU_PORT = 33493

#: Current hook/listener wire protocol. Older, unstamped snapshots are unsafe for dispatch.
MENU_PROTOCOL_VERSION = 2

#: Message type tag the hook stamps, so an unrelated datagram on the port is ignored.
_MESSAGE_TYPE = "vaivox.f10menu"

#: Interval at which the hook re-sends the settled snapshot (protocol-v7 heartbeat).
HEARTBEAT_INTERVAL_SECONDS = 5.0

#: Heartbeat silence beyond this invalidates the settled map (~2.5x the heartbeat interval),
#: so a DCS exit/crash cannot leave dispatchable handles pointing into the void.
MENU_STALE_AFTER_SECONDS = 2.5 * HEARTBEAT_INTERVAL_SECONDS

#: Receive timeout giving the blocking loop a periodic tick to evaluate staleness.
_RECV_TICK_SECONDS = 1.0

#: Status message prefix reported when heartbeat silence invalidates the map.
_LINK_LOST_MESSAGE = "DCS menu link lost"

#: Status message prefix reported when the hook signals an undeliverable oversized menu.
_MENU_OVERFLOW_MESSAGE = "DCS mission menu too large"

#: ``kind`` tag stamped on the hook's overflow marker datagram (never a snapshot).
_OVERFLOW_KIND = "overflow"

#: ``kind`` tag stamped when the v11 hook gave up waiting for VAICOM's scanner seam.
_SCANNER_UNAVAILABLE_KIND = "scanner_unavailable"

#: Status message reported when the hook says its menu scanner could not be installed.
_SCANNER_UNAVAILABLE_MESSAGE = (
    "DCS hook scanner inactive — VAICOM not detected; "
    "F10 menu snapshots will not arrive this DCS run"
)

#: Error prefixes cleared automatically once a live snapshot commits again.
_TRANSIENT_ERROR_PREFIXES = (
    _LINK_LOST_MESSAGE,
    _MENU_OVERFLOW_MESSAGE,
    _SCANNER_UNAVAILABLE_MESSAGE,
)

_RECV_BUFFER_BYTES = 64 * 1024
_MENU_FILE = "f10_menu.json"


@dataclass(frozen=True)
class MissionMenuHealth:
    """Observable listener and live-snapshot state for diagnostics."""

    listener_bound: bool
    runtime_confirmed: bool
    session_id: str | None
    revision: int | None
    current_aircraft: str | None
    command_count: int
    ambiguous_labels: tuple[str, ...]
    last_update_unix: float | None
    error: str | None


@dataclass(frozen=True)
class _OverflowMarker:
    """Hook notice that the current menu snapshot exceeds one UDP datagram (v9 hook)."""

    session_id: str
    revision: int
    payload_bytes: int
    entry_count: int


@dataclass(frozen=True)
class _MenuSnapshot:
    """One validated, path-aware hook snapshot ready for debounce/commit."""

    session_id: str
    revision: int
    phase: str
    current_aircraft: str | None
    entries: tuple[MissionMenuEntry, ...]
    ambiguous_labels: tuple[str, ...]

    @property
    def menu(self) -> dict[str, int]:
        """Compatibility label map, excluding path-ambiguous labels."""
        ambiguous = {label.casefold() for label in self.ambiguous_labels}
        return {
            entry.label: entry.action_index
            for entry in self.entries
            if entry.label.casefold() not in ambiguous
        }


class MissionMenuListener:
    """Keep the latest current-session F10 label-to-``ActionIndex`` map."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = DEFAULT_MENU_PORT,
        persist_path: Path | None = None,
        on_update: Callable[[int], None] | None = None,
        on_error: Callable[[str], None] | None = None,
        debounce_seconds: float = 0.4,
        stale_after_seconds: float = MENU_STALE_AFTER_SECONDS,
    ) -> None:
        """Configure the receiver without restoring any stale dispatch state.

        Args:
            host: Loopback host to bind.
            port: UDP port the DCS hook broadcasts to.
            persist_path: Optional diagnostic mirror of the last live snapshot. It is never
                restored because ``ActionIndex`` values cannot cross DCS sessions safely.
            on_update: Optional callback invoked with the settled, unambiguous command count.
            on_error: Optional callback invoked when the listener cannot bind, when
                heartbeat silence invalidates the settled map, when the hook reports an
                oversized (undeliverable) menu snapshot, or when the receive loop dies
                on an unexpected error — a socket failure or an exception escaping
                datagram handling (terminal, fail-closed).
            debounce_seconds: Quiet window before a cumulative snapshot becomes authoritative.
            stale_after_seconds: Heartbeat silence beyond which the settled map is invalidated.
        """
        self._host = host
        self._port = port
        self._persist_path = persist_path
        self._on_update = on_update
        self._on_error = on_error
        self._debounce_seconds = debounce_seconds
        self._stale_after_seconds = stale_after_seconds
        self._menu: dict[str, int] = {}
        self._entries: tuple[MissionMenuEntry, ...] = ()
        self._ambiguous_labels: tuple[str, ...] = ()
        self._session_id: str | None = None
        self._revision: int | None = None
        self._current_aircraft: str | None = None
        self._last_update_unix: float | None = None
        self._last_datagram_monotonic: float | None = None
        self._listener_bound = False
        self._error: str | None = None
        self._overflow_warned: tuple[str, int] | None = None
        self._scanner_unavailable_warned: str | None = None
        self._pending: _MenuSnapshot | None = None
        self._lock = threading.Lock()
        # The diagnostic mirror is written from the receive thread (immediate commits)
        # AND the debounce Timer thread; a dedicated lock keeps file I/O off the main
        # state lock while preventing two writers from tearing the file.
        self._persist_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._socket: socket.socket | None = None
        self._commit_timer: threading.Timer | None = None
        self._running = False

    def get_menu(self) -> dict[str, int]:
        """Return the settled current-session map, excluding ambiguous labels."""
        with self._lock:
            return dict(self._menu)

    def get_entries(self) -> tuple[MissionMenuEntry, ...]:
        """Return every settled path-aware entry, including duplicate labels."""
        with self._lock:
            return self._entries

    def get_health(self) -> MissionMenuHealth:
        """Return an immutable snapshot of listener and runtime-handshake state."""
        with self._lock:
            return MissionMenuHealth(
                listener_bound=self._listener_bound,
                runtime_confirmed=self._session_id is not None,
                session_id=self._session_id,
                revision=self._revision,
                current_aircraft=self._current_aircraft,
                command_count=len(self._entries),
                ambiguous_labels=self._ambiguous_labels,
                last_update_unix=self._last_update_unix,
                error=self._error,
            )

    def start(self) -> None:
        """Start the background receive loop on a daemon thread (idempotent)."""
        if self._thread is not None:
            return
        self._running = True
        self._thread = threading.Thread(
            target=self._serve, name="vaivox-f10-menu-listener", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        """Stop the receive loop, cancel a pending commit, and release the socket."""
        self._running = False
        if self._commit_timer is not None:
            self._commit_timer.cancel()
        if self._socket is not None:
            with contextlib.suppress(OSError):
                self._socket.close()

    def _serve(self) -> None:
        """Bind the UDP port and dispatch each datagram; degrade cleanly on failure."""
        try:
            self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self._socket.bind((self._host, self._port))
            # A finite receive timeout turns the blocking loop into a periodic tick so
            # heartbeat silence is detected even though no datagram ever arrives.
            self._socket.settimeout(_RECV_TICK_SECONDS)
        except OSError as error:
            message = f"F10 menu listener could not bind {self._host}:{self._port} ({error})"
            with self._lock:
                self._error = message
                self._listener_bound = False
            _LOGGER.warning("%s; live index disabled.", message)
            self._emit_error(message)
            return
        with self._lock:
            self._listener_bound = True
            self._error = None
        _LOGGER.info("F10 menu listener bound %s:%s", self._host, self._port)
        while self._running:
            data: bytes | None
            try:
                data, _addr = self._socket.recvfrom(_RECV_BUFFER_BYTES)
            except TimeoutError:  # socket.timeout: no datagram this tick, evaluate staleness
                data = None
            except OSError as error:
                # ``stop()`` flips ``_running`` before closing the socket, so an OSError
                # while still running is an unexpected loop death, not a requested stop.
                if self._running:
                    self._fail_listener(error)
                break
            try:
                if data is not None:
                    self._handle_datagram(data)
                # A datagram flood faster than the receive tick (e.g. invalid payloads that
                # never stamp liveness) must not starve the TTL, so staleness is evaluated
                # on the receive path too, not only on the silent timeout tick.
                self._check_staleness()
            except Exception as error:
                # The port is unauthenticated, so a datagram can trigger a fault no handler
                # anticipated. Letting it escape would kill the loop with the settled map
                # still dispatchable (the TTL can never fire again, health still reports
                # the listener bound) — silent wrong dispatch after the next mission load.
                # Route it to the same fail-closed invalidation as an unexpected socket
                # error: known-malformed datagrams are ignored upstream (`_decode_record`
                # returns ``None``), so anything landing here is unclassifiable and
                # therefore terminal.
                self._fail_listener(error)
                break
        with self._lock:
            self._listener_bound = False

    def _fail_listener(self, error: BaseException) -> None:
        """Fail closed when the receive loop dies on an unexpected error.

        Covers both an unexpected socket error and an exception escaping datagram
        handling or the staleness evaluation. A dead loop can no longer observe
        heartbeats, so the staleness TTL would never fire again — keeping the settled
        map dispatchable would leave stale handles live forever, exactly the misfire
        class the TTL exists to prevent. The map is therefore invalidated immediately
        (same effects as a TTL expiry: handles cleared, overlay emptied) and
        ``on_error`` is notified once. The death is terminal but noisy: no re-bind is
        attempted; restarting VAIVOX re-establishes the live menu link.

        Args:
            error: The error that killed the receive loop.
        """
        message = (
            f"F10 menu listener stopped unexpectedly ({error}); "
            "F10 index cleared — restart VAIVOX to restore the live DCS menu link"
        )
        with self._lock:
            self._listener_bound = False
            self._menu = {}
            self._entries = ()
            self._ambiguous_labels = ()
            self._session_id = None
            self._revision = None
            self._current_aircraft = None
            self._pending = None
            self._overflow_warned = None
            self._error = message
        if self._commit_timer is not None:
            self._commit_timer.cancel()
        _LOGGER.warning("%s", message)
        self._emit_error(message)
        self._emit_notify(0)

    def _handle_datagram(self, data: bytes) -> None:
        """Invalidate stale handles, then stage or immediately commit a snapshot."""
        record = _decode_record(data)
        if record is None:
            return
        scanner_session = _parse_scanner_unavailable(record)
        if scanner_session is not None:
            self._handle_scanner_unavailable(scanner_session)
            return
        marker = _parse_overflow_marker(record)
        if marker is not None:
            self._handle_overflow(marker)
            return
        snapshot = _parse_snapshot(record)
        if snapshot is None:
            return
        immediate = snapshot.phase in {"loaded", "reset"}
        with self._lock:
            session_changed = snapshot.session_id != self._session_id
            current_revision = self._revision if snapshot.session_id == self._session_id else None
            pending_revision = (
                self._pending.revision
                if self._pending is not None and self._pending.session_id == snapshot.session_id
                else None
            )
            newest = max(
                revision
                for revision in (current_revision, pending_revision, -1)
                if revision is not None
            )
            if snapshot.revision < newest:
                # Rejected by the revision floor WITHOUT stamping liveness: a colliding
                # session id from a NEW DCS process restarts revision at 1, and refreshing
                # the TTL here would keep the previous process's ActionIndex map
                # dispatchable forever. Left unstamped, the TTL expires, the invalidation
                # resets the floor, and the next snapshot re-establishes the map.
                return
            if snapshot.revision == newest:
                # A duplicate-revision re-send of the settled/pending snapshot — same
                # session by construction (a different session yields ``newest == -1``,
                # below any valid revision). Ignored for state, but the protocol-v7
                # heartbeat proves the DCS link is alive.
                self._last_datagram_monotonic = time.monotonic()
                return
            # Accepted: a newer same-session revision, or a genuinely new session that
            # reset the floor. Only an accepted datagram proves the DCS link is alive.
            self._last_datagram_monotonic = time.monotonic()
            # Any menu mutation invalidates the previously committed handles immediately.
            # The cumulative replacement becomes dispatchable only after its build settles.
            self._menu = {}
            self._entries = ()
            self._ambiguous_labels = ()
            if session_changed:
                self._revision = None
                self._current_aircraft = None
            self._session_id = snapshot.session_id
            if immediate:
                self._pending = None
                self._entries = snapshot.entries
                self._menu = snapshot.menu
                self._ambiguous_labels = snapshot.ambiguous_labels
                self._revision = snapshot.revision
                self._current_aircraft = snapshot.current_aircraft
                self._last_update_unix = time.time()
                # A committed snapshot supersedes any earlier overflow condition; keeping
                # the warned key would let a replayed stale marker match it later.
                self._overflow_warned = None
                self._clear_transient_error_locked()
                received_at = self._last_update_unix
            else:
                self._pending = snapshot
                received_at = None
        if immediate:
            if self._commit_timer is not None:
                self._commit_timer.cancel()
            assert received_at is not None
            self._persist(snapshot, received_at)
            self._emit_notify(len(snapshot.entries))
            return
        self._schedule_commit(snapshot.session_id, snapshot.revision)

    def _handle_overflow(self, marker: _OverflowMarker) -> None:
        """Fail closed on an oversized menu: invalidate handles and warn once per revision.

        The marker proves the hook is alive (liveness is stamped so the heartbeat TTL does
        not also fire) but reports a menu mutation whose content could not be delivered.
        A marker older than the committed **or pending** revision earns no liveness credit
        and never regresses state: like a stale snapshot, it may come from a colliding
        restarted DCS session (or arrive reordered behind a newer pending snapshot), so it
        must neither keep the TTL from expiring nor discard the newer snapshot already
        debouncing toward commit. The staleness check runs **before** the warned-key
        dedup, so a replayed marker matching a previously warned revision cannot sneak
        liveness past the floor.
        Per the ADR-0012 contract, every incoming mutation invalidates the old map
        immediately — keeping stale handles dispatchable after a known menu change would
        let speech fire the wrong action. The hook re-sends the marker with each 5s
        heartbeat, so the warning is deduplicated per session/revision; a later fitting
        snapshot (higher revision) recovers and clears the warning.

        Args:
            marker: The parsed overflow marker datagram.
        """
        with self._lock:
            committed_revision = self._revision if marker.session_id == self._session_id else None
            pending_revision = (
                self._pending.revision
                if self._pending is not None and self._pending.session_id == marker.session_id
                else None
            )
            floor = max(
                (
                    revision
                    for revision in (committed_revision, pending_revision)
                    if revision is not None
                ),
                default=None,
            )
            if floor is not None and marker.revision < floor:
                # Stale or reordered marker: older than the settled map or the newer
                # pending snapshot. No liveness credit, no state regression.
                return
            key = (marker.session_id, marker.revision)
            if key == self._overflow_warned:
                self._last_datagram_monotonic = time.monotonic()
                return  # the 5s heartbeat re-send of the same oversized revision
            self._last_datagram_monotonic = time.monotonic()
            self._overflow_warned = key
            self._menu = {}
            self._entries = ()
            self._ambiguous_labels = ()
            self._pending = None
            self._session_id = marker.session_id
            self._revision = marker.revision
            self._current_aircraft = None
            message = (
                f"{_MENU_OVERFLOW_MESSAGE}: snapshot of {marker.payload_bytes} bytes / "
                f"{marker.entry_count} entries exceeds one UDP datagram; "
                "F10 index cleared until the menu shrinks"
            )
            self._error = message
        if self._commit_timer is not None:
            self._commit_timer.cancel()
        _LOGGER.warning("%s", message)
        self._emit_error(message)
        self._emit_notify(0)

    def _handle_scanner_unavailable(self, session_id: str) -> None:
        """Warn once when the v11 hook reports its menu scanner never installed.

        The hook loads and publishes, but without VAICOM's ``vaicom.init.start`` seam it
        never registers the GUI scan callback — no snapshot or heartbeat will ever arrive
        for this DCS run. The marker exists so that dead link is loud instead of silent.
        It is diagnostic only: it never stamps liveness (there is no map to keep alive)
        and never mutates dispatch state, so fail-closed semantics are untouched.

        Args:
            session_id: The hook session that reported the inactive scanner.
        """
        with self._lock:
            if session_id == self._scanner_unavailable_warned:
                return
            self._scanner_unavailable_warned = session_id
            message = _SCANNER_UNAVAILABLE_MESSAGE
            if self._error is None or self._error.startswith(_TRANSIENT_ERROR_PREFIXES):
                self._error = message
        _LOGGER.warning("%s", message)
        self._emit_error(message)

    def _schedule_commit(self, session_id: str, revision: int) -> None:
        """Commit only after the hook's per-item datagrams have gone quiet."""
        if self._commit_timer is not None:
            self._commit_timer.cancel()
        if self._debounce_seconds <= 0:
            self._commit_pending(session_id, revision)
            return
        self._commit_timer = threading.Timer(
            self._debounce_seconds,
            self._commit_pending,
            (session_id, revision),
        )
        self._commit_timer.daemon = True
        self._commit_timer.start()

    def _commit_pending(
        self,
        expected_session: str | None = None,
        expected_revision: int | None = None,
    ) -> None:
        """Atomically expose and persist the latest settled snapshot."""
        with self._lock:
            snapshot = self._pending
            if snapshot is None:
                return
            if expected_session is not None and snapshot.session_id != expected_session:
                return
            if expected_revision is not None and snapshot.revision != expected_revision:
                return
            self._pending = None
            self._entries = snapshot.entries
            self._menu = dict(snapshot.menu)
            self._ambiguous_labels = snapshot.ambiguous_labels
            self._session_id = snapshot.session_id
            self._revision = snapshot.revision
            self._current_aircraft = snapshot.current_aircraft
            self._last_update_unix = time.time()
            # A committed snapshot supersedes any earlier overflow condition; keeping
            # the warned key would let a replayed stale marker match it later.
            self._overflow_warned = None
            self._clear_transient_error_locked()
            received_at = self._last_update_unix
        self._persist(snapshot, received_at)
        self._emit_notify(len(snapshot.entries))

    def _clear_transient_error_locked(self) -> None:
        """Drop a staleness or overflow warning once a live snapshot commits again.

        Prefix-scoped so a bind failure is never masked by a later commit.
        """
        if self._error is not None and self._error.startswith(_TRANSIENT_ERROR_PREFIXES):
            self._error = None

    def _check_staleness(self, now: float | None = None) -> None:
        """Invalidate the settled map when hook heartbeats stop (DCS exit or crash).

        Reuses the session-change invalidation semantics: handles, session, revision, and
        ``current_aircraft`` are all cleared, so a resumed heartbeat — even at the same
        session and revision (protocol-v7 re-send) — passes the revision floor and
        re-establishes the map.

        Args:
            now: Monotonic timestamp to evaluate against; defaults to ``time.monotonic()``.
                Injectable for deterministic tests.
        """
        tick = time.monotonic() if now is None else now
        with self._lock:
            if self._session_id is None:
                return
            last = self._last_datagram_monotonic
            if last is None or tick - last <= self._stale_after_seconds:
                return
            message = (
                f"{_LINK_LOST_MESSAGE}: no hook datagram for over "
                f"{self._stale_after_seconds:.0f}s; F10 index cleared until DCS resumes"
            )
            self._menu = {}
            self._entries = ()
            self._ambiguous_labels = ()
            self._session_id = None
            self._revision = None
            self._current_aircraft = None
            self._pending = None
            self._overflow_warned = None
            self._error = message
        if self._commit_timer is not None:
            self._commit_timer.cancel()
        _LOGGER.warning("%s", message)
        self._emit_error(message)
        self._emit_notify(0)

    def _emit_notify(self, count: int) -> None:
        """Invoke the update callback, guarding against a faulty consumer."""
        if self._on_update is None:
            return
        try:
            self._on_update(count)
        except Exception as error:  # a UI callback fault must not kill the listener
            _LOGGER.debug("F10 menu on_update callback failed: %s", error)

    def _emit_error(self, message: str) -> None:
        """Invoke the bind-error callback without letting UI code kill the listener."""
        if self._on_error is None:
            return
        try:
            self._on_error(message)
        except Exception as error:
            _LOGGER.debug("F10 menu on_error callback failed: %s", error)

    def _persist(self, snapshot: _MenuSnapshot, received_at: float) -> None:
        """Mirror live state for diagnostics; the file is deliberately never restored."""
        if self._persist_path is None:
            return
        record = {
            "protocol": MENU_PROTOCOL_VERSION,
            "session": snapshot.session_id,
            "revision": snapshot.revision,
            "phase": snapshot.phase,
            "aircraft": snapshot.current_aircraft,
            "received_at": received_at,
            "menu": snapshot.menu,
            "entries": [
                {
                    "label": entry.label,
                    "action_index": entry.action_index,
                    "path": list(entry.path),
                }
                for entry in snapshot.entries
            ],
            "ambiguous_labels": list(snapshot.ambiguous_labels),
        }
        payload = json.dumps(record)
        with self._persist_lock:
            try:
                # Temp + replace so a concurrent reader (or a crash mid-write) never
                # sees a torn mirror; the file stays diagnostic-only either way.
                temp_path = self._persist_path.with_suffix(".tmp")
                temp_path.write_text(payload, encoding="utf-8")
                temp_path.replace(self._persist_path)
            except OSError as error:
                _LOGGER.debug(
                    "Could not persist F10 menu diagnostics to %s: %s",
                    self._persist_path,
                    error,
                )


def menu_file_path(data_dir: str) -> Path:
    """Return the diagnostic live-menu mirror path in the application data directory."""
    return Path(data_dir) / _MENU_FILE


def _decode_record(data: bytes) -> dict[str, object] | None:
    """Decode one datagram into a current-protocol hook record, or ``None``.

    ``RecursionError`` is classified as malformed alongside the decode errors: a
    pathologically deep-nested JSON payload (e.g. thousands of ``[``) blows the
    recursion limit inside ``json.loads`` *before* a ``JSONDecodeError`` can be
    raised, and the port is unauthenticated — such a datagram must be ignored like
    any other garbage, not kill the receive loop.
    """
    try:
        record = json.loads(bytes(data).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        return None
    if not isinstance(record, dict) or record.get("type") != _MESSAGE_TYPE:
        return None
    if record.get("protocol") != MENU_PROTOCOL_VERSION:
        return None
    return record


def _parse_scanner_unavailable(record: dict[str, object]) -> str | None:
    """Parse the v11 hook's scanner-unavailable marker; returns its session id."""
    if record.get("kind") != _SCANNER_UNAVAILABLE_KIND:
        return None
    session_id = record.get("session")
    if not isinstance(session_id, str) or not session_id:
        return None
    return session_id


def _parse_overflow_marker(record: dict[str, object]) -> _OverflowMarker | None:
    """Parse the v9 hook's oversized-snapshot marker; never yields a dispatchable map."""
    if record.get("kind") != _OVERFLOW_KIND:
        return None
    session_id = record.get("session")
    revision = record.get("revision")
    payload_bytes = record.get("payload_bytes")
    entry_count = record.get("entry_count")
    if not isinstance(session_id, str) or not session_id:
        return None
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
        return None
    if not isinstance(payload_bytes, int) or isinstance(payload_bytes, bool) or payload_bytes < 0:
        return None
    if not isinstance(entry_count, int) or isinstance(entry_count, bool) or entry_count < 0:
        return None
    return _OverflowMarker(session_id, revision, payload_bytes, entry_count)


def _parse_snapshot(record: dict[str, object]) -> _MenuSnapshot | None:
    """Parse a decoded hook record into a snapshot, rejecting malformed fields."""
    session_id = record.get("session")
    revision = record.get("revision")
    phase = record.get("phase")
    aircraft = record.get("aircraft")
    if not isinstance(session_id, str) or not session_id:
        return None
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
        return None
    if not isinstance(phase, str):
        return None
    if aircraft is not None and not isinstance(aircraft, str):
        return None
    parsed = _coerce_entries(record.get("entries"))
    if parsed is None:
        return None
    entries, ambiguous = parsed
    return _MenuSnapshot(
        session_id,
        revision,
        phase,
        aircraft.strip() if isinstance(aircraft, str) and aircraft.strip() else None,
        entries,
        ambiguous,
    )


def _coerce_entries(
    raw: object,
) -> tuple[tuple[MissionMenuEntry, ...], tuple[str, ...]] | None:
    """Build path-aware entries while reporting duplicate labels as ambiguous."""
    # DCS's Lua JSON encoder may serialize an empty table as ``{}`` rather than ``[]``.
    if raw == {}:
        return (), ()
    if not isinstance(raw, list):
        return None
    grouped: dict[str, list[tuple[str, int, tuple[str, ...]]]] = {}
    for raw_entry in raw:
        if not isinstance(raw_entry, dict):
            continue
        label = raw_entry.get("label")
        index = raw_entry.get("action_index")
        if not isinstance(label, str) or not label.strip():
            continue
        if not isinstance(index, int) or isinstance(index, bool) or index < 0:
            continue
        path = _coerce_path(raw_entry.get("path"))
        grouped.setdefault(label.casefold(), []).append((label, index, path))

    entries: list[MissionMenuEntry] = []
    ambiguous: list[str] = []
    for values in grouped.values():
        signatures = {(index, path) for _label, index, path in values}
        label = values[0][0]
        if len(signatures) > 1:
            ambiguous.append(label)
        for index, path in sorted(signatures, key=lambda value: (value[1], value[0])):
            entries.append(MissionMenuEntry(label=label, action_index=index, path=path))
    entries.sort(key=lambda entry: (entry.path, entry.label.casefold(), entry.action_index))
    return tuple(entries), tuple(sorted(ambiguous, key=str.casefold))


def _coerce_path(raw: object) -> tuple[str, ...]:
    """Normalize the hook's optional submenu path for collision detection."""
    if raw is None:
        return ()
    if isinstance(raw, str):
        return (raw,)
    if isinstance(raw, list):
        return tuple(value for value in raw if isinstance(value, str))
    if raw == {}:
        return ()
    return (repr(raw),)


__all__ = [
    "DEFAULT_MENU_PORT",
    "HEARTBEAT_INTERVAL_SECONDS",
    "MENU_PROTOCOL_VERSION",
    "MENU_STALE_AFTER_SECONDS",
    "MissionMenuEntry",
    "MissionMenuHealth",
    "MissionMenuListener",
    "menu_file_path",
]
