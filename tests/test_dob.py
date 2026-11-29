import datetime as dt

import pytest

from core.dob import parse_dob


@pytest.mark.parametrize(
    "text,expected",
    [
        ("1988-05-14", dt.date(1988, 5, 14)),
        # punctuation glued to number words (eval regression: parsed as 1980-05-14)
        ("Yes, it's fourteenth May, nineteen eighty-eight.", dt.date(1988, 5, 14)),
        ("fourteenth May, nineteen eighty eight.", dt.date(1988, 5, 14)),
        ("It is fourteenth of May, nineteen-eighty-eight!", dt.date(1988, 5, 14)),
        ("May fourteenth, nineteen eighty-eight?", dt.date(1988, 5, 14)),
        ("second December ninety-five.", dt.date(1995, 12, 2)),
        ("twenty-third September, nineteen ninety-two.", dt.date(1992, 9, 23)),
        # Devanagari danda + spelling variants (eval regression: parsed as 2019-01-30)
        ("तीस जनवरी उन्नीस सौ उनासी।", dt.date(1979, 1, 30)),
        ("तीस जनवरी उन्नीस सौ उन्यासी", dt.date(1979, 1, 30)),
        ("मेरी जन्म तिथि उन्नीस अक्टूबर उन्नीस सौ पचहत्तर है।", dt.date(1975, 10, 19)),
        ("तीस जनवरी उन्नीस सौ कुछ", None),  # unresolvable spoken year -> no guess
        ("thirtieth January nineteen hundred and blah", None),
        ("14/05/1988", dt.date(1988, 5, 14)),
        ("14-5-88", dt.date(1988, 5, 14)),
        ("14 May 1988", dt.date(1988, 5, 14)),
        ("May 14th, 1988", dt.date(1988, 5, 14)),
        ("14th of May 88", dt.date(1988, 5, 14)),
        ("fourteenth may nineteen eighty eight", dt.date(1988, 5, 14)),
        ("twenty-first march two thousand five", dt.date(2005, 3, 21)),
        ("चौदह मई 1988", dt.date(1988, 5, 14)),
        ("चौदह मई उन्नीस सौ अट्ठासी", dt.date(1988, 5, 14)),
        ("chaudah mai unnees sau athasi", None),  # romanized Hindi numbers are left to Jev
        ("१४ मई १९८८", dt.date(1988, 5, 14)),
        ("30 february 1990", None),
        ("sometime in 1988", None),
    ],
)
def test_parse_dob(text, expected):
    assert parse_dob(text) == expected
