"""Deterministic DOB parser (Step A of the verification gate).

Handles the forms an LLM or STT typically produces: ISO dates, Indian-order
numeric dates (DD/MM/YYYY), month names in English / Hindi (Devanagari and
romanized), ordinal words ("fourteenth") and spoken years ("nineteen eighty
eight"). Anything it cannot parse returns None and is left to Jev (Step B).

Numeric dates are read in Indian order (day first). MM/DD is deliberately NOT
accepted, so verification is never loosened by ambiguity.
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Optional

_MONTHS = {
    # English
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3, "april": 4, "apr": 4,
    "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7, "august": 8, "aug": 8, "september": 9,
    "sept": 9, "sep": 9, "october": 10, "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12,
    # Romanized Hindi
    "janvari": 1, "farvari": 2, "pharvari": 2, "maarch": 3, "aprail": 4, "mai": 5, "joon": 6,
    "julai": 7, "agast": 8, "sitambar": 9, "aktubar": 10, "navambar": 11, "disambar": 12,
    # Devanagari
    "जनवरी": 1, "फ़रवरी": 2, "फरवरी": 2, "मार्च": 3, "अप्रैल": 4, "मई": 5, "जून": 6, "जुलाई": 7,
    "अगस्त": 8, "सितंबर": 9, "सितम्बर": 9, "अक्टूबर": 10, "अक्तूबर": 10, "नवंबर": 11, "नवम्बर": 11,
    "दिसंबर": 12, "दिसम्बर": 12,
}

_ORDINAL_WORDS = {
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7,
    "eighth": 8, "ninth": 9, "tenth": 10, "eleventh": 11, "twelfth": 12, "thirteenth": 13,
    "fourteenth": 14, "fifteenth": 15, "sixteenth": 16, "seventeenth": 17, "eighteenth": 18,
    "nineteenth": 19, "twentieth": 20, "thirtieth": 30,
}
_UNITS = {
    "zero": 0, "oh": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}

_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def _hindi_number_words() -> dict[str, int]:
    from core.formatters import _HI_0_99  # Devanagari 0-99 table

    table = {w: i for i, w in enumerate(_HI_0_99)}
    table.update(  # common STT / colloquial spellings
        {
            "पांच": 5, "छः": 6, "छे": 6, "नो": 9, "उन्निस": 19, "उन्नीस": 19, "इकत्तीस": 31,
            "उन्यासी": 79, "उन्नासी": 79, "उनयासी": 79, "अठासी": 88, "नब्बे": 90, "निन्यानबे": 99,
            "अट्ठानबे": 98, "सत्तानबे": 97, "छियानबे": 96, "पचानबे": 95, "चौरानबे": 94, "तिरानबे": 93,
            "बानबे": 92, "इक्यानबे": 91, "पिचासी": 85, "पचासी": 85, "छियासी": 86, "सतासी": 87,
        }
    )
    return table


_HI_NUMBERS = _hindi_number_words()


def _expand_year(y: int) -> int:
    if y >= 100:
        return y
    current = dt.date.today().year % 100
    return 2000 + y if y <= current else 1900 + y


def _safe_date(y: int, m: int, d: int) -> Optional[dt.date]:
    try:
        return dt.date(_expand_year(y), m, d)
    except ValueError:
        return None


def _words_to_numbers(text: str) -> str:
    """'twenty-first' -> '21', 'nineteen eighty eight' -> '19 88', 'fourteenth' -> '14'."""
    # split on anything that isn't a letter/digit/Devanagari: punctuation glued to a word
    # ("eighty-eight." -> "eight.") silently dropped digits (parsed 1988 as 1980)
    toks = [t for t in re.split(r"[^0-9a-zऀ-ॣ०-ॿ']+", text.lower()) if t]  # । ॥ (U+0964/5) are separators
    out: list[str] = []
    i = 0
    while i < len(toks):
        t = toks[i]
        if t in _TENS:
            val = _TENS[t]
            nxt = toks[i + 1] if i + 1 < len(toks) else ""
            if nxt in _UNITS and 0 < _UNITS[nxt] < 10:
                val += _UNITS[nxt]
                i += 1
            elif nxt in _ORDINAL_WORDS and _ORDINAL_WORDS[nxt] < 10:
                val += _ORDINAL_WORDS[nxt]
                i += 1
            out.append(str(val))
        elif t in _UNITS:
            out.append(str(_UNITS[t]))
        elif t in _ORDINAL_WORDS:
            out.append(str(_ORDINAL_WORDS[t]))
        elif t in _HI_NUMBERS:
            out.append(str(_HI_NUMBERS[t]))
        elif t in ("hundred", "thousand"):
            out.append(t)
        elif t == "हज़ार" or t == "हजार":
            out.append("thousand")
        else:
            out.append(t)
        i += 1
    # Join spoken years: "19 88" / "19 सौ 88" -> "1988", "2 thousand 5" -> "2005"
    joined = " ".join(out)
    joined = re.sub(r"\b(1[89])\s+(?:सौ|hundred)\s+(\d{1,2})\b", lambda m: str(int(m.group(1)) * 100 + int(m.group(2))), joined)
    joined = re.sub(r"\b(1[89]|20)\s+(\d{2})\b", r"\1\2", joined)
    joined = re.sub(r"\b2\s+thousand\s+(\d{1,2})\b", lambda m: str(2000 + int(m.group(1))), joined)
    joined = re.sub(r"\b2\s+thousand\b", "2000", joined)
    return joined


def parse_dob(text: str) -> Optional[dt.date]:
    if not text:
        return None
    # Devanagari digits -> ASCII; dandas and stray punctuation are separators
    raw = re.sub(r"[।॥,;:!?\"'()\[\]]", " ", text.strip().translate(_DEVANAGARI_DIGITS)).strip()

    # 1) ISO / year-first numeric
    m = re.search(r"\b(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\b", raw)
    if m:
        return _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))

    # 2) Indian-order numeric: DD/MM/YYYY, DD-MM-YY, "14 05 1988"
    m = re.search(r"\b(\d{1,2})[\s/.\-]+(\d{1,2})[\s/.\-]+(\d{2}|\d{4})\b", raw)
    if m:
        return _safe_date(int(m.group(3)), int(m.group(2)), int(m.group(1)))

    # 3) Month names (English / Hindi), with numbers or number words
    norm = _words_to_numbers(raw)
    norm = re.sub(r"(\d+)(st|nd|rd|th)\b", r"\1", norm)
    tokens = re.findall(r"[\wऀ-ॿ]+", norm.lower())
    month = None
    month_idx = -1
    for i, t in enumerate(tokens):
        if t in _MONTHS:
            month, month_idx = _MONTHS[t], i
            break
    if month is None:
        return None
    nums = [(i, int(t)) for i, t in enumerate(tokens) if t.isdigit()]
    year = next((n for _, n in nums if n >= 1900), None)
    day_candidates = [(i, n) for i, n in nums if 1 <= n <= 31]
    if year is None and ({"सौ", "hundred", "thousand"} & set(tokens)):
        # a spoken full year we could not resolve ("उन्नीस सौ <unknown word>"): never guess
        # a 2-digit year from its fragments (was parsed as 2019) — leave it to Jev
        return None
    if year is None:
        # 2-digit year after the month ("14 May 88")
        after = [n for i, n in nums if i > month_idx and n not in [d for _, d in day_candidates[:1]]]
        two_digit = [n for i, n in nums if i > month_idx and 32 <= n <= 99]
        if two_digit:
            year = two_digit[0]
        elif len(after) >= 1 and len(day_candidates) >= 2:
            year = day_candidates[-1][1]
            day_candidates = day_candidates[:-1]
    if year is None or not day_candidates:
        return None
    # day = closest number to the month token, preferring one before it ("14 May"), else after ("May 14")
    before = [n for i, n in day_candidates if i < month_idx]
    after = [n for i, n in day_candidates if i > month_idx and n != year]
    day = before[-1] if before else (after[0] if after else None)
    if day is None:
        return None
    return _safe_date(year, month, day)


def to_ddmmyyyy(d: dt.date) -> str:
    """The one captured DOB format: DD-MM-YYYY."""
    return d.strftime("%d-%m-%Y")


def deterministic_match(provided: str, expected_iso: str) -> tuple[bool, Optional[str]]:
    """(matched, parsed_iso_or_None)."""
    parsed = parse_dob(provided)
    if parsed is None:
        return False, None
    try:
        expected = dt.date.fromisoformat(expected_iso)
    except ValueError:
        return False, parsed.isoformat()
    return parsed == expected, parsed.isoformat()
