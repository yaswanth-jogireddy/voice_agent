"""Regression tests for the CALL_AUDIT.md fixes and the configurable dispositions."""

from __future__ import annotations

import asyncio
import datetime as dt
import pathlib
from types import SimpleNamespace

import httpx
import pytest
from livekit.agents import StopResponse, ToolResult, llm

from core import first_message, outcome_config as oc, prompt_engine, prompt_store, silence_lines, tool_config
from core.config import settings
from core.controller import OnceTask
from core.jev_client import JevClient, JevUnavailable, NoulDecision
from core.models import CallState
from core.outcome_builder import build_outcome, fallback_outcome
from core.storage import load_borrowers
from core.tools import _timed, continue_in_new_phase, run_record_promise_to_pay, run_send_payment_link, run_verify_dob
from tests.test_tools import FakeJev, make_borrower, make_ctl, verified_ctl

TODAY = dt.date(2026, 11, 28)


# ── fakes ────────────────────────────────────────────────────────────────────
class FakeHandle:
    _n = 0

    def __init__(self, hid: str | None = None, *, interrupted: bool = False, error: BaseException | None = None):
        FakeHandle._n += 1
        self.id = hid or f"speech_{FakeHandle._n}"
        self.interrupted = interrupted
        self._error = error
        self._cbs: list = []

    def exception(self):
        return self._error

    def add_done_callback(self, cb):
        self._cbs.append(cb)

    def finish(self):
        for cb in self._cbs:
            cb(self)


class FakeSession:
    def __init__(self, *, fail: bool = False):
        self.fail = fail
        self.replies: list = []
        self.says: list = []
        self.agent_state = "listening"
        self.user_state = "listening"
        self.current_speech = None
        self.handlers: dict = {}

    def generate_reply(self, **kw):
        if self.fail:
            raise RuntimeError("session closing")
        h = FakeHandle()
        self.replies.append((kw, h))
        return h

    def say(self, text, **kw):
        h = FakeHandle()
        self.says.append((text, kw, h))
        return h

    def on(self, event, cb):
        self.handlers[event] = cb


def _jev_settings():
    import dataclasses

    return dataclasses.replace(settings, jev_api_key="test-key", jev_api_url="http://jev.test/v1/decide")


def _loan_state(**kw) -> CallState:
    borrower = kw.pop("borrower", None) or make_borrower()
    s = CallState(call_id="t", borrower=borrower, verified=True, context_phase="LOAN", end_reason="HANGUP", **kw)
    s.transcript.append({"role": "user", "text": "I'll pay then"})
    return s


class NoJev:
    """Fails the test if the outcome step talks to Jev."""

    async def classify_call(self, *a, **kw):
        raise AssertionError("Jev must not be called")


# ── 1. DOB gate ──────────────────────────────────────────────────────────────
async def test_jev_outage_on_dob_is_technical_recovery_and_uses_no_attempt():
    ctl = make_ctl(jev=FakeJev(fail=True))
    res = await _timed(ctl, "verify_dob", {"provided_dob": "I dont remember exactly"}, run_verify_dob(ctl, "I dont remember exactly"))
    assert isinstance(res, ToolResult) and res.output["status"] == "error" and res.reply_required is False
    assert ctl.state.failed_auth_attempts == 0 and not ctl.state.verified
    assert ctl.spoken_log[-1]["kind"] == "tool_error" and "once more" in ctl.spoken_log[-1]["text"]
    out = await run_verify_dob(ctl, "01-01-1990")  # both attempts are still there
    assert out.output["status"] == "not_verified" and out.output["attempts_remaining"] == 1


def test_no_borrower_dob_appears_in_the_tool_schema():
    src = pathlib.Path(__file__).resolve().parents[1].joinpath("core", "tools.py").read_text(encoding="utf-8")
    for b in load_borrowers():
        y, m, d = b.dob.split("-")
        assert f"{d}-{m}-{y}" not in src and f"{d}-{m}-{y[2:]}" not in src, b.borrower_id


# ── 2. finalize owned once, shielded from a cancelled caller ─────────────────
async def test_finalize_survives_the_end_call_task_being_cancelled():
    ctl = make_ctl()
    once = OnceTask("finalize-test")
    runs: list[str] = []
    gate = asyncio.Event()

    async def finalize_work(reason: str) -> None:
        runs.append(reason)
        await gate.wait()  # e.g. Jev classifying
        runs.append("persisted")

    async def on_end_call() -> None:
        await once.run(lambda: finalize_work("HANGUP"))

    end_task = ctl._spawn(on_end_call())
    await asyncio.sleep(0)
    await ctl.aclose()  # the caller hangs up mid-classification: shutdown cancels controller work
    await asyncio.sleep(0)
    assert end_task.cancelled() and runs == ["HANGUP"]
    shutdown = asyncio.ensure_future(once.run(lambda: finalize_work("USER_DISCONNECT")))  # joins, never restarts
    await asyncio.sleep(0)
    assert not shutdown.done()
    gate.set()
    await shutdown
    assert runs == ["HANGUP", "persisted"]


