"""Prompt tab → Outcome: editable rules (Jinja over call facts) + the Jev questions."""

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
    assert oc.apply_rules(FACTS, "nonsense")["error"].startswith("'nonsense' is not a disposition id")
    assert oc.apply_rules(FACTS, "{{ 1 / 0 }}")["error"].startswith("ZeroDivisionError")
    with pytest.raises(oc.OutcomeConfigError):
        oc.save_rules("{% if %}")
    assert oc.save_rules("{{ mystery }}")["warnings"] == ["'mystery' is not a call fact (renders empty)"]
    assert oc.reset_rules()["rules"]["modified"] is False


def _disp(cfg, did):
    return next(d for d in cfg["dispositions"] if d["id"] == did)


def test_config_validation_and_reset():
    cfg = oc.load()
    assert [d["id"] for d in cfg["dispositions"]] == list(oc.BUILTIN_IDS)  # the 11 built-ins, in order
    _disp(cfg, "already_paid")["description"] = "Says it is paid."
    cfg["escalation_threshold"] = 0.9
    saved = oc.save_config(cfg)["config"]
    assert _disp(saved, "already_paid")["description"] == "Says it is paid."
    assert oc.load()["escalation_threshold"] == 0.9
    # a custom Python-only disposition: no description needed when it is not offered to Jev
    custom = {"id": "ptp_1_7", "label": "PTP 1-7 days", "description": "", "skip_jev": True, "include_in_jev": False}
    doc = oc.save_config({**cfg, "dispositions": [*cfg["dispositions"], custom]})
    assert "ptp_1_7" in doc["outcomes"] and "ptp_1_7" not in oc.jev_questions(oc.load(), ask_outcome=True)["outcome"]["criteria"]
    bad = [
        {**cfg, "dispositions": [d for d in cfg["dispositions"] if d["id"] != "disputed"]},  # built-ins can't be deleted
        {**cfg, "dispositions": [*cfg["dispositions"], {**custom, "id": "Bad Id"}]},
        {**cfg, "dispositions": [*cfg["dispositions"], custom, custom]},  # duplicate id
        {**cfg, "dispositions": [*cfg["dispositions"], {**custom, "include_in_jev": True}]},  # Jev needs a description
        {**cfg, "dispositions": [{**d, "include_in_jev": False} for d in cfg["dispositions"]]},  # Jev needs >= 1 choice
        {**cfg, "outcome_instructions": " "},
        {**cfg, "escalation_threshold": "high"},
    ]
    for body in bad:
        with pytest.raises(oc.OutcomeConfigError):
            oc.save_config(body)
    # an older client that only sends criteria still works
    legacy = {k: v for k, v in oc.DEFAULT_CONFIG.items() if k != "dispositions"}
    legacy["criteria"] = {d["id"]: d["description"] for d in oc.DEFAULT_CONFIG["dispositions"]}
    legacy["criteria"]["disputed"] = "Disputes it."
    assert _disp(oc.save_config(legacy)["config"], "disputed")["description"] == "Disputes it."
    assert oc.reset_config()["config_modified"] is False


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
    assert jev.asked == [] and rec.jev_skipped  # Skip Jev is on for promised_later_date: no request at all
    assert rec.escalation_confidence is None and rec.outcome_record.escalate_to_human is False
    # with Skip Jev off, the rule still decides the outcome and Jev is asked only about escalation
    cfg = oc.load()
    _disp(cfg, "promised_later_date")["skip_jev"] = False
    oc.save_config(cfg)
    jev2 = FakeJev()
    rec2 = await build_outcome(_state(promise_to_pay_date="2026-12-09", end_reason="HANGUP"), jev2, use_llm_notes=False)
    assert rec2.outcome_record.outcome == "promised_later_date" and not rec2.jev_skipped
    assert jev2.asked == [{"needs_human_escalation"}]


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
    assert c.post("/api/outcome/preview", json={"call_id": "nope"}).status_code == 404
    object.__setattr__(settings, "app_mode", "demo")
    try:
        assert c.get("/api/outcome/config").status_code == 403
    finally:
        object.__setattr__(settings, "app_mode", "dev")
