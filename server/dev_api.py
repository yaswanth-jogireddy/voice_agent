"""Developer endpoints: config + Engine & Voice Config (persisted pipeline), the unified
system prompt (Playground), the single-turn Playground runner, Phoenix-style call
traces + recordings, eval trials, tool schemas, static phrases, eval scenarios and jobs.

APP_MODE=demo: prompt / playground / tool-schema / write endpoints return 403 and
traces come back without rendered prompts or message history.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
import uuid
from typing import Any, Literal, Optional

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel

from core import prompt_store
from core.config import DATA_DIR, EVAL_RESULTS_DIR, ROOT_DIR, settings, today
from core.models import Borrower
from core.providers import catalog, default_config, load_active, save_active
from core.storage import RECORDINGS_DIR, get_borrower, get_outcome, load_borrowers, load_trace, read_json, write_json_atomic
from core.trace import annotate_transcript, build_turns, describe_call, enrich_turns, spoken_text

router = APIRouter(prefix="/api")


def require_dev() -> None:
    if not settings.is_dev:
        raise HTTPException(403, "Not available in demo mode (set APP_MODE=dev)")


def _borrower(borrower_id: Optional[str], inline: Optional[dict[str, Any]] = None) -> Borrower:
    if inline:
        try:
            return Borrower.model_validate(inline)
        except Exception as e:
            raise HTTPException(422, f"invalid borrower: {e}") from e
    b = get_borrower(borrower_id) if borrower_id else None
    b = b or (load_borrowers() or [None])[0]
    if b is None:
        raise HTTPException(404, "no borrowers configured")
    return b


# ── config + Engine & Voice Config ───────────────────────────────────────────
@router.get("/config")
def get_config() -> dict[str, Any]:
    return {
        "mode": "dev" if settings.is_dev else "demo",
        "pipeline": load_active().model_dump(),
        "defaults": default_config().model_dump(),
        "catalog": catalog(),
    }


@router.get("/config/pipeline")
def get_pipeline() -> dict[str, Any]:
    return load_active().model_dump()


@router.put("/config/pipeline")
def put_pipeline(patch: dict[str, Any]) -> dict[str, Any]:
    return save_active(patch).model_dump()


# ── unified system prompt ────────────────────────────────────────────────────
class PromptBody(BaseModel):
    content: str


class PreviewBody(BaseModel):
    borrower_id: Optional[str] = None
    borrower: Optional[dict[str, Any]] = None
    context_phase: Literal["AUTH", "LOAN"] = "AUTH"
    language_code: Literal["en-IN", "hi-IN"] = "en-IN"
    template_override: Optional[str] = None
    failed_auth_attempts: Optional[int] = None
    payment_link_sent: Optional[bool] = None
    payment_link_error: Optional[str] = None
    promise_to_pay_date: Optional[str] = None


@router.get("/prompt")
def get_prompt() -> dict[str, Any]:
    require_dev()
    return prompt_store.get_prompt()


@router.put("/prompt")
def save_prompt(body: PromptBody) -> dict[str, Any]:
    require_dev()
    try:
        return prompt_store.save(body.content, _borrower(None))
    except prompt_store.PromptSyntaxError as e:
        raise HTTPException(422, f"Jinja syntax error, {e}") from e


class FirstMessageBody(BaseModel):
    content: Optional[str] = None
    borrower_id: Optional[str] = None


class OutcomeRulesBody(BaseModel):
    content: str = ""


class OutcomeTryBody(BaseModel):
    call_id: str
    rules: Optional[str] = None
    config: Optional[dict[str, Any]] = None


def _outcome_record(call_id: str) -> dict[str, Any]:
    from core.storage import load_outcomes

    rec = next((r for r in load_outcomes() if r.get("call_id") == call_id), None)
    if rec is None:
        raise HTTPException(404, "call not found")
    return rec


@router.get("/outcome/config")
def get_outcome_config() -> dict[str, Any]:
    require_dev()
    from core import outcome_config as oc
    from core.storage import load_outcomes

    calls = sorted(load_outcomes(), key=lambda r: r.get("timestamp", 0), reverse=True)[:25]
    return {
        **oc.doc(),
        "calls": [
            {"call_id": r["call_id"], "borrower_name": r.get("borrower_name"), "timestamp": r.get("timestamp"), "outcome": (r.get("outcome_record") or {}).get("outcome")}
            for r in calls
        ],
    }


@router.put("/outcome/rules")
def put_outcome_rules(body: OutcomeRulesBody) -> dict[str, Any]:
    require_dev()
    from core import outcome_config as oc

    try:
        return oc.save_rules(body.content)
    except oc.OutcomeConfigError as e:
        raise HTTPException(422, f"Jinja syntax error, {e}") from e


@router.post("/outcome/rules/reset")
def reset_outcome_rules() -> dict[str, Any]:
    require_dev()
    from core import outcome_config as oc

    return oc.reset_rules()


@router.put("/outcome/config")
def put_outcome_config(body: dict[str, Any]) -> dict[str, Any]:
    require_dev()
    from core import outcome_config as oc

    try:
        return oc.save_config(body)
    except oc.OutcomeConfigError as e:
        raise HTTPException(422, str(e)) from e


@router.post("/outcome/config/reset")
def reset_outcome_config() -> dict[str, Any]:
    require_dev()
    from core import outcome_config as oc

    return oc.reset_config()


def _record_transcript(rec: dict[str, Any]) -> str:
    return "\n".join(
        ("Borrower: " if t.get("role") == "user" else "Agent: " if t.get("role") == "assistant" else "[tool] ") + (t.get("text") or "")
        for t in rec.get("transcript") or []
        if t.get("role") in ("user", "assistant", "tool")
    )


@router.post("/outcome/preview")
def preview_outcome(body: OutcomeTryBody) -> dict[str, Any]:
    """What the (unsaved) rules + config do for a stored call: its facts, the rule's
    verdict, whether Jev would be called at all (will_call_jev / skip_reason) and the exact
    Jev request. No model call."""
    require_dev()
    from core import outcome_config as oc

    rec = _outcome_record(body.call_id)
    facts = oc.facts_from_record(rec)
    try:
        cfg = oc.validate(body.config) if body.config is not None else oc.load()
        cfg_error = None
    except oc.OutcomeConfigError as e:
        cfg, cfg_error = oc.load(), str(e)
    syntax = None
    rules_warnings: list[str] = []
    try:
        rules_warnings = oc._check_rules(body.rules if body.rules is not None else oc.rules_source())
    except oc.OutcomeConfigError as e:
        syntax = str(e)
    if syntax is None:
        plan = oc.plan(facts, cfg, body.rules)
    else:
        plan = {
            "rule": {"outcome": None, "jev_escalation": False, "raw": "", "error": f"syntax error, {syntax}"},
            "will_call_jev": True,
            "skip_reason": None,
            "questions": oc.jev_questions(cfg, ask_outcome=True),
        }
    stored = rec.get("outcome_record") or {}
    return {
        "facts": facts,
        "rule": plan["rule"],
        "rules_warnings": rules_warnings,
        "will_call_jev": plan["will_call_jev"],
        "skip_reason": plan["skip_reason"],
        "config_error": cfg_error,
        "jev_request": (
            {"state": {"call_transcript": _record_transcript(rec), "system_flags": "the call's recorded flags"}, "questions": plan["questions"]}
            if plan["will_call_jev"]
            else None
        ),
        "stored": {
            "outcome": stored.get("outcome"),
            "source": rec.get("outcome_source"),
            "escalate_to_human": stored.get("escalate_to_human"),
            "promise_to_pay_date": stored.get("promise_to_pay_date"),
            "jev_skipped": bool(rec.get("jev_skipped")),
        },
    }


@router.post("/outcome/run")
async def run_outcome(body: OutcomeTryBody) -> dict[str, Any]:
    """Run the (unsaved) config on a stored call: the outcome it WOULD give. Jev is called
    only when the rules don't settle a skip-Jev disposition (exactly as on a live call)."""
    require_dev()
    from core import outcome_config as oc
    from core.jev_client import JevClient, JevUnavailable

    rec = _outcome_record(body.call_id)
    facts = oc.facts_from_record(rec)
    try:
        cfg = oc.validate(body.config) if body.config is not None else oc.load()
        if body.rules is not None:
            oc._check_rules(body.rules)
    except oc.OutcomeConfigError as e:
        raise HTTPException(422, str(e)) from e
    plan = oc.plan(facts, cfg, body.rules)
    rule_outcome = plan["rule"]["outcome"]
    in_call_escalation = rec.get("end_reason") == "TRANSFER" or rec.get("escalation_source") == "state"
    if not plan["will_call_jev"]:
        return {
            "outcome": rule_outcome,
            "source": "rule",
            "jev_skipped": True,
            "skip_reason": plan["skip_reason"],
            "confidence": None,
            "probabilities": None,
            "escalation_p": None,
            "escalate_to_human": in_call_escalation,
            "latency_ms": 0,
        }
    jev = JevClient()
    try:
        decision, escalation = await jev.classify_call(_record_transcript(rec), {**facts, "escalate_flag": None}, plan["questions"])
    except JevUnavailable as e:
        raise HTTPException(503, f"Jev unavailable: {e}") from e
    finally:
        await jev.aclose()
    allowed = set(cfg["outcome"])
    jev_choice = decision.choice if decision is not None and decision.choice in allowed else None
    outcome = rule_outcome or jev_choice
    p = round(escalation.p_yes, 3) if escalation is not None else None
    return {
        "outcome": outcome,
        "source": "rule" if rule_outcome else ("jev" if jev_choice else "unavailable"),
        "jev_skipped": False,
        "skip_reason": None,
        "confidence": round(decision.confidence, 3) if decision else None,
        "probabilities": decision.probabilities if decision else None,
        "escalation_p": p,
        "escalate_to_human": in_call_escalation or (p is not None and p >= cfg["escalation_threshold"]),
        "latency_ms": round((decision or escalation).latency_ms) if (decision or escalation) else None,
    }


