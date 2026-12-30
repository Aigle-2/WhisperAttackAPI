"""Per-language command translations kept in the user's data directory (ADR-0014)."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from pathlib import Path
from threading import Lock

from vaivox.domain.vocabulary.model import VocabularyPersistenceError

_LOGGER = logging.getLogger(__name__)

_VERSION = 1


def translations_file(code: str) -> str:
    """Return the file name holding the translations into language ``code``."""
    return f"command_translations_{code}.json"


class JsonCommandTranslationStore:
    """One JSON file per language: the English command, and how it is said there.

    The files are generated from the user's own VAICOM install and never shipped (ADR-0005).
    """

    def __init__(self, data_dir: str) -> None:
        """Bind the store to ``data_dir``; nothing is read yet."""
        self._data_dir = Path(data_dir)
        self._lock = Lock()
        self._cache: dict[str, dict[str, tuple[str, ...]]] = {}

    def load(self, code: str) -> Mapping[str, tuple[str, ...]]:
        """Return the known translations; empty when there are none."""
        with self._lock:
            return dict(self._entries(code))

    def add(self, code: str, translations: Mapping[str, tuple[str, ...]]) -> None:
        """Merge ``translations`` and save them.

        Raises:
            VocabularyPersistenceError: If the file cannot be written.
        """
        with self._lock:
            entries = {**self._entries(code), **translations}
            path = self._data_dir / translations_file(code)
            temporary = path.with_suffix(".tmp")
            payload = {"version": _VERSION, "language": code, "commands": entries}
            try:
                self._data_dir.mkdir(parents=True, exist_ok=True)
                temporary.write_text(
                    json.dumps(payload, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
                    encoding="utf-8",
                )
                temporary.replace(path)
            except OSError as error:
                raise VocabularyPersistenceError(f"cannot write '{path}': {error}") from error
            self._cache[code] = entries

    def _entries(self, code: str) -> dict[str, tuple[str, ...]]:
        if code not in self._cache:
            self._cache[code] = _read(self._data_dir / translations_file(code))
        return self._cache[code]


def _read(path: Path) -> dict[str, tuple[str, ...]]:
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        _LOGGER.warning("Ignoring unreadable translations '%s': %s", path, error)
        return {}
    commands = payload.get("commands") if isinstance(payload, dict) else None
    if not isinstance(commands, dict) or payload.get("version") != _VERSION:
        return {}
    return {
        phrase: tuple(variant for variant in variants if isinstance(variant, str))
        for phrase, variants in commands.items()
        if isinstance(variants, list)
    }
