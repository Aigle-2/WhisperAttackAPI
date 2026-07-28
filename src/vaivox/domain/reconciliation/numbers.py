"""Convert spoken number words to digits and separate joined numeric tokens.

Wraps the pure ``text2digits`` library; no I/O, so it is safe for the domain.
"""

from __future__ import annotations

import re

from text2digits import text2digits

_TEXT_TO_DIGITS = text2digits.Text2Digits()

#: Thousands-separator commas between digits are deleted before conversion so the
#: leading-zero splitter never sees "10,000" as a standalone "000" run.
_DIGIT_GROUP_COMMA = re.compile(r"(?<=\d),(?=\d)")

#: Ordinal words masked away from ``text2digits``, which would otherwise convert them
#: as cardinals and fuse them with neighbors ("stand by one second" -> "stand by 1 2").
#: The lookbehind keeps compound ordinals ("twenty-first") on the library's path.
_ORDINAL_WORDS = re.compile(
    r"(?<!-)\b(first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)\b",
    flags=re.IGNORECASE,
)

#: Placeholder token ``text2digits`` passes through untouched; restored positionally.
_ORDINAL_MASK = "vvxordinalxvv"


def words_to_digits(text: str) -> str:
    """Convert number words to digits and split joined numeric runs.

    Spoken numbers (``"two seven zero"``) become digits (``"270"``); hyphens
    between digits and leading-zero runs are separated so each digit stands alone.
    Ordinal words (``"first"`` through ``"tenth"``) are preserved verbatim — they are
    qualifiers, not numeric values, and converting them fuses digits across words
    (``"stand by one second"`` must become ``"stand by 1 second"``, never ``"1 2"``).

    Args:
        text: The text whose number words should be converted.

    Returns:
        The text with number words converted and numeric runs separated.
    """
    text = _DIGIT_GROUP_COMMA.sub("", text)
    ordinals: list[str] = []

    def _mask(match: re.Match[str]) -> str:
        ordinals.append(match.group(0))
        return _ORDINAL_MASK

    masked = _ORDINAL_WORDS.sub(_mask, text)
    converted: str = _TEXT_TO_DIGITS.convert(masked)
    for word in ordinals:
        converted = converted.replace(_ORDINAL_MASK, word, 1)
    converted = re.sub(r"(?<=\d)-(?=\d)", " ", converted)
    return re.sub(r"\b0\d+\b", lambda match: " ".join(match.group()), converted)
