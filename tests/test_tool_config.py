"""Tools tab: Input (description + params) → function → Response → Output (say.j2 / return.j2)."""

import datetime as dt
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from core import tool_config as tc
from core.config import settings
from core.models import CallState
from core.prompts import static_phrases as phrases
from core.tools import ALL_TOOLS, _schema_of, run_record_promise_to_pay, run_send_payment_link, run_verify_dob, tools_for
from tests.test_tools import LOAN_LEAK_TERMS, make_borrower, make_ctl

TODAY = dt.date(2026, 11, 28)


def _state(borrower, lang, verified):
    s = CallState(call_id="t", borrower=borrower, active_language=lang)
    if verified:
        s.verified, s.context_phase = True, "LOAN"
    return s


def _write(tool: str, part: str, text: str) -> None:
    tc.EDIT_DIR.mkdir(parents=True, exist_ok=True)
    (tc.EDIT_DIR / f"{tool}.{part}.j2").write_text(text, encoding="utf-8")


def _edit(tool: str, part: str, old: str, new: str) -> None:
    src = tc.default_source(tool, part)
    assert old in src, old
    _write(tool, part, src.replace(old, new))


def _builtin(tool: str) -> dict:
    sch = _schema_of(ALL_TOOLS[tool])
    return {"description": sch["description"], "params": {k: v.get("description", "") for k, v in sch["parameters"]["properties"].items()}}


def say(tool, status, state, inp=None, module=None, **resp):
    return tc.output(tool, inp or {}, {"status": status, **resp}, state, TODAY, module)[0]


# ── templates ────────────────────────────────────────────────────────────────
def test_output_templates_are_plain_jinja_grouped_by_module():
    for t in tc.TOOLS:
        for part in tc.PARTS:
            src = tc.default_source(t.name, part)
            assert "{#" not in src and "set note" not in src, (t.name, part)  # no comments, no hidden outputs
        if t.callable:
            assert "context_phase ==" in tc.default_source(t.name, "return")
    assert tc.phases_for("verify_dob") == ["AUTH"] and tc.phases_for("send_payment_link") == ["LOAN"]
    assert tc.phases_for("record_promise_to_pay") == ["LOAN"]
    assert [t.name for t in tc.TOOLS] == ["verify_dob", "send_payment_link", "record_promise_to_pay", "call"]


@pytest.mark.parametrize("lang", ["en-IN", "hi-IN"])
@pytest.mark.parametrize("days", [-7, 0, 8])
def test_default_say_lines_match_the_original_phrases(lang, days):
    b = make_borrower(days_overdue=days)
    auth, loan = _state(b, lang, False), _state(b, lang, True)
    n = tc.collapse
    from core import first_message

    assert first_message.render(auth, TODAY) == n(phrases.opening_greeting(b, lang))
    assert say("call", "tool_error", auth) == n(phrases.generic_tool_error(lang))
    assert say("verify_dob", "verified", loan, {"needs_dynamic_reply": False}, module="AUTH") == n(phrases.verified_intro(b, lang))
    assert say("verify_dob", "verified", loan, {"needs_dynamic_reply": True}, module="AUTH") == ""  # dynamic: the LLM replies
    assert say("verify_dob", "not_verified", auth) == n(phrases.auth_retry(lang))
    assert say("verify_dob", "verification_failed", auth) == n(phrases.auth_failed_close(lang))
    assert say("send_payment_link", "in_progress", loan) == n(phrases.payment_link_bridge(lang))
    from core.formatters import spell_digits

    assert say("send_payment_link", "sent", loan, phone_last4_spoken=spell_digits(b.registered_phone_last4, lang)) == n(phrases.payment_link_sent(b, lang))
    for err in ("SMS_GATEWAY_TIMEOUT", "RATE_LIMITED", "INVALID_NUMBER", "SOMETHING_ELSE"):
        assert say("send_payment_link", "failed", loan, error=err) == n(phrases.payment_link_error(err, lang))
    spoken = "Thursday, the third of December"
    recorded = say("record_promise_to_pay", "recorded", loan, promised_date="2026-12-03", promised_date_spoken=spoken)
    if lang == "en-IN":  # noted, thank you, goodbye: no payment link offer
        assert recorded == f"Got it, I've noted your payment for {spoken}. Thank you for your time. Have a nice day."
    else:
        assert spoken in recorded and "payment की तारीख" in recorded and "link" not in recorded


