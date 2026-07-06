"""Utterance-in-flight tracking for the ADR-0009 idle gate.

The idle-gated hot swap (ADR-0009) must never change matching state *mid-utterance*.
"Recording" alone is the wrong window: :class:`~vaivox.application.record_command.
StopAndReconcile` stops the recorder **before** the transcribe → reconcile → route phase,
which is exactly where the matching state (phrase index, command surfaces) is read. This
module provides the flag that covers the whole utterance, owned by the application layer
so the routing use cases themselves mark the window.

The composition root combines it with the recording flag into the swap predicate
(``not (recorder.is_recording or activity.active)``), closing the gap between
``recorder.stop()`` and the end of routing.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from threading import Lock


class UtteranceActivity:
    """A thread-safe counter of utterances currently being processed.

    A counter rather than a flag: the push-to-talk flow and the gated simulate action
    (ADR-0010) can overlap, and the gate must stay closed until *every* in-flight
    utterance has finished routing.
    """

    def __init__(self) -> None:
        """Start with no utterance in flight."""
        self._lock = Lock()
        self._count = 0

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
