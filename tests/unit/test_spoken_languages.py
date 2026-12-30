"""Unit tests for commands spoken in another language (ADR-0014)."""

from __future__ import annotations

import pytest

from vaivox.application.interpret_command import system_prompt
from vaivox.domain.commands.interpretation import (
    Candidate,
    StaticCommand,
    add_translations,
    is_consistent,
    is_translatable,
    shortlist,
)
from vaivox.domain.commands.languages import LANGUAGES, normalize_utterance
from vaivox.infrastructure.config.settings import VaivoxConfiguration
from vaivox.infrastructure.llm.language_settings import (
    LanguageSettings,
    active_languages,
    check_language_settings,
    read_language_settings,
)

FRENCH = (LANGUAGES["fr"],)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Switch waypoint quatre", "Switch waypoint 4"),
        ("Focus un", "Focus 1"),
        ("Focus un deux", "Focus 1 2"),
        ("Demande un vecteur", "Demande un vecteur"),
        ("Nenlève pas les cales", "Nenlève not les cales"),
        ("Verrouille la cible douze.", "Verrouille la cible 12"),
    ],
)
def test_french_numbers_and_negations_are_rewritten(text, expected):
    assert normalize_utterance(text, FRENCH) == expected


def test_nothing_changes_without_another_language():
    assert normalize_utterance("Switch waypoint quatre pas", ()) == "Switch waypoint quatre pas"


@pytest.mark.parametrize("code", sorted(LANGUAGES))
def test_every_language_covers_the_digits_and_a_negation(code):
    language = LANGUAGES[code]
    values = {*language.numbers.values(), *language.ambiguous_numbers.values()}
    assert values == {str(value) for value in range(13)}
    assert language.negations
    assert not set(language.numbers) & set(language.ambiguous_numbers)


def test_a_negated_french_request_cannot_fire_a_command():
    text = normalize_utterance("Nenlève pas les cales", FRENCH)
    assert not is_consistent(text, Candidate("Remove the Wheelchocks", "Remove the Wheelchocks"))


def test_a_translation_brings_the_english_command_into_the_shortlist():
    commands = [StaticCommand(f"Clear Note {letter}") for letter in "ABCDEFGHIJ"]
    commands.append(StaticCommand("Remove the Wheelchocks"))
    known = {"Remove the Wheelchocks": ("Retirer les cales", "Enlever les cales")}
    translated = add_translations(commands, FRENCH, [known])

    assert shortlist("Enlève les cales", translated, None, 3)[0] == Candidate(
        "Remove the Wheelchocks", "Remove the Wheelchocks"
    )
    untranslated = shortlist("Enlève les cales", commands, None, 3)
    assert "Remove the Wheelchocks" not in [c.command for c in untranslated]


@pytest.mark.parametrize(
    ("phrase", "translatable"),
    [
        ("Radar On", True),
        ("Radar Focus Target [1..20]", False),
        ("Eject", False),
        ("Action Flare", False),
        ("Gunner Hold Fire", False),
        ("", False),
    ],
)
def test_only_commands_a_translation_can_help_are_translated(phrase, translatable):
    assert is_translatable(phrase) is translatable


def test_the_prompt_names_the_languages_only_when_there_are_some():
    assert "another language" in system_prompt()
    assert "{" not in system_prompt().replace('{"choice": "<id>"}', "")
    french = system_prompt(FRENCH)
    assert "English, French, or a mix" in french
    assert "another language" not in french


@pytest.fixture
def config(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "settings.cfg").write_text("theme=default\n", encoding="utf-8")
    return VaivoxConfiguration(str(tmp_path / "app"), str(tmp_path / "data"))


def test_languages_are_off_by_default_and_need_the_ai_fallback(config):
    assert read_language_settings(config) == LanguageSettings()
    config.set_custom_settings(
        {"llm_translation_enabled": "true", "llm_languages": "fr, xx, DE,fr"}
    )
    assert read_language_settings(config).codes == ("fr", "de")
    assert active_languages(config) == ()
    config.set_custom_settings({"llm_enabled": "true"})
    assert [language.code for language in active_languages(config)] == ["fr", "de"]
    config.set_custom_settings({"llm_translation_enabled": "false"})
    assert active_languages(config) == ()


def test_unusable_language_settings_say_what_to_change():
    french = LanguageSettings(enabled=True, codes=("fr",))
    assert check_language_settings(french, ai_enabled=True) is None
    assert "AI fallback" in check_language_settings(french, ai_enabled=False)
    assert "at least one" in check_language_settings(LanguageSettings(True), ai_enabled=True)
    assert check_language_settings(LanguageSettings(), ai_enabled=False) is None