class SilenceLineBody(BaseModel):
    content: str = ""


class SilencePreviewBody(BaseModel):
    sources: Optional[dict[str, str]] = None
    borrower_id: Optional[str] = None


def _silence_times() -> dict[str, Any]:
    from core import silence_lines
    from core.providers import load_active

    cfg = load_active()
    return silence_lines.timing(cfg.silence_checkin_s, cfg.silence_hangup_s, cfg.max_call_s, cfg.max_user_turns)


@router.get("/prompt/silence")
def get_silence_lines() -> dict[str, Any]:
    require_dev()
    from core import silence_lines

    return {**silence_lines.doc(), "timing": _silence_times()}


@router.put("/prompt/silence/{name}")
def put_silence_line(name: str, body: SilenceLineBody) -> dict[str, Any]:
    require_dev()
    from core import silence_lines

    if name not in silence_lines.NAMES:
        raise HTTPException(404, f"unknown silence line '{name}'")
    try:
        return {**silence_lines.save(name, body.content), "timing": _silence_times()}
    except silence_lines.SilenceLineError as e:
        raise HTTPException(422, f"Jinja syntax error, {e}") from e


@router.post("/prompt/silence/{name}/reset")
def reset_silence_line(name: str) -> dict[str, Any]:
    require_dev()
    from core import silence_lines

    if name not in silence_lines.NAMES:
        raise HTTPException(404, f"unknown silence line '{name}'")
    return {**silence_lines.reset(name), "timing": _silence_times()}


