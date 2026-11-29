"""Phoenix-style call traces: what the LLM saw and produced on every turn, with timings.

Capture (live calls AND evals — both run the same LumenAgent):
  * `serialize_chat_ctx` turns the exact ChatContext sent to the LLM into Playground
    messages (user / assistant / tool_call / tool_output).
  * LumenAgent.llm_node appends one *generation* per model call to
    `ctl.llm_generations` (rendered prompt, messages, raw output with tags, tool calls,
    TTFT, total time, or the tool-shortcut label when the model was bypassed).
  * CallController records speaking-state changes in `ctl.timeline`.

`build_turns` groups transcript entries, tool events, generations, latency metrics
and the timeline into turns (turn 0 = the greeting; each borrower utterance opens a
new turn) with per-turn spans and seek offsets into the call recording.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import statistics
from typing import Any, Optional

from core.tag_parser import strip_control_tags


def serialize_chat_ctx(chat_ctx: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in getattr(chat_ctx, "items", []):
        kind = getattr(item, "type", None)
        if kind == "message":
            if item.role in ("system", "developer"):
                continue  # the rendered prompt is stored separately
            out.append({"role": item.role, "content": item.text_content or ""})
        elif kind == "function_call":
            out.append({"role": "tool_call", "name": item.name, "arguments": item.arguments or "{}", "call_id": item.call_id})
        elif kind == "function_call_output":
            out.append({"role": "tool_output", "name": item.name, "output": item.output, "call_id": item.call_id})
    return out


def system_notes(chat_ctx: Any) -> list[str]:
    """Per-generation system notes (e.g. the language guard) after the main prompt."""
    notes = []
    seen_first = False
    for item in getattr(chat_ctx, "items", []):
        if getattr(item, "type", None) == "message" and item.role in ("system", "developer"):
            if seen_first:
                notes.append(item.text_content or "")
            seen_first = True
    return notes


def _parse_args(raw: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw or "{}")
    except (TypeError, ValueError):
        return raw


def _offset(ts: Optional[float], t0: Optional[float]) -> Optional[float]:
    if ts is None or t0 is None:
        return None
    return round(max(0.0, ts - t0), 2)


def build_turns(
    transcript: list[dict[str, Any]],
    tool_events: list[dict[str, Any]],
    generations: list[dict[str, Any]],
    latency_metrics: list[dict[str, Any]],
    timeline: list[dict[str, Any]],
    *,
    t0: Optional[float] = None,
    started_at: Optional[float] = None,
    include_prompts: bool = True,
    initial_language: str = "en-IN",
) -> list[dict[str, Any]]:
    user_ts = [e["ts"] for e in transcript if e.get("role") == "user" and e.get("ts")]
    bounds = [float("-inf"), *user_ts, float("inf")]

    def turn_of(ts: Optional[float], slack: float = 0.0) -> int:
        if ts is None:
            return 0
        ts = ts + slack
        for i in range(len(bounds) - 1):
            if bounds[i] <= ts < bounds[i + 1]:
                return i
        return len(bounds) - 2

    n = len(bounds) - 1
    turns: list[dict[str, Any]] = [
        {
            "turn_idx": i,
            "start_sec": None,
            "user_text": None,
            "assistant": [],
            "tool_calls": [],
            "spans": {},
            "llm": None,
            "llm_followups": [],
            "state": {"context_phase": "AUTH", "language_code": initial_language, "verified": False},
            "_user_ts": None,
        }
        for i in range(n)
    ]

    for e in transcript:
        role = e.get("role")
        i = turn_of(e.get("ts"))
        t = turns[i]
        if role == "user":
            t["user_text"] = e.get("text")
            t["_user_ts"] = e.get("ts")
            t["state"] = {
                "context_phase": e.get("phase", t["state"]["context_phase"]),
                "language_code": e.get("language", t["state"]["language_code"]),
                "verified": bool(e.get("verified", False)),
            }
        elif role == "assistant":
            t["assistant"].append(
                {
                    "text": e.get("text", ""),
                    "raw_text": e.get("raw_text") or e.get("text", ""),
                    "source": e.get("source", "llm"),
                    "static_kind": e.get("static_kind"),
                    "interrupted": bool(e.get("interrupted")),
                    "start_sec": None,
                    "_end_ts": e.get("ts"),
                }
            )
    for ev in tool_events:
        res = ev.get("result") or {}
        # Jev's score only when Jev actually judged (the parser decides readable dates)
        jev_judged = res.get("method") == "jev" if "method" in res else True
        conf = res.get("confidence") if ev.get("name") in DOB_TOOLS and jev_judged else None
        turns[turn_of(ev.get("ts"))]["tool_calls"].append(
            {
                "name": ev.get("name"),
                "args": ev.get("args") or {},
                "result": res,
                "mode": ev.get("mode"),
                "latency_ms": ev.get("latency_ms"),
                "jev_confidence": conf,
            }
        )
    # a generation can start a little before the borrower's turn is committed (preemptive
    # generation) -> 1.5 s of slack when assigning it to its turn
    for g in generations:
        if g.get("cancelled"):
            continue
        t = turns[turn_of(g.get("ts"), slack=1.5)]
        entry = {
            "rendered_prompt": g.get("rendered_prompt") if include_prompts else None,
            "messages": g.get("messages") if include_prompts else None,
            "raw_output": g.get("raw_output", ""),
            "tool_calls": [{"name": c["name"], "arguments": _parse_args(c.get("arguments"))} for c in g.get("tool_calls", [])],
            "ttft_ms": g.get("ttft_ms"),
            "total_ms": g.get("total_ms"),
            "model": g.get("model", ""),
            "fast_path": g.get("fast_path"),
        }
        if t["llm"] is None:
            t["llm"] = entry
        else:
            t["llm_followups"].append(entry)
    for m in latency_metrics:
        if m.get("ts") is None:
            # calls recorded before metrics carried a timestamp: the k-th metric belongs to turn k
            t = turns[min(max(int(m.get("turn_index") or 0), 0), n - 1)]
        else:
            t = turns[turn_of(m.get("ts"))]
        if t["spans"].get("e2e_ms") is None:
            t["spans"].update(
                {
                    "eou_ms": m.get("eou_delay_ms"),
                    "tts_ttfb_ms": m.get("tts_ttfb_ms") or None,
                    "e2e_ms": m.get("total_perceived_ms") or None,
                    "metric_llm_ttft_ms": m.get("llm_ttft_ms"),
                }
            )

    user_speaking = [x["ts"] for x in timeline if x["who"] == "user" and x["state"] == "speaking"]
    user_listening = [x["ts"] for x in timeline if x["who"] == "user" and x["state"] == "listening"]
    agent_speaking = [x["ts"] for x in timeline if x["who"] == "agent" and x["state"] == "speaking"]

    for t in turns:
        ut = t.pop("_user_ts")
        llm = t["llm"]
        if llm:
            t["spans"]["llm_ttft_ms"] = llm.get("ttft_ms")
            t["spans"]["llm_total_ms"] = llm.get("total_ms")
        elif t["spans"].get("metric_llm_ttft_ms") is not None:
            t["spans"]["llm_ttft_ms"] = t["spans"]["metric_llm_ttft_ms"]
        t["spans"].pop("metric_llm_ttft_ms", None)
        tool_ms = [c["latency_ms"] for c in t["tool_calls"] if isinstance(c.get("latency_ms"), (int, float))]
        t["spans"]["tool_ms"] = round(sum(tool_ms), 1) if tool_ms else None
        # seek offsets + an agent-side e2e for turns without a LiveKit metric (tool replies)
        if ut is not None:
            starts = [s for s in user_speaking if s <= ut]
            ends = [s for s in user_listening if s <= ut + 0.05]
            t["start_sec"] = _offset(starts[-1] if starts else ut, t0)
            first_agent = next((s for s in agent_speaking if s >= ut - 0.2), None)
            if ends and first_agent is not None:
                # caller went quiet -> Rhea's FIRST audio of the turn (a static tool line counts).
                # LiveKit's metric rides on the LLM message, which on tool turns is the later
                # follow-up line, so it is only the fallback.
                t["spans"]["e2e_ms"] = round((first_agent - ends[-1]) * 1000, 1)
        else:
            first = agent_speaking[0] if agent_speaking else started_at
            t["start_sec"] = _offset(first, t0)
        for a in t["assistant"]:
            end_ts = a.pop("_end_ts")
            begun = [s for s in agent_speaking if end_ts is not None and s <= end_ts]
            a["start_sec"] = _offset(begun[-1] if begun else None, t0)
    return turns


def annotate_transcript(transcript: list[dict[str, Any]], turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Copy of the transcript with turn_idx / turn_start_sec on every entry."""
    user_seen = 0
    out = []
    for e in transcript:
        if e.get("role") == "user":
            user_seen += 1
        idx = min(user_seen, len(turns) - 1) if turns else 0
        out.append({**e, "turn_idx": idx, "turn_start_sec": turns[idx].get("start_sec") if turns else None})
    return out


