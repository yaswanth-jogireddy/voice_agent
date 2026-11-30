"""Tool implementations, LLM-facing schemas, and the static/dynamic reply router.

Three live tools, each doing real work mid-call:
  verify_dob            AUTH only. Checks the date of birth (Python parser first, Jev as
                        backup); on a match it switches the call to LOAN internally
                        (re-rendered prompt + LOAN tools). The LLM never sees AUTH/LOAN.
  send_payment_link     LOAN only.
  record_promise_to_pay LOAN only, with the 7-day window policy.
How a call ENDS (already paid, hardship, dispute, wrong number, callback, ...) is not a
tool: the LLM says its closing line with <HANGUP> / <TRANSFER>, and the post-call
outcome builder classifies the outcome and escalation from the transcript (Jev).

Each tool has two layers:
  * `run_<tool>(ctl, ...) -> ToolOutcome`  logic on the CallController (unit-tested
    without LiveKit), always an explicit if / elif / else with a generic fallback;
  * a `@function_tool` wrapper with the LLM-facing description of every parameter.

Static vs dynamic replies:
  needs_dynamic_reply=False -> the tool speaks a complete deterministic line itself
      (session.say(), also appended to chat_ctx) and returns reply_required=False:
      no extra LLM round-trip, lowest latency.
  needs_dynamic_reply=True  -> the LLM writes the reply from the returned facts.
Each tool's spoken lines and notes live in editable Jinja files (Tools tab):
core/prompts/tools/<tool>.say.j2 / .return.j2.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import time
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, Optional

from livekit.agents import RunContext, ToolResult, function_tool
from pydantic import Field

from core import tool_config as tc
from core.controller import CallController
from core.dob import deterministic_match, parse_dob, to_ddmmyyyy
from core.formatters import format_date, spell_digits
from core.jev_client import JevUnavailable
from core.models import SUPPORTED_LANGUAGES

logger = logging.getLogger("lumen.tools")


@dataclass
class ToolOutcome:
    output: dict[str, Any]
    reply_required: bool
    mode: Literal["static", "dynamic"]
    spoken: list[str] = field(default_factory=list)

    def to_tool_result(self) -> ToolResult | dict[str, Any]:
        if self.reply_required:
            return self.output
        return ToolResult(self.output, reply_required=False)


# ═════════════════════════════════════════════════════════════════════════════
# Input → function → Response → Output
# Every runner builds `inp` (what the LLM sent) and `response` (what the function
# produced); the Output templates (core/prompts/tools/<tool>.say.j2 / .return.j2) turn
# them into the line the tool speaks and the text returned to the LLM.
# ═════════════════════════════════════════════════════════════════════════════
def _respond(
    ctl: CallController,
    tool: str,
    inp: dict[str, Any],
    response: dict[str, Any],
    *,
    kind: str,
    module: Optional[str] = None,
    action: Optional[str] = None,
    allow_interruptions: bool = True,
    spoken_before: Optional[list[str]] = None,
) -> ToolOutcome:
    """Render the Output for (inp, response), speak the say-line if there is one, and
    decide who talks next: a spoken line is the reply (no LLM round-trip) unless the
    model asked for a dynamic reply; no line = the LLM writes the reply."""
    say, note = tc.output(tool, inp, response, ctl.state, ctl.today, module)
    result = {**response, **({"note": note} if note else {})}
    spoken = list(spoken_before or [])
    if say:
        ctl.speak_static(say, kind=kind, action=action, allow_interruptions=allow_interruptions)
        spoken.append(say)
    # A spoken fixed line IS the reply: the LLM only writes the reply when the template renders
    # nothing for this response (e.g. verified / sent / recorded with needs_dynamic_reply=True).
    # Otherwise a dynamic flag on a retry / closing / failure line made Rhea speak twice.
    reply = not say
    return ToolOutcome(result, reply_required=reply, mode="dynamic" if reply else "static", spoken=spoken)


# ── Tool 1 — verify_dob ───────────────────────────────────────────────────────
def capture_dob(provided: str) -> Optional[str]:
    """The date of birth in its ONE captured format, DD-MM-YYYY (a 2-digit year is
    expanded: 00-26 -> 20xx, 27-99 -> 19xx), or None if the parser cannot read one full
    date (day, month and year) — then Jev judges the words."""
    parsed = parse_dob(provided or "")
    return to_ddmmyyyy(parsed) if parsed else None


async def run_verify_dob(
    ctl: CallController,
    provided_dob: str,
    language_code: Optional[str] = None,
    needs_dynamic_reply: bool = False,
    next_focus: Optional[str] = None,
    *,
    speech_id: Optional[str] = None,
) -> ToolOutcome:
    state = ctl.state
    borrower = state.borrower
    before = state.context_phase
    inp = {
        "provided_dob": provided_dob,
        "language_code": language_code,
        "needs_dynamic_reply": needs_dynamic_reply,
        "next_focus": next_focus,
    }

    def respond(response: dict[str, Any], **kw: Any) -> ToolOutcome:
        return _respond(ctl, "verify_dob", inp, response, module=before, **kw)

    if state.verified:  # defence in depth: the tool is only offered before verification
        return respond({"status": "already_verified"}, kind="dob_already_verified")

    # 1. Optional language update (non-strict): else keep the current language.
    if language_code in SUPPORTED_LANGUAGES:
        await ctl.set_language(language_code, source="verify_dob")

    # 2. Verification gate. The Python parser decides whenever it can read the date (<1 ms);
    #    Jev is asked ONLY when it cannot (words it does not understand).
    dob = capture_dob(provided_dob)
    if dob is not None:
        matched, _ = deterministic_match(dob, borrower.dob)
        method: Optional[str] = "deterministic"
        confidence: Optional[float] = 1.0 if matched else 0.0
    else:
        method = "jev"
        try:
            # Jev judges with the whole conversation so far, not just the passed string
            decision = await ctl.jev.verify_dob(borrower.dob, provided_dob, ctl.conversation_text())
        except JevUnavailable:
            # A service failure is not a wrong date: no attempt is used. _timed speaks the
            # technical-recovery line ("could you say that once more?") and the LLM retries.
            logger.warning("Jev DOB check unavailable — technical recovery, no attempt used")
            raise
        confidence = round(decision.p_yes, 3)
        matched = decision.p_yes >= ctl.jev.cfg.jev_dob_threshold
    state.verification_confidence = confidence

    # 3. Branching.
    if matched:
        state.verified = True
        state.verified_at = time.time()
        state.verification_method = method
        await ctl.switch_context("LOAN")  # internal: LOAN prompt + LOAN tools, invisible to the LLM
        response = {
            "status": "verified",
            "captured_dob": dob,
            "confidence": confidence,
            "method": method,
            "context_phase_before": before,
            "context_phase_after": state.context_phase,
        }
        if needs_dynamic_reply:
            response["next_focus"] = next_focus or "share the EMI reminder naturally"
        return respond(response, kind="verified_intro")
    elif state.failed_auth_attempts == 0:
        state.failed_auth_attempts = 1
        await ctl.refresh_instructions()
        out = respond(
            {"status": "not_verified", "attempts_remaining": 1, "captured_dob": dob, "confidence": confidence, "method": method},
            kind="auth_retry",
        )
        ctl.publish_state()
        return out
    else:  # second failure OR any unexpected state: close securely, disclose nothing
        state.failed_auth_attempts += 1
        state.end_reason = state.end_reason or "HANGUP"
        out = respond(
            {"status": "verification_failed", "captured_dob": dob, "confidence": confidence, "method": method},
            kind="auth_failed_close",
            action="HANGUP",
            allow_interruptions=False,
        )
        if not out.spoken:  # no closing line in say.j2: the LLM writes it on THIS handle, then the hang-up
            ctl.expect_closing_action("HANGUP", speech_id, kind="auth_failed_close")
        ctl.publish_state()
        return out


# ── Tool 2 — send_payment_link ────────────────────────────────────────────────
async def run_send_payment_link(
    ctl: CallController,
    needs_dynamic_reply: bool = False,
    next_focus: Optional[str] = None,
    language_code: Optional[str] = None,
    *,
    speech_id: Optional[str] = None,
) -> ToolOutcome:
    state = ctl.state
    borrower = state.borrower
    inp = {"needs_dynamic_reply": needs_dynamic_reply, "next_focus": next_focus, "language_code": language_code}

    def respond(response: dict[str, Any], **kw: Any) -> ToolOutcome:
        return _respond(ctl, "send_payment_link", inp, response, **kw)

    if not state.verified or state.context_phase != "LOAN":  # defence in depth
        return respond({"status": "not_allowed"}, kind="link_not_allowed")
    if language_code in SUPPORTED_LANGUAGES:
        await ctl.set_language(language_code, source="send_payment_link")
    lang = state.active_language
    if state.payment_link_sent:
        return respond({"status": "already_sent"}, kind="link_already_sent")

    state.payment_link_attempts += 1
    spoken: list[str] = []
    # 1. Zero dead air: the `in_progress` line while the (slow) gateway call is in flight —
    #    skipped if the LLM already said something in this same turn.
    if not ctl.agent_spoke_in(speech_id):
        bridge, _ = tc.output("send_payment_link", inp, {"status": "in_progress"}, state, ctl.today)
        if bridge:
            ctl.speak_static(bridge, kind="link_bridge")
            spoken.append(bridge)
    await asyncio.sleep(ctl.payment_link_latency_s)

    # 2. Simulated gateway result.
    error = borrower.simulate_link_error
    if error == "SMS_GATEWAY_TIMEOUT":
        kind = "link_error_timeout"
    elif error == "RATE_LIMITED":
        kind = "link_error_rate_limited"
    elif error == "INVALID_NUMBER":
        kind = "link_error_invalid_number"
        state.escalate_to_human = True
        state.escalation_reason = state.escalation_reason or "invalid_registered_number"
    elif error is not None:
        kind = "link_error_generic"  # generic else fallback for any unknown error
    else:
        kind = None

    if kind is not None:
        state.payment_link_error = error
        await ctl.refresh_instructions()
        return respond({"status": "failed", "error": error}, kind=kind, spoken_before=spoken)

    state.payment_link_sent = True
    state.payment_link_error = None
    await ctl.refresh_instructions()
    response = {"status": "sent", "phone_last4_spoken": spell_digits(borrower.registered_phone_last4, lang)}
    if needs_dynamic_reply:
        response["next_focus"] = next_focus or "ask if anything else is needed"
    return respond(response, kind="link_sent", spoken_before=spoken)


# ── Tool 3 — record_promise_to_pay ────────────────────────────────────────────
def _valid_iso_date(value: str) -> Optional[dt.date]:
    try:
        return dt.date.fromisoformat((value or "").strip())
    except ValueError:
        return None


PTP_WINDOW_DAYS = 7


async def run_record_promise_to_pay(
    ctl: CallController,
    promised_date_iso: str,
    needs_dynamic_reply: bool = False,
    next_focus: Optional[str] = None,
    language_code: Optional[str] = None,
    *,
    speech_id: Optional[str] = None,
) -> ToolOutcome:
    """Every valid date is recorded on the FIRST call: within 7 days -> "recorded"; further
    out -> "recorded_far" (same, plus a gentle nudge to pay earlier). No re-ask loop.

    Static (needs_dynamic_reply=False): the tool speaks the closing line and the call ends
    after it (HANGUP), with zero extra LLM round-trips.
    Dynamic (needs_dynamic_reply=True, the caller also asked or said something else): the
    LLM confirms the date, handles next_focus and decides the next step itself:
    send_payment_link, the Transfer Workflow (<TRANSFER>) or the Hangup Workflow (<HANGUP>).
    No hang-up is forced. end_reason is never stamped here; it is committed when the
    hang-up / transfer actually runs."""
    state = ctl.state
    parsed = _valid_iso_date(promised_date_iso)
    inp = {
        "promised_date_iso": promised_date_iso,
        "needs_dynamic_reply": needs_dynamic_reply,
        "next_focus": next_focus,
        "language_code": language_code,
    }

    def respond(response: dict[str, Any], **kw: Any) -> ToolOutcome:
        return _respond(ctl, "record_promise_to_pay", inp, response, **kw)

    if not state.verified or state.context_phase != "LOAN":  # defence in depth
        return respond({"status": "not_allowed"}, kind="promise_not_allowed")
    if language_code in SUPPORTED_LANGUAGES:
        await ctl.set_language(language_code, source="record_promise_to_pay")
    lang = state.active_language
    if parsed is None:  # malformed / missing date — generic fallback
        return respond({"status": "clarify_date", "reason": "unclear"}, kind="promise_clarify")
    if parsed < ctl.today:
        return respond({"status": "clarify_date", "reason": "past"}, kind="promise_clarify")

    iso = parsed.isoformat()
    days_away = (parsed - ctl.today).days
    far = days_away > PTP_WINDOW_DAYS
    kind = "promise_far_close" if far else "promise_recorded"
    state.promise_to_pay_date = iso
    await ctl.refresh_instructions()
    response = {
        "status": "recorded_far" if far else "recorded",
        "promised_date": iso,
        "promised_date_spoken": format_date(iso, lang, with_weekday=True),
        "days_away": days_away,
    }
    if needs_dynamic_reply:  # the LLM decides what happens next: no forced HANGUP
        response["next_focus"] = next_focus or "confirm the date and close the call"
        return respond(response, kind=kind)
    out = respond(response, kind=kind, action="HANGUP")
    if not out.spoken:  # static, but say.j2 has no line: the LLM writes the goodbye on THIS handle, then HANGUP
        ctl.expect_closing_action("HANGUP", speech_id, kind=kind)
    return out


# ═════════════════════════════════════════════════════════════════════════════
# LiveKit function_tool wrappers (LLM-facing descriptions)
# ═════════════════════════════════════════════════════════════════════════════
async def _timed(ctl: CallController, name: str, args: dict[str, Any], coro) -> ToolResult | dict[str, Any]:
    t0 = time.perf_counter()
    try:
        outcome: ToolOutcome = await coro
    except Exception as e:  # generic else: any unexpected tool failure -> polite static recovery
        logger.exception("tool %s crashed", name)
        say, text = tc.output("call", {}, {"status": "tool_error"}, ctl.state, ctl.today)
        ctl.speak_static(say, kind="tool_error")
        ctl.record_tool_event(name, args, {"status": "error", "error": str(e)}, mode="static", latency_ms=(time.perf_counter() - t0) * 1000)
        return ToolResult({"status": "error", **({"note": text} if text else {})}, reply_required=False)
    ctl.record_tool_event(name, args, outcome.output, mode=outcome.mode, latency_ms=(time.perf_counter() - t0) * 1000)
    return outcome.to_tool_result()


_NEXT_FOCUS_DESC = "Max 8 words: what your next line must address (e.g. 'answer late fee question'). Null when needs_dynamic_reply is false."
_LANGUAGE_CODE_DESC = (
    "Optional, non-strict: 'en-IN' or 'hi-IN' if the caller clearly switched language in this turn "
    "(so the tool speaks its line in the new language). A date, number or amount said in English is NOT a "
    "switch. Leave null to keep the current language."
)


@function_tool(
    name="verify_dob",
    description=(
        "Verify the caller's date of birth against our records. Call this immediately as soon as the caller "
        "provides their full date of birth (day, month, and year). Do not speak before calling it and do not "
        "judge correctness yourself."
    ),
)
async def verify_dob(
    context: RunContext[CallController],
    provided_dob: Annotated[
        str,
        Field(
            description=(
                "Caller's full date of birth normalized to DD-MM-YYYY (or DD-MM-YY if only a 2-digit year was "
                "spoken, e.g. '01-01-1900' or '01-01-00'). If unsure, pass the exact words spoken."
            )
        ),
    ],
    language_code: Annotated[
        Optional[str],
        Field(
            description=(
                "Optional, non-strict: 'en-IN' or 'hi-IN' if the caller clearly switched language during "
                "verification. A date of birth said in English (e.g. '30 January 1979') is NOT a switch. Leave "
                "null to keep the current language."
            )
        ),
    ] = None,
    needs_dynamic_reply: Annotated[
        bool,
        Field(
            description=(
                "False for standard verification (fast static EMI intro). True only if the caller mentioned extra "
                "intent in the same turn (e.g. already paid, busy, hardship)."
            )
        ),
    ] = False,
    next_focus: Annotated[
        Optional[str],
        Field(description="If needs_dynamic_reply is True, briefly state what the next reply must address."),
    ] = None,
) -> ToolResult | dict[str, Any]:
    ctl = context.userdata
    args = {"provided_dob": provided_dob, "language_code": language_code, "needs_dynamic_reply": needs_dynamic_reply, "next_focus": next_focus}
    result = await _timed(
        ctl,
        "verify_dob",
        args,
        run_verify_dob(ctl, provided_dob, language_code, needs_dynamic_reply, next_focus, speech_id=_speech_id(context)),
    )
    return continue_in_new_phase(ctl, context, result)


def continue_in_new_phase(ctl: CallController, context: Any, result: ToolResult | dict[str, Any]) -> ToolResult | dict[str, Any]:
    """A DYNAMIC verify that switched AUTH -> LOAN: LiveKit's automatic tool reply would
    run with the turn's original (AUTH) tool list, so the caller's "...and send me the
    link" could not be acted on. Suppress it and ask for a fresh reply once this tool's
    speech finishes: that generation sees the LOAN prompt AND the LOAN tools."""
    if isinstance(result, dict) and result.get("status") == "verified":
        ctl.reply_after(getattr(context, "speech_handle", None), "verify_dob")
        return ToolResult(result, reply_required=False)
    return result


@function_tool(
    name="send_payment_link",
    description=(
        "Send a payment link SMS for the current EMI to the borrower's registered mobile number. Call this ONLY "
        "when the borrower asks for a payment link. Call it without speaking first: the tool plays its own short "
        "'sending it now' line and the result."
    ),
)
async def send_payment_link(
    context: RunContext[CallController],
    language_code: Annotated[Optional[str], Field(description=_LANGUAGE_CODE_DESC)] = None,
    needs_dynamic_reply: Annotated[
        bool,
        Field(
            description=(
                "False for a normal 'please send me the payment link' (fast static confirmation that asks 'anything else?'). True "
                "if the borrower asked an additional question in the same turn, or already said they're done "
                "('that's all, thanks', 'bas itna hi') so your line can close the call instead."
            )
        ),
    ] = False,
    next_focus: Annotated[Optional[str], Field(description=_NEXT_FOCUS_DESC)] = None,
) -> ToolResult | dict[str, Any]:
    ctl = context.userdata
    args = {"language_code": language_code, "needs_dynamic_reply": needs_dynamic_reply, "next_focus": next_focus}
    return await _timed(
        ctl,
        "send_payment_link",
        args,
        run_send_payment_link(ctl, needs_dynamic_reply, next_focus, language_code, speech_id=_speech_id(context)),
    )


@function_tool(
    name="record_promise_to_pay",
    description=(
        "Record the specific future date on which the borrower promises to pay their EMI. Resolve relative dates "
        "like 'this Friday' or 'the 10th' into YYYY-MM-DD using current_date and current_day in your "
        "instructions. Only call it once the borrower has committed to one exact day, and call it WITHOUT speaking "
        "first: the tool records the date and speaks its own line (a date more than seven days away is recorded too, "
        "with a gentle nudge to pay earlier)."
    ),
)
async def record_promise_to_pay(
    context: RunContext[CallController],
    promised_date_iso: Annotated[
        str, Field(description="The promised payment date formatted strictly as YYYY-MM-DD (e.g. '2026-12-08').")
    ],
    language_code: Annotated[Optional[str], Field(description=_LANGUAGE_CODE_DESC)] = None,
    needs_dynamic_reply: Annotated[
        bool,
        Field(
            description=(
                "False (default) for a plain date commitment: the tool confirms the date, thanks the caller and ends "
                "the call (saves a full LLM round-trip). True ONLY if the borrower also said something else in the "
                "same turn that your next line must address (a question, a payment link request, a waiver request, a "
                "complaint): the call is NOT ended for you, you confirm the date and decide the next step."
            )
        ),
    ] = False,
    next_focus: Annotated[Optional[str], Field(description=_NEXT_FOCUS_DESC)] = None,
) -> ToolResult | dict[str, Any]:
    ctl = context.userdata
    args = {
        "promised_date_iso": promised_date_iso,
        "language_code": language_code,
        "needs_dynamic_reply": needs_dynamic_reply,
        "next_focus": next_focus,
    }
    return await _timed(
        ctl,
        "record_promise_to_pay",
        args,
        run_record_promise_to_pay(ctl, promised_date_iso, needs_dynamic_reply, next_focus, language_code, speech_id=_speech_id(context)),
    )


def _speech_id(context: RunContext[CallController]) -> Optional[str]:
    try:
        return context.speech_handle.id if context.speech_handle is not None else None
    except Exception:
        return None


ALL_TOOLS = {
    "verify_dob": verify_dob,
    "send_payment_link": send_payment_link,
    "record_promise_to_pay": record_promise_to_pay,
}


def _schema_of(tool: Any) -> dict[str, Any]:
    from livekit.agents.llm import utils as llm_utils

    sch = llm_utils.build_legacy_openai_schema(tool, internally_tagged=True)
    return sch.get("function", sch)


def with_descriptions(name: str, description: str, params: dict[str, str]) -> Any:
    """The tool as the model should see it, per its file, core/prompts/tools/<tool>.j2:
      * text unchanged            -> the built-in tool;
      * only the description      -> the same function re-wrapped with the new description;
      * parameter descriptions    -> a raw-schema tool (patched JSON schema) whose handler
        validates the arguments with the built-in tool's model and calls it unchanged."""
    import copy

    import pydantic
    from livekit.agents import ToolError
    from livekit.agents.llm import utils as llm_utils

    base = ALL_TOOLS[name]
    schema = _schema_of(base)
    props = schema["parameters"]["properties"]
    new_desc = description or schema["description"]
    changed = {k: v for k, v in params.items() if k in props and v and v != tc.collapse(props[k].get("description", ""))}
    if new_desc == tc.collapse(schema["description"]) and not changed:
        return base
    if not changed:
        return function_tool(base._func, name=name, description=new_desc)

    raw = copy.deepcopy(schema)
    raw["description"] = new_desc
    for k, v in changed.items():
        raw["parameters"]["properties"][k]["description"] = v

    async def handler(raw_arguments: dict[str, object], context: RunContext[CallController]) -> Any:
        try:
            args = llm_utils.validated_arguments(base, dict(raw_arguments))
        except (pydantic.ValidationError, ValueError, TypeError) as e:
            raise ToolError(f"Invalid arguments for {name}: {e}") from e
        return await base(context, **args)

    return function_tool(handler, raw_schema=raw)


def tools_for(phase: str, today: Optional[dt.date] = None) -> list:
    """The tools offered in AUTH / LOAN (a tool is offered in a module when its Output or
    Response file has a branch for it) with their Input text (description + params, Jinja)
    rendered for the call state — AUTH variables only until the caller is verified."""
    out = []
    for name in tc.tools_in(phase):
        if name not in ALL_TOOLS:
            continue
        description, params, _ = tc.describe(name, phase, today)
        try:
            out.append(with_descriptions(name, description, params))
        except Exception:
            logger.exception("custom description for %s failed; using the built-in tool", name)
            out.append(ALL_TOOLS[name])
    return out