def test_worker_uses_the_owned_finalize_and_registers_shutdown_first():
    src = pathlib.Path(__file__).resolve().parents[1].joinpath("voice", "agent_worker.py").read_text(encoding="utf-8")
    assert "OnceTask(" in src and "finalized = asyncio.Event()" not in src
    assert src.index("ctx.add_shutdown_callback(on_shutdown)") < src.index("build_stt_for(")
    assert "today=ctl.today" in src


# ── 3. dynamic verify gets a fresh reply with the LOAN tools ─────────────────
async def test_dynamic_verify_suppresses_the_auto_reply_and_asks_for_a_fresh_one():
    ctl = make_ctl()
    out = await run_verify_dob(ctl, "14-05-1988", needs_dynamic_reply=True, next_focus="caller asked for the link")
    assert out.reply_required and ctl.state.context_phase == "LOAN"
    session = FakeSession()
    ctl.session = session
    handle = FakeHandle("tool_speech")
    res = continue_in_new_phase(ctl, SimpleNamespace(speech_handle=handle), out.to_tool_result())
    assert isinstance(res, ToolResult) and res.reply_required is False and res.output["status"] == "verified"
    assert session.replies == []  # nothing until the tool's speech has finished
    handle.finish()
    assert len(session.replies) == 1 and session.replies[0][0] == {"tool_choice": "auto"}
    # skipped when the handle was interrupted, a newer caller turn arrived, or the call is closing
    for setup in ("interrupted", "newer_turn", "closing"):
        h = FakeHandle()
        continue_in_new_phase(ctl, SimpleNamespace(speech_handle=h), out.to_tool_result())
        if setup == "interrupted":
            h.interrupted = True
        elif setup == "newer_turn":
            ctl.user_turn_count += 1
        else:
            ctl._closing = True
        h.finish()
    assert len(session.replies) == 1
    # other results (static verify, failures) pass through untouched
    passthrough = {"status": "not_verified"}
    assert continue_in_new_phase(ctl, SimpleNamespace(speech_handle=FakeHandle()), passthrough) is passthrough


# ── 4. closing actions bound to their own handle; barge-in; end_reason ───────
async def test_closing_action_fires_only_after_its_own_handle():
    ctl = make_ctl()
    ctl.session = FakeSession()
    ctl.expect_closing_action("HANGUP", "tool_speech", kind="promise_recorded")
    older = FakeHandle("older")
    ctl._speech_text_chars["older"] = 20
    ctl._on_speech_done(older)  # an older line finishing is NOT the closing line
    assert ctl.state.pending_action is None and ctl._expected_action is not None
    ctl._speech_text_chars["tool_speech"] = 30  # the LLM's goodbye played on the tool's own handle
    ctl._on_speech_done(FakeHandle("tool_speech"))
    await ctl._action_task
    assert ctl.ended.is_set() and ctl.state.end_reason == "HANGUP" and ctl._expected_action is None


async def test_barge_in_disarms_the_closing_action_and_the_real_reason_is_kept():
    ctl = make_ctl()
    ctl.session = FakeSession()
    ctl.expect_closing_action("HANGUP", "goodbye")
    ctl._speech_text_chars["goodbye"] = 25
    ctl._on_speech_done(FakeHandle("goodbye", interrupted=True))
    assert ctl._expected_action is None and ctl.state.pending_action is None
    later = FakeHandle("later")
    ctl._speech_text_chars["later"] = 10
    ctl._on_speech_done(later)
    assert not ctl.ended.is_set() and ctl._action_task is None  # a stale expectation can't end a later line
    # a TAGGED closing line that is interrupted clears both the tag and the expectation
    ctl.expect_closing_action("HANGUP", "g2")
    ctl.state.pending_action, ctl._pending_action_speech_id = "HANGUP", "g2"
    ctl._on_speech_done(FakeHandle("g2", interrupted=True))
    assert ctl.state.pending_action is None and ctl._expected_action is None
    ctl.end_after_speech("TRANSFER", "t1")  # the caller then asked for a human
    ctl._on_speech_done(FakeHandle("t1"))
    await ctl._action_task
    assert ctl.state.end_reason == "TRANSFER"


