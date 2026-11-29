"""Tool logic tests: auth gating, static/dynamic modes, the 7-day promise window, the
passive unclear-audio / turn guard, if/elif/else fallbacks.

These run the real CallController with no LiveKit session attached (speak_static
records phrases in `spoken_log`), and a fake Jev client.
"""

import datetime as dt

import pytest

from core.controller import CallController
from core.jev_client import JevUnavailable, NoulDecision
from core.models import Borrower
from core.prompt_engine import render_auth, render_loan
from core.tools import (
    capture_dob,
    run_record_promise_to_pay,
    run_send_payment_link,
    run_verify_dob,
)


class FakeJev:
    def __init__(self, p_yes=None, fail=False):
        self.p_yes, self.fail, self.calls = p_yes, fail, 0

        class Cfg:
            jev_dob_threshold = 0.85

        self.cfg = Cfg()

    async def verify_dob(self, expected, provided, utterance):
        self.calls += 1
        if self.fail or self.p_yes is None:
            raise JevUnavailable("not configured")
        return NoulDecision(p_yes=self.p_yes, latency_ms=100.0)

    async def aclose(self):
        pass


def make_borrower(**kw) -> Borrower:
    base = dict(
        borrower_id="LUM-T1",
        name="Rajesh Sharma",
        name_hi="राजेश शर्मा",
        dob="1988-05-14",
        loan_account_last4="7821",
        registered_phone_last4="4569",
        loan_type="Personal Loan",
        emi_amount=12500,
        due_date="2026-12-05",
        days_overdue=-7,
        preferred_language="en-IN",
    )
    base.update(kw)
    return Borrower(**base)


def make_ctl(jev=None, **kw) -> CallController:
    ctl = CallController(make_borrower(**kw), "call-test", jev=jev or FakeJev(), payment_link_latency_s=0.0)
    ctl.today = dt.date(2026, 11, 28)
    return ctl


# Concrete account VALUES that must never appear before verification (instruction words like
# "never mention anything overdue" are fine — they carry no account data).
LOAN_LEAK_TERMS = ["12500", "12,500", "twelve thousand", "Personal Loan", "fifth of December", "2026-12-05", "7821", "4569", "seven, eight", "four, five, six"]


# ── auth gating ──────────────────────────────────────────────────────────────
def test_auth_prompt_contains_zero_loan_details():
    for lang in ("en-IN", "hi-IN"):
        ctl = make_ctl(preferred_language=lang)
        prompt = render_auth(ctl.state, ctl.today)
        for term in LOAN_LEAK_TERMS + ["बारह हज़ार", "पर्सनल लोन", "दिसंबर"]:
            assert term not in prompt, f"auth prompt leaked {term!r} ({lang})"
        assert "Rajesh" in prompt


def test_loan_prompt_requires_verification():
    ctl = make_ctl()
    with pytest.raises(PermissionError):
        render_loan(ctl.state, ctl.today)


async def test_verify_dob_deterministic_success_static():
    ctl = make_ctl()
    out = await run_verify_dob(ctl, "14-05-1988")
    assert out.output["status"] == "verified" and out.mode == "static" and out.reply_required is False
    assert ctl.state.verified and ctl.state.context_phase == "LOAN"
    assert ctl.state.verification_method == "deterministic" and out.output["method"] == "deterministic"
    # the context switch is internal, but the trace still shows AUTH -> LOAN
    assert out.output["context_phase_before"] == "AUTH" and out.output["context_phase_after"] == "LOAN"
    assert out.output["captured_dob"] == "14-05-1988"
    spoken = ctl.spoken_log[-1]["text"]
    assert "twelve thousand five hundred rupees" in spoken and "the fifth of December" in spoken
    assert ctl.jev.calls == 0  # Jev not needed when the parser matches


async def test_verify_dob_formats_parse_in_python_first():
    said_forms = [
        "14-05-1988", "14-05-88", "14/05/1988", "14/05/88", "14 05 1988", "1988-05-14",
        "14 May 1988", "14 May 88", "May 14 1988", "14th of May, 1988", "14-05-1988।", "१४-०५-१९८८",
        "fourteenth may nineteen eighty eight", "चौदह मई 1988",
    ]
    for said in said_forms:
        jev = FakeJev(p_yes=0.0)
        ctl = make_ctl(jev=jev)
        out = await run_verify_dob(ctl, said)
        assert out.output["status"] == "verified" and out.output["captured_dob"] == "14-05-1988", said
        assert jev.calls == 0, said


