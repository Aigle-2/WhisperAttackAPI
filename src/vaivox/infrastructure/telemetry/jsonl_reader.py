"""Read side of the append-only JSONL telemetry log (ADR-0010, over ADR-0006).

The :class:`~vaivox.application.ports.TelemetryReader` adapter. It reads the last N
records the :class:`~vaivox.infrastructure.telemetry.jsonl_sink.JsonlTelemetrySink`
appended to ``telemetry.jsonl`` in the per-user VAIVOX data directory under
%LOCALAPPDATA% and reconstructs each line into a
:class:`~vaivox.domain.telemetry.model.ReconciliationOutcome` (recursing into the
nested :class:`~vaivox.domain.telemetry.model.MatchOutcome` and
:class:`~vaivox.domain.telemetry.model.SnapSummary`).

Reads are best-effort and degrade gracefully (mirroring the other JSONL adapters): a
missing file yields an empty list, and a malformed line is logged and skipped rather
than raised — the read-only introspection queries must never crash on a bad record.

Stdlib only (``json``, ``pathlib``) — no runtime dependency and nothing heavy at
import time, so the package smoke test keeps importing this module cleanly.
"""

from __future__ import annotations

import json
import logging
from collections import deque
from pathlib import Path

from vaivox.domain.commands.model import DispatchOutcome
from vaivox.domain.telemetry.model import (
    CommandResolutionSummary,
    InterpretationSummary,
    MatchOutcome,
    ReconciliationOutcome,
    SnapSummary,
)
from vaivox.infrastructure.telemetry.jsonl_sink import TELEMETRY_FILE

_LOGGER = logging.getLogger(__name__)


class JsonlTelemetryReader:
    """Read recent reconciliation outcomes back from the JSONL telemetry log.

    The read counterpart of
    :class:`~vaivox.infrastructure.telemetry.jsonl_sink.JsonlTelemetrySink`; both bind
    to the same ``telemetry.jsonl`` file in the data directory.

    Args:
        data_dir: The per-user VAIVOX data directory the telemetry log lives in.
    """

    def __init__(self, data_dir: str) -> None:
        """Bind the reader to ``data_dir`` (the path is resolved lazily per call)."""
        self._path = Path(data_dir) / TELEMETRY_FILE

    def recent(self, limit: int) -> list[ReconciliationOutcome]:
        """Return up to ``limit`` most recent outcomes, oldest first.

        Args:
            limit: The maximum number of outcomes to return. A non-positive limit
                yields an empty list.

        Returns:
            The reconstructed outcomes in recording order (oldest first), at most
            ``limit`` long; empty when the log is absent, unreadable, or empty.
        """
        if limit <= 0:
            return []
        return self._tail_outcomes(limit)

    def _tail_outcomes(self, limit: int) -> list[ReconciliationOutcome]:
        """Return the last ``limit`` valid outcomes of the log, oldest first.

        Each line is parsed while scanning so a malformed line never occupies a slot of
        the bounded tail window — ``limit`` corrupt lines cannot shrink the returned
        window while older valid records exist. Memory stays bounded: one line is parsed
        at a time and only up to ``limit`` reconstructed outcomes are retained.

        The file is decoded with ``errors="replace"`` so a torn multi-byte UTF-8
        sequence (e.g. a crash mid-append; the sink writes ``ensure_ascii=False``)
        degrades into a line that fails JSON parsing and is skipped like any other
        malformed record, instead of raising ``UnicodeDecodeError`` out of every read.
        """
        if not self._path.is_file():
            return []
        try:
            with open(self._path, encoding="utf-8", errors="replace") as file:
                tail: deque[ReconciliationOutcome] = deque(maxlen=limit)
                for raw in file:
                    line = raw.strip()
                    if not line:
                        continue
                    outcome = _outcome_from_line(line)
                    if outcome is not None:
                        tail.append(outcome)
        except (OSError, ValueError) as error:
            _LOGGER.warning("Failed to read telemetry log '%s': %s", self._path, error)
            return []
        return list(tail)