async def test_far_promise_does_not_stamp_the_end_reason_before_the_goodbye_plays():
    ctl = await verified_ctl()
    out = await run_record_promise_to_pay(ctl, "2026-12-20")
    assert out.output["status"] == "recorded_far" and ctl.spoken_log[-1]["action"] == "HANGUP"
    assert ctl.state.end_reason is None


async def test_failed_or_empty_llm_goodbye_falls_back_to_the_static_line():
    ctl = make_ctl()
    s = FakeSession()
    ctl.session = s
    ctl.close_with_llm("say goodbye", "We'll call you back a little later. Thank you, have a nice day.", "silence_close", deadline_s=60)
    kw, h = s.replies[-1]
    assert kw["tool_choice"] == "none" and kw["allow_interruptions"] is False
    ctl._on_speech_done(h)  # the LLM goodbye said nothing
    assert ctl.spoken_log[-1]["kind"] == "silence_close" and ctl.spoken_log[-1]["action"] == "HANGUP"
    assert s.says[-1][0].endswith("<HANGUP>") and s.says[-1][1]["allow_interruptions"] is False
    await ctl.aclose()


async def test_caller_turns_get_no_reply_while_the_call_is_closing():
    from core.agent import LumenAgent

    ctl = make_ctl()
    agent = LumenAgent(ctl)
    ctl._closing = True
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["hello?"]))
    assert ctl.state.transcript[-1]["dropped"] == "closing"


# ── 5. silence watchdog ──────────────────────────────────────────────────────
async def test_close_arms_the_hard_deadline_before_any_speech():
    ctl = make_ctl()
    ctl.session = FakeSession(fail=True)  # generate_reply raises: static fallback
    ctl.close_with_llm("bye", "Thank you, have a nice day.", "max_duration_close", deadline_s=0.05)
    assert ctl.closing and ctl.spoken_log[-1]["kind"] == "max_duration_close"
    await asyncio.sleep(0.15)
    assert ctl.ended.is_set()
    ctl2 = make_ctl()  # static mode, and no speech can play at all: the deadline still ends the call
    ctl2.close_with_llm("bye", "Bye.", "silence_close", deadline_s=0.05, use_llm=False)
    await asyncio.sleep(0.15)
    assert ctl2.ended.is_set()


async def test_silence_watchdog_stops_when_the_session_closes():
    from voice.silence_manager import SilenceManager

    ctl = make_ctl()
    s = FakeSession()
    ctl.session = s
    sm = SilenceManager(s, ctl, checkin_s=0.05, hangup_s=5, max_duration_s=300, tick_s=0.01)
    sm.start()
    task = sm._task
    s.handlers["close"](None)  # the caller hung up: LiveKit closes the session
    await asyncio.sleep(0.15)  # well past checkin_s
    assert sm._task is None and task.done()
    assert s.replies == [] and sm.stage == 0  # no check-in into the closed session


async def test_silence_watchdog_starts_from_the_live_session_state_and_checkin_falls_back():
    from voice.silence_manager import SilenceManager

    ctl = make_ctl()
    s = FakeSession()
    ctl.session = s
    sm = SilenceManager(s, ctl, checkin_s=5, hangup_s=5, max_duration_s=300)
    assert sm.agent_state == "initializing"
    sm.start()
    try:
        assert sm.agent_state == "listening" and not sm._busy()
        sm._llm_line("silence_checkin", "Hello, are you still there?", "silence_checkin")
        _, h = s.replies[-1]
        h.finish()  # the LLM check-in said nothing
        assert ctl.spoken_log[-1]["text"] == "Hello, are you still there?"
        n = len(ctl.spoken_log)
        sm._llm_line("silence_checkin", "Hello, are you still there?", "silence_checkin")
        _, h2 = s.replies[-1]
        ctl._speech_text_chars[h2.id] = 12  # this one spoke
        h2.finish()
        sm._llm_line("silence_checkin", "Hello, are you still there?", "silence_checkin")
        _, h3 = s.replies[-1]
        ctl.user_turn_count += 1  # the caller came back before it finished
        h3.finish()
        assert len(ctl.spoken_log) == n
    finally:
        sm.stop()