def test_capture_dob_two_digit_years():
    assert capture_dob("14-05-88") == "14-05-1988"
    assert capture_dob("01-02-05") == "01-02-2005"
    assert capture_dob("14 May") is None and capture_dob("") is None


async def test_verify_dob_dynamic_reply():
    ctl = make_ctl()
    out = await run_verify_dob(ctl, "14-05-1988", needs_dynamic_reply=True, next_focus="borrower says already paid")
    assert out.reply_required and out.mode == "dynamic"
    assert out.output["next_focus"] == "borrower says already paid"
    assert ctl.spoken_log == []  # dynamic = the LLM writes the whole reply
    assert ctl.state.verified and "Thank them briefly" in out.output["note"]


async def test_verify_dob_parser_decides_when_it_can_read_the_date():
    # a readable but wrong date: the parser's "no" stands, Jev is NOT asked
    jev = FakeJev(p_yes=0.99)
    ctl = make_ctl(jev=jev)
    out = await run_verify_dob(ctl, "14-05-78")
    assert out.output["status"] == "not_verified" and out.output["captured_dob"] == "14-05-1978"
    assert out.output["method"] == "deterministic" and out.output["confidence"] == 0.0 and jev.calls == 0
    # words the parser cannot read: only then Jev judges (pass at >= 0.85)
    ctl2 = make_ctl(jev=FakeJev(p_yes=0.84))
    out2 = await run_verify_dob(ctl2, "chaudah mai unnees sau athasi")
    assert out2.output["status"] == "not_verified" and out2.output["method"] == "jev" and ctl2.jev.calls == 1


async def test_verify_dob_unparseable_words_go_to_jev():
    # "if unsure, pass the exact words spoken": the parser cannot read it, Jev decides
    jev = FakeJev(p_yes=0.95)
    ctl = make_ctl(jev=jev)
    out = await run_verify_dob(ctl, "chaudah mai unnees sau athasi")
    assert out.output["status"] == "verified" and out.output["captured_dob"] is None and jev.calls == 1
    jev2 = FakeJev(p_yes=0.1)
    ctl2 = make_ctl(jev=jev2)
    out2 = await run_verify_dob(ctl2, "14 May")
    assert out2.output["status"] == "not_verified" and ctl2.state.failed_auth_attempts == 1


async def test_verify_dob_two_failures_close_without_disclosure():
    ctl = make_ctl(jev=FakeJev(fail=True))
    first = await run_verify_dob(ctl, "01-01-1990")
    assert first.output["status"] == "not_verified" and first.mode == "static"
    assert ctl.state.failed_auth_attempts == 1 and ctl.state.context_phase == "AUTH"
    second = await run_verify_dob(ctl, "02-02-1991")
    assert second.output["status"] == "verification_failed"
    assert ctl.state.failed_auth_attempts == 2 and not ctl.state.verified
    assert ctl.spoken_log[-1]["action"] == "HANGUP"
    for entry in ctl.spoken_log:
        for term in LOAN_LEAK_TERMS:
            assert term not in entry["text"]


async def test_verify_dob_after_verification_is_a_no_op():
    ctl = await verified_ctl()
    out = await run_verify_dob(ctl, "14-05-1988")
    assert out.output["status"] == "already_verified" and ctl.state.context_phase == "LOAN"


async def test_verify_dob_language_code_switches():
    ctl = make_ctl()
    await run_verify_dob(ctl, "14-05-1988", language_code="hi-IN")
    assert ctl.state.active_language == "hi-IN"
    assert "बारह हज़ार पाँच सौ रुपये" in ctl.spoken_log[-1]["text"]
    ctl2 = make_ctl()
    await run_verify_dob(ctl2, "14-05-1988", language_code="fr-FR")  # non-strict: keep current
    assert ctl2.state.active_language == "en-IN"


def test_only_three_live_tools():
    from core.tools import ALL_TOOLS, tools_for

    assert set(ALL_TOOLS) == {"verify_dob", "send_payment_link", "record_promise_to_pay"}
    names = lambda ts: {getattr(t, "id", None) or t.info.name for t in ts}  # noqa: E731
    assert names(tools_for("AUTH")) == {"verify_dob"}
    assert names(tools_for("LOAN")) == {"send_payment_link", "record_promise_to_pay"}