def latency_profile(generations: list[dict[str, Any]], tool_events: list[dict[str, Any]]) -> dict[str, Any]:
    """LLM latency layer for evals: TTFT / full generation percentiles, tool + Jev time."""
    real = [g for g in generations if not g.get("cancelled") and not g.get("fast_path")]
    ttft = sorted(g["ttft_ms"] for g in real if isinstance(g.get("ttft_ms"), (int, float)))
    total = sorted(g["total_ms"] for g in real if isinstance(g.get("total_ms"), (int, float)))

    def pct(xs: list[float], p: float) -> Optional[float]:
        if not xs:
            return None
        return round(xs[max(0, int(round(p * (len(xs) - 1))))], 1)

    tool = [e["latency_ms"] for e in tool_events if isinstance(e.get("latency_ms"), (int, float)) and e.get("name") != "send_payment_link"]
    return {
        "llm_ttft_p50_ms": round(statistics.median(ttft), 1) if ttft else None,
        "llm_ttft_p90_ms": pct(ttft, 0.9),
        "llm_turn_p50_ms": round(statistics.median(total), 1) if total else None,
        "llm_turn_p90_ms": pct(total, 0.9),
        "tool_jev_avg_ms": round(statistics.mean(tool), 1) if tool else None,
        "trust": "high",
    }


