"""Build the language model named in the settings (ADR-0013).

A provider is a protocol plus an address. The presets only save typing: ``custom`` reaches
any other endpoint that speaks one of the two protocols.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from threading import Lock
from typing import TYPE_CHECKING, Any
from urllib import parse

from vaivox.application.ports import LanguageModel, LanguageModelError
from vaivox.infrastructure.llm.anthropic import AnthropicModel
from vaivox.infrastructure.llm.http_json import is_loopback
from vaivox.infrastructure.llm.openai_compatible import OpenAICompatibleModel

if TYPE_CHECKING:
    from vaivox.infrastructure.config.settings import VaivoxConfiguration

CUSTOM_PROVIDER = "custom"
DEFAULT_TIMEOUT_SECONDS = 6.0

_PROTOCOLS: dict[str, type[OpenAICompatibleModel] | type[AnthropicModel]] = {
    "openai": OpenAICompatibleModel,
    "anthropic": AnthropicModel,
}


@dataclass(frozen=True)
class Provider:
    """Connection defaults of a known provider.

    Attributes:
        base_url: The API root, without the endpoint path.
        api_key_env: The environment variable holding the key; empty when none is needed.
        protocol: ``"openai"`` or ``"anthropic"``.
        default_model: Set only for a model measured on real VAIVOX utterances.
        default_effort: The reasoning effort that measurement used.
    """

    base_url: str
    api_key_env: str = ""
    protocol: str = "openai"
    default_model: str = ""
    default_effort: str = ""


PROVIDERS: dict[str, Provider] = {
    "anthropic": Provider(
        "https://api.anthropic.com/v1",
        "ANTHROPIC_API_KEY",
        protocol="anthropic",
        default_model="claude-sonnet-5-6",
        default_effort="low",
    ),
    "openai": Provider("https://api.openai.com/v1", "OPENAI_API_KEY"),
    "gemini": Provider("https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY"),
    "mistral": Provider("https://api.mistral.ai/v1", "MISTRAL_API_KEY"),
    "groq": Provider("https://api.groq.com/openai/v1", "GROQ_API_KEY"),
    "openrouter": Provider("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    "deepseek": Provider("https://api.deepseek.com/v1", "DEEPSEEK_API_KEY"),
    "xai": Provider("https://api.x.ai/v1", "XAI_API_KEY"),
    "together": Provider("https://api.together.xyz/v1", "TOGETHER_API_KEY"),
    "cortecs": Provider("https://api.cortecs.ai/v1", "CORTECS_API_KEY"),
    "ollama": Provider("http://127.0.0.1:11434/v1"),
    "lmstudio": Provider("http://127.0.0.1:1234/v1"),
    CUSTOM_PROVIDER: Provider(""),
}


@dataclass(frozen=True)
class ModelSettings:
    """The ``llm_*`` settings, as written by the user (blank means "use the default")."""

    enabled: bool = False
    provider: str = "anthropic"
    model: str = ""
    base_url: str = ""
    api_key_env: str = ""
    protocol: str = ""
    effort: str = ""
    extra_body: str = ""
    timeout: float = DEFAULT_TIMEOUT_SECONDS


def read_model_settings(config: VaivoxConfiguration) -> ModelSettings:
    """Read the ``llm_*`` settings."""
    return ModelSettings(
        enabled=config.get_bool_setting("llm_enabled", False),
        provider=config.get_setting("llm_provider", "anthropic").strip().lower(),
        model=config.get_setting("llm_model").strip(),
        base_url=config.get_setting("llm_base_url").strip(),
        api_key_env=config.get_setting("llm_api_key_env").strip(),
        protocol=config.get_setting("llm_protocol").strip().lower(),
        effort=config.get_setting("llm_effort").strip().lower(),
        extra_body=config.get_setting("llm_extra_body").strip(),
        timeout=config.get_float_setting(
            "llm_timeout_seconds", DEFAULT_TIMEOUT_SECONDS, min_value=0.5, max_value=60.0
        ),
    )


def create_model(settings: ModelSettings) -> LanguageModel:
    """Build the adapter ``settings`` describe.

    Raises:
        LanguageModelError: If the settings are incomplete or unsafe, saying what to change.
    """
    provider = PROVIDERS.get(settings.provider)
    if provider is None:
        raise LanguageModelError(
            f"unknown llm_provider '{settings.provider}'. Use one of: {', '.join(PROVIDERS)}."
        )
    base_url = settings.base_url or provider.base_url
    if not base_url:
        raise LanguageModelError("set llm_base_url for the custom provider.")
    url = parse.urlsplit(base_url)
    if url.scheme not in ("http", "https") or not url.hostname:
        raise LanguageModelError(f"llm_base_url is not a web address: '{base_url}'.")
    if url.username or url.password:
        raise LanguageModelError("llm_base_url must not contain a password or key.")
    if url.scheme == "http" and not is_loopback(base_url):
        raise LanguageModelError("llm_base_url must use https unless it is on this computer.")
    model = settings.model or provider.default_model
    if not model:
        raise LanguageModelError(f"set llm_model for the {settings.provider} provider.")
    protocol = _PROTOCOLS.get(settings.protocol or provider.protocol)
    if protocol is None:
        raise LanguageModelError("llm_protocol must be 'openai' or 'anthropic'.")

    # A preset's key only goes to the preset's own address: redirecting the provider with
    # llm_base_url requires naming the key to send there.
    api_key_env = settings.api_key_env or (
        "" if settings.base_url and settings.base_url != provider.base_url else provider.api_key_env
    )
    api_key = os.getenv(api_key_env, "").strip() if api_key_env else ""
    if api_key_env and not api_key:
        raise LanguageModelError(
            f"the {api_key_env} environment variable is not set. Set it with "
            "'Set STT API Key.cmd', then restart VAIVOX."
        )

    default_effort = provider.default_effort if model == provider.default_model else ""
    return protocol(
        name=f"{settings.provider}/{model}",
        model=model,
        base_url=base_url,
        api_key=api_key,
        timeout=settings.timeout,
        effort=settings.effort or default_effort,
        extra_body=_parse_extra_body(settings.extra_body),
    )


def check_model_settings(settings: ModelSettings) -> str | None:
    """Return why ``settings`` cannot work, or ``None``. Nothing is sent."""
    if not settings.enabled:
        return None
    try:
        create_model(settings)
    except LanguageModelError as error:
        return str(error)
    return None


def build_model_source(config: VaivoxConfiguration) -> Callable[[], LanguageModel | None]:
    """Return a callable giving the configured model, or ``None`` when the feature is off.

    Settings are read on every call, and the adapter is rebuilt only when they change, so the
    Settings window applies without a restart.
    """
    lock = Lock()
    current: tuple[ModelSettings, LanguageModel] | None = None

    def get_model() -> LanguageModel | None:
        nonlocal current
        settings = read_model_settings(config)
        if not settings.enabled:
            return None
        with lock:
            if current is None or current[0] != settings:
                current = (settings, create_model(settings))
            return current[1]

    return get_model


def _parse_extra_body(text: str) -> dict[str, Any]:
    if not text:
        return {}
    try:
        decoded = json.loads(text)
    except ValueError as error:
        raise LanguageModelError("llm_extra_body is not valid JSON.") from error
    if not isinstance(decoded, dict):
        raise LanguageModelError("llm_extra_body must be a JSON object.")
    return decoded
