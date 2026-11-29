import type { CallRecord, CallTrace, ChatMessage, EvalRun, LatencyMetric, ToolEvent, TraceToolCall, TraceTurn, TranscriptItem } from "./types";

export const TAG_RE = /<LANG:[a-zA-Z-]+>|<HANGUP>|<TRANSFER>/g;
export const stripTags = (s: string) => s.replace(TAG_RE, "").replace(/\s+/g, " ").trim();

const jevOf = (name: string, result: Record<string, unknown> | undefined): number | null =>
  (name === "verify_dob" || name === "context_switch") && typeof result?.confidence === "number" && (!result || !("method" in result) || result.method === "jev")
    ? (result.confidence as number)
    : null;

function toolFromTranscript(it: TranscriptItem, events: ToolEvent[] | undefined): TraceToolCall {
  const ev = events?.find((e) => e.name === it.name && Math.abs(e.ts - it.ts) < 1.5);
  return {
    name: it.name ?? ev?.name ?? "tool",
    args: ev?.args ?? {},
    result: (ev?.result ?? it.result ?? {}) as Record<string, unknown>,
    mode: ev?.mode ?? it.mode,
    latency_ms: ev?.latency_ms,
    jev_confidence: jevOf(it.name ?? "", (ev?.result ?? it.result) as Record<string, unknown>),
  };
}

/**
 * Turn list from a plain transcript (fallback when the backend has no trace for the
 * call yet). Turn 0 = everything before the first borrower line (the greeting).
 */
export function turnsFromTranscript(items: TranscriptItem[], events?: ToolEvent[], metrics?: LatencyMetric[]): TraceTurn[] {
  const turns: TraceTurn[] = [];
  const t0 = items[0]?.ts ?? 0;
  let cur: TraceTurn | null = null;
  const open = (user: TranscriptItem | null): TraceTurn => ({
    turn_idx: turns.length,
    start_sec: user?.turn_start_sec ?? (user ? Math.max(0, user.ts - t0) : 0),
    user_text: user?.text ?? null,
    assistant: [],
    tool_calls: [],
    spans: {},
    llm: null,
    state: { context_phase: "AUTH", language_code: user?.language ?? "en-IN", verified: false },
  });
  for (const it of items) {
    if (it.role === "user" || !cur) {
      cur = open(it.role === "user" ? it : null);
      turns.push(cur);
      if (it.role === "user") continue;
    }
    if (it.role === "assistant") {
      cur.assistant.push({ text: it.text, raw_text: it.text, source: it.source ?? "llm", static_kind: it.static_kind ?? null, interrupted: !!it.interrupted, start_sec: it.turn_start_sec ?? null });
      if (it.language) cur.state.language_code = it.language;
    } else if (it.role === "tool") {
      const tc = toolFromTranscript(it, events);
      cur.tool_calls.push(tc);
      if ((it.name === "verify_dob" || it.name === "context_switch") && (tc.result as any)?.status === "verified") cur.state.verified = true;
    }
  }
  // carry phase/verification forward
  let verified = false;
  for (const t of turns) {
    verified = verified || t.state.verified;
    t.state.verified = verified;
    t.state.context_phase = verified ? "LOAN" : "AUTH";
  }
  // latency metrics: only attach when they line up 1:1 with borrower turns
  const userTurns = turns.filter((t) => t.user_text != null);
  if (metrics?.length && metrics.length === userTurns.length) {
    metrics.forEach((m, i) => {
      userTurns[i].spans = { eou_ms: m.eou_delay_ms, llm_ttft_ms: m.llm_ttft_ms, tts_ttfb_ms: m.tts_ttfb_ms, e2e_ms: m.total_perceived_ms };
    });
  }
  return turns;
}