def spoken_text(raw: str) -> str:
    return strip_control_tags(raw or "").strip()


# ── trace debugger view: spec fields + one-line descriptions ─────────────────
_LANG_TAG = re.compile(r"<LANG:([a-zA-Z-]+)>")
_ACTION_TAG = re.compile(r"<(HANGUP|TRANSFER)>")
_AUTH_FAILURES = ("not_verified", "verification_failed")
DOB_TOOLS = ("verify_dob", "context_switch")  # context_switch: calls recorded before the rename


def _fmt_date(iso: Any) -> str:
    try:
        d = dt.date.fromisoformat(str(iso))
    except (TypeError, ValueError):
        return str(iso)
    return f"{d.day} {d.strftime('%b %Y')}"


def _tool_phrase(c: dict[str, Any]) -> str:
    name, res, args = c.get("name") or "tool", c.get("result") or {}, c.get("args") or {}
    status = res.get("status") or "called"
    if name == "record_promise_to_pay":
        d = res.get("promised_date") or args.get("promised_date_iso")
        s = f"record_promise_to_pay({d}) → {status}" if d else f"record_promise_to_pay → {status}"
    elif name == "record_call_disposition":  # calls recorded before the tool was removed
        s = f"record_call_disposition({res.get('disposition') or args.get('disposition') or '?'}) → {status}"
    else:
        s = f"{name} → {status}"
    if c.get("jev_confidence") is not None:
        s += f" (Jev {c['jev_confidence']:.2f})"
    if res.get("error"):
        s += f" [{res['error']}]"
    return s


def _reply_phrase(t: dict[str, Any]) -> str:
    static = [a.get("static_kind") or "line" for a in t["assistant"] if a.get("source") == "static"]
    llm_lines = [a for a in t["assistant"] if a.get("source") != "static"]
    shortcut = (t.get("llm") or {}).get("fast_path")
    if static and llm_lines:
        s = f"spoke static {', '.join(static)} then an LLM line"
    elif static:
        s = f"spoke static {', '.join(static)}"
    elif llm_lines:
        s = "replied via LLM"
    else:
        s = "no reply"
    if shortcut:
        s += f" (tool shortcut: {shortcut})"
    if any(a.get("interrupted") for a in t["assistant"]):
        s += ", interrupted by the caller"
    return s


def describe_turn(t: dict[str, Any]) -> str:
    """Deterministic one-liner for the inspector strip (no model involved)."""
    if t.get("user_text") is None:
        return "Opening greeting (static)." if t["assistant"] else "Call opened."
    parts = [f"called {_tool_phrase(c)}" for c in t["tool_calls"]]
    if t["context_phase_after"] != t["context_phase_before"]:
        parts.append(f"switched {t['context_phase_before']} → {t['context_phase_after']}")
    reply = _reply_phrase(t)
    e2e = (t.get("spans") or {}).get("e2e_ms")
    if isinstance(e2e, (int, float)) and t["assistant"]:
        reply += f" in {round(e2e)} ms"
    parts.append(reply)
    if t["parsed_tags"]["action"]:
        parts.append(f"ended with {t['parsed_tags']['action']}")
    s = "; ".join(parts)
    return s[:1].upper() + s[1:] + "."