@pytest.mark.parametrize("tool", [t.name for t in tc.TOOLS])
def test_every_scenario_renders_cleanly(tool):
    p = tc.preview(tool, make_borrower(), "en-IN", today=TODAY)
    assert p["errors"] == {} and p["warnings"] == [], p
    for g in p["modules"]:
        for row in g["rows"]:
            assert row["issues"] == [], row
            assert row["say"] or row["return"], row  # every outcome does something


def test_input_and_response_drive_the_output():
    out = tc.preview("verify_dob", make_borrower(), "en-IN", today=TODAY)
    rows = {r["title"]: r for r in out["modules"][0]["rows"]}
    assert rows["Verified"]["reply"] == "tool speaks — no LLM reply" and rows["Verified"]["say"].startswith("Thank you, Rajesh")
    assert rows["Verified · dynamic"]["say"] == "" and rows["Verified · dynamic"]["reply"] == "LLM replies"
    assert "call verify_dob again" in rows["Wrong date, first attempt"]["return"]
    ptp = {r["title"]: r for r in tc.preview("record_promise_to_pay", make_borrower(), "en-IN", today=TODAY)["modules"][0]["rows"]}
    far, far_dyn = ptp["More than 7 days"], ptp["More than 7 days · dynamic"]
    assert "more than a week away" in far["say"] and "pay earlier if you can" in far["say"] and far["reply"] == "tool speaks — no LLM reply"
    assert far_dyn["say"] == "" and far_dyn["reply"] == "LLM replies" and "Call send_payment_link" in far_dyn["return"]
    assert not any("first time" in t or "again" in t for t in ptp)  # no re-ask loop any more


def test_unverified_context_cannot_leak_loan_fields():
    _edit(
        "verify_dob", "say",
        "That doesn't match our records.",
        "No {{ emi_amount | spell_number(language_code) }} {{ due_date }} {{ registered_phone_last4 | spell_digits(language_code) }} {{ loan_type }}.",
    )
    text = say("verify_dob", "not_verified", _state(make_borrower(), "en-IN", False))
    assert text.startswith("No . Could you please")
    for term in LOAN_LEAK_TERMS:
        assert term not in text


# ── runtime ──────────────────────────────────────────────────────────────────
async def test_edited_templates_are_used_and_empty_say_means_the_llm_replies():
    _edit("verify_dob", "say", "Thank you, {{ first_name }}, you're verified. This is a friendly reminder",
          "Verified, {{ first_name }} ({{ response.captured_dob }}). This is a friendly reminder")
    _edit("verify_dob", "return", "The EMI reminder has ALREADY been spoken", "Custom return. The EMI reminder has ALREADY been spoken")
    ctl = make_ctl()
    res = await run_verify_dob(ctl, "14th of May, 1988")
    assert ctl.spoken_log[-1]["text"].startswith("Verified, Rajesh (14-05-1988). This is a friendly reminder")
    assert res.output["note"].startswith("Custom return.") and not res.reply_required
    # remove the recorded line -> nothing spoken, the LLM writes the reply
    src = tc.default_source("record_promise_to_pay", "say")
    _write("record_promise_to_pay", "say", src.replace('response.status == "recorded"', 'response.status == "never"'))
    ctl2 = make_ctl()
    await run_verify_dob(ctl2, "14-05-1988")
    out = await run_record_promise_to_pay(ctl2, "2026-12-03")
    assert out.reply_required and ctl2.spoken_log[-1]["kind"] == "verified_intro"


def test_modules_decide_where_the_tool_is_offered():
    assert "verify_dob" in [t.info.name for t in tools_for("AUTH")]
    for part in tc.PARTS:
        _edit("verify_dob", part, 'context_phase == "AUTH"', 'context_phase == "LOAN"')
    assert "verify_dob" not in [t.info.name for t in tools_for("AUTH")] and tc.phases_for("verify_dob") == ["LOAN"]
    _edit("record_promise_to_pay", "return", '{% if context_phase == "LOAN" %}', '{% if context_phase == "LOAN" or context_phase == "AUTH" %}')
    assert [t.info.name for t in tools_for("AUTH")] == ["record_promise_to_pay"]
    tc.reset("record_promise_to_pay", "return")
    assert "record_promise_to_pay" not in [t.info.name for t in tools_for("AUTH")]


