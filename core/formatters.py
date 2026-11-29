"""Language-aware spoken formatters (registered as Jinja2 globals).

Everything the agent speaks about money, digits and dates is produced here,
deterministically, so the LLM never has to "read" a number or a date — it is
handed the exact words a person would say:

    spell_number(12500, "en-IN") -> "twelve thousand five hundred rupees"
    spell_number(12500, "hi-IN") -> "बारह हज़ार पाँच सौ रुपये"
    format_date("2026-12-05", "en-IN") -> "the fifth of December"
    format_date("2026-12-05", "hi-IN") -> "पाँच दिसंबर"

Every function has a generic `else` fallback: unknown language -> en-IN,
unparseable input -> returned unchanged (never raises).
"""

from __future__ import annotations

import datetime as dt

# ── English ───────────────────────────────────────────────────────────────────
_EN_ONES = [
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
    "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen",
    "seventeen", "eighteen", "nineteen",
]
_EN_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
_EN_ORDINALS = [
    "", "first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth",
    "tenth", "eleventh", "twelfth", "thirteenth", "fourteenth", "fifteenth", "sixteenth",
    "seventeenth", "eighteenth", "nineteenth", "twentieth", "twenty-first", "twenty-second",
    "twenty-third", "twenty-fourth", "twenty-fifth", "twenty-sixth", "twenty-seventh",
    "twenty-eighth", "twenty-ninth", "thirtieth", "thirty-first",
]
_EN_MONTHS = [
    "", "January", "February", "March", "April", "May", "June", "July", "August",
    "September", "October", "November", "December",
]
_EN_WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

# ── Hindi (0–99 are irregular words, so they are listed explicitly) ───────────
_HI_0_99 = [
    "शून्य", "एक", "दो", "तीन", "चार", "पाँच", "छह", "सात", "आठ", "नौ",
    "दस", "ग्यारह", "बारह", "तेरह", "चौदह", "पंद्रह", "सोलह", "सत्रह", "अठारह", "उन्नीस",
    "बीस", "इक्कीस", "बाईस", "तेईस", "चौबीस", "पच्चीस", "छब्बीस", "सत्ताईस", "अट्ठाईस", "उनतीस",
    "तीस", "इकतीस", "बत्तीस", "तैंतीस", "चौंतीस", "पैंतीस", "छत्तीस", "सैंतीस", "अड़तीस", "उनतालीस",
    "चालीस", "इकतालीस", "बयालीस", "तैंतालीस", "चवालीस", "पैंतालीस", "छियालीस", "सैंतालीस", "अड़तालीस", "उनचास",
    "पचास", "इक्यावन", "बावन", "तिरपन", "चौवन", "पचपन", "छप्पन", "सत्तावन", "अट्ठावन", "उनसठ",
    "साठ", "इकसठ", "बासठ", "तिरसठ", "चौंसठ", "पैंसठ", "छियासठ", "सड़सठ", "अड़सठ", "उनहत्तर",
    "सत्तर", "इकहत्तर", "बहत्तर", "तिहत्तर", "चौहत्तर", "पचहत्तर", "छिहत्तर", "सतहत्तर", "अठहत्तर", "उनासी",
    "अस्सी", "इक्यासी", "बयासी", "तिरासी", "चौरासी", "पचासी", "छियासी", "सत्तासी", "अट्ठासी", "नवासी",
    "नब्बे", "इक्यानवे", "बानवे", "तिरानवे", "चौरानवे", "पचानवे", "छियानवे", "सत्तानवे", "अट्ठानवे", "निन्यानवे",
]
_HI_MONTHS = [
    "", "जनवरी", "फ़रवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त",
    "सितंबर", "अक्टूबर", "नवंबर", "दिसंबर",
]
_HI_WEEKDAYS = ["सोमवार", "मंगलवार", "बुधवार", "गुरुवार", "शुक्रवार", "शनिवार", "रविवार"]

