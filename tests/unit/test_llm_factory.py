"""Unit tests for building a language model from the settings (ADR-0013)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from vaivox.application.ports import LanguageModelError
from vaivox.infrastructure.config.settings import VaivoxConfiguration
from vaivox.infrastructure.llm.anthropic import AnthropicModel
from vaivox.infrastructure.llm.factory import (
    CUSTOM_PROVIDER,
    PROVIDERS,
    ModelSettings,
    build_model_source,
    check_model_settings,
    create_model,
    read_model_settings,
)
from vaivox.infrastructure.llm.http_json import is_loopback
from vaivox.infrastructure.llm.openai_compatible import OpenAICompatibleModel

ON = ModelSettings(enabled=True, model="some-model")


@pytest.fixture(autouse=True)
def no_real_keys(monkeypatch):
    for provider in PROVIDERS.values():
        if provider.api_key_env:
            monkeypatch.delenv(provider.api_key_env, raising=False)


@pytest.fixture
def config(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "settings.cfg").write_text("theme=default\n", encoding="utf-8")
    return VaivoxConfiguration(str(tmp_path / "app"), str(tmp_path / "data"))


@pytest.mark.parametrize("name", [name for name in PROVIDERS if name != CUSTOM_PROVIDER])
def test_every_preset_builds_with_a_model_and_its_key(name, monkeypatch):
    preset = PROVIDERS[name]
    if preset.api_key_env:
        monkeypatch.setenv(preset.api_key_env, "key")
    model = create_model(replace(ON, provider=name))
    expected = AnthropicModel if preset.protocol == "anthropic" else OpenAICompatibleModel
    assert isinstance(model, expected)
    assert model.name == f"{name}/some-model"
    assert preset.base_url.startswith("https://") or is_loopback(preset.base_url)


def test_custom_reaches_any_address_with_either_protocol(monkeypatch):
    monkeypatch.setenv("MY_KEY", "key")
    custom = replace(ON, provider="custom", base_url="https://llm.example/v1", api_key_env="MY_KEY")
    assert isinstance(create_model(custom), OpenAICompatibleModel)
    assert isinstance(create_model(replace(custom, protocol="anthropic")), AnthropicModel)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"provider": "nope"}, "unknown llm_provider"),
        ({"provider": "custom"}, "set llm_base_url"),
        ({"provider": "ollama", "model": ""}, "set llm_model"),
        ({"provider": "mistral"}, "MISTRAL_API_KEY environment variable is not set"),
        ({"provider": "custom", "base_url": "llm.example"}, "not a web address"),
        ({"provider": "custom", "base_url": "http://llm.example/v1"}, "must use https"),
        ({"provider": "custom", "base_url": "https://u:p@llm.example"}, "password or key"),
        ({"provider": "ollama", "protocol": "grpc"}, "llm_protocol"),
        ({"provider": "ollama", "extra_body": "{"}, "not valid JSON"),
        ({"provider": "ollama", "extra_body": "[1]"}, "must be a JSON object"),
    ],
)
def test_unusable_settings_say_what_to_change(changes, message):
    settings = replace(ON, **changes)
    with pytest.raises(LanguageModelError, match=message):
        create_model(settings)
    assert message in check_model_settings(settings)
    assert check_model_settings(replace(settings, enabled=False)) is None


def test_a_preset_key_never_follows_a_changed_address(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "secret")
    moved = replace(ON, provider="openai", base_url="https://elsewhere.example/v1")
    assert create_model(moved)._headers == {}
    explicit = replace(moved, api_key_env="OPENAI_API_KEY")
    assert create_model(explicit)._headers == {"Authorization": "Bearer secret"}


def test_the_measured_effort_only_applies_to_the_measured_model(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "key")
    assert create_model(ModelSettings(enabled=True))._effort == "low"
    assert create_model(replace(ON, provider="anthropic"))._effort == ""


def test_the_feature_is_off_by_default(config):
    assert read_model_settings(config).enabled is False
    assert build_model_source(config)() is None


def test_a_settings_change_applies_to_the_next_utterance(config):
    source = build_model_source(config)
    config.set_custom_settings(
        {"llm_enabled": "true", "llm_provider": "ollama", "llm_model": "first"}
    )
    first = source()
    assert first.name == "ollama/first"
    assert source() is first
    config.set_custom_settings({"llm_model": "second"})
    assert source().name == "ollama/second"
    config.set_custom_settings({"llm_enabled": "false"})
    assert source() is None