@router.post("/prompt/silence/preview")
def preview_silence_lines(body: SilencePreviewBody) -> dict[str, Any]:
    require_dev()
    from core import silence_lines

    return silence_lines.preview(_borrower(body.borrower_id), body.sources, _silence_times(), today())


@router.get("/prompt/first-message")
def get_first_message() -> dict[str, Any]:
    require_dev()
    from core import first_message

    return first_message.doc()


@router.put("/prompt/first-message")
def put_first_message(body: FirstMessageBody) -> dict[str, Any]:
    require_dev()
    from core import first_message

    try:
        return first_message.save(body.content or "", _borrower(body.borrower_id))
    except first_message.FirstMessageError as e:
        raise HTTPException(422, f"Jinja syntax error, {e}") from e


@router.post("/prompt/first-message/reset")
def reset_first_message() -> dict[str, Any]:
    require_dev()
    from core import first_message

    return first_message.reset()


@router.post("/prompt/first-message/preview")
def preview_first_message(body: FirstMessageBody) -> dict[str, Any]:
    require_dev()
    from core import first_message

    return first_message.preview(_borrower(body.borrower_id), body.content, today())


@router.post("/prompt/reset")
def reset_prompt() -> dict[str, Any]:
    require_dev()
    return prompt_store.reset()


