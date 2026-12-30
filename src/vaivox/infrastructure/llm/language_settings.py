"""The languages a pilot may speak besides English, from the settings (ADR-0014)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from vaivox.domain.commands.languages import LANGUAGES, SpokenLanguage

if TYPE_CHECKING:
    from vaivox.infrastructure.config.settings import VaivoxConfiguration


@dataclass(frozen=True)
class LanguageSettings:
    """The ``llm_translation_enabled`` and ``llm_languages`` settings."""

    enabled: bool = False
    codes: tuple[str, ...] = ()


def read_language_settings(config: VaivoxConfiguration) -> LanguageSettings:
    """Read the settings, dropping codes VAIVOX does not know."""
    codes = (code.strip().lower() for code in config.get_setting("llm_languages").split(","))
    return LanguageSettings(
        enabled=config.get_bool_setting("llm_translation_enabled", False),
        codes=tuple(dict.fromkeys(code for code in codes if code in LANGUAGES)),
    )


def active_languages(config: VaivoxConfiguration) -> tuple[SpokenLanguage, ...]:
    """Return the languages in use; empty unless this and the AI fallback are both on."""
    settings = read_language_settings(config)
    if not settings.enabled or not config.get_bool_setting("llm_enabled", False):
        return ()
    return tuple(LANGUAGES[code] for code in settings.codes)


def check_language_settings(settings: LanguageSettings, *, ai_enabled: bool) -> str | None:
    """Return why ``settings`` cannot work, or ``None``."""
    if not settings.enabled:
        return None
    if not ai_enabled:
        return "Other languages need the AI fallback to be on."
    if not settings.codes:
        return "Choose at least one language."
    return None
