"""Unit tests for configuration safety and runtime fallback parsing."""

from __future__ import annotations

import logging

import pytest

from vaivox.infrastructure.config.identity import VAIVOX
from vaivox.infrastructure.config.settings import VaivoxConfiguration


def _config(tmp_path, settings: str) -> VaivoxConfiguration:
    app_dir = tmp_path / "app"
    data_dir = tmp_path / "data"
    app_dir.mkdir()
    data_dir.mkdir()
    (app_dir / "settings.cfg").write_text(settings, encoding="utf-8")
    return VaivoxConfiguration(str(app_dir), str(data_dir))


def test_configuration_logs_redact_secret_values(tmp_path, caplog) -> None:
    caplog.set_level(logging.INFO)

    config = _config(
        tmp_path,
        "\n".join(
            [
                "elevenlabs_api_key=super-secret-key",
                "api_token=local-token",
                "plain_setting=visible",
                "openai_api_key_env=OPENAI_API_KEY",
            ]
        ),
    )

    logs = "\n".join(record.getMessage() for record in caplog.records)
    assert "super-secret-key" not in logs
    assert "local-token" not in logs
    assert "'elevenlabs_api_key': '<redacted>'" in logs
    assert "'api_token': '<redacted>'" in logs
    assert "'plain_setting': 'visible'" in logs
    assert config.get_safe_configuration()["openai_api_key_env"] == "OPENAI_API_KEY"


def test_invalid_critical_integers_fall_back_to_safe_defaults(tmp_path) -> None:
    config = _config(
        tmp_path,
        "\n".join(
            [
                "voiceattack_port=not-a-port",
                "control_port=70000",
                "api_port=0",
                "stt_timeout_seconds=-3",
                "text_line_length=2",
                "api_max_post_bytes=1",
            ]
        ),
    )

    assert config.get_voiceattack_port() == VAIVOX.voiceattack_port
    assert config.get_control_port() == VAIVOX.control_port
    assert config.get_api_port() == VAIVOX.api_port
    assert config.get_stt_timeout_seconds() == 30
    assert config.get_text_line_length() == 53
    assert config.get_api_max_post_bytes() == 16 * 1024


def test_invalid_bounded_float_falls_back_to_default(tmp_path, caplog) -> None:
    caplog.set_level(logging.WARNING)
    config = _config(tmp_path, "snap_high=120.0\n")

    assert config.get_float_setting("snap_high", 88.0, min_value=0.0, max_value=100.0) == 88.0
    assert "above maximum" in caplog.text


@pytest.mark.parametrize("raw", ["nan", "inf", "-inf", "NaN", "Infinity"])
def test_non_finite_float_falls_back_to_default(tmp_path, caplog, raw) -> None:
    caplog.set_level(logging.WARNING)
    config = _config(tmp_path, f"snap_high={raw}\n")

    assert config.get_float_setting("snap_high", 88.0, min_value=0.0, max_value=100.0) == 88.0
    assert "snap_high" in caplog.text
    assert "Non-finite" in caplog.text


def test_nan_float_falls_back_even_without_bounds(tmp_path, caplog) -> None:
    caplog.set_level(logging.WARNING)
    config = _config(tmp_path, "snap_margin=nan\n")

    assert config.get_float_setting("snap_margin", 5.0) == 5.0
    assert "Non-finite" in caplog.text


@pytest.mark.parametrize("raw", ["1", "true", "TRUE", "Yes", "y", "ON"])
def test_bool_setting_recognizes_true_tokens(tmp_path, raw) -> None:
    config = _config(tmp_path, f"telemetry_enabled={raw}\n")

    assert config.get_bool_setting("telemetry_enabled", default=False) is True


@pytest.mark.parametrize("raw", ["0", "false", "FALSE", "No", "n", "OFF"])
def test_bool_setting_recognizes_false_tokens(tmp_path, raw) -> None:
    config = _config(tmp_path, f"telemetry_enabled={raw}\n")

    assert config.get_bool_setting("telemetry_enabled", default=True) is False


@pytest.mark.parametrize("default", [True, False])
def test_bool_setting_typo_falls_back_to_default_with_warning(tmp_path, caplog, default) -> None:
    caplog.set_level(logging.WARNING)
    config = _config(tmp_path, "vaicom_f10_live_menu=ture\n")

    assert config.get_bool_setting("vaicom_f10_live_menu", default=default) is default
    assert "vaicom_f10_live_menu" in caplog.text
    assert "ture" in caplog.text


def test_empty_string_values_fall_back_to_defaults(tmp_path) -> None:
    config = _config(
        tmp_path,
        "\n".join(
            [
                "voiceattack_host=",
                "stt_backend=",
                "theme=   ",
                "whisper_model=",
            ]
        ),
    )

    assert config.get_voiceattack_host() == VAIVOX.voiceattack_host
    assert config.get_stt_backend() == "faster_whisper"
    assert config.get_theme() == "default"
    assert config.get_whisper_model() == "small.en"
    assert config.get_setting("stt_backend", "faster_whisper") == "faster_whisper"


def test_empty_bool_int_float_values_fall_back_silently(tmp_path, caplog) -> None:
    caplog.set_level(logging.WARNING)
    config = _config(
        tmp_path,
        "\n".join(
            [
                "telemetry_enabled=",
                "voiceattack_port=",
                "snap_high=",
            ]
        ),
    )

    assert config.get_bool_setting("telemetry_enabled", default=True) is True
    assert config.get_bool_setting("telemetry_enabled", default=False) is False
    assert config.get_int_setting("voiceattack_port", 65042, min_value=1, max_value=65535) == 65042
    assert config.get_float_setting("snap_high", 88.0, min_value=0.0, max_value=100.0) == 88.0
    assert not [record for record in caplog.records if record.levelno >= logging.WARNING]


def test_custom_settings_are_persisted_and_applied_live(tmp_path) -> None:
    app_dir = tmp_path / "app"
    data_dir = tmp_path / "data"
    app_dir.mkdir()
    data_dir.mkdir()
    (app_dir / "settings.cfg").write_text("snap_high=90.0\n", encoding="utf-8")
    (data_dir / "settings.cfg").write_text(
        "# user overrides\nsnap_low=60.0\n",
        encoding="utf-8",
    )
    config = VaivoxConfiguration(str(app_dir), str(data_dir))

    config.set_custom_settings({"snap_high": "88.0", "snap_low": "55.0"})

    assert config.get_float_setting("snap_high", 90.0) == 88.0
    assert config.get_float_setting("snap_low", 60.0) == 55.0
    assert (data_dir / "settings.cfg").read_text(encoding="utf-8") == (
        "# user overrides\nsnap_low=55.0\n\nsnap_high=88.0\n"
    )


def test_non_local_voiceattack_host_is_warned(tmp_path, caplog) -> None:
    caplog.set_level(logging.WARNING)
    config = _config(tmp_path, "voiceattack_host=192.0.2.10\n")

    assert config.get_voiceattack_host() == "192.0.2.10"
    assert "non-local address" in caplog.text
