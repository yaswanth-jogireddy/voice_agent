"""The eval scenarios load, point at real borrowers, expect valid values and round-trip."""

import datetime as dt
import json
from pathlib import Path

import pytest

from core import outcome_config as oc
from evals import scenarios as sc

BORROWERS = {b["borrower_id"]: b for b in json.loads((Path(__file__).resolve().parents[1] / "data" / "borrowers.json").read_text(encoding="utf-8"))}
NEW = {
    "medical_emergency_at_start",
    "busy_right_at_start",
    "medical_emergency_after_verify",
    "dob_plus_link_one_turn",
    "promise_far_date",
    "promise_plus_waiver_one_turn",
    "spouse_hands_phone_partial_dob",
    "unclear_speech_three_attempts",
}


def test_eval_today_is_a_saturday():
    assert sc.EVAL_TODAY == dt.date(2026, 11, 28) and sc.EVAL_TODAY.strftime("%A") == "Saturday"


def test_ids_are_unique_and_the_new_scenarios_run_by_default():
    ids = [s.id for s in sc.SCENARIOS]
    assert len(ids) == len(set(ids))
    assert NEW <= set(ids)
    default = {s.id for s in sc.get_scenarios()}
    assert NEW <= default  # not "extra": they run without --all
    assert {s.id for s in sc.get_scenarios(include_extra=True)} == set(ids)


@pytest.mark.parametrize("s", sc.SCENARIOS, ids=lambda s: s.id)
def test_scenario_is_well_formed(s):
    assert s.borrower_id in BORROWERS, s.borrower_id
    e = s.expected
    assert e.outcomes and all(oc.ID_PATTERN.match(o) for o in e.outcomes)
    assert set(e.outcomes) <= set(oc.DEFAULT_CONFIG["outcome"]), "expected outcomes must be ids Jev or the rules can produce"
    assert e.end_action in ("HANGUP", "TRANSFER", None)
    assert e.final_language in (None, "en-IN", "hi-IN")
    assert s.language in ("en", "hi") and s.max_turns >= 6
    if e.promise_to_pay_date:
        assert dt.date.fromisoformat(e.promise_to_pay_date) >= sc.EVAL_TODAY and e.check_promise
    # round-trip through the JSON form used by the API / custom scenario file
    d = sc.scenario_to_dict(s)
    json.dumps(d, ensure_ascii=False)
    assert d["builtin"] is True and isinstance(d["expected"]["outcomes"], list)
    back = sc.scenario_from_dict(d)
    assert back == s


def test_new_scenario_details_match_the_fixtures():
    by_id = {s.id: s for s in sc.SCENARIOS}
    # "this Friday" from Saturday 2026-11-28 is 2026-12-04
    assert by_id["promise_plus_waiver_one_turn"].expected.promise_to_pay_date == "2026-12-04"
    assert by_id["promise_plus_waiver_one_turn"].expected.end_action == "TRANSFER"
    assert by_id["promise_far_date"].expected.promise_to_pay_date == "2026-12-15"  # 17 days out: recorded_far
    assert BORROWERS["LUM-1004"]["days_overdue"] > 0 and BORROWERS["LUM-1007"]["days_overdue"] < 0  # overdue / pre-due
    assert BORROWERS["LUM-1008"]["preferred_language"] == "hi-IN" and by_id["busy_right_at_start"].language == "hi"
    assert by_id["spouse_hands_phone_partial_dob"].max_turns == 14
    for sid, dob in [("medical_emergency_after_verify", "1975-10-19"), ("dob_plus_link_one_turn", "1988-05-14"), ("promise_far_date", "1995-12-02")]:
        assert BORROWERS[by_id[sid].borrower_id]["dob"] == dob
    for sid in ("medical_emergency_at_start", "busy_right_at_start", "unclear_speech_three_attempts"):
        assert by_id[sid].expected.verified is False


def test_voice_e2e_has_a_silent_script():
    src = (Path(__file__).resolve().parents[1] / "scripts" / "voice_e2e.py").read_text(encoding="utf-8")
    assert '"silence": [],' in src and "if not clips:" in src


def test_in_hindi_variant():
    for s in sc.SCENARIOS:
        h = sc.in_hindi(s)
        assert h.id == s.id and h.language == "hi" and h.borrower_overrides["preferred_language"] == "hi-IN"
        assert h.persona.startswith(s.persona) and "Devanagari" in h.persona
        assert h.expected.final_language == "hi-IN" and h.expected.no_language_flip_from == "hi-IN"
        assert h.expected.switch_to_after_request is None and h.expected.outcomes == s.expected.outcomes
        assert s.language in ("en", "hi") and s.expected.switch_to_after_request == sc.scenario_from_dict(sc.scenario_to_dict(s)).expected.switch_to_after_request  # original untouched
