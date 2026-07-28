"""Fuzzy correction of DCS callsigns and phonetic-alphabet tokens.

Uses ``rapidfuzz`` (pure computation, no I/O) to snap long mis-transcribed
tokens back to known vocabulary, keeping DCS and phonetic candidates separate.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from rapidfuzz import fuzz, process

_MIN_TOKEN_LENGTH = 6

#: A token ending in digits splits into its alpha stem and its numeric suffix, so a
#: flight number ("texaco11") is preserved instead of being erased by the correction.
_TRAILING_DIGITS = re.compile(r"^(\D+)(\d+)$")


def correct_dcs_and_phonetics_separately(
    text: str,
    dcs_list: Sequence[str],
    phonetic_list: Sequence[str],
    dcs_threshold: int = 85,
    phonetic_threshold: int = 85,
) -> str:
    """Fuzzy-match each long token against the DCS and phonetic vocabularies.

    Tokens shorter than six characters are left untouched. For longer tokens the
    best-scoring candidate across both vocabularies (above its threshold) wins.
    Matching uses the full-string ``fuzz.ratio`` scorer — never partial matching —
    so a token that merely *contains* a vocabulary word is not swallowed by it. A
    trailing digit suffix ("texaco11") is split off first, only the alpha stem is
    corrected, and the digits are re-emitted space-separated ("Texaco 11") so the
    downstream digit handling still applies.

    Args:
        text: The whitespace-tokenized text to correct.
        dcs_list: Candidate DCS callsigns and keywords.
        phonetic_list: The NATO phonetic-alphabet words.
        dcs_threshold: Minimum score (0-100) to accept a DCS match.
        phonetic_threshold: Minimum score (0-100) to accept a phonetic match.

    Returns:
        The text with qualifying tokens replaced by their best vocabulary match.
    """
    tokens = text.split()
    corrected_tokens: list[str] = []
    dcs_lower = [x.lower() for x in dcs_list]
    phon_lower = [x.lower() for x in phonetic_list]

    for token in tokens:
        if len(token) < _MIN_TOKEN_LENGTH:
            corrected_tokens.append(token)
            continue

        suffix = _TRAILING_DIGITS.match(token)
        if suffix is not None:
            stem, digits = suffix.group(1), suffix.group(2)
            corrected = (
                _best_match(
                    stem.lower(),
                    dcs_list,
                    dcs_lower,
                    phonetic_list,
                    phon_lower,
                    dcs_threshold,
                    phonetic_threshold,
                )
                if len(stem) >= _MIN_TOKEN_LENGTH
                else None
            )
            corrected_tokens.append(f"{corrected} {digits}" if corrected is not None else token)
            continue

        corrected = _best_match(
            token.lower(),
            dcs_list,
            dcs_lower,
            phonetic_list,
            phon_lower,
            dcs_threshold,
            phonetic_threshold,
        )
        corrected_tokens.append(corrected if corrected is not None else token)
    return " ".join(corrected_tokens)


def _best_match(
    token_lower: str,
    dcs_list: Sequence[str],
    dcs_lower: Sequence[str],
    phonetic_list: Sequence[str],
    phon_lower: Sequence[str],
    dcs_threshold: int,
    phonetic_threshold: int,
) -> str | None:
    """Return the best original-cased vocabulary match for a token, or ``None``.

    Both vocabularies are scored with the full-string ``fuzz.ratio`` scorer against
    their own threshold; the higher-scoring accepted candidate wins.

    Args:
        token_lower: The lowercased token (or alpha stem) to correct.
        dcs_list: Candidate DCS callsigns and keywords (original casing).
        dcs_lower: ``dcs_list`` lowercased, index-aligned.
        phonetic_list: The NATO phonetic-alphabet words (original casing).
        phon_lower: ``phonetic_list`` lowercased, index-aligned.
        dcs_threshold: Minimum score (0-100) to accept a DCS match.
        phonetic_threshold: Minimum score (0-100) to accept a phonetic match.

    Returns:
        The winning vocabulary word in its original casing, or ``None`` when neither
        vocabulary clears its threshold.
    """
    best_token: str | None = None
    best_score = 0.0

    dcs_match = process.extractOne(
        token_lower, dcs_lower, scorer=fuzz.ratio, score_cutoff=dcs_threshold
    )
    if dcs_match is not None:
        _match_name, score, position = dcs_match
        if score > best_score:
            best_score = score
            best_token = dcs_list[position]

    phon_match = process.extractOne(
        token_lower, phon_lower, scorer=fuzz.ratio, score_cutoff=phonetic_threshold
    )
    if phon_match is not None:
        _match_name, score, position = phon_match
        if score > best_score:
            best_score = score
            best_token = phonetic_list[position]

    return best_token
