"""Post-call outcome builder — runs on EVERY call end (HANGUP, TRANSFER, USER_DISCONNECT,
SILENCE_TIMEOUT, MAX_DURATION, MAX_TURNS).

How a call ended is not an in-call tool: the LLM closes with <HANGUP> / <TRANSFER> and
this module classifies it from the full transcript.
1. Deterministic fields straight from CallState (verified, payment_link_sent,
   promise_to_pay_date).
2. Outcome: the editable RULES first (Dispositions tab, core/prompts/outcome/rules.j2:
   e.g. a recorded promise date decides it). If the rule's disposition has skip_jev on,
   Jev is NOT called at all. Otherwise ONE Jev request with the editable questions:
   `outcome` (choice, only when the rules rendered nothing) and `needs_human_escalation`
   (noul, >= the threshold). Generic else -> a state-only fallback (no keyword matching).
   Every date comes from the CALL's date (CallController.today), never the host clock.
3. escalate_to_human = end_reason == TRANSFER or an in-call flag (invalid registered
   number) or Jev's escalation check — so a medical emergency that ends warmly with
   <HANGUP> is still escalated.
4. ONE fast Gemini call writes 1–2 sentence notes (and recovers a promise date only if
   the outcome is promised_later_date and the caller hung up before the tool fired).
5. Persist to data/call_outcomes.json.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import statistics
import time
from typing import Any, Optional

from core.config import settings
from core.jev_client import JevClient, JevUnavailable
from core.models import CallRecord, CallState, LatencySummary, OutcomeRecord
from core.storage import append_outcome

logger = logging.getLogger("lumen.outcome")



def latency_summary(state: CallState) -> LatencySummary:
    totals = [m.total_perceived_ms for m in state.latency_metrics if m.total_perceived_ms > 0]
    ttfts = [m.llm_ttft_ms for m in state.latency_metrics if m.llm_ttft_ms > 0]
    ttfbs = [m.tts_ttfb_ms for m in state.latency_metrics if m.tts_ttfb_ms > 0]
    eous = [m.eou_delay_ms for m in state.latency_metrics if m.eou_delay_ms > 0]

    def p90(xs: list[float]) -> Optional[float]:
        if not xs:
            return None
        xs = sorted(xs)
        idx = max(0, int(round(0.9 * (len(xs) - 1))))
        return round(xs[idx], 1)

    def med(xs: list[float]) -> Optional[float]:
        return round(statistics.median(xs), 1) if xs else None

    return LatencySummary(
        turns=len(state.latency_metrics),
        median_ms=med(totals),
        p90_ms=p90(totals),
        llm_ttft_median_ms=med(ttfts),
        tts_ttfb_median_ms=med(ttfbs),
        eou_median_ms=med(eous),
    )


def transcript_text(state: CallState) -> str:
    lines = []
    for t in state.transcript:
        if t.get("role") == "user":
            lines.append(f"Borrower: {t['text']}")
        elif t.get("role") == "assistant":
            lines.append(f"Agent: {t['text']}")
        elif t.get("role") == "tool":
            lines.append(f"[tool] {t.get('text', '')}")
    return "\n".join(lines)


def deterministic_flags(state: CallState) -> dict[str, Any]:
    return {
        "verified": state.verified,
        "failed_auth_attempts": state.failed_auth_attempts,
        "payment_link_sent": state.payment_link_sent,
        "payment_link_error": state.payment_link_error,
        "promise_to_pay_date": state.promise_to_pay_date,
        "emi_due_date": state.borrower.due_date if state.verified else None,
        "days_overdue": state.borrower.days_overdue if state.verified else None,
        "escalation_reason": state.escalation_reason,
        "end_reason": state.end_reason,
    }


def fallback_outcome(state: CallState, today: Optional[dt.date] = None) -> str:
    """Generic else when Jev is unavailable: from the call STATE only (no keyword matching
    on the transcript). Marked outcome_source="fallback" in the record. Always one of the
    built-in disposition ids (they cannot be deleted)."""
    if state.promise_to_pay_date:
        due = state.borrower.due_date
        today_iso = (today or dt.date.today()).isoformat()
        threshold = today_iso if state.borrower.days_overdue > 0 else due
        return "promised_later_date" if state.promise_to_pay_date > threshold else "will_pay_on_time"
    if state.payment_link_sent:
        return "will_pay_on_time"
    if state.end_reason == "SILENCE_TIMEOUT":
        return "no_response"
    return "caller_ended_or_rude"


async def _gemini_notes(state: CallState, outcome: str, transcript: str, call_date: dt.date) -> tuple[str, Optional[str]]:
    """One short Gemini call: CRM notes (+ promise-date recovery only when needed)."""
    from google import genai
    from google.genai import types

    need_date = outcome == "promised_later_date" and not state.promise_to_pay_date
    client = genai.Client(api_key=settings.google_api_key)
    prompt = (
        "You write CRM notes for a lender's EMI reminder call. In 1-2 short factual sentences, say what the "
        "borrower said and what was agreed or flagged. No greetings, no speculation.\n"
        f"Outcome: {outcome}\nFlags: {json.dumps(deterministic_flags(state), ensure_ascii=False)}\n"
        + (f"Also extract the promised payment date as YYYY-MM-DD (today is {call_date.isoformat()}), or null.\n" if need_date else "")
        + f"Transcript:\n{transcript[-6000:]}"
    )
    schema = {
        "type": "object",
        "properties": {"notes": {"type": "string"}, "promise_to_pay_date": {"type": "string", "nullable": True}},
        "required": ["notes"],
    }
    cfg = types.GenerateContentConfig(
        temperature=settings.llm_temperature,
        response_mime_type="application/json",
        response_schema=schema,
        thinking_config=types.ThinkingConfig(thinking_level=settings.llm_thinking_level.upper(), include_thoughts=False),
    )
    resp = await asyncio.wait_for(
        client.aio.models.generate_content(model=settings.notes_llm_model, contents=prompt, config=cfg), timeout=8
    )
    data = json.loads(resp.text or "{}")
    date = data.get("promise_to_pay_date") if need_date else None
    return str(data.get("notes") or "").strip(), date


def _fallback_notes(state: CallState, outcome: str) -> str:
    bits = [f"Outcome: {outcome.replace('_', ' ')}."]
    if state.promise_to_pay_date:
        bits.append(f"Promised to pay on {state.promise_to_pay_date}.")
    if state.payment_link_sent:
        bits.append("Payment link sent.")
    if state.payment_link_error:
        bits.append(f"Payment link failed ({state.payment_link_error}).")
    if state.end_reason == "TRANSFER" or state.escalate_to_human:
        bits.append("Escalated to a specialist" + (f" ({state.escalation_reason})." if state.escalation_reason else "."))
    return " ".join(bits)


async def build_outcome(
    state: CallState, jev: JevClient, *, use_llm_notes: bool = True, today: Optional[dt.date] = None
) -> CallRecord:
    """`today` is the call's date (CallController.today); the host clock only if omitted."""
    from core import outcome_config as oc

    call_date = today or dt.date.today()
    transcript = transcript_text(state)
    cfg = oc.load()
    facts = oc.facts_from_state(state, today=call_date)
    plan = oc.plan(facts, cfg)  # the editable rules (Dispositions tab) decide first
    outcome: Optional[str] = plan["rule"]["outcome"]
    source, confidence = ("rule", None) if outcome else ("jev", None)
    jev_escalation: Optional[float] = None
    if not plan["will_call_jev"]:
        logger.info("outcome %s decided by a Python rule; Jev skipped (%s)", outcome, plan["skip_reason"])
    else:
        allowed = {d["id"] for d in cfg["dispositions"] if d["include_in_jev"]}
        try:
            decision, escalation = await jev.classify_call(transcript, deterministic_flags(state), plan["questions"])
            if escalation is not None:
                jev_escalation = round(escalation.p_yes, 3)
            if outcome is None:
                if decision is not None and decision.choice in allowed:
                    outcome, confidence = decision.choice, round(decision.confidence, 3)
                else:
                    logger.warning("Jev gave no usable outcome (%s); using the state fallback", decision.choice if decision else None)
        except JevUnavailable as e:
            logger.warning("Jev post-call classification unavailable: %s", e)
        if outcome is None:
            outcome, source = fallback_outcome(state, call_date), "fallback"

    if state.end_reason == "TRANSFER":
        escalate, escalation_source = True, "transfer"
    elif state.escalate_to_human:
        escalate, escalation_source = True, "state"
    elif jev_escalation is not None and jev_escalation >= cfg["escalation_threshold"]:
        escalate, escalation_source = True, "jev"
    else:
        escalate, escalation_source = False, None

    promise = state.promise_to_pay_date
    notes = ""
    if use_llm_notes and settings.google_api_key:
        try:
            notes, recovered = await _gemini_notes(state, outcome, transcript, call_date)
            if outcome == "promised_later_date" and not promise and recovered:
                promise = recovered
        except Exception as e:
            logger.warning("Gemini notes failed, using fallback notes: %s", e)
    if not notes:
        notes = _fallback_notes(state, outcome)

    record = OutcomeRecord(
        borrower_id=state.borrower.borrower_id,
        verified=state.verified,
        outcome=outcome,  # type: ignore[arg-type]
        promise_to_pay_date=promise,
        payment_link_sent=state.payment_link_sent,
        escalate_to_human=escalate,
        notes=notes,
    )
    ended = state.ended_at or time.time()
    return CallRecord(
        call_id=state.call_id,
        timestamp=ended,
        borrower_id=state.borrower.borrower_id,
        borrower_name=state.borrower.name,
        outcome_record=record,
        outcome_source=source,
        outcome_confidence=confidence,
        escalation_source=escalation_source,
        escalation_confidence=jev_escalation,
        jev_skipped=not plan["will_call_jev"],
        call_date=call_date.isoformat(),
        end_reason=state.end_reason,
        duration_s=round(ended - state.started_at, 1),
        final_language=state.active_language,
        latency_summary=latency_summary(state),
        latency_metrics=state.latency_metrics,
        transcript=state.transcript,
        tool_events=state.tool_events,
    )


async def finalize_and_persist(state: CallState, jev: JevClient, *, today: Optional[dt.date] = None) -> CallRecord:
    record = await build_outcome(state, jev, today=today)
    append_outcome(record.model_dump())
    return record
