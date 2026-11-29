import pytest

from core.formatters import format_date, loan_type_label, overdue_phrase, spell_digits, spell_number, spell_year_en


@pytest.mark.parametrize(
    "n,expected",
    [
        (0, "zero rupees"),
        (1, "one rupee"),
        (45, "forty-five rupees"),
        (999, "nine hundred ninety-nine rupees"),
        (2875, "two thousand eight hundred seventy-five rupees"),
        (12500, "twelve thousand five hundred rupees"),
        (45000, "forty-five thousand rupees"),
        (100000, "one lakh rupees"),
        (150000, "one lakh fifty thousand rupees"),
        (2537500, "twenty-five lakh thirty-seven thousand five hundred rupees"),
        (10000000, "one crore rupees"),
    ],
)
def test_spell_number_en(n, expected):
    assert spell_number(n, "en-IN") == expected


@pytest.mark.parametrize(
    "n,expected",
    [
        (12500, "बारह हज़ार पाँच सौ रुपये"),
        (1, "एक रुपया"),
        (3450, "तीन हज़ार चार सौ पचास रुपये"),
        (28750, "अट्ठाईस हज़ार सात सौ पचास रुपये"),
        (99, "निन्यानवे रुपये"),
        (150000, "एक लाख पचास हज़ार रुपये"),
        (10000000, "एक करोड़ रुपये"),
    ],
)
def test_spell_number_hi(n, expected):
    assert spell_number(n, "hi-IN") == expected


def test_spell_number_without_currency_and_fallbacks():
    assert spell_number(8, "en-IN", with_currency=False) == "eight"
    assert spell_number(12500, "fr-FR") == "twelve thousand five hundred rupees"  # unknown -> en-IN
    assert spell_number("abc", "en-IN") == "abc"  # unparseable -> unchanged


def test_spell_digits():
    assert spell_digits("4569", "en-IN") == "four, five, six, nine"
    assert spell_digits("4569", "hi-IN") == "चार, पाँच, छह, नौ"
    assert spell_digits("0648", "en-IN") == "zero, six, four, eight"
    assert spell_digits("4569", "xx") == "four, five, six, nine"


def test_format_date():
    assert format_date("2026-12-05", "en-IN") == "the fifth of December"
    assert format_date("2026-12-05", "hi-IN") == "पाँच दिसंबर"
    assert format_date("2026-11-21", "en-IN") == "the twenty-first of November"
    assert format_date("2026-12-05", "en-IN", with_weekday=True) == "Saturday, the fifth of December"
    assert format_date("not-a-date", "en-IN") == "not-a-date"  # never crashes
    assert format_date("2026-12-05", "de-DE") == "the fifth of December"


def test_year_and_misc():
    assert spell_year_en(1988) == "nineteen eighty-eight"
    assert spell_year_en(2026) == "twenty twenty-six"
    assert spell_year_en(2005) == "two thousand five"
    assert spell_year_en(1905) == "nineteen oh five"
    assert overdue_phrase(1, "en-IN") == "one day"
    assert overdue_phrase(8, "hi-IN") == "आठ दिन"
    assert loan_type_label("Personal Loan", "hi-IN") == "पर्सनल लोन"
    assert loan_type_label("Unknown Loan", "hi-IN") == "Unknown Loan"
