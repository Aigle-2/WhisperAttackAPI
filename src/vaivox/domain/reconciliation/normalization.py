"""Unicode, word-mapping, and punctuation normalization of transcribed text.

These are the deterministic, vocabulary-independent cleanup steps; they are pure
functions so the reconciliation pipeline can be exercised with no I/O.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping


def normalize_unicode(text: str) -> str:
    """Trim surrounding whitespace and apply Unicode NFC normalization.

    Args:
        text: The raw transcription text.

    Returns:
        The trimmed, NFC-normalized text.
    """
    return unicodedata.normalize("NFC", text.strip())


def replace_word_mappings(word_mappings: Mapping[str, str], text: str) -> str:
    """Replace each mapped alias with its replacement.

    Matching is case-insensitive and constrained to whole words.

    Args:
        word_mappings: A mapping of alias to replacement word.
        text: The text in which to apply the replacements.

    Returns:
        The text with every alias replaced by its mapped value.
    """
    for word, replacement in word_mappings.items():
        pattern = rf"\b{re.escape(word)}\b"
        text = re.sub(pattern, replacement, text, flags=re.IGNORECASE)
    return text


#: Apostrophes joining two word characters are deleted so contractions stay one token
#: ("don't" -> "dont"), covering both the ASCII quote and the typographic U+2019.
_INTRA_WORD_APOSTROPHE = re.compile("(?<=\\w)['\u2019](?=\\w)")

#: Thousands-separator commas between digits are deleted ("10,000" -> "10000").
_DIGIT_GROUP_COMMA = re.compile(r"(?<=\d),(?=\d)")

#: Every remaining punctuation mark except the hyphen folds to a space.
_NON_WORD = re.compile(r"[^\w\s-]")

#: Hyphens survive only between two word characters ("bogey-dope"); stray ones fold.
_STRAY_HYPHEN = re.compile(r"(?<!\w)-|-(?!\w)")


def strip_punctuation(text: str) -> str:
    """Remove stray punctuation and collapse runs of whitespace.

    Apostrophes inside contractions and commas inside digit groups are deleted (the
    surrounding characters join); every other punctuation mark folds to a space, except
    a hyphen between two word characters, which is kept ("bogey-dope").

    Args:
        text: The text to clean.

    Returns:
        The text with punctuation removed and whitespace collapsed to single spaces.
    """
    text = _INTRA_WORD_APOSTROPHE.sub("", text)
    text = _DIGIT_GROUP_COMMA.sub("", text)
    text = _NON_WORD.sub(" ", text)
    text = _STRAY_HYPHEN.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()