async def test_safety_nets():
    # a broken template falls back to the shipped default
    _write("send_payment_link", "say", tc.default_source("send_payment_link", "say").replace("Sure, sending that link over right now...", "{{ 1 / 0 }}"))
    ctl = make_ctl()
    await run_verify_dob(ctl, "14-05-1988")
    await run_send_payment_link(ctl)
    assert [x["kind"] for x in ctl.spoken_log[-2:]] == ["link_bridge", "link_sent"]
    assert ctl.spoken_log[-2]["text"] == tc.collapse(phrases.payment_link_bridge("en-IN"))
    # the crash line can never be empty
    _write("call", "say", "")
    assert say("call", "tool_error", _state(make_borrower(), "en-IN", False)).startswith("I hit a small technical glitch")


def test_save_blocks_only_on_syntax():
    b = make_borrower()
    with pytest.raises(tc.ToolTemplateError, match="line"):
        tc.save("verify_dob", "say", "{% if response.status == 'x' %}open", b)
    out = tc.save("send_payment_link", "return", tc.default_source("send_payment_link", "return").replace("Caller is not verified.", "Caller is not verified. {{ my_custom_var }}"), b)
    assert any("my_custom_var" in w for w in out["warnings"]) and out["modified"]["return"] and not out["modified"]["say"]


# ── Input: description + params (Jinja, not per customer) ────────────────────
def test_untouched_inputs_are_the_built_in_tools():
    for phase in ("AUTH", "LOAN"):
        for t in tools_for(phase, TODAY):
            assert t is ALL_TOOLS[t.info.name]


async def test_input_jinja_renders_without_customer_data():
    from livekit.agents.llm import FunctionTool, RawFunctionTool

    tc.save_input("verify_dob", "Verify the date of birth. Today is {{ today_iso }}.{% if context_phase == 'AUTH' %} AUTH only.{% endif %}",
                  {}, list(_builtin("verify_dob")["params"]), _builtin("verify_dob"))
    w = tc.save_input("record_promise_to_pay", None, {"promised_date_iso": "YYYY-MM-DD only. {{ first_name }}"},
                      list(_builtin("record_promise_to_pay")["params"]), _builtin("record_promise_to_pay"))
    assert any("first_name" in x for x in w)  # customer data is not available in a description
    cs = {t.info.name: t for t in tools_for("AUTH", TODAY)}["verify_dob"]
    assert isinstance(cs, FunctionTool) and cs.info.description == "Verify the date of birth. Today is 2026-11-28. AUTH only."
    promise = {t.info.name: t for t in tools_for("LOAN", TODAY)}["record_promise_to_pay"]
    assert isinstance(promise, RawFunctionTool)
    assert promise.info.raw_schema["parameters"]["properties"]["promised_date_iso"]["description"] == "YYYY-MM-DD only."

    ctl = make_ctl()
    await run_verify_dob(ctl, "14-05-1988")
    await promise(raw_arguments={"promised_date_iso": "2026-12-03"}, context=SimpleNamespace(userdata=ctl, speech_handle=None))
    assert ctl.state.promise_to_pay_date == "2026-12-03" and ctl.spoken_log[-1]["kind"] == "promise_recorded"

    with pytest.raises(tc.ToolTemplateError):
        tc.save_input("verify_dob", "{% if %}", {}, [], _builtin("verify_dob"))
    with pytest.raises(tc.ToolTemplateError):
        tc.save_input("verify_dob", None, {"nope": "x"}, list(_builtin("verify_dob")["params"]), _builtin("verify_dob"))
    tc.reset_input("verify_dob")
    assert tc.input_overrides("verify_dob") == {"description": None, "params": {}}


