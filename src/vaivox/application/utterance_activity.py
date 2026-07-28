"""Utterance-in-flight tracking for the ADR-0009 idle gate.

The idle-gated hot swap (ADR-0009) must never change matching state *mid-utterance*.
"Recording" alone is the wrong window: :class:`~vaivox.application.record_command.
StopAndReconcile` stops the recorder **before** the transcribe → reconcile → route phase,
which is exactly where the matching state (phrase index, command surfaces) is read. This
module provides the flag that covers the whole utterance, owned by the application layer
so the routing use cases themselves mark the window.

The composition root combines it with the recording flag into the swap predicate
(``not (recorder.is_recording or activity.active)``), closing the gap between
``recorder.stop()`` and the end of routing. It also wires :attr:`UtteranceActivity.
on_all_clear` to the matching checkpoint: the routing path only *reads* matching state
while the gate is closed, so without an eager checkpoint at gate-open a swap staged
mid-utterance would stay pending indefinitely.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from threading import Lock

_LOGGER = logging.getLogger(__name__)


class UtteranceActivity:
    """A thread-safe counter of utterances currently being processed.

    A counter rather than a flag: the push-to-talk flow and the gated simulate action
    (ADR-0010) can overlap, and the gate must stay closed until *every* in-flight
    utterance has finished routing.

    Attributes:
        on_all_clear: Optional callback invoked (outside the internal lock) each time the
            in-flight count returns to zero — the idle-gate-open moment. The composition
            root points it at the matching checkpoint so a vocabulary swap staged during
            an utterance applies the instant the utterance finishes (ADR-0009). A failing
            callback is logged and swallowed: it must never break the routing flow.
    """

    def __init__(self) -> None:
        """Start with no utterance in flight."""
        self._lock = Lock()
        self._count = 0
        # ``object`` return: callbacks like the matching checkpoint return a status the
        # tracker deliberately ignores.
        self.on_all_clear: Callable[[], object] | None = None

    @property
    def active(self) -> bool:
        """Whether at least one utterance is currently being processed."""
        with self._lock:
            return self._count > 0

    @contextmanager
    def track(self) -> Iterator[None]:
        """Mark an utterance in flight for the duration of the ``with`` block.

        Exception-safe: the count is decremented even when transcription or routing
        raises, so a failed utterance can never wedge the idle gate shut.
        """
        with self._lock:
            self._count += 1
        try:
            yield
        finally:
            with self._lock:
                self._count -= 1
                all_clear = self._count == 0
            if all_clear:
                self._notify_all_clear()

    def _notify_all_clear(self) -> None:
        """Fire the all-clear callback, shielding the routing flow from its failures."""
        callback = self.on_all_clear
        if callback is None:
            return
        try:
            callback()
        except Exception:
            _LOGGER.exception("The utterance all-clear callback failed.")
