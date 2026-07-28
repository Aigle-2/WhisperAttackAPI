"""Minimal localhost introspection HTTP API (ADR-0010).

A JSON API over the application use cases, built on the standard library so it adds no
dependency. It is **off by default**, binds 127.0.0.1 only, and supports an optional bearer
token. The read surface never mutates state; a small set of **mutating actions** (reload /
generate vocabulary, simulate an utterance) is **additionally gated** behind
``api_actions_enabled`` (off by default) and returns 403 until enabled (ADR-0010). The MCP
adapter is a deferred fast-follow (see ``.claude/skills/vaivox-debug/SKILL.md``).

Endpoints:
    GET  /healthz             -> ``{"status": "ok"}``
    GET  /status              -> the :class:`~vaivox.application.queries.StatusReport`
    GET  /metrics             -> the :class:`~vaivox.application.queries.LiveMetrics`
    GET  /reconciliations     -> recent events (``?limit=N``, default 20)
    GET  /near-misses         -> the near-miss review report (``?window=N``, default 1000)
    GET  /vocabulary          -> the :class:`~vaivox.application.queries.VocabularyReport`
    POST /reconcile/dry-run   -> ``{"text": "..."}`` -> staged reconciliation result
    POST /reconcile/simulate  -> ``{"text": "..."}`` -> reconcile + **dispatch** (gated)
    POST /vocabulary/reload   -> re-read the phrase index from disk + hot-apply (gated)
    POST /vocabulary/generate -> regenerate from VAICOM + hot-apply (gated)
    POST /vocabulary/forget   -> ``{"id": "..."}`` -> remove a LEARNED mapping (gated)
"""

from __future__ import annotations

import contextlib
import json
import logging
import threading
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
from typing import cast
from urllib.parse import parse_qs, urlsplit

from vaivox.application.queries import (
    ComputeMetrics,
    ComputeNearMissReport,
    DescribeStatus,
    DescribeVocabulary,
    DryRunReconcile,
    ListRecentReconciliations,
)
from vaivox.application.record_command import SimulateUtterance
from vaivox.application.refresh_vocabulary import RefreshVocabulary, ReloadVocabulary
from vaivox.application.vocabulary_commands import ForgetWordMapping

_LOGGER = logging.getLogger(__name__)

DEFAULT_API_HOST = "127.0.0.1"
DEFAULT_API_PORT = 8765
DEFAULT_MAX_POST_BYTES = 16 * 1024

DEFAULT_RECONCILIATIONS_LIMIT = 20
MAX_RECONCILIATIONS_LIMIT = 500
DEFAULT_NEAR_MISS_WINDOW = 1000
MAX_NEAR_MISS_WINDOW = 5000
_LOCALHOST_NAMES = {"localhost"}

#: POST paths for the gated mutating actions (ADR-0010), 403 unless actions are enabled.
_ACTION_PATHS = frozenset(
    {
        "/vocabulary/reload",
        "/vocabulary/generate",
        "/vocabulary/forget",
        "/reconcile/simulate",
    }
)

#: Upper bound on how many unread request-body bytes a handler discards before replying.
_MAX_DRAIN_BYTES = 1 << 20


def _is_loopback_host(host: str) -> bool:
    """Return whether ``host`` names a local loopback bind address."""
    normalized = host.strip().lower()
    if normalized in _LOCALHOST_NAMES:
        return True
    try:
        return ip_address(normalized).is_loopback
    except ValueError:
        return False