def _outcome_from_line(line: str) -> ReconciliationOutcome | None:
    """Reconstruct one outcome from a JSON line, or ``None`` if the record is malformed."""
    try:
        record = json.loads(line)
    except json.JSONDecodeError:
        _LOGGER.warning("Skipping malformed telemetry record: %r", line)
        return None
    if not isinstance(record, dict):
        _LOGGER.warning("Skipping non-object telemetry record: %r", line)
        return None
    raw_text = record.get("raw_text")
    cleaned_text = record.get("cleaned_text")
    command_text = record.get("command_text")
    sent_text = record.get("sent_text")
    destination = record.get("destination")
    if not (
        isinstance(raw_text, str)
        and isinstance(cleaned_text, str)
        and isinstance(command_text, str)
        and isinstance(sent_text, str)
        and isinstance(destination, str)
    ):
        _LOGGER.warning("Skipping telemetry record with missing fields: %r", line)
        return None
    return ReconciliationOutcome(
        raw_text=raw_text,
        cleaned_text=cleaned_text,
        command_text=command_text,
        sent_text=sent_text,
        destination=destination,
        match=_match_from_record(record.get("match")),
        snap=_snap_from_record(record.get("snap")),
        resolution=_resolution_from_record(record.get("resolution")),
        dispatch=_dispatch_from_record(record.get("dispatch")),
        interpretation=_interpretation_from_record(record.get("interpretation")),
    )


def _match_from_record(record: object) -> MatchOutcome | None:
    """Reconstruct the nested match outcome, or ``None`` when unknown/malformed."""
    if not isinstance(record, dict):
        return None
    matched = record.get("matched")
    if not isinstance(matched, bool):
        return None
    resolved = record.get("resolved_command")
    return MatchOutcome(
        matched=matched,
        resolved_command=resolved if isinstance(resolved, str) else None,
    )


def _snap_from_record(record: object) -> SnapSummary | None:
    """Reconstruct the nested snap summary, or ``None`` when absent/malformed."""
    if not isinstance(record, dict):
        return None
    decision = record.get("decision")
    if not isinstance(decision, str):
        return None
    candidate = record.get("candidate")
    raw_score = record.get("score", 0.0)
    score = float(raw_score) if isinstance(raw_score, (int, float)) else 0.0
    return SnapSummary(
        decision=decision,
        candidate=candidate if isinstance(candidate, str) else None,
        score=score,
        near_misses=_near_misses_from_record(record.get("near_misses")),
    )


def _resolution_from_record(record: object) -> CommandResolutionSummary | None:
    """Reconstruct the nested command-surface resolution summary, if present."""
    if not isinstance(record, dict):
        return None
    decision = record.get("decision")
    if not isinstance(decision, str):
        return None
    raw_score = record.get("score", 0.0)
    score = float(raw_score) if isinstance(raw_score, (int, float)) else 0.0
    return CommandResolutionSummary(
        decision=decision,
        surface_id=_optional_str(record.get("surface_id")),
        label=_optional_str(record.get("label")),
        source=_optional_str(record.get("source")),
        target_kind=_optional_str(record.get("target_kind")),
        matched_alias=_optional_str(record.get("matched_alias")),
        score=score,
        reason_code=_optional_str(record.get("reason_code")),
        reason=_optional_str(record.get("reason")),
        menu_path=_string_tuple(record.get("menu_path")),
        intent=_optional_str(record.get("intent")),
        agency=_optional_str(record.get("agency")),
    )


def _dispatch_from_record(record: object) -> DispatchOutcome | None:
    """Reconstruct the nested typed dispatch outcome, if present."""
    if not isinstance(record, dict):
        return None
    target_kind = record.get("target_kind")
    accepted = record.get("accepted")
    if not isinstance(target_kind, str) or not isinstance(accepted, bool):
        return None
    return DispatchOutcome(
        target_kind=target_kind,
        accepted=accepted,
        resolved_target=_optional_str(record.get("resolved_target")),
        detail=_optional_str(record.get("detail")),
    )


def _interpretation_from_record(record: object) -> InterpretationSummary | None:
    """Reconstruct the nested language-model summary, if present."""
    if not isinstance(record, dict):
        return None
    model = record.get("model")
    decision = record.get("decision")
    if not isinstance(model, str) or not isinstance(decision, str):
        return None
    candidates = record.get("candidates")
    duration_ms = record.get("duration_ms")
    return InterpretationSummary(
        model=model,
        decision=decision,
        command=_optional_str(record.get("command")),
        candidates=candidates if isinstance(candidates, int) else 0,
        duration_ms=duration_ms if isinstance(duration_ms, int) else 0,
        error=_optional_str(record.get("error")),
    )


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _string_tuple(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value if isinstance(item, str))


def _near_misses_from_record(record: object) -> tuple[tuple[str, float], ...]:
    """Reconstruct the near-miss ``(phrase, score)`` pairs, dropping malformed rows."""
    if not isinstance(record, list):
        return ()
    pairs: list[tuple[str, float]] = []
    for item in record:
        if (
            isinstance(item, list)
            and len(item) == 2
            and isinstance(item[0], str)
            and isinstance(item[1], (int, float))
        ):
            pairs.append((item[0], float(item[1])))
    return tuple(pairs)