@router.post("/prompt/preview")
def preview_prompt(body: PreviewBody) -> dict[str, Any]:
    require_dev()
    prompt, warnings = prompt_store.render_preview(
        _borrower(body.borrower_id, body.borrower),
        body.context_phase,
        body.language_code,
        template_override=body.template_override,
        today=today(),
        failed_auth_attempts=body.failed_auth_attempts,
        payment_link_sent=body.payment_link_sent,
        payment_link_error=body.payment_link_error,
        promise_to_pay_date=body.promise_to_pay_date,
    )
    return {"prompt": prompt, "chars": len(prompt), "approx_tokens": round(len(prompt) / 3.6), "warnings": warnings}


# ── Playground: run one LLM turn ─────────────────────────────────────────────
_PLAYGROUND_LLMS: dict[tuple, Any] = {}


class RunBody(BaseModel):
    template_source: Optional[str] = None
    borrower_id: Optional[str] = None
    borrower: Optional[dict[str, Any]] = None
    context_phase: Literal["AUTH", "LOAN"] = "AUTH"
    language_code: Literal["en-IN", "hi-IN"] = "en-IN"
    messages: list[dict[str, Any]] = []
    llm_provider: Optional[str] = None
    llm_model: Optional[str] = None
    llm_temperature: Optional[float] = None


@router.post("/playground/run")
async def playground_run(body: RunBody) -> dict[str, Any]:
    require_dev()
    from livekit.agents import llm as lk_llm

    from core.prompt_engine import TEMPLATE_NAME, build_auth_context, build_loan_context, make_env
    from core.providers import build_llm_for, resolve
    from core.tag_parser import StreamingTagParser
    from core.tools import tools_for

    borrower = _borrower(body.borrower_id, body.borrower)
    state = prompt_store._state(borrower, body.context_phase, body.language_code)
    ctx = build_loan_context(state, today()) if body.context_phase == "LOAN" else build_auth_context(state, today())
    source = body.template_source if body.template_source is not None else prompt_store.get_prompt()["content"]
    try:
        rendered = make_env({TEMPLATE_NAME: source}).get_template(TEMPLATE_NAME).render(**ctx).strip()
    except Exception as e:
        raise HTTPException(422, f"Prompt render failed: {type(e).__name__}: {e}") from e

    patch: dict[str, Any] = {}
    if body.llm_provider:
        patch["llm_provider"] = body.llm_provider
    if body.llm_model:
        patch["llm_model"] = body.llm_model
    if body.llm_temperature is not None:
        patch["llm_temperature"] = body.llm_temperature
    cfg = resolve(patch, base=load_active())
    key = (cfg.llm_provider, cfg.llm_model, cfg.llm_temperature, cfg.llm_thinking_level)
    model = _PLAYGROUND_LLMS.get(key)
    if model is None:  # one warm client per model: TTFT measures the model, not TLS setup
        model = _PLAYGROUND_LLMS[key] = build_llm_for(cfg, fallback=False)  # the model you picked, no fallback

    chat_ctx = lk_llm.ChatContext()
    chat_ctx.add_message(role="system", content=rendered)
    for m in body.messages:
        role = m.get("role")
        if role in ("user", "assistant"):
            chat_ctx.add_message(role=role, content=str(m.get("content") or ""))
        elif role == "tool_call":
            chat_ctx.items.append(lk_llm.FunctionCall(call_id=str(m.get("call_id") or uuid.uuid4().hex[:8]), name=str(m.get("name")), arguments=str(m.get("arguments") or "{}")))
        elif role == "tool_output":
            chat_ctx.items.append(lk_llm.FunctionCallOutput(call_id=str(m.get("call_id") or ""), name=str(m.get("name") or ""), output=str(m.get("output") or ""), is_error=False))
    tools = tools_for(body.context_phase, today())

    raw, calls, ttft = "", [], None
    t0 = time.perf_counter()
    try:
        async with model.chat(chat_ctx=chat_ctx, tools=tools) as stream:
            async for chunk in stream:
                delta = getattr(chunk, "delta", None)
                if delta is None:
                    continue
                if ttft is None and (delta.content or delta.tool_calls):
                    ttft = round((time.perf_counter() - t0) * 1000, 1)
                if delta.content:
                    raw += delta.content
                for c in delta.tool_calls or []:
                    try:
                        args = json.loads(c.arguments or "{}")
                    except ValueError:
                        args = c.arguments
                    calls.append({"name": c.name, "arguments": args})
    except Exception as e:
        _PLAYGROUND_LLMS.pop(key, None)
        raise HTTPException(502, f"LLM call failed ({cfg.llm_provider}/{cfg.llm_model}): {type(e).__name__}: {e}") from e
    total = round((time.perf_counter() - t0) * 1000, 1)

    tags: dict[str, Any] = {"language": None, "action": None}
    parser = StreamingTagParser(
        default_language=body.language_code,
        on_language=lambda lang: tags.__setitem__("language", lang),
        on_action=lambda act: tags.__setitem__("action", act),
    )
    parser.feed(raw)
    parser.finish()
    return {
        "raw_output": raw,
        "spoken_output": spoken_text(raw),
        "parsed_tags": tags,
        "tool_calls": calls,
        "llm_ttft_ms": ttft,
        "llm_total_ms": total,
        "rendered_prompt": rendered,
        "provider": cfg.llm_provider,
        "model": cfg.llm_model,
        "temperature": cfg.llm_temperature,
    }