# ── 6. partial / malformed Jev replies ───────────────────────────────────────
async def test_jev_answers_are_decoded_independently(monkeypatch):
    jev = JevClient(_jev_settings())
    answers: dict = {}

    async def fake_decide(state, questions, retries=1):
        return answers, 12.0

    monkeypatch.setattr(jev, "decide", fake_decide)
    both = {"outcome": {}, "needs_human_escalation": {}}
    answers = {"outcome": {"choice": None}, "needs_human_escalation": {"noul": 1.0}}
    choice, esc = await jev.classify_call("t", {}, both)
    assert choice is None and esc is not None and esc.p_yes == 1.0
    answers = {"outcome": {"choice": "already_paid", "confidence": 0.9}, "needs_human_escalation": {"noul": "abc"}}
    choice, esc = await jev.classify_call("t", {}, both)
    assert choice is not None and choice.choice == "already_paid" and esc is None
    for bad in ("nan", float("inf"), 1.5, -0.1, True, "x"):
        with pytest.raises(JevUnavailable):
            JevClient._prob(bad, "p")
    await jev.aclose()


async def test_jev_non_object_response_is_unavailable():
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=[1, 2]))
    jev = JevClient(_jev_settings(), http=httpx.AsyncClient(transport=transport))
    with pytest.raises(JevUnavailable):
        await jev.decide({}, {"q": {"type": "noul", "instructions": "?"}}, retries=0)
    await jev.aclose()


async def test_a_missing_outcome_answer_keeps_a_valid_escalation():
    class PartialJev:
        async def classify_call(self, transcript, flags, questions):
            return None, NoulDecision(p_yes=1.0, latency_ms=5.0)

    rec = await build_outcome(_loan_state(), PartialJev(), use_llm_notes=False, today=TODAY)
    assert rec.outcome_source == "fallback" and rec.outcome_record.escalate_to_human
    assert rec.escalation_source == "jev" and rec.escalation_confidence == 1.0

    class NoEscalationJev:
        async def classify_call(self, transcript, flags, questions):
            from core.jev_client import ChoiceDecision

            return ChoiceDecision("already_paid", 0.9, {}, 5.0), None

    rec2 = await build_outcome(_loan_state(), NoEscalationJev(), use_llm_notes=False, today=TODAY)
    assert rec2.outcome_record.outcome == "already_paid" and rec2.escalation_confidence is None
    assert rec2.outcome_record.escalate_to_human is False


# ── 8. call date, not the host clock ─────────────────────────────────────────
async def test_outcome_uses_the_call_date_not_the_host_clock():
    overdue = make_borrower(days_overdue=5, due_date="2026-11-23")

    def st():
        return _loan_state(borrower=overdue, promise_to_pay_date="2026-11-29")

    rec = await build_outcome(st(), NoJev(), use_llm_notes=False, today=dt.date(2026, 11, 28))
    assert rec.outcome_record.outcome == "promised_later_date" and rec.call_date == "2026-11-28"
    rec2 = await build_outcome(st(), NoJev(), use_llm_notes=False, today=dt.date(2026, 11, 30))
    assert rec2.outcome_record.outcome == "will_pay_on_time" and rec2.call_date == "2026-11-30"
    facts = oc.facts_from_state(st(), today=dt.date(2026, 11, 28))
    assert facts["today_iso"] == "2026-11-28" and facts["ptp_days_away"] == 1 and facts["ptp_within_7_days"] is True
    assert fallback_outcome(st(), dt.date(2026, 11, 28)) == "promised_later_date"
    assert fallback_outcome(st(), dt.date(2026, 11, 30)) == "will_pay_on_time"


# ── 9. guards ────────────────────────────────────────────────────────────────
async def test_promise_tool_is_refused_before_verification():
    ctl = make_ctl()
    out = await run_record_promise_to_pay(ctl, "2026-12-01")
    assert out.output["status"] == "not_allowed" and ctl.state.promise_to_pay_date is None


def test_empty_system_prompt_falls_back_to_the_shipped_default(monkeypatch):
    env = prompt_engine.make_env({prompt_engine.TEMPLATE_NAME: "{{ missing.nested }}", prompt_engine.DEFAULT_TEMPLATE_NAME: "Shipped default for {{ first_name }}"})
    monkeypatch.setattr(prompt_engine, "_env", env)
    assert prompt_engine.render_auth(make_ctl().state, TODAY) == "Shipped default for Rajesh"
    _, warnings = prompt_store.render_preview(make_borrower(), "AUTH", "en-IN", template_override="{{ missing.nested }}", today=TODAY)
    assert any("renders EMPTY" in w for w in warnings)


def test_unknown_filters_are_validation_errors_not_crashes():
    bad = "{{ first_name | no_such_filter }}"
    with pytest.raises(prompt_store.PromptSyntaxError):
        prompt_store._syntax_check(bad)
    assert prompt_store.render_preview(make_borrower(), "AUTH", "en-IN", template_override=bad, today=TODAY)[1][0].startswith("Syntax error")
    with pytest.raises(first_message.FirstMessageError):
        first_message._check(bad)
    with pytest.raises(silence_lines.SilenceLineError):
        silence_lines._check(bad)
    with pytest.raises(tool_config.ToolTemplateError):
        tool_config._syntax(bad)
    with pytest.raises(oc.OutcomeConfigError):
        oc._check_rules("{{ verified | no_such_filter }}")