def test_verify_dob_schema_hides_the_phases():
    from core.tools import ALL_TOOLS, _schema_of

    props = _schema_of(ALL_TOOLS["verify_dob"])["parameters"]["properties"]
    assert set(props) == {"provided_dob", "language_code", "needs_dynamic_reply", "next_focus"}
    assert "DD-MM-YYYY" in props["provided_dob"]["description"]


# ── payment link ────────────────────────────────────────────────────────────
async def verified_ctl(**kw):
    ctl = make_ctl(**kw)
    await run_verify_dob(ctl, "14-05-1988")
    ctl.spoken_log.clear()
    return ctl


async def test_payment_link_requires_verification():
    ctl = make_ctl()
    out = await run_send_payment_link(ctl)
    assert out.output["status"] == "not_allowed" and not ctl.state.payment_link_sent


async def test_payment_link_success_static_with_bridge():
    ctl = await verified_ctl()
    out = await run_send_payment_link(ctl)
    assert out.output["status"] == "sent" and out.mode == "static" and not out.reply_required
    kinds = [e["kind"] for e in ctl.spoken_log]
    assert kinds == ["link_bridge", "link_sent"]
    assert "four, five, six, nine" in ctl.spoken_log[-1]["text"]
    assert ctl.state.payment_link_sent


async def test_payment_link_dynamic():
    ctl = await verified_ctl()
    out = await run_send_payment_link(ctl, needs_dynamic_reply=True, next_focus="answer UPI question")
    assert out.reply_required and out.output["next_focus"] == "answer UPI question"
    assert out.output["phone_last4_spoken"] == "four, five, six, nine"
    assert [e["kind"] for e in ctl.spoken_log] == ["link_bridge"]
    assert "four, five, six, nine" in out.output["note"]


@pytest.mark.parametrize(
    "error,kind",
    [
        ("SMS_GATEWAY_TIMEOUT", "link_error_timeout"),
        ("RATE_LIMITED", "link_error_rate_limited"),
        ("INVALID_NUMBER", "link_error_invalid_number"),
        ("SOMETHING_NEW", "link_error_generic"),  # generic else
    ],
)
async def test_payment_link_errors(error, kind):
    ctl = await verified_ctl()
    ctl.state.borrower.simulate_link_error = error  # bypass Literal validation for the generic case
    out = await run_send_payment_link(ctl)
    assert out.output["status"] == "failed" and out.output["error"] == error
    assert not ctl.state.payment_link_sent and ctl.state.payment_link_error == error
    assert ctl.spoken_log[-1]["kind"] == kind
    assert ctl.state.escalate_to_human == (error == "INVALID_NUMBER")


async def test_payment_link_not_resent():
    ctl = await verified_ctl()
    await run_send_payment_link(ctl)
    again = await run_send_payment_link(ctl)
    assert again.output["status"] == "already_sent"


# ── promise to pay: 7-day window ────────────────────────────────────────────
async def test_promise_within_seven_days_static_and_dynamic():
    ctl = await verified_ctl()  # today = 2026-11-28
    out = await run_record_promise_to_pay(ctl, "2026-12-03", needs_dynamic_reply=True)
    assert out.output["status"] == "recorded" and out.reply_required and out.output["days_away"] == 5
    assert out.output["promised_date_spoken"] == "Thursday, the third of December"
    assert ctl.state.promise_to_pay_date == "2026-12-03"
    assert ctl.spoken_log == [] and "Thursday, the third of December" in out.output["note"]
    # dynamic: NO forced hang-up; the LLM decides (send the link, transfer, or close with <HANGUP>)
    assert ctl._expected_action is None and ctl.state.pending_action is None and ctl.state.end_reason is None
    assert "Call send_payment_link if they asked for a link" in out.output["note"] and "<TRANSFER>" in out.output["note"]
    ctl2 = await verified_ctl()
    out2 = await run_record_promise_to_pay(ctl2, "2026-12-05")  # exactly 7 days: still inside
    last = ctl2.spoken_log[-1]
    assert out2.output["status"] == "recorded" and not out2.reply_required
    assert last["text"] == "Got it, I've noted your payment for Saturday, the fifth of December. Thank you for your time. Have a nice day."
    assert last["action"] == "HANGUP"  # the tool ends the call: no payment link offer


