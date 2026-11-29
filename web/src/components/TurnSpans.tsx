import { ShieldCheck, Wrench } from "lucide-react";
import type { ReactNode } from "react";
import type { CallTelemetry } from "../telemetry";
import { turnsFromTranscript, turnTotal } from "../traceUtils";
import type { TraceTurn } from "../types";
import { Badge, cx } from "./ui";

const SEGS = [
  { key: "eou", label: "EOU", color: "bg-zinc-400" },
  { key: "llm", label: "LLM", color: "bg-zinc-400" },
  { key: "tool", label: "Tool", color: "bg-amber-400" },
  { key: "tts", label: "TTS", color: "bg-lumen-400" },
] as const;

function segValues(t: TraceTurn) {
  const s = t.spans;
  const toolMs = s.tool_ms ?? (t.tool_calls.reduce((a, c) => a + (c.latency_ms ?? 0), 0) || null);
  return { eou: s.eou_ms ?? null, llm: s.llm_ttft_ms ?? null, tool: toolMs, tts: s.tts_ttfb_ms ?? null };
}

const ms = (v: number | null | undefined) => (v == null ? "—" : `${Math.round(v)}`);

/** Live call → turn rows (latency metrics are placed by their transcript position). */
export function liveTurns(tel: CallTelemetry): TraceTurn[] {
  const turns = turnsFromTranscript(tel.transcript, tel.tools);
  // map transcript index -> turn
  const owner: number[] = [];
  let ti = -1;
  tel.transcript.forEach((it, i) => {
    if (it.role === "user" || ti < 0) ti++;
    owner[i] = ti;
  });
  for (const m of tel.latency) {
    const idx = (m.at ?? 0) - 1;
    const turn = idx >= 0 ? turns[owner[idx]] : undefined;
    if (turn) turn.spans = { eou_ms: m.eou_delay_ms, llm_ttft_ms: m.llm_ttft_ms, tts_ttfb_ms: m.tts_ttfb_ms, e2e_ms: m.total_perceived_ms };
  }
  return turns;
}

export function TurnSpans({
  turns,
  activeIdx,
  onSelect,
  action,
  empty,
  className,
}: {
  turns: TraceTurn[];
  activeIdx?: number | null;
  onSelect?: (t: TraceTurn) => void;
  action?: (t: TraceTurn) => ReactNode;
  empty?: ReactNode;
  className?: string;
}) {
  if (!turns.length) return <div className="py-6 text-center text-[12.5px] text-slate-500">{empty ?? "No turns yet."}</div>;
  const totals = turns.map((t) => turnTotal(t) ?? 0);
  const max = Math.max(1500, ...totals, ...turns.map((t) => Object.values(segValues(t)).reduce<number>((a, v) => a + (v ?? 0), 0)));
  return (
    <div className={cx("space-y-1", className)}>
      {turns.map((t) => {
        const v = segValues(t);
        const total = turnTotal(t);
        const jev = t.tool_calls.find((c) => c.jev_confidence != null);
        return (
          <div
            key={t.turn_idx}
            onClick={onSelect ? () => onSelect(t) : undefined}
            className={cx(
              "group rounded-lg px-2 py-1.5 ring-1 transition",
              onSelect && "cursor-pointer",
              activeIdx === t.turn_idx ? "bg-lumen-500/8 ring-lumen-400/40" : "ring-transparent hover:bg-ink-850/80",
            )}
          >
            <div className="grid grid-cols-[26px_minmax(0,1fr)_54px] items-center gap-2">
              <span className="text-[10.5px] tabular-nums text-slate-500">#{t.turn_idx}</span>
              <div className="relative h-3.5 overflow-hidden rounded bg-ink-800">
                <div className="flex h-full">
                  {SEGS.map((s) => {
                    const x = v[s.key];
                    return x && x > 0 ? <div key={s.key} className={cx(s.color, "h-full opacity-85")} style={{ width: `${(x / max) * 100}%` }} title={`${s.label} ${Math.round(x)} ms`} /> : null;
                  })}
                </div>
                {total != null && total > 0 && <div className="absolute top-0 h-full w-0.5 bg-white/80" style={{ left: `${Math.min(99.5, (total / max) * 100)}%` }} title={`end-to-end ${Math.round(total)} ms`} />}
              </div>
              <span className={cx("text-right text-[11.5px] tabular-nums", total != null && total > 1500 ? "text-amber-300" : "text-slate-200")}>
                {total != null && total > 0 ? Math.round(total) : "—"}
                <span className="text-slate-500"> ms</span>
              </span>
            </div>
            <div className="mt-1 flex flex-wrap items-center gap-1.5 pl-[34px] text-[10.5px] text-slate-500">
              {t.turn_idx === 0 && !t.user_text ? (
                <span>greeting</span>
              ) : (
                <span className="font-mono tabular-nums">
                  EOU {ms(v.eou)} · LLM {ms(v.llm)} · TTS {ms(v.tts)}
                </span>
              )}
              {t.assistant.some((a) => a.source === "static") && !t.llm && <Badge tone="blue">static</Badge>}
              {jev?.jev_confidence != null && (
                <Badge tone={jev.jev_confidence >= 0.85 ? "green" : "amber"}>
                  <ShieldCheck size={10} /> DOB {jev.jev_confidence.toFixed(2)}
                </Badge>
              )}
              {t.tool_calls.map((c, i) => (
                <span key={i} className="inline-flex items-center gap-1 rounded-full bg-ink-850 px-1.5 py-px font-mono text-[10px] text-slate-300 ring-1 ring-ink-700/70">
                  <Wrench size={9} className="text-amber-300" />
                  {c.name}
                </span>
              ))}
              {action && <span className="ml-auto">{action(t)}</span>}
            </div>
          </div>
        );
      })}
    </div>
  );
}

export function SpanLegend() {
  return (
    <div className="flex flex-wrap gap-x-3 gap-y-1 text-[10.5px] text-slate-500">
      {SEGS.map((s) => (
        <span key={s.key} className="inline-flex items-center gap-1">
          <span className={cx("h-2 w-2 rounded-sm", s.color)} /> {s.label}
        </span>
      ))}
      <span className="inline-flex items-center gap-1">
        <span className="h-2 w-0.5 bg-white/80" /> end-to-end
      </span>
    </div>
  );
}