_LOAN_TYPES_HI = {
    "personal loan": "पर्सनल लोन",
    "two-wheeler loan": "टू-व्हीलर लोन",
    "two wheeler loan": "टू-व्हीलर लोन",
    "home loan": "होम लोन",
    "car loan": "कार लोन",
    "gold loan": "गोल्ड लोन",
    "business loan": "बिज़नेस लोन",
    "education loan": "एजुकेशन लोन",
    "consumer durable loan": "कंज़्यूमर ड्यूरेबल लोन",
    "credit card emi": "क्रेडिट कार्ड EMI",
}


def normalize_language(language_code: str | None) -> str:
    """Generic else-fallback: anything that is not hi-IN is treated as en-IN."""
    if language_code in ("hi-IN", "hi", "hindi"):
        return "hi-IN"
    return "en-IN"


# ── Numbers ───────────────────────────────────────────────────────────────────
def _en_below_100(n: int) -> str:
    if n < 20:
        return _EN_ONES[n]
    tens, ones = divmod(n, 10)
    return _EN_TENS[tens] + (f"-{_EN_ONES[ones]}" if ones else "")


def _en_below_1000(n: int) -> str:
    hundreds, rest = divmod(n, 100)
    parts = []
    if hundreds:
        parts.append(f"{_EN_ONES[hundreds]} hundred")
    if rest:
        parts.append(_en_below_100(rest))
    return " ".join(parts)


def _indian_groups(n: int) -> list[tuple[int, str]]:
    """Split n into Indian-system groups: crore, lakh, thousand, (hundreds+rest)."""
    crore, n = divmod(n, 10_000_000)
    lakh, n = divmod(n, 100_000)
    thousand, rest = divmod(n, 1_000)
    return [(crore, "crore"), (lakh, "lakh"), (thousand, "thousand"), (rest, "")]


def _en_number_words(n: int) -> str:
    if n == 0:
        return "zero"
    parts: list[str] = []
    for value, unit in _indian_groups(n):
        if not value:
            continue
        if unit == "crore" and value >= 100:
            words = _en_number_words(value)  # e.g. "one hundred crore"
        elif unit == "":
            words = _en_below_1000(value)
        else:
            words = _en_below_100(value) if value < 100 else _en_below_1000(value)
        parts.append(f"{words} {unit}".strip())
    return " ".join(parts)


def _hi_below_1000(n: int) -> str:
    hundreds, rest = divmod(n, 100)
    parts = []
    if hundreds:
        parts.append(f"{_HI_0_99[hundreds]} सौ")
    if rest:
        parts.append(_HI_0_99[rest])
    return " ".join(parts)


def _hi_number_words(n: int) -> str:
    if n == 0:
        return _HI_0_99[0]
    units = {"crore": "करोड़", "lakh": "लाख", "thousand": "हज़ार", "": ""}
    parts: list[str] = []
    for value, unit in _indian_groups(n):
        if not value:
            continue
        if unit == "crore" and value >= 100:
            words = _hi_number_words(value)
        elif unit == "":
            words = _hi_below_1000(value)
        else:
            words = _HI_0_99[value] if value < 100 else _hi_below_1000(value)
        parts.append(f"{words} {units[unit]}".strip())
    return " ".join(parts)


def _missing(value: object) -> bool:
    """None, a Jinja Undefined (missing / custom template variable) or a blank string.
    Every helper returns "" for these instead of raising, so an edited prompt never
    crashes a render."""
    if value is None:
        return True
    try:
        from jinja2 import Undefined

        if isinstance(value, Undefined):
            return True
    except ImportError:  # pragma: no cover
        pass
    return str(value).strip() == ""


def spell_number(amount: int | float | str, language_code: str = "en-IN", with_currency: bool = True) -> str:
    """Speak an integer the way a person in India would (thousand / lakh / crore)."""
    if _missing(amount):
        return ""
    try:
        n = int(round(float(amount)))
    except (TypeError, ValueError):
        return str(amount)  # generic else: unparseable -> unchanged
    negative = n < 0
    n = abs(n)
    lang = normalize_language(language_code)
    if lang == "hi-IN":
        words = _hi_number_words(n)
        if negative:
            words = f"माइनस {words}"
        if with_currency:
            words = f"{words} {'रुपया' if n == 1 else 'रुपये'}"
        return words
    words = _en_number_words(n)
    if negative:
        words = f"minus {words}"
    if with_currency:
        words = f"{words} {'rupee' if n == 1 else 'rupees'}"
    return words