def enrich_turns(turns: list[dict[str, Any]], param_names: Optional[dict[str, list[str]]] = None) -> list[dict[str, Any]]:
    """Adds the trace-debugger fields to every turn (additive: existing keys stay):
    turn_index, timestamp_sec, context_phase_before/after, language_code, summary,
    assistant_raw_text / assistant_spoken_text, parsed_tags, rendered_system_prompt,
    messages_sent, tool_calls[].params (every schema param, null when omitted) /
    duration_ms / error_code, spans.eou_delay_ms / total_perceived_ms and
    state.failed_auth_attempts (as of the start of the turn)."""
    failed = 0
    out = []
    for t in turns:
        t = {"start_sec": None, "user_text": None, "assistant": [], "tool_calls": [], "llm": None, **t}
        state = {"context_phase": "AUTH", "language_code": "en-IN", "verified": False, **(t.get("state") or {})}
        t = {**t, "state": {**state, "failed_auth_attempts": failed}, "spans": dict(t.get("spans") or {})}
        before = after = t["state"]["context_phase"]
        calls = []
        for c in t["tool_calls"]:
            res = c.get("result") or {}
            status = res.get("status")
            if c.get("name") in DOB_TOOLS:
                if status == "verified":
                    after = res.get("context_phase_after") or res.get("current_context") or "LOAN"
                elif status in _AUTH_FAILURES:
                    failed += 1
            params = {**{p: None for p in (param_names or {}).get(c.get("name") or "", [])}, **(c.get("args") or {})}
            error = res.get("error_code") or (res.get("error") if status in ("failed", "error") else None)
            calls.append({**c, "params": params, "duration_ms": c.get("latency_ms"), "error_code": error})
        raw = "\n".join(a.get("raw_text") or a.get("text") or "" for a in t["assistant"]).strip()
        langs = _LANG_TAG.findall(raw)
        actions = _ACTION_TAG.findall(raw)
        llm = t.get("llm") or {}
        t.update(
            {
                "turn_index": t["turn_idx"],
                "timestamp_sec": t.get("start_sec"),
                "context_phase_before": before,
                "context_phase_after": after,
                "language_code": t["state"].get("language_code"),
                "assistant_raw_text": raw,
                "assistant_spoken_text": " ".join(a.get("text") or "" for a in t["assistant"]).strip(),
                "parsed_tags": {"lang": langs[0] if langs else None, "action": actions[-1] if actions else None},
                "rendered_system_prompt": llm.get("rendered_prompt"),
                "messages_sent": llm.get("messages"),
                "tool_calls": calls,
            }
        )
        t["spans"]["eou_delay_ms"] = t["spans"].get("eou_ms")
        t["spans"]["total_perceived_ms"] = t["spans"].get("e2e_ms")
        t["summary"] = describe_turn(t)
        out.append(t)
    return out


def describe_call(turns: list[dict[str, Any]], outcome: Optional[dict[str, Any]], end_reason: Optional[str]) -> str:
    """One factual line for the trace header, from the enriched turns + outcome record."""
    o = outcome or {}
    calls = [(t, c) for t in turns for c in t["tool_calls"]]
    parts: list[str] = []
    verified = next(((t, c) for t, c in calls if c.get("name") in DOB_TOOLS and (c.get("result") or {}).get("status") == "verified"), None)
    if verified:
        t, c = verified
        jev = f" (Jev {c['jev_confidence']:.2f})" if c.get("jev_confidence") is not None else ""
        parts.append(f"Verified DOB on turn #{t['turn_idx']}{jev}")
    else:
        fails = sum(1 for _, c in calls if c.get("name") in DOB_TOOLS and (c.get("result") or {}).get("status") in _AUTH_FAILURES)
        plural = "s" if fails != 1 else ""
        parts.append(f"Not verified ({fails} wrong DOB attempt{plural})" if fails else "Not verified")
    if o.get("promise_to_pay_date"):
        parts.append(f"promised to pay on {_fmt_date(o['promise_to_pay_date'])}")
    link = next((c for _, c in calls if c.get("name") == "send_payment_link" and (c.get("result") or {}).get("status") in ("sent", "failed")), None)
    if link and (link.get("result") or {}).get("status") == "failed":
        parts.append(f"payment link failed ({(link.get('result') or {}).get('error') or 'error'})")
    elif o.get("payment_link_sent") or link:
        parts.append("payment link sent")
    if o.get("escalate_to_human"):
        parts.append("escalated to a human")
    action = next((t["parsed_tags"]["action"] for t in reversed(turns) if (t.get("parsed_tags") or {}).get("action")), None)
    if action:
        parts.append(f"ended with {action}")
    elif end_reason:
        parts.append(f"ended: {end_reason.replace('_', ' ')}")
    return ", ".join(parts) + "." if parts else ""
