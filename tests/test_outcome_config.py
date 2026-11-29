"""Dispositions tab: `if / elif` rules (Jinja over call facts) -> `else` flat JSON for Jev."""

import pytest
from fastapi.testclient import TestClient

from core import outcome_config as oc
from core.config import settings
from core.jev_client import ChoiceDecision, NoulDecision
from core.models import CallState
from core.outcome_builder import build_outcome
from tests.test_tools import make_borrower

FACTS = {
    "verified": True, "failed_auth_attempts": 0, "caller_turns": 3, "promise_to_pay_date": None,
    "payment_link_sent": False, "payment_link_error": None, "end_reason": "HANGUP", "due_date": "2026-12-05",
    "days_overdue": -7, "today_iso": "2026-11-28",
}


@pytest.mark.parametrize(
    "change,expected",
    [
        ({"promise_to_pay_date": "2026-12-04"}, "will_pay_on_time"),  # on/before the due date
        ({"promise_to_pay_date": "2026-12-09"}, "promised_later_date"),
        ({"promise_to_pay_date": "2026-12-01", "days_overdue": 8}, "promised_later_date"),  # overdue: later than today
        ({"verified": False, "failed_auth_attempts": 2}, "verification_failed"),
        ({"caller_turns": 0}, "no_response"),
        ({}, None),  # nothing decided -> Jev
    ],
)
def test_default_rules(change, expected):
    assert oc.apply_rules({**FACTS, **change})["outcome"] == expected


def test_rules_are_editable_and_safe():
    oc.save_rules("{% if promise_to_pay_date %}callback_requested{% endif %}")
    assert oc.doc()["rules"]["modified"]
    assert oc.apply_rules({**FACTS, "promise_to_pay_date": "2026-12-04"})["outcome"] == "callback_requested"
    # ANY snake_case id is an outcome: it does not have to be declared in config.json
    assert oc.apply_rules(FACTS, "ptp_1_7") == {"outcome": "ptp_1_7", "jev_escalation": False, "raw": "ptp_1_7", "error": None}
    plus = oc.apply_rules(FACTS, "  ptp_1_7 \n +jev ")
    assert plus["outcome"] == "ptp_1_7" and plus["jev_escalation"] is True
    assert oc.apply_rules(FACTS, "Not An Id")["error"].startswith("'Not An Id' is not a snake_case id")
    assert oc.apply_rules(FACTS, "{{ 1 / 0 }}")["error"].startswith("ZeroDivisionError")
    with pytest.raises(oc.OutcomeConfigError):
        oc.save_rules("{% if %}")
    assert oc.save_rules("{{ mystery }}")["warnings"] == ["'mystery' is not a call fact (renders empty)"]
    assert oc.reset_rules()["rules"]["modified"] is False


def test_flat_config_validation_custom_ids_and_reset():
    cfg = oc.load()
    assert set(cfg) == {"outcome_prompt", "outcome", "escalation_prompt", "escalation_threshold"}
    assert "verification_failed" in cfg["outcome"] and cfg["outcome_prompt"].startswith("Which single outcome")
    # any use case: replace the whole outcome set with arbitrary ids (no built-in lock)
    custom = {
        "outcome_prompt": "How did the appointment call end?",
        "outcome": {"booked": "The caller booked a slot.", "rescheduled": "The caller moved the appointment.", "not_interested": "The caller declined."},
        "escalation_prompt": "",  # no escalation check for this use case
        "escalation_threshold": 0.9,
    }
    d = oc.save_config(custom)
    assert d["config"] == custom and d["outcomes"] == ["booked", "rescheduled", "not_interested"] and d["config_modified"]
    q = oc.jev_questions(oc.load(), ask_outcome=True)
    assert q == {"outcome": {"type": "choice", "instructions": "How did the appointment call end?", "criteria": custom["outcome"]}}
    assert oc.save_config({**custom, "escalation_prompt": None})["config"]["escalation_prompt"] == ""
    bad = [
        {**custom, "outcome": {}},
        {**custom, "outcome": {"Bad Id": "x"}},
        {**custom, "outcome": {"booked": " "}},
        {**custom, "outcome": ["booked"]},
        {**custom, "outcome_prompt": " "},
        {**custom, "escalation_prompt": 3},
        {**custom, "escalation_threshold": 1.5},
        {**custom, "escalation_threshold": True},
        {**custom, "questions": {}},  # Jev's wire format is never part of the editable JSON
        ["not", "an", "object"],
    ]
    for body in bad:
        with pytest.raises(oc.OutcomeConfigError):
            oc.save_config(body)
    # Reset restores the shipped rules.j2 and flat JSON
    oc.save_rules("{{ verified }}")
    assert oc.reset_config()["config"] == oc.DEFAULT_CONFIG
    assert oc.reset_rules()["rules"]["content"] == oc.default_rules()