class _IntrospectionHTTPServer(ThreadingHTTPServer):
    """A threading HTTP server carrying the wired query use cases."""

    def __init__(
        self,
        server_address: tuple[str, int],
        handler: type[BaseHTTPRequestHandler],
        describe_status: DescribeStatus,
        dry_run: DryRunReconcile,
        recent_reconciliations: ListRecentReconciliations,
        compute_metrics: ComputeMetrics,
        describe_vocabulary: DescribeVocabulary,
        near_miss_report: ComputeNearMissReport,
        refresh_vocabulary: RefreshVocabulary,
        reload_vocabulary: ReloadVocabulary,
        simulate: SimulateUtterance,
        forget_word_mapping: ForgetWordMapping,
        token: str | None,
        actions_enabled: bool,
        max_post_bytes: int,
    ) -> None:
        super().__init__(server_address, handler)
        self.describe_status = describe_status
        self.dry_run = dry_run
        self.recent_reconciliations = recent_reconciliations
        self.compute_metrics = compute_metrics
        self.describe_vocabulary = describe_vocabulary
        self.near_miss_report = near_miss_report
        self.refresh_vocabulary = refresh_vocabulary
        self.reload_vocabulary = reload_vocabulary
        self.simulate = simulate
        self.forget_word_mapping = forget_word_mapping
        self.token = token
        self.actions_enabled = actions_enabled
        self.max_post_bytes = max_post_bytes