export function traceFromRecord(r: CallRecord): CallTrace {
  return {
    call_id: r.call_id,
    borrower_id: r.borrower_id,
    borrower_name: r.borrower_name,
    timestamp: r.timestamp,
    duration_s: r.duration_s,
    end_reason: r.end_reason,
    final_language: r.final_language,
    outcome_record: r.outcome_record,
    outcome_source: r.outcome_source,
    outcome_confidence: r.outcome_confidence,
    latency_summary: r.latency_summary,
    audio_url: r.audio_url ?? null,
    turns: turnsFromTranscript(r.transcript ?? [], r.tool_events, r.latency_metrics),
    tool_events: r.tool_events,
    transcript: r.transcript,
  };
}

export function traceFromEvalRun(run: EvalRun, runId: string): CallTrace {
  return {
    call_id: run.trial_id ?? `${run.scenario_id}__t${run.trial}`,
    borrower_id: run.outcome_record?.borrower_id ?? "",
    borrower_name: run.title,
    timestamp: 0,
    duration_s: run.duration_s ?? 0,
    end_reason: run.end_reason ?? null,
    outcome_record: run.outcome_record ?? null,
    outcome_source: run.outcome_source,
    audio_url: null,
    turns: turnsFromTranscript(run.transcript ?? []),
    transcript: run.transcript,
    eval_run: runId,
    scenario_id: run.scenario_id,
    scenario_title: run.title,
    trial: run.trial,
    passed: run.passed,
    layers: run.layers,
  };
}

/** Defensive normaliser for whatever /api/calls/{id} or the trial endpoint returns. */
export function normalizeTrace(t: CallTrace): CallTrace {
  const turns = Array.isArray(t.turns) && t.turns.length ? t.turns : turnsFromTranscript(t.transcript ?? [], t.tool_events);
  return {
    ...t,
    turns: turns.map((x, i) => ({
      ...x,
      turn_idx: x.turn_idx ?? i,
      start_sec: x.start_sec ?? null,
      user_text: x.user_text ?? null,
      assistant: x.assistant ?? [],
      tool_calls: x.tool_calls ?? [],
      spans: x.spans ?? {},
      llm: x.llm ?? null,
      state: x.state ?? { context_phase: "AUTH", language_code: "en-IN", verified: false },
    })),
  };
}

/** Message history the LLM saw before answering `turnIdx` (when no recorded messages exist). */
export function rebuildMessages(turns: TraceTurn[], turnIdx: number): ChatMessage[] {
  const out: ChatMessage[] = [];
  let n = 0;
  for (const t of turns) {
    if (t.turn_idx > turnIdx) break;
    if (t.user_text) out.push({ role: "user", content: t.user_text });
    if (t.turn_idx === turnIdx) break; // the turn being debugged: stop at the borrower's line
    for (const tc of t.tool_calls) {
      const id = `call_${++n}`;
      out.push({ role: "tool_call", name: tc.name, arguments: JSON.stringify(tc.args ?? {}), call_id: id });
      out.push({ role: "tool_output", name: tc.name, output: JSON.stringify(tc.result ?? {}), call_id: id });
    }
    for (const a of t.assistant) out.push({ role: "assistant", content: a.raw_text || a.text });
  }
  return out;
}

export const turnTotal = (t: TraceTurn) =>
  t.spans.e2e_ms ?? (((t.spans.eou_ms ?? 0) + (t.spans.llm_total_ms ?? t.spans.llm_ttft_ms ?? 0) + (t.spans.tool_ms ?? 0) + (t.spans.tts_ttfb_ms ?? 0)) || null);

/** The turn a playground deep link should open: the requested one, else the last LLM turn. */
export function pickTurn(turns: TraceTurn[], requested: number | null): TraceTurn | null {
  if (requested != null) {
    const t = turns.find((x) => x.turn_idx === requested);
    if (t) return t;
  }
  return [...turns].reverse().find((t) => t.llm) ?? [...turns].reverse().find((t) => t.user_text) ?? turns.at(-1) ?? null;
}