async def test_promise_line_never_offers_the_link():
    for sent in (False, True):
        ctl = await verified_ctl()
        if sent:
            await run_send_payment_link(ctl)
        await run_record_promise_to_pay(ctl, "2026-12-01")
        assert "link" not in ctl.spoken_log[-1]["text"] and ctl.spoken_log[-1]["action"] == "HANGUP"


async def test_promise_over_seven_days_is_recorded_at_once_with_a_nudge():
    ctl = await verified_ctl()
    out = await run_record_promise_to_pay(ctl, "2026-12-10")  # 12 days away: recorded on the FIRST call
    assert out.output["status"] == "recorded_far" and out.output["days_away"] == 12 and not out.reply_required
    assert ctl.state.promise_to_pay_date == "2026-12-10" and len(ctl.spoken_log) == 1
    last = ctl.spoken_log[-1]
    assert last["text"] == (
        "I've noted your payment for Thursday, the tenth of December. Since that's more than a week away, "
        "please try to pay earlier if you can. Thank you for your time. Have a nice day."
    )
    assert last["action"] == "HANGUP" and last["kind"] == "promise_far_close"
    assert ctl.state.end_reason is None  # committed only when the HANGUP actually runs (a barge-in can still change it)
    loan = render_loan(ctl.state, ctl.today)
    assert "asked once for an earlier date" not in loan and "ptp_reask_count" not in loan


async def test_promise_over_seven_days_dynamic_lets_the_llm_decide():
    ctl = await verified_ctl()
    out = await run_record_promise_to_pay(ctl, "2026-12-10", needs_dynamic_reply=True, next_focus="caller asked for the payment link")
    assert out.output["status"] == "recorded_far" and out.reply_required and ctl.spoken_log == []
    assert ctl.state.promise_to_pay_date == "2026-12-10" and out.output["next_focus"] == "caller asked for the payment link"
    assert ctl._expected_action is None and ctl.state.pending_action is None and ctl.state.end_reason is None
    note = out.output["note"]
    assert "more than a week away" in note and "Call send_payment_link if they asked for a link" in note and "<HANGUP>" in note


async def test_a_later_date_simply_replaces_the_earlier_one():
    ctl = await verified_ctl()
    await run_record_promise_to_pay(ctl, "2026-12-20", needs_dynamic_reply=True)
    out = await run_record_promise_to_pay(ctl, "2026-12-04", needs_dynamic_reply=True)
    assert out.output["status"] == "recorded" and ctl.state.promise_to_pay_date == "2026-12-04"


async def test_promise_over_seven_days_hindi_line():
    ctl = await verified_ctl(preferred_language="hi-IN")
    await run_record_promise_to_pay(ctl, "2026-12-15")
    text = ctl.spoken_log[-1]["text"]
    assert "एक हफ्ते से ज़्यादा दूर" in text and "पहले payment" in text and ctl.spoken_log[-1]["action"] == "HANGUP"
    assert len(ctl.spoken_log) == 1


async def test_promise_bad_dates_clarify():
    ctl = await verified_ctl()
    assert (await run_record_promise_to_pay(ctl, "next friday")).output["status"] == "clarify_date"
    assert (await run_record_promise_to_pay(ctl, "2026-11-01")).output["status"] == "clarify_date"
    assert ctl.state.promise_to_pay_date is None


# ── turn ceiling: a counter, never the caller's words ───────────────────────
def test_turn_ceiling_counts_turns_not_words():
    ctl = make_ctl()
    ctl.max_user_turns = 4
    assert [ctl.count_user_turn() for _ in range(4)] == [False, False, False, True]
    ctl2 = make_ctl()
    ctl2.max_user_turns = 3
    assert [ctl2.count_user_turn() for _ in ("", ".", "?")] == [False, False, True]  # the text plays no part


def test_no_hidden_word_triggers_left():
    import importlib.util

    for mod in ("core.fast_path", "core.language"):
        assert importlib.util.find_spec(mod) is None, mod
    from core import controller

    assert not hasattr(controller.CallController, "screen_user_turn")