@pytest.mark.parametrize(
    "legacy",
    [
        {"outcome_instructions": "Old question?", "criteria": {"paid": "Paid already."}, "escalation_instructions": "Human?", "escalation_threshold": 0.6},
        {"outcome_instructions": "Old question?", "escalation_instructions": "Human?", "escalation_threshold": 0.6,
         "dispositions": [{"id": "paid", "label": "Paid", "description": "Paid already.", "skip_jev": True, "include_in_jev": True},
                          {"id": "python_only", "label": "x", "description": "", "skip_jev": True, "include_in_jev": False}]},
    ],
)
def test_older_config_files_are_read_into_the_flat_schema(legacy):
    import json

    oc.EDIT_DIR.mkdir(parents=True, exist_ok=True)
    (oc.EDIT_DIR / "config.json").write_text(json.dumps(legacy), encoding="utf-8")
    assert oc.load() == {"outcome_prompt": "Old question?", "outcome": {"paid": "Paid already."}, "escalation_prompt": "Human?", "escalation_threshold": 0.6}
    (oc.EDIT_DIR / "config.json").write_text("{broken", encoding="utf-8")
    assert oc.load() == oc.DEFAULT_CONFIG  # an unreadable file never breaks a call


class FakeJev:
    def __init__(self, choice="already_paid", p=0.1):
        self.choice, self.p, self.asked = choice, p, []

    async def classify_call(self, transcript, flags, questions):
        self.asked.append(set(questions))
        decision = ChoiceDecision(self.choice, 0.9, {}, 1.0) if "outcome" in questions else None
        return decision, NoulDecision(self.p, 1.0)


def _state(**kw):
    s = CallState(call_id="t", borrower=make_borrower(), verified=True, context_phase="LOAN", **kw)
    s.transcript.append({"role": "user", "text": "I'll pay on the 9th"})
    return s


async def test_a_promise_date_decides_the_outcome_without_asking_jev():
    jev = FakeJev()
    rec = await build_outcome(_state(promise_to_pay_date="2026-12-09", end_reason="HANGUP"), jev, use_llm_notes=False)
    assert rec.outcome_record.outcome == "promised_later_date" and rec.outcome_source == "rule"
    assert jev.asked == [] and rec.jev_skipped  # a rule match stops before Jev
    assert rec.escalation_confidence is None and rec.outcome_record.escalate_to_human is False
    # "<id> +jev": the rule still sets the outcome, and Jev is asked ONLY the escalation question
    oc.save_rules("{% if promise_to_pay_date %}promised_later_date +jev{% endif %}")
    jev2 = FakeJev(p=0.9)
    rec2 = await build_outcome(_state(promise_to_pay_date="2026-12-09", end_reason="HANGUP"), jev2, use_llm_notes=False)
    assert rec2.outcome_record.outcome == "promised_later_date" and rec2.outcome_source == "rule" and not rec2.jev_skipped
    assert jev2.asked == [{"needs_human_escalation"}] and rec2.outcome_record.escalate_to_human and rec2.escalation_source == "jev"
    # in-call flags always escalate, even when the rule skipped Jev
    oc.reset_rules()
    rec3 = await build_outcome(_state(promise_to_pay_date="2026-12-09", end_reason="TRANSFER"), FakeJev(), use_llm_notes=False)
    assert rec3.jev_skipped and rec3.outcome_record.escalate_to_human and rec3.escalation_source == "transfer"


