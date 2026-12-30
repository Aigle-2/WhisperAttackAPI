"""Languages a pilot may mix with English, and the few words the guards must understand.

The language model reads the sentence itself. This table only covers what VAIVOX checks
without it: numbers and negations (ADR-0014). They are rewritten to digits and ``not``, so
every rule downstream has a single form to handle.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class SpokenLanguage:
    """A language and its number and negation words.

    Attributes:
        code: The ISO 639-1 code used in the settings.
        name: The English name, for prompts and messages.
        numbers: Number words from 0 to 12, with their digits.
        ambiguous_numbers: Number words that also have an everyday meaning (French "un" is
            both 1 and "a"). They count as numbers only when no other word follows.
        negations: Words that negate a request.
    """

    code: str
    name: str
    numbers: Mapping[str, str]
    ambiguous_numbers: Mapping[str, str]
    negations: frozenset[str]


def _language(
    code: str, name: str, numbers: str, ambiguous: Mapping[str, str], negations: str
) -> SpokenLanguage:
    """Build an entry from ``numbers`` listed from 0; ``-`` skips one, ``|`` adds a variant."""
    return SpokenLanguage(
        code=code,
        name=name,
        numbers={
            word: str(value)
            for value, variants in enumerate(numbers.split())
            for word in variants.split("|")
            if word != "-"
        },
        ambiguous_numbers=ambiguous,
        negations=frozenset(negations.split()),
    )


LANGUAGES: dict[str, SpokenLanguage] = {
    language.code: language
    for language in (
        _language(
            "fr",
            "French",
            "zéro - deux trois quatre cinq six sept huit neuf dix onze douze",
            {"un": "1", "une": "1"},
            "ne pas jamais",
        ),
        _language(
            "de",
            "German",
            "null eins zwei|zwo drei vier fünf sechs sieben acht neun zehn elf zwölf",
            {},
            "nicht nie niemals kein keine keinen",
        ),
        _language(
            "es",
            "Spanish",
            "cero - dos tres cuatro cinco seis siete ocho nueve diez - doce",
            {"uno": "1", "una": "1", "once": "11"},
            "no nunca",
        ),
        _language(
            "it",
            "Italian",
            "zero - - tre quattro cinque - sette otto nove dieci undici dodici",
            {"uno": "1", "una": "1", "due": "2", "sei": "6"},
            "non mai",
        ),
        _language(
            "pt",
            "Portuguese",
            "zero - dois|duas três|tres quatro cinco seis sete oito nove dez onze doze",
            {"um": "1", "uma": "1"},
            "não nao nunca",
        ),
        _language(
            "nl",
            "Dutch",
            "nul één twee drie vier vijf zes zeven acht negen tien elf twaalf",
            {"een": "1"},
            "niet nooit geen",
        ),
        _language(
            "pl",
            "Polish",
            "zero jeden dwa trzy cztery pięć sześć siedem osiem dziewięć dziesięć jedenaście "
            "dwanaście",
            {},
            "nie nigdy",
        ),
    )
}

_PUNCTUATION = ".,;:!?\"'\u2019()"


def normalize_utterance(text: str, languages: Sequence[SpokenLanguage]) -> str:
    """Rewrite the number and negation words of ``languages`` as digits and ``not``.

    Args:
        text: The utterance, or the translation of a command.
        languages: The languages the pilot speaks besides English.

    Returns:
        ``text`` unchanged when there is nothing to rewrite.
    """
    if not languages:
        return text
    words = text.split()
    rewritten: list[str] = []
    only_numbers_follow = True
    for word in reversed(words):
        replacement = _rewrite(
            word.casefold().strip(_PUNCTUATION), languages, allow_ambiguous=only_numbers_follow
        )
        rewritten.append(word if replacement is None else replacement)
        only_numbers_follow = only_numbers_follow and rewritten[-1].strip(_PUNCTUATION).isdigit()
    return " ".join(reversed(rewritten))


def _rewrite(
    word: str, languages: Sequence[SpokenLanguage], *, allow_ambiguous: bool
) -> str | None:
    for language in languages:
        if word in language.numbers:
            return language.numbers[word]
        if allow_ambiguous and word in language.ambiguous_numbers:
            return language.ambiguous_numbers[word]
        if word in language.negations:
            return "not"
    return None
