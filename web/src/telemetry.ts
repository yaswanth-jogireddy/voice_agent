import type { CallRecord, Context, LatencyMetric, PipelineConfig, PromptUpdate, StateSnapshot, ToolEvent, TranscriptItem } from "./types";

type RuntimeConfig = Partial<PipelineConfig>;

export interface CallTelemetry {
  promptUpdates: PromptUpdate[];
  /** partial prompt_update packets (large prompts arrive split into ordered parts) */
  promptParts: Record<string, { parts: number; slices: (string | null)[]; meta: any }>;
  activeTools: { context: Context; tools: string[] } | null;
  runtimeConfig: RuntimeConfig | null;
  contextSwitches: { previous_context: string; current_context: string; ts: number }[];
  callId: string | null;
  transcript: TranscriptItem[];
  liveAgent: { speechId: string | null; text: string } | null;
  liveUser: string | null;
  state: StateSnapshot | null;
  latency: LatencyMetric[];
  tools: ToolEvent[];
  outcome: Partial<CallRecord> | null;
  transfer: { reason: string } | null;
  agentState: string;
  userState: string;
  languageSwitches: { from: string; to: string; source: string; ts: number }[];
  guards: { kind: string; target: string | null; user_text: string; ts: number }[];
  startedAt: number | null;
}

export const emptyTelemetry = (): CallTelemetry => ({
  promptUpdates: [],
  promptParts: {},
  activeTools: null,
  runtimeConfig: null,
  contextSwitches: [],
  callId: null,
  transcript: [],
  liveAgent: null,
  liveUser: null,
  state: null,
  latency: [],
  tools: [],
  outcome: null,
  transfer: null,
  agentState: "idle",
  userState: "listening",
  languageSwitches: [],
  guards: [],
  startedAt: null,
});

export type TelemetryAction =
  | { kind: "event"; data: any }
  | { kind: "reset"; callId: string | null; runtimeConfig?: RuntimeConfig | null }
  | { kind: "outcome"; record: CallRecord };

const MAX_PROMPT_HISTORY = 20;

