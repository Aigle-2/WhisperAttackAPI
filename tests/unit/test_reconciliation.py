"""Unit and characterization tests for the reconciliation domain.

The ``clean_transcription`` / ``reconcile`` expectations are golden values captured
from the original ``whisper_server`` implementation before extraction, so they pin
behavior parity (the migration plan's Phase 2 risk note).
"""

from __future__ import annotations

import pytest

from vaivox.domain.reconciliation.fuzzy import correct_dcs_and_phonetics_separately
from vaivox.domain.reconciliation.model import ReconciliationResult
from vaivox.domain.reconciliation.normalization import (
    normalize_unicode,
    replace_word_mappings,
    strip_punctuation,
)
from vaivox.domain.reconciliation.numbers import words_to_digits
from vaivox.domain.reconciliation.pipeline import clean_transcription, reconcile
from vaivox.domain.reconciliation.spelled_codes import compact_spelled_codes

PHONETIC_ALPHABET = [
    "Alpha",
    "Bravo",
    "Charlie",
    "Delta",
    "Echo",
    "Foxtrot",
    "Golf",
    "Hotel",
    "India",
    "Juliet",
    "Kilo",
    "Lima",
    "Mike",
    "November",
    "Oscar",
    "Papa",
    "Quebec",
    "Romeo",
    "Sierra",
    "Tango",
    "Uniform",
    "Victor",
    "Whiskey",
    "X-ray",
    "Yankee",
    "Zulu",
]
FUZZY_WORDS = ["Kobuleti", "Senaki", "Krymsk", "Texaco"]
WORD_MAPPINGS = {"inter": "Enter", "wilco roger": "wilco"}


# --- normalization ---------------------------------------------------------
def test_normalize_unicode_trims_and_composes() -> None:
    # "cafe" + U+0301 (combining acute) must NFC-normalize to precomposed U+00E9.
    decomposed_input = "  cafe" + chr(0x301) + "  "
    composed_expected = "caf" + chr(0xE9)
    assert normalize_unicode(decomposed_input) == composed_expected


def test_replace_word_mappings_is_case_insensitive_and_word_bounded() -> None:
    assert replace_word_mappings(WORD_MAPPINGS, "INTER and inter") == "Enter and Enter"
    assert replace_word_mappings(WORD_MAPPINGS, "wilco roger out") == "wilco out"
    assert replace_word_mappings(WORD_MAPPINGS, "winter") == "winter"


def test_strip_punctuation_removes_marks_and_collapses_whitespace() -> None:
    assert strip_punctuation("Overlord!!   bogey??") == "Overlord bogey"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # Regression: the old regex never removed punctuation followed by a word char.
        ("don't", "dont"),
        ("10,000 feet", "10000 feet"),
        ("!!alpha", "alpha"),
        ("A/A refuel", "A A refuel"),
        # Intra-word hyphens are deliberately kept (pinned by the pipeline golden).
        ("Overlord!! bogey-dope??", "Overlord bogey-dope"),
        # Typographic apostrophe (U+2019) behaves like the ASCII one.
        ("don" + chr(0x2019) + "t stop", "dont stop"),
        # Stray hyphens (not between word chars) fold to a space.
        ("copy - out", "copy out"),
    ],
)
def test_strip_punctuation_regressions(raw: str, expected: str) -> None:
    assert strip_punctuation(raw) == expected


# --- numbers ---------------------------------------------------------------
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("set heading two seven zero", "set heading 270"),
        ("button five", "button 5"),
        ("waypoint 3-4", "waypoint 3 4"),
        ("squawk 0123", "squawk 0 1 2 3"),
        # Regression: ordinals are qualifiers, not values — text2digits used to convert
        # them as cardinals and fuse them with neighboring numbers ("1 2", "3 1").
        ("stand by one second", "stand by 1 second"),
        ("the third one", "the third 1"),
        ("cleared for the second approach", "cleared for the second approach"),
        ("Second approach approved", "Second approach approved"),
        # Regression: the digit-group comma is dropped before the leading-zero splitter,
        # so "10,000" never degrades into a standalone "000" run.
        ("descend to 10,000 feet", "descend to 10000 feet"),
    ],
)
def test_words_to_digits(raw: str, expected: str) -> None:
    assert words_to_digits(raw) == expected


