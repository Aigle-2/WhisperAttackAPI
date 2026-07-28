"""Unit tests for the Deepgram speech-to-text adapter's transcript extraction."""

from __future__ import annotations

import pytest

from vaivox.application.ports import SpeechToTextError
from vaivox.infrastructure.config.settings import VaivoxConfiguration
from vaivox.infrastructure.stt.deepgram import DeepgramBackend
from vaivox.infrastructure.stt.keyterms import SttKeyterms


class EmptyVocabulary:
    """Empty reconciliation vocabulary for keyterm-builder tests."""

    def get_word_mappings(self):
        return {}

    def get_fuzzy_words(self):
        return []


def make_config(tmp_path, settings: str) -> VaivoxConfiguration:
    app_dir = tmp_path / "app"
    data_dir = tmp_path / "data"
    app_dir.mkdir()
    data_dir.mkdir()
    (app_dir / "settings.cfg").write_text(settings, encoding="utf-8")
    return VaivoxConfiguration(str(app_dir), str(data_dir))


def _make_backend(tmp_path) -> DeepgramBackend:
    config = make_config(tmp_path, "stt_backend=deepgram\n")
    return DeepgramBackend(config, SttKeyterms(config, EmptyVocabulary()))


def test_extract_text_joins_channel_transcripts(tmp_path) -> None:
    backend = _make_backend(tmp_path)

    payload = {
        "results": {
            "channels": [
                {"alternatives": [{"transcript": "Magic ready"}]},
                {"alternatives": [{"transcript": "to copy"}]},
            ]
        }
    }

    assert backend._extract_text(payload) == "Magic ready to copy"


def test_extract_text_empty_transcript_is_valid_silence_not_an_error(tmp_path) -> None:
    # BUG regression: a silent PTT press yields {"transcript": ""} — a VALID result.
    # It used to raise SpeechToTextError ("did not contain transcript text"), showing
    # a scary ERROR line; it must return "" so the calm blank-audio path runs, matching
    # every other backend.
    backend = _make_backend(tmp_path)

    payload = {"results": {"channels": [{"alternatives": [{"transcript": ""}]}]}}

    assert backend._extract_text(payload) == ""


def test_extract_text_without_transcript_field_still_raises(tmp_path) -> None:
    backend = _make_backend(tmp_path)

    payload = {"results": {"channels": [{"alternatives": [{"confidence": 0.1}]}]}}

    with pytest.raises(SpeechToTextError):
        backend._extract_text(payload)


def test_extract_text_without_alternatives_still_raises(tmp_path) -> None:
    backend = _make_backend(tmp_path)

    payload = {"results": {"channels": [{"alternatives": []}]}}

    with pytest.raises(SpeechToTextError):
        backend._extract_text(payload)


def test_extract_text_non_list_channels_raises(tmp_path) -> None:
    backend = _make_backend(tmp_path)

    with pytest.raises(SpeechToTextError):
        backend._extract_text({"results": {"channels": "junk"}})