export function telemetryReducer(s: CallTelemetry, a: TelemetryAction): CallTelemetry {
  if (a.kind === "reset") return { ...emptyTelemetry(), callId: a.callId, startedAt: Date.now() / 1000, runtimeConfig: a.runtimeConfig ?? null };
  if (a.kind === "outcome") {
    // a late fetch for an earlier call must never land on the call that is now on screen
    if (a.record.call_id !== s.callId) return s;
    return {
      ...s,
      outcome: a.record,
      transcript: s.transcript.length ? s.transcript : a.record.transcript ?? [],
      latency: s.latency.length ? s.latency : a.record.latency_metrics ?? [],
    };
  }
  const d = a.data;
  switch (d.type) {
    case "transcript_event": {
      const item = d as TranscriptItem;
      if (item.id && s.transcript.some((t) => t.id === item.id)) return s;
      return {
        ...s,
        transcript: [...s.transcript, item],
        liveAgent: item.role === "assistant" ? null : s.liveAgent,
        liveUser: item.role === "user" ? null : s.liveUser,
      };
    }
    case "agent_text_delta": {
      const prev = s.liveAgent && s.liveAgent.speechId === d.speech_id ? s.liveAgent.text : "";
      return { ...s, liveAgent: { speechId: d.speech_id, text: prev + d.delta } };
    }
    case "user_transcript":
      return { ...s, liveUser: d.is_final ? s.liveUser : d.text || s.liveUser };
    case "state_update":
      return { ...s, state: d as StateSnapshot };
    case "tool_event": {
      const ev = d as ToolEvent;
      const item: TranscriptItem = {
        role: "tool",
        name: ev.name,
        text: toolSummary(ev),
        ts: ev.ts,
        mode: ev.mode,
        result: ev.result,
      };
      return { ...s, tools: [...s.tools, ev], transcript: [...s.transcript, item] };
    }
    case "latency_metric":
      // the metric follows the assistant transcript_event it measures: remember where
      return { ...s, latency: [...s.latency, { ...(d as LatencyMetric), at: s.transcript.length }] };
    case "transfer_event":
      return { ...s, transfer: { reason: d.reason } };
    case "call_outcome":
      return { ...s, outcome: d };
    case "agent_state":
      return { ...s, agentState: d.state };
    case "user_state":
      return { ...s, userState: d.state };
    case "language_switch":
      return { ...s, languageSwitches: [...s.languageSwitches, d] };
    case "language_guard":
      return { ...s, guards: [...s.guards, d] };
    case "call_started":
      return { ...s, callId: d.call_id ?? s.callId };
    case "prompt_update": {
      let full = d;
      let promptParts = s.promptParts;
      // Large prompts arrive split: {prompt_id, part (0-based), parts}. Buffer until complete.
      if (typeof d.parts === "number" && d.parts > 1 && d.prompt_id != null) {
        const id = String(d.prompt_id);
        const prev = s.promptParts[id] ?? { parts: d.parts, slices: Array<string | null>(d.parts).fill(null), meta: d };
        const slices = [...prev.slices];
        const idx = Number(d.part);
        if (Number.isInteger(idx) && idx >= 0 && idx < slices.length) slices[idx] = String(d.prompt ?? "");
        if (slices.some((x) => x == null)) {
          return { ...s, promptParts: { ...s.promptParts, [id]: { ...prev, slices } } };
        }
        const { [id]: _done, ...rest } = s.promptParts;
        promptParts = rest;
        const joined = slices.join("");
        full = { ...prev.meta, ...d, prompt: joined, chars: prev.meta.chars ?? d.chars ?? joined.length };
      }
      const u: PromptUpdate = {
        context: full.context,
        language: full.language,
        reason: full.reason ?? "refresh",
        prompt: full.prompt ?? "",
        chars: full.chars ?? (full.prompt ? String(full.prompt).length : 0),
        ts: full.ts ?? Date.now() / 1000,
      };
      return { ...s, promptParts, promptUpdates: [...s.promptUpdates, u].slice(-MAX_PROMPT_HISTORY) };
    }
    case "tools_update":
      return { ...s, activeTools: { context: d.context, tools: Array.isArray(d.tools) ? d.tools : [] } };
    case "runtime_config": {
      const { type: _t, ...cfg } = d;
      return { ...s, runtimeConfig: cfg as RuntimeConfig };
    }
    case "context_switch":
      return {
        ...s,
        contextSwitches: [...s.contextSwitches, { previous_context: d.previous_context, current_context: d.current_context, ts: d.ts ?? Date.now() / 1000 }],
      };
    default:
      return s;
  }
}

export function toolSummary(ev: ToolEvent): string {
  const r = ev.result as Record<string, any>;
  switch (ev.name) {
    case "verify_dob":
    case "context_switch": {
      const conf = typeof r.confidence === "number" ? ` (confidence ${r.confidence.toFixed(2)})` : "";
      const before = r.context_phase_before ?? r.previous_context;
      const after = r.context_phase_after ?? r.current_context;
      const hop = before && after && before !== after ? ` · ${before} → ${after}` : "";
      return `DOB check → ${r.status}${conf}${hop}`;
    }
    case "send_payment_link":
      return `Payment link → ${r.status}${r.error ? ` [${r.error}]` : ""}`;
    case "record_promise_to_pay":
      return r.promised_date ? `Promise to pay → ${r.promised_date} (${r.status})` : `Promise to pay → ${r.status}`;
    case "record_call_disposition":
      return `Disposition → ${r.disposition ?? r.status}${r.escalate ? " (escalate)" : ""}`;
    default:
      return `${ev.name} → ${r.status}`;
  }
}

export function percentile(xs: number[], p: number): number | null {
  if (!xs.length) return null;
  const s = [...xs].sort((a, b) => a - b);
  return s[Math.max(0, Math.round(p * (s.length - 1)))];
}

export function median(xs: number[]): number | null {
  if (!xs.length) return null;
  const s = [...xs].sort((a, b) => a - b);
  const m = Math.floor(s.length / 2);
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
}