async def test_no_rule_match_jev_decides_and_threshold_comes_from_config():
    jev = FakeJev(choice="already_paid", p=0.8)
    rec = await build_outcome(_state(end_reason="HANGUP"), jev, use_llm_notes=False)
    assert rec.outcome_record.outcome == "already_paid" and rec.outcome_source == "jev"
    assert jev.asked == [{"outcome", "needs_human_escalation"}]
    assert rec.outcome_record.escalate_to_human and rec.escalation_source == "jev"  # 0.8 >= 0.75
    cfg = oc.load()
    oc.save_config({**cfg, "escalation_threshold": 0.85})
    rec2 = await build_outcome(_state(end_reason="HANGUP"), FakeJev(p=0.8), use_llm_notes=False)
    assert rec2.outcome_record.escalate_to_human is False


def test_outcome_api(monkeypatch):
    object.__setattr__(settings, "app_mode", "dev")
    rec = {
        "call_id": "call-x", "borrower_id": "LUM-1001", "borrower_name": "Rajesh Sharma", "timestamp": 1764400000, "end_reason": "HANGUP",
        "outcome_record": {"outcome": "will_pay_on_time", "verified": True, "payment_link_sent": False, "escalate_to_human": False},
        "outcome_source": "jev",
        "transcript": [{"role": "user", "text": "Friday"}, {"role": "assistant", "text": "Noted."}],
        "tool_events": [{"name": "record_promise_to_pay", "result": {"status": "recorded", "promised_date": "2026-12-04"}}],
    }
    import core.storage

    monkeypatch.setattr(core.storage, "load_outcomes", lambda: [rec])
    c = TestClient(__import__("server.app", fromlist=["app"]).app)
    d = c.get("/api/outcome/config").json()
    assert "promised_later_date" in d["rules"]["content"] and d["calls"][0]["call_id"] == "call-x"
    pv = c.post("/api/outcome/preview", json={"call_id": "call-x"}).json()
    assert pv["facts"]["promise_to_pay_date"] == "2026-12-04" and pv["rule"]["outcome"] == "will_pay_on_time"
    assert pv["will_call_jev"] is False and "will_pay_on_time" in pv["skip_reason"] and pv["jev_request"] is None
    assert pv["facts"]["ptp_days_away"] is not None and "ptp_within_7_days" in pv["facts"]
    pv2 = c.post("/api/outcome/preview", json={"call_id": "call-x", "rules": ""}).json()
    assert pv2["rule"]["outcome"] is None and pv2["will_call_jev"] is True and pv2["skip_reason"] is None
    assert set(pv2["jev_request"]["questions"]) == {"outcome", "needs_human_escalation"}
    assert c.post("/api/outcome/preview", json={"call_id": "call-x", "rules": "{% if %}"}).json()["rule"]["error"].startswith("syntax error")
    assert c.put("/api/outcome/rules", json={"content": "{% if %}"}).status_code == 422
    flat = {"outcome_prompt": "Q?", "outcome": {"booked": "Booked a slot."}, "escalation_prompt": "", "escalation_threshold": 0.5}
    assert c.put("/api/outcome/config", json=flat).json()["config"] == flat
    assert c.put("/api/outcome/config", json={**flat, "outcome": {}}).status_code == 422
    pv3 = c.post("/api/outcome/preview", json={"call_id": "call-x", "rules": "{{ mystery }}"}).json()
    assert pv3["rules_warnings"] == ["'mystery' is not a call fact (renders empty)"]
    assert c.post("/api/outcome/config/reset").json()["config"] == oc.DEFAULT_CONFIG
    assert c.post("/api/outcome/preview", json={"call_id": "nope"}).status_code == 404
    object.__setattr__(settings, "app_mode", "demo")
    try:
        assert c.get("/api/outcome/config").status_code == 403
    finally:
        object.__setattr__(settings, "app_mode", "dev")