# ── API ──────────────────────────────────────────────────────────────────────
def test_tools_api():
    object.__setattr__(settings, "app_mode", "dev")
    c = TestClient(__import__("server.app", fromlist=["app"]).app)
    lst = c.get("/api/tools/config").json()
    assert [t["name"] for t in lst["tools"]] == ["verify_dob", "send_payment_link", "record_promise_to_pay", "call"]
    assert "today_iso" in lst["input_variables"]
    d = c.get("/api/tools/config/verify_dob").json()
    assert d["files"]["say"]["file"] == "tools/verify_dob.say.j2" and d["phases"] == ["AUTH"]
    assert [s["value"] for s in d["statuses"]][:3] == ["verified", "not_verified", "verification_failed"]
    dob = next(p for p in d["builtin"]["params"] if p["name"] == "provided_dob")
    assert "DD-MM-YYYY" in dob["description"] and dob["required"]
    assert {p["name"] for p in d["builtin"]["params"]} == {"provided_dob", "language_code", "needs_dynamic_reply", "next_focus"}
    pv = c.post("/api/tools/preview/send_payment_link", json={"borrower_id": "LUM-1001", "language_code": "hi-IN"}).json()
    rows = {r["title"]: r for r in pv["modules"][0]["rows"]}
    assert pv["modules"][0]["module"] == "LOAN" and "चार" in rows["Sent"]["say"] and rows["Sent · dynamic"]["say"] == ""
    ret = d["files"]["return"]["content"]
    unsaved = c.post("/api/tools/preview/verify_dob", json={"borrower_id": "LUM-1001", "sources": {"return": ret.replace("The caller is already verified.", "Nope {{ first_name }}, already verified.")}}).json()
    assert next(r for r in unsaved["modules"][0]["rows"] if r["title"] == "Already verified")["return"].startswith("Nope Rajesh")
    inp = c.post("/api/tools/preview/verify_dob", json={"input": {"description": "On {{ today_iso }}", "params": {}}}).json()
    assert inp["input"]["description"].startswith("On 20")
    assert c.post("/api/tools/preview/verify_dob", json={"sources": {"say": "{% if %}"}}).json()["errors"]["say"]
    assert c.put("/api/tools/config/verify_dob/return", json={"content": "{% if x %}"}).status_code == 422
    link = c.get("/api/tools/config/send_payment_link").json()["files"]["return"]["content"]
    saved = c.put("/api/tools/config/send_payment_link/return", json={"content": link.replace('{% if context_phase == "LOAN" %}', '{% if context_phase == "LOAN" or context_phase == "AUTH" %}')}).json()
    assert saved["phases"] == ["AUTH", "LOAN"] and saved["modified"]["return"]
    assert [s["name"] for s in c.get("/api/tools").json()["AUTH"]] == ["verify_dob", "send_payment_link"]
    assert c.post("/api/tools/config/send_payment_link/return/reset").json()["modified"]["return"] is False
    si = c.put("/api/tools/config/verify_dob/input", json={"description": "Custom", "params": {"provided_dob": "DD-MM-YYYY only"}}).json()
    assert si["modified"]["input"] and si["input"]["params"]["provided_dob"] == "DD-MM-YYYY only"
    assert c.post("/api/tools/config/verify_dob/input/reset").json()["modified"]["input"] is False
    assert c.get("/api/tools/config/nope").status_code == 404
    object.__setattr__(settings, "app_mode", "demo")
    try:
        assert c.get("/api/tools/config").status_code == 403
    finally:
        object.__setattr__(settings, "app_mode", "dev")


# ── first message (Prompt tab) ───────────────────────────────────────────────
def test_first_message_edit_preview_and_safety_net():
    from core import first_message as fm

    object.__setattr__(settings, "app_mode", "dev")
    c = TestClient(__import__("server.app", fromlist=["app"]).app)
    d = c.get("/api/prompt/first-message").json()
    assert d["name"] == "first_message.j2" and not d["modified"] and 'language_code == "hi-IN"' in d["content"]
    pv = c.post("/api/prompt/first-message/preview", json={"borrower_id": "LUM-1001"}).json()
    assert pv["messages"]["en-IN"].startswith("Hello, this is Rhea") and "Rajesh Sharma" in pv["messages"]["hi-IN"]
    custom = '{% if language_code == "hi-IN" %}नमस्ते {{ first_name }} जी{% else %}Hi {{ first_name }}, Lumen here. {{ emi_amount }}{% endif %}'
    pv2 = c.post("/api/prompt/first-message/preview", json={"borrower_id": "LUM-1001", "content": custom}).json()
    assert pv2["messages"]["en-IN"] == "Hi Rajesh, Lumen here." and any("emi_amount" in w for w in pv2["warnings"])  # no loan field before verification
    assert c.put("/api/prompt/first-message", json={"content": "{% if %}"}).status_code == 422
    assert c.put("/api/prompt/first-message", json={"content": custom}).json()["modified"]
    ctl = make_ctl()
    ctl.greet()
    assert ctl.spoken_log[-1] == {"kind": "greeting", "text": "Hi Rajesh, Lumen here.", "action": None, "language": "en-IN"}
    fm.EDIT_PATH.write_text("{{ 1/0 }}", encoding="utf-8")  # broken -> the shipped default, never silence
    ctl2 = make_ctl()
    ctl2.greet()
    assert ctl2.spoken_log[-1]["text"].startswith("Hello, this is Rhea")
    assert c.post("/api/prompt/first-message/reset").json()["modified"] is False