# ── Part 2: a custom Python-only disposition settles with ZERO Jev requests ──
PTP_1_7_RULE = (
    "{% if ptp_days_away is not none and ptp_days_away >= 1 and ptp_days_away <= 7 %}ptp_1_7"
    "{% elif promise_to_pay_date %}promised_later_date{% endif %}"
)


async def test_custom_ptp_1_7_disposition_resolves_in_python_with_zero_jev_requests():
    # the rule alone defines ptp_1_7: it does not have to be declared in config.json
    oc.save_rules(PTP_1_7_RULE)
    requests: list = []

    def handler(req):
        requests.append(req)
        return httpx.Response(200, json={"answers": {"outcome": {"choice": "already_paid", "confidence": 0.9}, "needs_human_escalation": {"noul": 0.1}}})

    jev = JevClient(_jev_settings(), http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    rec = await build_outcome(_loan_state(promise_to_pay_date="2026-12-01"), jev, use_llm_notes=False, today=TODAY)
    assert rec.outcome_record.outcome == "ptp_1_7" and rec.outcome_source == "rule" and rec.jev_skipped
    assert requests == [] and rec.escalation_confidence is None
    # a promise 12 days out matches the next rule: still no request
    rec2 = await build_outcome(_loan_state(promise_to_pay_date="2026-12-10"), jev, use_llm_notes=False, today=TODAY)
    assert rec2.outcome_record.outcome == "promised_later_date" and requests == []
    # no rule match: the else-JSON runs in Jev, with exactly its outcome ids as the choices
    rec3 = await build_outcome(_loan_state(), jev, use_llm_notes=False, today=TODAY)
    assert len(requests) == 1 and rec3.outcome_source == "jev" and not rec3.jev_skipped
    import json

    asked = json.loads(requests[0].content)["questions"]
    assert asked["outcome"]["criteria"] == oc.DEFAULT_CONFIG["outcome"] and "ptp_1_7" not in asked["outcome"]["criteria"]
    assert asked["outcome"]["instructions"] == oc.DEFAULT_CONFIG["outcome_prompt"]
    assert asked["needs_human_escalation"]["instructions"] == oc.DEFAULT_CONFIG["escalation_prompt"]
    await jev.aclose()
    # the preview says the same thing before anything runs
    plan = oc.plan(oc.facts_from_state(_loan_state(promise_to_pay_date="2026-12-01"), today=TODAY))
    assert plan["will_call_jev"] is False and "ptp_1_7" in plan["skip_reason"] and plan["questions"] == {}


# ── a spoken fixed line IS the reply: no LLM line on top of it ─────────────────
async def test_a_fixed_line_is_never_followed_by_an_llm_reply():
    ctl = make_ctl()
    retry = await run_verify_dob(ctl, "01-01-1990", needs_dynamic_reply=True, next_focus="caller is in a hurry")
    assert retry.output["status"] == "not_verified" and retry.reply_required is False and len(ctl.spoken_log) == 1
    close = await run_verify_dob(ctl, "02-02-1991", needs_dynamic_reply=True, next_focus="caller asked why we called")
    assert close.output["status"] == "verification_failed" and close.reply_required is False
    assert len(ctl.spoken_log) == 2 and ctl.spoken_log[-1]["action"] == "HANGUP"
    failed = make_ctl(simulate_link_error="SMS_GATEWAY_TIMEOUT")
    await run_verify_dob(failed, "14-05-1988")
    out = await run_send_payment_link(failed, needs_dynamic_reply=True, next_focus="caller wants to pay today")
    assert out.output["status"] == "failed" and out.reply_required is False
    # where the template is silent for a dynamic reply, the LLM still writes it
    ok = make_ctl()
    v = await run_verify_dob(ok, "14-05-1988", needs_dynamic_reply=True, next_focus="caller also asked for the link")
    assert v.output["status"] == "verified" and v.reply_required is True and ok.spoken_log == []


def test_related_party_and_wrong_number_are_separate_outcomes():
    out = oc.DEFAULT_CONFIG["outcome"]
    assert "wrong_number_or_family" not in out
    assert "does not know the borrower" in out["wrong_number"]
    assert "knows the borrower" in out["related_party"] and "verification never happened" in out["related_party"]
    assert "date of birth that did not match" in out["verification_failed"]