# --- spelled codes ---------------------------------------------------------
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("request U L M B weather and I F F", "request ULMB weather and IFF"),
        ("tune U-L-M-B then E.S.N.J and T-V", "tune ULMB then ESNJ and TV"),
        ("A B C D E F G", "A B C D E F G"),
    ],
)
def test_compact_spelled_codes(raw: str, expected: str) -> None:
    assert compact_spelled_codes(raw) == expected


# --- fuzzy -----------------------------------------------------------------
def test_fuzzy_snaps_long_mistranscribed_token() -> None:
    assert (
        correct_dcs_and_phonetics_separately("kobuletti tower", FUZZY_WORDS, PHONETIC_ALPHABET)
        == "Kobuleti tower"
    )


def test_fuzzy_leaves_short_tokens_untouched() -> None:
    # "alfa" (4) and "bravo" (5) are below the six-character minimum.
    assert (
        correct_dcs_and_phonetics_separately("alfa bravo", FUZZY_WORDS, PHONETIC_ALPHABET)
        == "alfa bravo"
    )


def test_fuzzy_snaps_to_phonetic_alphabet() -> None:
    assert (
        correct_dcs_and_phonetics_separately("novemberr inbound", FUZZY_WORDS, PHONETIC_ALPHABET)
        == "November inbound"
    )


def test_fuzzy_abstains_below_threshold() -> None:
    assert (
        correct_dcs_and_phonetics_separately("texako request", FUZZY_WORDS, PHONETIC_ALPHABET)
        == "texako request"
    )


def test_fuzzy_preserves_trailing_digit_suffix() -> None:
    # Regression: WRatio partial matching replaced "texaco11" with "Texaco", silently
    # deleting the flight number. The stem is corrected and the digits re-emitted.
    assert (
        correct_dcs_and_phonetics_separately(
            "texaco11 request rejoin", FUZZY_WORDS, PHONETIC_ALPHABET
        )
        == "Texaco 11 request rejoin"
    )


def test_fuzzy_corrects_misheard_stem_with_digit_suffix() -> None:
    assert (
        correct_dcs_and_phonetics_separately("kobuletti2 tower", FUZZY_WORDS, PHONETIC_ALPHABET)
        == "Kobuleti 2 tower"
    )


def test_fuzzy_does_not_swallow_token_containing_vocab_word() -> None:
    # Regression: WRatio's partial alignment scored "texacotower" ~90 against "Texaco";
    # the full-string ratio leaves a token that merely contains a vocab word alone.
    assert (
        correct_dcs_and_phonetics_separately("texacotower inbound", FUZZY_WORDS, PHONETIC_ALPHABET)
        == "texacotower inbound"
    )


# --- pipeline (golden characterization) ------------------------------------
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  Texaco, request rejoin.  ", "Texaco request rejoin"),
        ("tune U L M B and I F F", "tune ULMB and IFF"),
        ("set heading two seven zero", "set heading 270"),
        ("contact on button five", "contact on button 5"),
        # Deliberate golden update (punctuation-regex fix): the old output "124 .5" kept
        # a stray period glued to the digit — itself the strip_punctuation bug. The
        # rewritten step folds the period to a space like any other mark.
        ("frequency one two four point five", "frequency 124 5"),
        ("squawk 0123", "squawk 0 1 2 3"),
        ("go to waypoint 3-4", "go to waypoint 3 4"),
        ("inter the pattern", "Enter the pattern"),
        ("Overlord!! bogey-dope??", "Overlord bogey-dope"),
        ("note request startup", "note request startup"),
        ("descend to 10,000 feet", "descend to 10000 feet"),
        ("stand by one second", "stand by 1 second"),
        ("don't answer", "dont answer"),
    ],
)
def test_clean_transcription_golden(raw: str, expected: str) -> None:
    assert clean_transcription(raw, WORD_MAPPINGS) == expected


def test_reconcile_preserves_flight_number_suffix() -> None:
    result = reconcile("texaco11 request rejoin", {}, FUZZY_WORDS, PHONETIC_ALPHABET)

    assert result.command_text == "Texaco 11 request rejoin"


def test_reconcile_returns_staged_result() -> None:
    result = reconcile("kobuletti tower", {}, FUZZY_WORDS, PHONETIC_ALPHABET)

    assert isinstance(result, ReconciliationResult)
    assert result.raw_text == "kobuletti tower"
    assert result.cleaned_text == "kobuletti tower"
    assert result.command_text == "Kobuleti tower"