def spell_digits(digits: str | int, language_code: str = "en-IN") -> str:
    """Read digits one by one with short pauses: '4569' -> 'four, five, six, nine'."""
    if _missing(digits):
        return ""
    text = "".join(ch for ch in str(digits) if ch.isdigit())
    if not text:
        return str(digits)
    lang = normalize_language(language_code)
    table = _HI_0_99 if lang == "hi-IN" else _EN_ONES
    return ", ".join(table[int(ch)] for ch in text)


# ── Dates ─────────────────────────────────────────────────────────────────────
def _parse_iso(iso_date: str) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(iso_date).strip()[:10])
    except (TypeError, ValueError):
        return None


def format_date(iso_date: str, language_code: str = "en-IN", with_year: bool = False, with_weekday: bool = False) -> str:
    """'2026-12-05' -> 'the fifth of December' / 'पाँच दिसंबर'. Unparseable -> unchanged."""
    if _missing(iso_date):
        return ""
    d = _parse_iso(iso_date)
    if d is None:
        return str(iso_date)
    lang = normalize_language(language_code)
    if lang == "hi-IN":
        text = f"{_HI_0_99[d.day]} {_HI_MONTHS[d.month]}"
        if with_year:
            text += f" {_hi_number_words(d.year)}"
        if with_weekday:
            text = f"{_HI_WEEKDAYS[d.weekday()]}, {text}"
        return text
    text = f"the {_EN_ORDINALS[d.day]} of {_EN_MONTHS[d.month]}"
    if with_year:
        text += f" {spell_year_en(d.year)}"
    if with_weekday:
        text = f"{_EN_WEEKDAYS[d.weekday()]}, {text}"
    return text


def spell_year_en(year: int) -> str:
    """2026 -> 'twenty twenty-six'; 2000 -> 'two thousand'; 2005 -> 'two thousand five'."""
    if 2000 <= year <= 2009:
        return _en_number_words(year)
    hi, lo = divmod(year, 100)
    if lo == 0:
        return f"{_en_below_100(hi)} hundred"
    return f"{_en_below_100(hi)} {_en_below_100(lo) if lo >= 10 else 'oh ' + _EN_ONES[lo]}"


def weekday_name(iso_date: str, language_code: str = "en-IN") -> str:
    if _missing(iso_date):
        return ""
    d = _parse_iso(iso_date)
    if d is None:
        return ""
    return (_HI_WEEKDAYS if normalize_language(language_code) == "hi-IN" else _EN_WEEKDAYS)[d.weekday()]


def loan_type_label(loan_type: str, language_code: str = "en-IN") -> str:
    """Hindi transliteration for common loan types; else returns the English label."""
    if _missing(loan_type):
        return ""
    loan_type = str(loan_type)
    if normalize_language(language_code) == "hi-IN":
        return _LOAN_TYPES_HI.get(loan_type.strip().lower(), loan_type)
    return loan_type


def overdue_phrase(days: int, language_code: str = "en-IN") -> str:
    """'eight days' / 'आठ दिन' (1 -> 'one day' / 'एक दिन')."""
    if _missing(days):
        return ""
    try:
        days = abs(int(days))
    except (TypeError, ValueError):
        return ""
    if normalize_language(language_code) == "hi-IN":
        return f"{_hi_number_words(days)} दिन"
    return f"{_en_number_words(days)} {'day' if days == 1 else 'days'}"


def upcoming_calendar(today: dt.date, days: int = 21) -> list[dict[str, str]]:
    """A small lookup table the LLM uses to resolve 'this Friday' / 'the 10th' to ISO."""
    out = []
    for i in range(days):
        d = today + dt.timedelta(days=i)
        label = "today" if i == 0 else ("tomorrow" if i == 1 else "")
        out.append({"iso": d.isoformat(), "weekday": _EN_WEEKDAYS[d.weekday()], "label": label})
    return out


JINJA_GLOBALS = {
    "spell_number": spell_number,
    "spell_digits": spell_digits,
    "format_date": format_date,
    "weekday_name": weekday_name,
    "loan_type_label": loan_type_label,
    "overdue_phrase": overdue_phrase,
}