class _IntrospectionRequestHandler(BaseHTTPRequestHandler):
    """Route introspection requests to the query use cases."""

    #: Socket timeout (seconds) so a client that declares a Content-Length and then
    #: stalls cannot park the handler thread forever — the read raises and the
    #: connection closes instead.
    timeout = 10

    @property
    def _api(self) -> _IntrospectionHTTPServer:
        return cast("_IntrospectionHTTPServer", self.server)

    def _authorized(self) -> bool:
        token = self._api.token
        if not token:
            return True
        return self.headers.get("Authorization") == f"Bearer {token}"

    def _drain_request_body(self) -> None:
        """Discard an unread request body before replying.

        Closing the connection while unread request bytes remain in the socket buffer
        makes the OS send a TCP reset instead of a clean FIN (observed on Windows), which
        can destroy the in-flight response before the client reads it — the client then
        sees ``ConnectionAbortedError`` instead of the HTTP status. Every POST path that
        does not consume the body calls this first. The drain is capped at
        :data:`_MAX_DRAIN_BYTES` so an absurd ``Content-Length`` cannot stall the handler.
        """
        try:
            remaining = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return
        remaining = min(remaining, _MAX_DRAIN_BYTES)
        while remaining > 0:
            chunk = self.rfile.read(min(remaining, 65536))
            if not chunk:
                return
            remaining -= len(chunk)

    def _send_json(self, status: HTTPStatus, payload: dict[str, object]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_internal_error(self) -> None:
        """Reply a generic JSON 500; the traceback goes to the log, never the body."""
        # The client may already be gone (broken pipe); nothing left to send then.
        with contextlib.suppress(OSError):
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "internal server error"})

    def do_GET(self) -> None:
        try:
            self._route_get()
        except TimeoutError:
            # Let the base class handle a stalled socket (close_connection + log).
            raise
        except Exception:
            _LOGGER.exception("Introspection API: unhandled error serving GET %s", self.path)
            self._send_internal_error()

    def _route_get(self) -> None:
        if not self._authorized():
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
            return
        parts = urlsplit(self.path)
        path = parts.path
        if path == "/healthz":
            self._send_json(HTTPStatus.OK, {"status": "ok"})
            return
        if path == "/status":
            self._send_json(HTTPStatus.OK, asdict(self._api.describe_status.execute()))
            return
        if path == "/metrics":
            self._send_json(HTTPStatus.OK, asdict(self._api.compute_metrics.execute()))
            return
        if path == "/vocabulary":
            self._send_json(HTTPStatus.OK, asdict(self._api.describe_vocabulary.execute()))
            return
        if path == "/reconciliations":
            self._handle_reconciliations(parts.query)
            return
        if path == "/near-misses":
            self._handle_near_misses(parts.query)
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def _handle_reconciliations(self, query: str) -> None:
        """Serve recent reconciliation events with an optional ``?limit=N`` cap."""
        limit = self._parse_limit(query)
        if limit is None:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid 'limit' parameter"})
            return
        self._send_json(HTTPStatus.OK, asdict(self._api.recent_reconciliations.execute(limit)))

    def _handle_near_misses(self, query: str) -> None:
        """Serve the near-miss review report with an optional ``?window=N`` scan size."""
        values = parse_qs(query).get("window")
        window = DEFAULT_NEAR_MISS_WINDOW
        if values:
            try:
                window = int(values[0])
            except ValueError:
                window = 0
            if window < 1:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid 'window' parameter"})
                return
            window = min(window, MAX_NEAR_MISS_WINDOW)
        self._send_json(HTTPStatus.OK, asdict(self._api.near_miss_report.execute(window)))

    @staticmethod
    def _parse_limit(query: str) -> int | None:
        """Parse and clamp the ``limit`` query parameter.

        Returns:
            The clamped limit in ``[1, MAX_RECONCILIATIONS_LIMIT]``, the default when
            absent, or ``None`` when the supplied value is not a positive integer.
        """
        values = parse_qs(query).get("limit")
        if not values:
            return DEFAULT_RECONCILIATIONS_LIMIT
        try:
            limit = int(values[0])
        except ValueError:
            return None
        if limit < 1:
            return None
        return min(limit, MAX_RECONCILIATIONS_LIMIT)

    def do_POST(self) -> None:
        try:
            self._route_post()
        except TimeoutError:
            # Let the base class handle a stalled socket (close_connection + log).
            raise
        except Exception:
            _LOGGER.exception("Introspection API: unhandled error serving POST %s", self.path)
            self._send_internal_error()

    def _route_post(self) -> None:
        if not self._authorized():
            self._drain_request_body()
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
            return
        path = urlsplit(self.path).path

        if path == "/reconcile/dry-run":
            text = self._read_text_payload()
            if text is not None:
                self._send_json(HTTPStatus.OK, asdict(self._api.dry_run.execute(text)))
            return
        if path in _ACTION_PATHS:
            self._handle_action(path)
            return

        self._drain_request_body()
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def _handle_action(self, path: str) -> None:
        """Dispatch a gated mutating action (ADR-0010); 403 when actions are disabled."""
        if not self._api.actions_enabled:
            self._drain_request_body()
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "mutating actions disabled"})
            return
        if path == "/vocabulary/reload":
            self._drain_request_body()
            self._send_json(HTTPStatus.OK, asdict(self._api.reload_vocabulary.execute()))
            return
        if path == "/vocabulary/generate":
            self._drain_request_body()
            result = self._api.refresh_vocabulary.execute(force=True)
            self._send_json(HTTPStatus.OK, asdict(result))
            return
        if path == "/reconcile/simulate":
            text = self._read_text_payload()
            if text is not None:
                self._send_json(HTTPStatus.OK, asdict(self._api.simulate.execute(text)))
            return
        if path == "/vocabulary/forget":
            entry_id = self._read_json_field("id")
            if entry_id is not None:
                forgotten = self._api.forget_word_mapping.execute(entry_id)
                self._send_json(HTTPStatus.OK, {"forgotten": forgotten, "id": entry_id})

    def _read_text_payload(self) -> str | None:
        """Read and validate a ``{"text": "..."}`` JSON body, sending 400 on failure."""
        return self._read_json_field("text")

    def _read_json_field(self, field: str) -> str | None:
        """Read one string ``field`` from the JSON body, sending 400 on failure.

        Returns:
            The field's string value, or ``None`` after a 400 response (invalid JSON or
            missing/non-string field).
        """
        content_length_header = self.headers.get("Content-Length", "0")
        try:
            content_length = int(content_length_header)
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid Content-Length"})
            return None
        if content_length < 0:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid Content-Length"})
            return None
        if content_length > self._api.max_post_bytes:
            self._drain_request_body()
            self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "payload too large"})
            return None
        raw_body = self.rfile.read(content_length) if content_length else b""
        try:
            payload = json.loads(raw_body or b"{}")
        except json.JSONDecodeError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid JSON body"})
            return None
        value = payload.get(field) if isinstance(payload, dict) else None
        if not isinstance(value, str):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"missing '{field}' field"})
            return None
        return value

    def log_message(self, format: str, *args: object) -> None:
        _LOGGER.debug("introspection api: " + format, *args)


