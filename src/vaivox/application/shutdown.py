"""Use case: request an orderly application shutdown."""

from __future__ import annotations

import logging
from collections.abc import Callable

from vaivox.application.ports import StatusReporter

_LOGGER = logging.getLogger(__name__)


class Shutdown:
    """Signal the application to stop in response to a shutdown command."""

    def __init__(
        self,
        request_shutdown: Callable[[], None],
        reporter: StatusReporter,
        is_recording: Callable[[], bool] | None = None,
        flush_recording: Callable[[], None] | None = None,
    ) -> None:
        """Wire the shutdown callback and status reporter.

        Args:
            request_shutdown: Callback that stops the control loop and closes the app.
            reporter: The user-facing status reporter port.
            is_recording: Optional probe for an in-flight recording. When wired
                together with ``flush_recording``, the recording is flushed BEFORE
                the UI shutdown so the last command is not lost against destroyed
                widgets.
            flush_recording: Optional stop-and-reconcile callback for the in-flight
                recording (best-effort; a failure never blocks the shutdown).
        """
        self._request_shutdown = request_shutdown
        self._reporter = reporter
        self._is_recording = is_recording
        self._flush_recording = flush_recording

    def execute(self) -> None:
        """Flush any in-flight recording, report the shutdown, and invoke the callback."""
        _LOGGER.info("Received shutdown command. Stopping server...")
        self._reporter.report("Received shutdown command. Stopping server...")
        self._flush_in_flight_recording()
        self._request_shutdown()

    def _flush_in_flight_recording(self) -> None:
        """Stop-and-reconcile an in-flight recording before the UI goes away.

        The flush must run while the status widgets still exist; any failure is
        logged and swallowed so the shutdown always proceeds.
        """
        if self._is_recording is None or self._flush_recording is None:
            return
        try:
            if self._is_recording():
                self._flush_recording()
        except Exception:
            _LOGGER.exception("Failed to flush the in-flight recording before shutdown.")