# ── traces + recordings ──────────────────────────────────────────────────────
def _redact(turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if settings.is_dev:
        return turns
    out = []
    for t in turns:
        t = dict(t)
        for key in ("llm",):
            if t.get(key):
                t[key] = {**t[key], "rendered_prompt": None, "messages": None}
        t["llm_followups"] = [{**f, "rendered_prompt": None, "messages": None} for f in t.get("llm_followups", [])]
        out.append(t)
    return out


_TOOL_PARAMS: dict[str, list[str]] = {}


def _tool_params() -> dict[str, list[str]]:
    """tool name -> every parameter in its schema (the trace shows omitted ones as null)."""
    if not _TOOL_PARAMS:
        from livekit.agents.llm import utils as llm_utils

        from core.tools import ALL_TOOLS

        for t in ALL_TOOLS.values():
            sch = llm_utils.build_legacy_openai_schema(t, internally_tagged=True)
            params = sch.get("parameters") or sch.get("function", {}).get("parameters") or {}
            _TOOL_PARAMS[sch.get("name") or sch.get("function", {}).get("name", "")] = list((params.get("properties") or {}).keys())
    return _TOOL_PARAMS


def _trace_view(turns: list[dict[str, Any]], outcome: Optional[dict[str, Any]], end_reason: Optional[str]) -> dict[str, Any]:
    enriched = enrich_turns(_redact(turns), _tool_params())
    return {"turns": enriched, "description": describe_call(enriched, outcome, end_reason)}


def _pipeline_of(trace: Optional[dict[str, Any]], turns: list[dict[str, Any]]) -> dict[str, Optional[str]]:
    """Model / STT / TTS the call ran with (older calls only recorded the LLM)."""
    p = dict((trace or {}).get("pipeline") or {})
    if not p.get("llm"):
        p["llm"] = (trace or {}).get("llm") or next(((t.get("llm") or {}).get("model") for t in turns if (t.get("llm") or {}).get("model") and not (t.get("llm") or {}).get("fast_path")), None)
    return {"llm": p.get("llm"), "stt": p.get("stt"), "tts": p.get("tts")}


@router.get("/calls/{call_id}")
def get_call_trace(call_id: str) -> dict[str, Any]:
    record = get_outcome(call_id)
    if record is None:
        raise HTTPException(404, "call not found (it may still be finalizing)")
    trace = load_trace(call_id)
    if trace and trace.get("turns") is not None:
        turns = trace["turns"]
    else:  # calls recorded before tracing existed: rebuild what we can from the record
        turns = build_turns(record.get("transcript", []), record.get("tool_events", []), [], record.get("latency_metrics", []), [])
    wav = RECORDINGS_DIR / f"{call_id}.wav"
    return {
        **{k: v for k, v in record.items() if k not in ("transcript",)},
        "audio_url": f"/api/calls/{call_id}/audio" if wav.exists() else None,
        "transcript": annotate_transcript(record.get("transcript", []), turns),
        "pipeline": _pipeline_of(trace, turns),
        **_trace_view(turns, record.get("outcome_record"), record.get("end_reason")),
    }


@router.get("/calls/{call_id}/audio")
def get_call_audio(call_id: str) -> FileResponse:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", call_id):
        raise HTTPException(400, "bad call id")
    path = RECORDINGS_DIR / f"{call_id}.wav"
    if not path.exists():
        raise HTTPException(404, "no recording for this call")
    return FileResponse(path, media_type="audio/wav", filename=f"{call_id}.wav", content_disposition_type="inline")


@router.get("/evals/runs/{run_id}/trials/{trial_id}")
def get_eval_trial(run_id: str, trial_id: str) -> dict[str, Any]:
    require_dev()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", run_id):
        raise HTTPException(400, "bad run id")
    run = read_json(EVAL_RESULTS_DIR / f"{run_id}.json", None)
    if run is None:
        raise HTTPException(404, "run not found")
    r = next((x for x in run.get("runs", []) if x.get("trial_id") == trial_id), None)
    if r is None:
        raise HTTPException(404, "trial not found")
    turns = r.get("trace", {}).get("turns") or build_turns(r.get("transcript", []), [], [], [], [])
    return {
        "call_id": trial_id,
        "eval_run": run_id,
        "scenario_id": r.get("scenario_id"),
        "scenario_title": r.get("title"),
        "trial": r.get("trial"),
        "passed": r.get("passed"),
        "layers": r.get("layers"),
        "borrower_id": r.get("borrower_id"),
        "borrower_name": r.get("borrower_name"),
        "timestamp": run.get("created_at"),
        "duration_s": r.get("duration_s"),
        "end_reason": r.get("end_reason"),
        "final_language": r.get("final_language"),
        "outcome_record": r.get("outcome_record"),
        "outcome_source": r.get("outcome_source"),
        "outcome_confidence": None,
        "latency_summary": None,
        "audio_url": None,
        "tool_events": r.get("trace", {}).get("tool_events", []),
        "transcript": annotate_transcript(r.get("transcript", []), turns),
        "pipeline": _pipeline_of({"llm": "/".join(x for x in ((run.get("config") or {}).get("llm_provider"), (run.get("config") or {}).get("llm_model")) if x) or None}, turns),
        **_trace_view(turns, r.get("outcome_record"), r.get("end_reason")),
    }


def _schema(t: Any) -> dict[str, Any]:
    from livekit.agents.llm import RawFunctionTool
    from livekit.agents.llm import utils as llm_utils

    if isinstance(t, RawFunctionTool):  # a tool whose parameter text was edited in its tools/<tool>.j2
        return dict(t.info.raw_schema)
    sch = llm_utils.build_legacy_openai_schema(t, internally_tagged=True)
    return sch.get("function", sch)


@router.get("/tools")
def tool_schemas() -> dict[str, Any]:
    """The tool schemas the model gets in each phase (per the Tools tab config)."""
    require_dev()
    from core.tools import tools_for

    return {phase: [_schema(t) for t in tools_for(phase)] for phase in ("AUTH", "LOAN")}


# ── Tools tab: per tool Input (description + params) · Response (reference) · Output (say / return) ──
def _builtin(tool: str) -> dict[str, Any]:
    """The built-in description + parameters of a model tool (from its schema)."""
    from core.tools import ALL_TOOLS

    fn = ALL_TOOLS.get(tool)
    if fn is None:
        return {"description": None, "params": []}
    sch = _schema(fn)
    props = (sch.get("parameters") or {}).get("properties") or {}
    required = set((sch.get("parameters") or {}).get("required") or [])
    return {
        "description": sch.get("description"),
        "params": [
            {
                "name": name,
                "type": p.get("type") or "/".join(x.get("type", "?") for x in p.get("anyOf", [])) or "any",
                "enum": p.get("enum"),
                "required": name in required,
                "description": p.get("description", ""),
            }
            for name, p in props.items()
        ],
    }


def _with_builtin(t: dict[str, Any]) -> dict[str, Any]:
    t["builtin"] = _builtin(t["name"])
    return t


def _tool_or_404(tool: str) -> str:
    from core import tool_config

    if tool not in tool_config.SPECS:
        raise HTTPException(404, f"unknown tool '{tool}'")
    return tool


class ToolPartSave(BaseModel):
    content: str


class ToolInputSave(BaseModel):
    description: Optional[str] = None
    params: dict[str, Optional[str]] = {}


class ToolPreviewBody(BaseModel):
    sources: dict[str, str] = {}  # unsaved Output templates: {"say": ..., "return": ...}
    input: Optional[ToolInputSave] = None
    borrower_id: Optional[str] = None
    language_code: Literal["en-IN", "hi-IN"] = "en-IN"


@router.get("/tools/config")
def list_tool_configs() -> dict[str, Any]:
    require_dev()
    from core import tool_config

    out = tool_config.tools_list()
    out["tools"] = [_with_builtin(t) for t in out["tools"]]
    return out


@router.get("/tools/config/{tool}")
def get_tool_config(tool: str) -> dict[str, Any]:
    require_dev()
    from core import tool_config

    return _with_builtin(tool_config.doc(_tool_or_404(tool)))


@router.put("/tools/config/{tool}/input")
def put_tool_input(tool: str, body: ToolInputSave) -> dict[str, Any]:
    require_dev()
    from core import tool_config

    b = _builtin(_tool_or_404(tool))
    if b["description"] is None:
        raise HTTPException(422, f"{tool} is not a model tool")
    builtin = {"description": b["description"], "params": {p["name"]: p["description"] for p in b["params"]}}
    try:
        warnings = tool_config.save_input(tool, body.description, body.params, [p["name"] for p in b["params"]], builtin)
    except tool_config.ToolTemplateError as e:
        raise HTTPException(422, f"Jinja syntax error, {e}") from e
    return {**_with_builtin(tool_config.doc(tool)), "warnings": warnings}


@router.post("/tools/config/{tool}/input/reset")
def reset_tool_input(tool: str) -> dict[str, Any]:
    require_dev()
    from core import tool_config

    tool_config.reset_input(_tool_or_404(tool))
    return _with_builtin(tool_config.doc(tool))


@router.put("/tools/config/{tool}/{part}")
def put_tool_part(tool: str, part: Literal["say", "return"], body: ToolPartSave) -> dict[str, Any]:
    require_dev()
    from core import tool_config

    try:
        return _with_builtin(tool_config.save(_tool_or_404(tool), part, body.content, _borrower(None)))
    except tool_config.ToolTemplateError as e:
        raise HTTPException(422, f"Jinja syntax error, {e}") from e


@router.post("/tools/config/{tool}/{part}/reset")
def reset_tool_part(tool: str, part: Literal["say", "return"]) -> dict[str, Any]:
    require_dev()
    from core import tool_config

    return _with_builtin(tool_config.reset(_tool_or_404(tool), part))


@router.post("/tools/preview/{tool}")
def preview_tool(tool: str, body: ToolPreviewBody) -> dict[str, Any]:
    require_dev()
    from core import tool_config

    srcs = {k: v for k, v in body.sources.items() if k in tool_config.PARTS}
    inp = body.input.model_dump() if body.input is not None else None
    return tool_config.preview(_tool_or_404(tool), _borrower(body.borrower_id), body.language_code, srcs, inp, today=today())


# ── eval scenarios ───────────────────────────────────────────────────────────
@router.get("/evals/scenarios")
def list_scenarios() -> list[dict[str, Any]]:
    require_dev()
    from evals.scenarios import all_scenarios, scenario_to_dict

    return [scenario_to_dict(s) for s in all_scenarios()]


@router.post("/evals/scenarios")
def upsert_scenario(payload: dict[str, Any]) -> dict[str, Any]:
    require_dev()
    from evals.scenarios import BUILTIN_IDS, load_custom, save_custom, scenario_from_dict, scenario_to_dict

    try:
        s = scenario_from_dict(payload)
    except Exception as e:
        raise HTTPException(422, f"invalid scenario: {e}") from e
    if s.id in BUILTIN_IDS:
        raise HTTPException(400, f"'{s.id}' is a built-in scenario id — pick another id")
    if get_borrower(s.borrower_id) is None:
        raise HTTPException(422, f"unknown borrower_id {s.borrower_id}")
    custom = [c for c in load_custom() if c.id != s.id] + [s]
    save_custom(custom)
    return scenario_to_dict(s)


@router.delete("/evals/scenarios/{scenario_id}", status_code=204)
def delete_scenario(scenario_id: str) -> Response:
    require_dev()
    from evals.scenarios import BUILTIN_IDS, load_custom, save_custom

    if scenario_id in BUILTIN_IDS:
        raise HTTPException(400, "built-in scenarios can't be deleted")
    custom = load_custom()
    remaining = [c for c in custom if c.id != scenario_id]
    if len(remaining) == len(custom):
        raise HTTPException(404, "scenario not found")
    save_custom(remaining)
    return Response(status_code=204)


# ── eval jobs (background `python -m evals.run_evals`) ───────────────────────
JOBS_DIR = DATA_DIR / "eval_jobs"
JOBS_INDEX = JOBS_DIR / "jobs.json"
_procs: dict[str, subprocess.Popen] = {}


class EvalJobBody(BaseModel):
    scenario_ids: Optional[list[str]] = None
    trials: int = 3
    label: str = ""
    include_extra: bool = False
    llm_provider: Optional[str] = None
    llm_model: Optional[str] = None
    concurrency: Optional[int] = None


def _jobs() -> dict[str, dict[str, Any]]:
    return read_json(JOBS_INDEX, {})


def _save_jobs(jobs: dict[str, dict[str, Any]]) -> None:
    write_json_atomic(JOBS_INDEX, jobs)


def _tail(path: str, lines: int = 40) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return "".join(f.readlines()[-lines:])
    except FileNotFoundError:
        return ""


def _refresh(job: dict[str, Any]) -> dict[str, Any]:
    if job["status"] == "running":
        proc = _procs.get(job["job_id"])
        if proc is None:  # API restarted while the job ran: infer from the log
            log = _tail(job["log_path"], 400)
            if "Saved " in log:
                job["status"] = "done"
            elif time.time() - job["started_at"] > 3 * 3600:
                job["status"] = "failed"
        elif proc.poll() is not None:
            job["status"] = "done" if proc.returncode == 0 else "failed"
            job["returncode"] = proc.returncode
            job["ended_at"] = time.time()
    if job["status"] == "done" and not job.get("run_id"):
        m = re.findall(r"(run_\d{8}_\d{6})\.json", _tail(job["log_path"], 400))
        job["run_id"] = m[-1] if m else None
    return job


def _public(job: dict[str, Any], lines: int = 40) -> dict[str, Any]:
    out = {k: v for k, v in job.items() if k != "log_path"}
    out["log_tail"] = _tail(job["log_path"], lines)
    return out


@router.post("/evals/jobs")
def start_eval_job(body: EvalJobBody) -> dict[str, Any]:
    require_dev()
    if any(j["status"] == "running" for j in map(_refresh, _jobs().values())):
        raise HTTPException(409, "an eval job is already running — wait for it to finish")
    job_id = f"job_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4]}"
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    log_path = JOBS_DIR / f"{job_id}.log"
    cmd = [sys.executable, "-u", "-m", "evals.run_evals", "--trials", str(max(1, body.trials)), "--label", body.label or job_id]
    if body.scenario_ids:
        cmd += ["--only", *body.scenario_ids]
    if body.include_extra:
        cmd.append("--all")
    if body.llm_provider:
        cmd += ["--llm-provider", body.llm_provider]
    if body.llm_model:
        cmd += ["--llm-model", body.llm_model]
    if body.concurrency:
        cmd += ["--concurrency", str(body.concurrency)]
    log = open(log_path, "w", encoding="utf-8")
    creation = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(cmd, cwd=str(ROOT_DIR), stdout=log, stderr=subprocess.STDOUT, creationflags=creation, env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"})
    _procs[job_id] = proc
    job = {
        "job_id": job_id,
        "status": "running",
        "started_at": time.time(),
        "ended_at": None,
        "label": body.label or job_id,
        "scenario_ids": body.scenario_ids,
        "trials": body.trials,
        "llm_provider": body.llm_provider,
        "llm_model": body.llm_model,
        "run_id": None,
        "cmd": " ".join(cmd[2:]),
        "log_path": str(log_path),
    }
    jobs = _jobs()
    jobs[job_id] = job
    _save_jobs(jobs)
    return _public(job)


@router.get("/evals/jobs")
def list_eval_jobs() -> list[dict[str, Any]]:
    require_dev()
    jobs = _jobs()
    changed = False
    for jid, job in jobs.items():
        before = json.dumps(job, sort_keys=True)
        _refresh(job)
        changed = changed or before != json.dumps(job, sort_keys=True)
    if changed:
        _save_jobs(jobs)
    return [_public(j, 30) for j in sorted(jobs.values(), key=lambda j: j["started_at"], reverse=True)]


@router.get("/evals/jobs/{job_id}")
def get_eval_job(job_id: str) -> dict[str, Any]:
    require_dev()
    jobs = _jobs()
    job = jobs.get(job_id)
    if job is None:
        raise HTTPException(404, "job not found")
    _refresh(job)
    _save_jobs(jobs)
    return _public(job, 200)