class IntrospectionServer:
    """Lifecycle wrapper around the localhost introspection HTTP server."""

    def __init__(
        self,
        describe_status: DescribeStatus,
        dry_run: DryRunReconcile,
        recent_reconciliations: ListRecentReconciliations,
        compute_metrics: ComputeMetrics,
        describe_vocabulary: DescribeVocabulary,
        near_miss_report: ComputeNearMissReport,
        refresh_vocabulary: RefreshVocabulary,
        reload_vocabulary: ReloadVocabulary,
        simulate: SimulateUtterance,
        forget_word_mapping: ForgetWordMapping,
        host: str = DEFAULT_API_HOST,
        port: int = DEFAULT_API_PORT,
        token: str | None = None,
        actions_enabled: bool = False,
        max_post_bytes: int = DEFAULT_MAX_POST_BYTES,
    ) -> None:
        """Configure (but do not start) the introspection server.

        Args:
            describe_status: The status query use case.
            dry_run: The dry-run reconcile query use case.
            recent_reconciliations: The recent-events query use case.
            compute_metrics: The live-metrics query use case.
            describe_vocabulary: The vocabulary query use case.
            near_miss_report: The near-miss review report query use case (ADR-0006 §3).
            refresh_vocabulary: The generate-vocabulary action use case (gated).
            reload_vocabulary: The reload-vocabulary-from-disk action use case (gated).
            simulate: The simulate-utterance action use case (gated; dispatches for real).
            forget_word_mapping: The un-learn action use case (gated; LEARNED entries only).
            host: Bind address (localhost by default).
            port: Bind port (0 selects an ephemeral port).
            token: Optional bearer token required on every request.
            actions_enabled: Whether the mutating actions are enabled (off by default;
                ADR-0010 keeps the API non-destructive unless explicitly opted in).
            max_post_bytes: Maximum accepted POST body size in bytes.
        """
        self._describe_status = describe_status
        self._dry_run = dry_run
        self._recent_reconciliations = recent_reconciliations
        self._compute_metrics = compute_metrics
        self._describe_vocabulary = describe_vocabulary
        self._near_miss_report = near_miss_report
        self._refresh_vocabulary = refresh_vocabulary
        self._reload_vocabulary = reload_vocabulary
        self._simulate = simulate
        self._forget_word_mapping = forget_word_mapping
        self._host = host
        self._port = port
        self._token = token or None
        self._actions_enabled = actions_enabled
        self._max_post_bytes = max_post_bytes
        self._server: _IntrospectionHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> tuple[str, int]:
        """Start serving on a background daemon thread.

        Returns:
            The bound ``(host, port)``.
        """
        if not _is_loopback_host(self._host):
            raise ValueError(
                "Introspection API refuses non-local bind host "
                f"{self._host!r}; use 127.0.0.1/localhost."
            )
        server = _IntrospectionHTTPServer(
            (self._host, self._port),
            _IntrospectionRequestHandler,
            self._describe_status,
            self._dry_run,
            self._recent_reconciliations,
            self._compute_metrics,
            self._describe_vocabulary,
            self._near_miss_report,
            self._refresh_vocabulary,
            self._reload_vocabulary,
            self._simulate,
            self._forget_word_mapping,
            self._token,
            self._actions_enabled,
            self._max_post_bytes,
        )
        self._server = server
        self._thread = threading.Thread(
            target=server.serve_forever, name="vaivox-introspection-api", daemon=True
        )
        self._thread.start()
        host, port = server.server_address[0], server.server_address[1]
        _LOGGER.info("Introspection API listening on http://%s:%s", host, port)
        return str(host), int(port)

    def stop(self) -> None:
        """Stop serving and release the socket."""
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
