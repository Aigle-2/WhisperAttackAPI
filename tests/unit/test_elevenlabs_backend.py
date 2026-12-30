"""Unit tests for the ElevenLabs speech-to-text adapter."""

from __future__ import annotations

import io
import re

import pytest

from vaivox.application.ports import SpeechToTextError
from vaivox.infrastructure.config.settings import VaivoxConfiguration
from vaivox.infrastructure.stt.elevenlabs import ElevenLabsBackend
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


def test_elevenlabs_keyterms_drop_terms_with_more_than_four_spaces(tmp_path) -> None:
    config = make_config(
        tmp_path,
        "\n".join(
            [
                "stt_backend=elevenlabs",
                "stt_keyterm_sources=custom",
                (
                    "stt_keyterms=Alpha Bravo Charlie Delta Echo,"
                    "Alpha Bravo Charlie Delta Echo Foxtrot,Texaco"
                ),
                "",
            ]
        ),
    )
    keyterms = SttKeyterms(config, EmptyVocabulary())
    backend = ElevenLabsBackend(config, keyterms)

    assert backend._budgeted_keyterms() == ["Alpha Bravo Charlie Delta Echo", "Texaco"]


def test_elevenlabs_keyterm_space_limit_is_configurable(tmp_path) -> None:
    config = make_config(
        tmp_path,
        "\n".join(
            [
                "stt_backend=elevenlabs",
                "stt_keyterm_sources=custom",
                "stt_keyterms=Alpha Bravo Charlie Delta Echo Foxtrot",
                "elevenlabs_max_keyterm_spaces=5",
                "",
            ]
        ),
    )
    keyterms = SttKeyterms(config, EmptyVocabulary())
    backend = ElevenLabsBackend(config, keyterms)

    assert backend._budgeted_keyterms() == ["Alpha Bravo Charlie Delta Echo Foxtrot"]


def _make_backend(tmp_path) -> ElevenLabsBackend:
    config = make_config(tmp_path, "stt_backend=elevenlabs\n")
    return ElevenLabsBackend(config, SttKeyterms(config, EmptyVocabulary()))


def test_extract_text_returns_string_text_unchanged(tmp_path) -> None:
    backend = _make_backend(tmp_path)

    assert backend._extract_text({"text": "ok"}) == "ok"
    assert backend._extract_text({"text": ""}) == ""


def test_extract_text_null_text_becomes_blank_not_the_literal_none(tmp_path) -> None:
    # BUG regression: {"text": null} used to be str()-ified into the literal command
    # "None", which passed the blank check and got dispatched. It must be treated as
    # silence ("") so the calm blank-audio path runs.
    backend = _make_backend(tmp_path)

    assert backend._extract_text({"text": None}) == ""


def test_extract_text_non_string_text_becomes_blank(tmp_path) -> None:
    backend = _make_backend(tmp_path)

    assert backend._extract_text({"text": 42}) == ""
    assert backend._extract_text({"text": {"nested": "junk"}}) == ""


def test_extract_text_non_string_text_falls_through_to_transcripts(tmp_path) -> None:
    backend = _make_backend(tmp_path)

    payload = {"text": None, "transcripts": [{"text": "Texaco"}, {"text": "request rejoin"}]}

    assert backend._extract_text(payload) == "Texaco request rejoin"


def test_extract_text_transcripts_ignore_non_string_entries(tmp_path) -> None:
    backend = _make_backend(tmp_path)

    payload = {"transcripts": [{"text": None}, {"text": 7}, "junk", {"text": "ok"}]}

    assert backend._extract_text(payload) == "ok"


def test_extract_text_without_any_transcript_field_raises_typed_error(tmp_path) -> None:
    backend = _make_backend(tmp_path)

    with pytest.raises(SpeechToTextError):
        backend._extract_text({"unexpected": "shape"})


_FRENCH_ON = "llm_enabled=true\nllm_translation_enabled=true\nllm_languages=fr,de\n"


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        (_FRENCH_ON + "elevenlabs_model=scribe_v3\n", ["fr", "de"]),
        (_FRENCH_ON + "elevenlabs_model=scribe_v3\nstt_language=fr\n", ["en", "de"]),
        ("elevenlabs_model=scribe_v3\n", []),
        # Scribe v2 rejects the whole request when it carries the parameter.
        (_FRENCH_ON + "elevenlabs_model=scribe_v2\n", []),
    ],
)
def test_scribe_v3_is_told_every_language_the_pilot_speaks(
    tmp_path, monkeypatch, settings: str, expected: list[str]
) -> None:
    sent: list[bytes] = []

    def fake_urlopen(http_request, timeout):
        sent.append(http_request.data)
        return io.BytesIO(b'{"text": "ok"}')

    monkeypatch.setattr("vaivox.infrastructure.stt.elevenlabs.request.urlopen", fake_urlopen)
    config = make_config(tmp_path, settings)
    audio = tmp_path / "clip.wav"
    audio.write_bytes(b"RIFF")

    ElevenLabsBackend(config, SttKeyterms(config, EmptyVocabulary())).transcribe(str(audio))

    codes = re.findall(rb'name="secondary_language_codes"\r\n\r\n(\w+)', sent[0])
    assert [code.decode() for code in codes] == expected
