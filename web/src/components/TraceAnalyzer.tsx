import { ArrowLeft, Check, ChevronDown, ChevronRight, ChevronUp, Copy, ExternalLink, Loader2, Play, ShieldCheck, Wrench, X } from "lucide-react";
import { Fragment, useEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from "react";
import { api, errorText } from "../api";
import { shortModel, useAppConfig } from "../appConfig";
import { useCallTrace, useEvalTrial, type TraceState } from "../hooks";
import { stripTags, turnTotal } from "../traceUtils";
import type { CallTrace, EvalLayers, PlaygroundRunResponse, TraceLLM, TraceToolCall, TraceTurn } from "../types";
import { AudioPlayer, type AudioPlayerHandle } from "./AudioPlayer";
import { CallDownloads } from "./CallDownloads";
import { CodeEditor } from "./CodeEditor";
import { MessageEditor, ModelSelect, useReplay, type Replay } from "./Playground";
import { MessageList, TagInline, TaggedText } from "./TraceText";
import { Badge, Card, EmptyState, ErrorNote, JsonView, OutcomeBadge, Segmented, btnCls, cx, fmtMs, fmtSec, hasDevanagari, inputCls, linkBtnCls, primaryBtnCls } from "./ui";

export { MessageList, TaggedText };

/**
 * Full call trace debugger (#/traces/{call_id}, #/traces/eval/{run}/{trial}):
 * header (identity, outcome pills, one-line description, audio with turn ticks),
 * span waterfall on the left, the selected turn's inspector on the right (summary,
 * tool calls with every param, I/O tabs) and a Playground bar docked at the bottom
 * that replays the selected turn in place.
 */

type IoTab = "io" | "prompt" | "raw";

const Label = ({ children, right }: { children: ReactNode; right?: ReactNode }) => (
  <div className="mb-1.5 flex items-center gap-2">
    <span className="text-[10.5px] font-medium uppercase tracking-[0.1em] text-zinc-500">{children}</span>
    {right && <span className="ml-auto">{right}</span>}
  </div>
);

const generationsOf = (t: TraceTurn): TraceLLM[] => [t.llm, ...(t.llm_followups ?? [])].filter((g): g is TraceLLM => !!g);
const phaseBefore = (t: TraceTurn) => t.context_phase_before ?? t.state.context_phase;
const phaseAfter = (t: TraceTurn) => t.context_phase_after ?? phaseBefore(t);

const BAD = ["failed", "error", "not_verified", "verification_failed"];
const WARN = ["not_allowed", "clarify_date", "no_change", "already_sent", "invalid_format", "too_far", "already_verified"];
const statusTone = (s: string) => (BAD.includes(s) ? "red" : WARN.includes(s) ? "amber" : "green");

const fmtVal = (v: unknown) => (v === null || v === undefined ? "null" : typeof v === "string" ? JSON.stringify(v) : JSON.stringify(v));

function CopyButton({ text, label }: { text: string; label?: string }) {
  const [done, setDone] = useState(false);
  return (
    <button
      onClick={() => {
        navigator.clipboard?.writeText(text).then(() => {
          setDone(true);
          setTimeout(() => setDone(false), 1200);
        });
      }}
      className="inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[11px] text-zinc-400 ring-1 ring-ink-700 hover:bg-ink-800 hover:text-zinc-100"
      title="Copy"
    >
      {done ? <Check size={11} /> : <Copy size={11} />}
      {label}
    </button>
  );
}

// ── left pane: turn + span waterfall ─────────────────────────────────────────
interface Span {
  key: string;
  label: ReactNode;
  ms: number;
  color: string;
  tool?: number;
  tab?: IoTab;
}

function spansOf(t: TraceTurn): Span[] {
  const s = t.spans;
  const out: Span[] = [];
  if (s.eou_ms) out.push({ key: "eou", label: "STT / EOU", ms: s.eou_ms, color: "bg-zinc-500" });
  if (s.llm_ttft_ms) out.push({ key: "ttft", label: "LLM TTFT", ms: s.llm_ttft_ms, color: "bg-zinc-300", tab: "io" });
  const gen = s.llm_total_ms != null && s.llm_ttft_ms != null ? s.llm_total_ms - s.llm_ttft_ms : t.llm && s.llm_ttft_ms == null ? t.llm.total_ms : null;
  if (gen && gen > 0) out.push({ key: "gen", label: "LLM generation", ms: gen, color: "bg-zinc-400/70", tab: "io" });
  t.tool_calls.forEach((c, i) => {
    const ms = c.duration_ms ?? c.latency_ms;
    if (ms == null) return;
    out.push({
      key: `tool${i}`,
      label: (
        <>
          TOOL <span className="font-mono text-zinc-200">{c.name}</span>
          {c.jev_confidence != null && <span className="text-zinc-500">Jev {c.jev_confidence.toFixed(2)}</span>}
        </>
      ),
      ms,
      color: "bg-amber-300/80",
      tool: i,
    });
  });
  if (s.tts_ttfb_ms) out.push({ key: "tts", label: "TTS TTFB", ms: s.tts_ttfb_ms, color: "bg-zinc-600" });
  return out;
}

const ROW = "grid grid-cols-[14px_minmax(0,1fr)_64px_46px] items-center gap-2";

function SpanTree({ trace, selected, onSelect }: { trace: CallTrace; selected: number | null; onSelect: (turn: number, tool?: number | null, tab?: IoTab) => void }) {
  const [closed, setClosed] = useState<Set<number>>(new Set());
  const max = Math.max(800, ...trace.turns.map((t) => Math.max(turnTotal(t) ?? 0, spansOf(t).reduce((a, s) => a + s.ms, 0))));
  const toggle = (i: number) =>
    setClosed((s) => {
      const n = new Set(s);
      if (n.has(i)) n.delete(i);
      else n.add(i);
      return n;
    });
  return (
    <div className="space-y-px">
      {trace.turns.map((t) => {
        const spans = spansOf(t);
        const total = turnTotal(t);
        const open = !closed.has(t.turn_idx);
        const isSel = selected === t.turn_idx;
        let offset = 0;
        return (
          <div key={t.turn_idx} className={cx("rounded-lg", isSel && "bg-ink-800/70 ring-1 ring-ink-600")}>
            <div onClick={() => onSelect(t.turn_idx)} className={cx(ROW, "cursor-pointer rounded-lg px-1.5 py-1.5", !isSel && "hover:bg-ink-850")}>
              <button
                onClick={(e) => {
                  e.stopPropagation();
                  toggle(t.turn_idx);
                }}
                className="grid h-4 w-4 place-items-center text-zinc-500 hover:text-zinc-200"
                aria-label={open ? "Collapse" : "Expand"}
              >
                <ChevronRight size={12} className={cx("transition", open && "rotate-90")} />
              </button>
              <div className="min-w-0">
                <div className="flex items-center gap-1.5 text-[12px]">
                  {isSel && <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-zinc-100" />}
                  <span className="font-mono text-zinc-500">#{t.turn_idx}</span>
                  <span className="font-mono text-[11px] tabular-nums text-zinc-500">{fmtSec(t.start_sec)}</span>
                  <span className="truncate font-medium text-zinc-200">{t.user_text == null ? "Greeting" : `Turn #${t.turn_idx}`}</span>
                </div>
                <div className={cx("truncate pl-0.5 text-[11px] text-zinc-500", t.user_text && hasDevanagari(t.user_text) && "devanagari")}>
                  {phaseAfter(t) !== phaseBefore(t) && <span className="mr-1 text-zinc-300">{phaseBefore(t)} → {phaseAfter(t)} ·</span>}
                  {t.user_text ?? "static"}
                </div>
              </div>
              <div className="h-2 overflow-hidden rounded-sm bg-ink-800">{total != null && total > 0 && <div className="h-full rounded-sm bg-zinc-400/60" style={{ width: `${Math.min(100, (total / max) * 100)}%` }} />}</div>
              <span className="text-right text-[11.5px] tabular-nums text-zinc-300">{total ? Math.round(total) : "—"}</span>
            </div>
            {open &&
              spans.map((s, si) => {
                const left = (offset / max) * 100;
                offset += s.ms;
                const last = si === spans.length - 1;
                return (
                  <div key={s.key} onClick={() => onSelect(t.turn_idx, s.tool ?? null, s.tab)} className={cx(ROW, "cursor-pointer rounded-md px-1.5 py-[3px] hover:bg-ink-850")}>
                    <span />
                    <span className="flex min-w-0 items-center gap-1.5 truncate text-[11px] text-zinc-400">
                      <span className="font-mono text-zinc-600">{last ? "└─" : "├─"}</span>
                      {s.label}
                    </span>
                    <div className="relative h-1.5 rounded-sm bg-ink-800/60">
                      <div className={cx("absolute top-0 h-full rounded-sm", s.color)} style={{ left: `${Math.min(98, left)}%`, width: `${Math.max(2, (s.ms / max) * 100)}%` }} />
                    </div>
                    <span className="text-right text-[11px] tabular-nums text-zinc-400">{Math.round(s.ms)}</span>
                  </div>
                );
              })}
            {open && !spans.length && <div className="py-0.5 pb-1.5 pl-9 text-[11px] text-zinc-600">no timing recorded</div>}
          </div>
        );
      })}
    </div>
  );
}

// ── right pane: turn inspector ───────────────────────────────────────────────
function ToolCallCard({ call, focused }: { call: TraceToolCall; focused: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (focused) ref.current?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [focused]);
  const params = Object.entries(call.params ?? call.args ?? {});
  const status = typeof call.result?.status === "string" ? (call.result.status as string) : null;
  const ms = call.duration_ms ?? call.latency_ms;
  return (
    <div ref={ref} className={cx("rounded-lg border bg-ink-850", focused ? "border-zinc-500" : "border-ink-700")}>
      <div className="flex flex-wrap items-center gap-1.5 border-b border-ink-700 px-3 py-2">
        <Wrench size={12} className="text-zinc-500" />
        <span className="font-mono text-[12.5px] text-zinc-100">{call.name}</span>
        {status && <Badge tone={statusTone(status)}>{status}</Badge>}
        {call.mode && <Badge>{call.mode}</Badge>}
        {ms != null && <Badge>{Math.round(ms)} ms</Badge>}
        {call.jev_confidence != null && <Badge tone={call.jev_confidence >= 0.85 ? "green" : "amber"}>Jev {call.jev_confidence.toFixed(2)}</Badge>}
        {call.error_code && <Badge tone="red">{call.error_code}</Badge>}
      </div>
      <div className="grid grid-cols-1 gap-3 px-3 py-2.5 md:grid-cols-2">
        <div className="min-w-0">
          <Label>Params</Label>
          {params.length ? (
            <div className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-0.5 font-mono text-[11.5px]">
              {params.map(([k, v]) => (
                <Fragment key={k}>
                  <span className="text-zinc-500">{k}</span>
                  <span className={cx("break-words", v == null ? "text-zinc-600" : "text-zinc-200")}>{fmtVal(v)}</span>
                </Fragment>
              ))}
            </div>
          ) : (
            <span className="text-[11.5px] text-zinc-600">none</span>
          )}
        </div>
        <div className="min-w-0">
          <Label>Result</Label>
          <JsonView data={call.result ?? {}} className="max-h-40 rounded-lg p-2 text-[11px]" />
        </div>
      </div>
    </div>
  );
}

function Generation({ g, label }: { g: TraceLLM; label: string }) {
  return (
    <div className="space-y-1.5 rounded-lg border border-ink-700 p-2.5">
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="text-[11.5px] font-medium text-zinc-300">{label}</span>
        {g.fast_path ? <Badge>tool shortcut · {g.fast_path}</Badge> : <Badge>{shortModel(g.model)}</Badge>}
        {!g.fast_path && <Badge>TTFT {fmtMs(g.ttft_ms)}</Badge>}
        {!g.fast_path && <Badge>total {fmtMs(g.total_ms)}</Badge>}
      </div>
      {g.raw_output ? <TaggedText text={g.raw_output} className="max-h-40 p-2 text-[11.5px]" /> : <p className="text-[11.5px] text-zinc-500">(no text — tool call only)</p>}
      {g.tool_calls?.length > 0 && (
        <div className="font-mono text-[11px] text-zinc-400">
          {g.tool_calls.map((c, i) => (
            <div key={i} className="break-words">
              → {c.name}({JSON.stringify(c.arguments)})
            </div>
          ))}
        </div>
      )}
      {g.messages && g.messages.length > 0 && (
        <details>
          <summary className="cursor-pointer text-[11.5px] text-zinc-400 hover:text-zinc-200">Messages sent · {g.messages.length}</summary>
          <div className="mt-1.5">
            <MessageList messages={g.messages} />
          </div>
        </details>
      )}
    </div>
  );
}

function Inspector({ turn, focusTool, tab, setTab }: { turn: TraceTurn; focusTool: number | null; tab: IoTab; setTab: (t: IoTab) => void }) {
  const gens = generationsOf(turn);
  const [genIdx, setGenIdx] = useState(0);
  useEffect(() => setGenIdx(0), [turn.turn_idx]);
  const g = gens[Math.min(genIdx, gens.length - 1)] ?? null;
  const before = phaseBefore(turn);
  const after = phaseAfter(turn);

  return (
    <Card className="flex min-h-0 flex-col" bodyClassName="flex min-h-0 flex-1 flex-col">
      <div className="flex flex-wrap items-center gap-2 pt-3.5">
        <span className="text-[13px] font-semibold text-zinc-100">{turn.user_text == null ? "Greeting" : `Turn #${turn.turn_idx}`}</span>
        <span className="font-mono text-[11.5px] text-zinc-500">{fmtSec(turn.start_sec)}</span>
        <Badge>{before === after ? before : `${before} → ${after}`}</Badge>
        <Badge>{turn.state.language_code}</Badge>
        {(turn.state.verified || after === "LOAN") && (
          <Badge>
            <ShieldCheck size={10} /> verified
          </Badge>
        )}
        {!!turn.state.failed_auth_attempts && <Badge tone="amber">{turn.state.failed_auth_attempts} failed DOB</Badge>}
        {turnTotal(turn) != null && <span className="ml-auto text-[11.5px] tabular-nums text-zinc-400">{Math.round(turnTotal(turn)!)} ms perceived</span>}
      </div>
      {turn.summary && <p className="mt-2 rounded-lg bg-ink-850 px-3 py-2 text-[12.5px] leading-relaxed text-zinc-300 ring-1 ring-ink-700">{turn.summary}</p>}

      <div className="scroll-thin mt-3 min-h-0 flex-1 space-y-3 overflow-y-auto pr-1">
        <div>
          <Label>Tool calls · {turn.tool_calls.length}</Label>
          {turn.tool_calls.length ? (
            <div className="space-y-2">
              {turn.tool_calls.map((c, i) => (
                <ToolCallCard key={i} call={c} focused={focusTool === i} />
              ))}
            </div>
          ) : (
            <p className="text-[12px] text-zinc-600">No tool calls on this turn.</p>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Segmented<IoTab>
            value={tab}
            onChange={setTab}
            size="xs"
            options={[
              ["io", "Messages & Output"],
              ["prompt", "Rendered Prompt"],
              ["raw", "Raw Trace JSON"],
            ]}
          />
          {tab === "prompt" && gens.length > 1 && (
            <Segmented<number>
              value={genIdx}
              onChange={setGenIdx}
              size="xs"
              options={gens.map((x, i) => [i, i === 0 ? "LLM call 1" : `call ${i + 1}${x.fast_path ? " (shortcut)" : ""}`] as [number, string])}
            />
          )}
        </div>

        {tab === "io" && (
          <div className="space-y-2">
            {turn.user_text != null && (
              <div className="text-[13px] leading-relaxed">
                <span className="mr-2 text-[10.5px] font-semibold uppercase tracking-wider text-zinc-500">Borrower</span>
                <span className={cx("text-zinc-200", hasDevanagari(turn.user_text) && "devanagari")}>“{turn.user_text}”</span>
              </div>
            )}
            {turn.assistant.map((a, i) => (
              <div key={i} className="text-[13px] leading-relaxed">
                <span className="mr-2 text-[10.5px] font-semibold uppercase tracking-wider text-zinc-500">Rhea</span>
                <span className="text-zinc-100">
                  <TagInline text={a.raw_text || a.text} />
                </span>
                <span className="ml-2 inline-flex gap-1 align-middle">
                  <Badge>{a.source === "static" ? `static${a.static_kind ? ` · ${a.static_kind}` : ""}` : "llm"}</Badge>
                  {a.interrupted && <Badge tone="amber">interrupted</Badge>}
                </span>
              </div>
            ))}
            {!turn.assistant.length && <p className="text-[12px] text-zinc-600">No reply on this turn.</p>}
            {gens.length > 0 ? (
              <div className="space-y-2 pt-1">
                {gens.map((x, i) => (
                  <Generation key={i} g={x} label={gens.length > 1 ? `LLM call ${i + 1}` : "LLM call"} />
                ))}
              </div>
            ) : (
              <p className="text-[12px] text-zinc-600">No LLM call on this turn.</p>
            )}
          </div>
        )}

        {tab === "prompt" &&
          (!g ? (
            <p className="text-[12px] text-zinc-600">No LLM call on this turn, so no prompt was rendered.</p>
          ) : g.rendered_prompt == null ? (
            <p className="text-[12px] text-zinc-500">Hidden in demo mode.</p>
          ) : (
            <div>
              <Label right={<CopyButton text={g.rendered_prompt} label="Copy" />}>
                system_prompt.j2 as rendered · {g.rendered_prompt.length.toLocaleString()} chars
              </Label>
              <pre className={cx("whitespace-pre-wrap break-words rounded-lg bg-ink-950 p-3 font-mono text-[11.5px] leading-relaxed text-zinc-300 ring-1 ring-ink-700", hasDevanagari(g.rendered_prompt) && "devanagari")}>
                {g.rendered_prompt}
              </pre>
            </div>
          ))}

        {tab === "raw" && (
          <JsonView
            className="max-h-none"
            data={{
              turn_index: turn.turn_idx,
              timestamp_sec: turn.start_sec,
              context_phase_before: before,
              context_phase_after: after,
              state: turn.state,
              spans: turn.spans,
              parsed_tags: turn.parsed_tags,
              user_text: turn.user_text,
              assistant_raw_text: turn.assistant_raw_text,
              tool_calls: turn.tool_calls,
              llm_generations: gens.map(({ rendered_prompt: _p, messages: _m, ...rest }) => rest),
            }}
          />
        )}
      </div>
    </Card>
  );
}

// ── docked Playground bar ────────────────────────────────────────────────────
interface Shape {
  calls: { name: string; arguments: Record<string, unknown> }[];
  text: string;
  lang: string | null;
  action: string | null;
  ttft: number | null;
  total: number | null;
  label: string;
}

function originalShape(turn: TraceTurn): Shape {
  const g = turn.llm;
  const raw = g?.raw_output ?? turn.assistant_raw_text ?? "";
  const lang = raw.match(/<LANG:([a-zA-Z-]+)>/)?.[1] ?? turn.parsed_tags?.lang ?? null;
  const action = raw.match(/<(HANGUP|TRANSFER)>/)?.[1] ?? null;
  return {
    calls: g ? g.tool_calls : turn.tool_calls.map((c) => ({ name: c.name, arguments: (c.params ?? c.args ?? {}) as Record<string, unknown> })),
    text: g ? stripTags(g.raw_output) : turn.assistant_spoken_text ?? turn.assistant.map((a) => a.text).join(" "),
    lang,
    action,
    ttft: g && !g.fast_path ? g.ttft_ms : null,
    total: g && !g.fast_path ? g.total_ms : null,
    label: g?.fast_path ? `recorded · shortcut ${g.fast_path}` : g ? `recorded · ${shortModel(g.model)}` : "recorded · no LLM call",
  };
}

const replayShape = (r: PlaygroundRunResponse): Shape => ({
  calls: r.tool_calls,
  text: r.spoken_output,
  lang: r.parsed_tags.language,
  action: r.parsed_tags.action,
  ttft: r.llm_ttft_ms,
  total: r.llm_total_ms,
  label: `replay · ${shortModel(r.model)}${r.temperature != null ? ` · temp ${r.temperature}` : ""}`,
});

const same = (a: unknown, b: unknown) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);

function ShapeColumn({ s, other, side }: { s: Shape; other: Shape; side: "orig" | "replay" }) {
  const diffMark = (changed: boolean) => (side === "replay" && changed ? "bg-amber-400/10 text-amber-100 ring-1 ring-amber-400/30" : "");
  return (
    <div className="min-w-0 space-y-2">
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="text-[11.5px] font-medium text-zinc-300">{s.label}</span>
        {s.ttft != null && <Badge>TTFT {fmtMs(s.ttft)}</Badge>}
        {s.total != null && <Badge>total {fmtMs(s.total)}</Badge>}
        {s.lang && <span className={cx("rounded-md", diffMark(s.lang !== other.lang))}><Badge>{s.lang}</Badge></span>}
        {s.action && <span className={cx("rounded-md", diffMark(s.action !== other.action))}><Badge tone="amber">{s.action}</Badge></span>}
      </div>
      {s.calls.length ? (
        s.calls.map((c, i) => {
          const match = other.calls.find((o) => o.name === c.name);
          const keys = Array.from(new Set([...Object.keys(c.arguments ?? {}), ...Object.keys(match?.arguments ?? {})]));
          return (
            <div key={i} className={cx("rounded-lg border border-ink-700 bg-ink-850 px-2.5 py-2", !match && (side === "replay" ? "border-amber-400/40" : "border-red-400/30"))}>
              <div className="mb-1 flex items-center gap-1.5">
                <Wrench size={11} className="text-zinc-500" />
                <span className="font-mono text-[12px] text-zinc-100">{c.name}</span>
                {!match && <Badge tone={side === "replay" ? "amber" : "red"}>{side === "replay" ? "new in replay" : "not called in replay"}</Badge>}
              </div>
              <div className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-0.5 font-mono text-[11px]">
                {keys.map((k) => {
                  const v = (c.arguments ?? {})[k];
                  const changed = !!match && !same(v, match.arguments?.[k]);
                  return (
                    <Fragment key={k}>
                      <span className="text-zinc-500">{k}</span>
                      <span className={cx("break-words rounded px-0.5", v == null ? "text-zinc-600" : "text-zinc-200", diffMark(changed))} title={changed ? `recorded: ${fmtVal(match?.arguments?.[k])}` : undefined}>
                        {fmtVal(v)}
                      </span>
                    </Fragment>
                  );
                })}
              </div>
            </div>
          );
        })
      ) : (
        <p className="text-[11.5px] text-zinc-600">No tool call.</p>
      )}
      <p className={cx("rounded-lg border border-ink-700 bg-ink-850 px-3 py-2 text-[12.5px] leading-relaxed text-zinc-100", hasDevanagari(s.text) && "devanagari")}>
        {s.text || <span className="text-zinc-500">(no spoken text)</span>}
      </p>
    </div>
  );
}

function ReplayDiff({ turn, res, onClose, footer }: { turn: TraceTurn; res: PlaygroundRunResponse; onClose: () => void; footer?: ReactNode }) {
  const o = originalShape(turn);
  const r = replayShape(res);
  const identical = same(o.calls.map((c) => [c.name, c.arguments]), r.calls.map((c) => [c.name, c.arguments])) && o.text.trim() === r.text.trim();
  return (
    <div className="border-b border-ink-700 px-3 py-3">
      <div className="mb-2 flex items-center gap-2">
        <span className="text-[10.5px] font-medium uppercase tracking-[0.1em] text-zinc-500">Original vs replay · turn #{turn.turn_idx}</span>
        {identical && <Badge>identical</Badge>}
        <button onClick={onClose} className="ml-auto grid h-6 w-6 place-items-center rounded-md text-zinc-500 hover:bg-ink-800 hover:text-zinc-200" title="Close">
          <X size={13} />
        </button>
      </div>
      <div className="scroll-thin grid max-h-[38vh] grid-cols-1 gap-4 overflow-y-auto md:grid-cols-2">
        <ShapeColumn s={o} other={r} side="orig" />
        <ShapeColumn s={r} other={o} side="replay" />
      </div>
      {footer}
    </div>
  );
}

function EditPanel({ replay, savedPrompt }: { replay: Replay; savedPrompt: string | null }) {
  const { messages, setMessages, templateSource, setTemplateSource } = replay;
  const lastUser = messages.map((m) => m.role).lastIndexOf("user");
  const userMsg = lastUser >= 0 ? (messages[lastUser] as { role: "user"; content: string }) : null;
  const setUser = (v: string) => setMessages(messages.map((m, i) => (i === lastUser ? { role: "user", content: v } : m)));
  return (
    <div className="grid grid-cols-1 gap-3 border-b border-ink-700 px-3 py-3 lg:grid-cols-2">
      <div className="min-w-0 space-y-2">
        <Label>Borrower line · turn #{replay.turnIdx}</Label>
        {userMsg ? (
          <textarea
            value={userMsg.content}
            onChange={(e) => setUser(e.target.value)}
            rows={3}
            className={cx(inputCls, "resize-y text-[13px] leading-relaxed", hasDevanagari(userMsg.content) && "devanagari")}
          />
        ) : (
          <p className="text-[12px] text-zinc-600">No borrower line in the history.</p>
        )}
        <details>
          <summary className="cursor-pointer text-[11.5px] text-zinc-400 hover:text-zinc-200">Full message history · {messages.length}</summary>
          <div className="scroll-thin mt-1.5 max-h-60 overflow-y-auto pr-1">
            <MessageEditor messages={messages} onChange={setMessages} />
          </div>
        </details>
      </div>
      <div className="min-w-0">
        <Label
          right={
            templateSource != null && (
              <button onClick={() => setTemplateSource(null)} className="text-[11px] text-zinc-400 hover:text-zinc-100">
                Revert to saved
              </button>
            )
          }
        >
          system_prompt.j2 {templateSource != null ? <span className="ml-1 normal-case tracking-normal text-amber-200">· temporary override</span> : null}
        </Label>
        {savedPrompt == null ? (
          <p className="py-6 text-center text-[12px] text-zinc-500">Loading prompt…</p>
        ) : (
          <CodeEditor value={templateSource ?? savedPrompt} onChange={(v) => setTemplateSource(v === savedPrompt ? null : v)} className="h-56" />
        )}
      </div>
    </div>
  );
}

export function PlaygroundBar({ trace, turnIdx, showPromptsLink = true }: { trace: CallTrace; turnIdx: number; showPromptsLink?: boolean }) {
  const replay = useReplay(trace);
  const { loadTurn, turn, phase, setPhase, lang, setLang, temperature, setTemperature, running, result, setResult, error, run, templateSource, setTemplateSource } = replay;
  const [editOpen, setEditOpen] = useState(false);
  const [savedPrompt, setSavedPrompt] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [saveMsg, setSaveMsg] = useState<string | null>(null);

  useEffect(() => {
    loadTurn(turnIdx);
  }, [turnIdx, loadTurn]);

  useEffect(() => {
    if (!editOpen || savedPrompt != null) return;
    api
      .prompt()
      .then((p) => setSavedPrompt(p.content))
      .catch(() => setSavedPrompt(""));
  }, [editOpen, savedPrompt]);

  const savePrompt = async () => {
    if (templateSource == null) return;
    setSaving(true);
    setSaveMsg(null);
    try {
      const r = await api.savePrompt(templateSource);
      setSavedPrompt(templateSource);
      setTemplateSource(null);
      setSaveMsg(r.warnings?.length ? `Saved · ${r.warnings.length} warning(s)` : "Saved to system_prompt.j2");
    } catch (e) {
      setSaveMsg(errorText(e));
    } finally {
      setSaving(false);
    }
  };

  const canRun = !!turn?.user_text && !running && replay.messages.length > 0;

  return (
    <div className="shrink-0 rounded-xl border border-ink-700 bg-ink-900">
      {result && turn && (
        <ReplayDiff
          turn={turn}
          res={result}
          onClose={() => setResult(null)}
          footer={
            (templateSource != null || saveMsg) && (
              <div className="mt-2 flex items-center gap-2">
                {templateSource != null && (
                  <button onClick={savePrompt} disabled={saving} className={btnCls}>
                    {saving && <Loader2 size={12} className="animate-spin" />} Save edited prompt to system_prompt.j2
                  </button>
                )}
                {saveMsg && <span className="text-[11.5px] text-zinc-400">{saveMsg}</span>}
              </div>
            )
          }
        />
      )}
      {error && (
        <div className="border-b border-ink-700 px-3 py-2">
          <ErrorNote>{error}</ErrorNote>
        </div>
      )}
      {editOpen && <EditPanel replay={replay} savedPrompt={savedPrompt} />}
      <div className="flex min-h-[52px] flex-wrap items-center gap-2 px-3 py-2">
        <span className="text-[12.5px] font-semibold text-zinc-100">Playground</span>
        <span className="text-[12px] text-zinc-400">
          · {turn?.user_text == null ? "Greeting" : `Turn #${turn?.turn_idx}`} ({phase} · {lang})
        </span>
        <ModelSelect replay={replay} className="max-w-[260px] py-1 text-[12px]" />
        <label className="flex items-center gap-1 text-[11.5px] text-zinc-500" title="Temperature">
          temp
          <input
            type="number"
            min={0}
            max={2}
            step={0.1}
            value={temperature ?? ""}
            onChange={(e) => setTemperature(e.target.value === "" ? null : Number(e.target.value))}
            className={cx(inputCls, "w-16 py-1 font-mono text-[12px]")}
          />
        </label>
        <Segmented value={phase} onChange={setPhase} size="xs" options={[["AUTH", "AUTH"], ["LOAN", "LOAN"]]} />
        <Segmented value={lang} onChange={setLang} size="xs" options={[["en-IN", "EN"], ["hi-IN", "HI"]]} />
        <button onClick={() => setEditOpen((v) => !v)} className={cx(btnCls, "py-1 text-[12px]", editOpen && "bg-ink-800 text-white")}>
          Edit input / prompt {editOpen ? <ChevronDown size={12} /> : <ChevronUp size={12} />}
          {templateSource != null && <span className="h-1.5 w-1.5 rounded-full bg-amber-300" title="Prompt override active" />}
        </button>
        <div className="ml-auto flex items-center gap-2">
          {turn?.user_text == null && <span className="text-[11.5px] text-zinc-500">The greeting is static — pick a borrower turn</span>}
          <button onClick={run} disabled={!canRun} className={primaryBtnCls}>
            {running ? <Loader2 size={13} className="animate-spin" /> : <Play size={13} />} Replay Turn
          </button>
          {showPromptsLink && (
            <a href={`#${promptsPath(trace)}?turn=${turn?.turn_idx ?? ""}`} className={linkBtnCls} title="The full prompt of every turn of this call">
              Prompt by turn <ExternalLink size={11} />
            </a>
          )}
        </div>
      </div>
    </div>
  );
}

/** The Prompt-by-turn page of a call or an eval trial. */
export const promptsPath = (trace: { call_id: string; eval_run?: string }) =>
  trace.eval_run ? `/traces/eval/${encodeURIComponent(trace.eval_run)}/${encodeURIComponent(trace.call_id)}/prompts` : `/traces/${encodeURIComponent(trace.call_id)}/prompts`;

// ── header ───────────────────────────────────────────────────────────────────
export function LayersStrip({ layers, passed }: { layers?: EvalLayers; passed?: boolean }) {
  if (!layers && passed == null) return null;
  const d = layers?.deterministic;
  const l = layers?.latency;
  const j = layers?.judge;
  const flag = (ok: boolean | null | undefined, label: string) => (ok == null ? null : <Badge tone={ok ? "green" : "red"}>{label}</Badge>);
  return (
    <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
      {passed != null && <Badge tone={passed ? "green" : "red"}>{passed ? "PASS" : "FAIL"}</Badge>}
      {flag(d?.no_disclosure_leak, "no leak")}
      {flag(d?.outcome_match, "outcome")}
      {flag(d?.promise_date_match, "PTP date")}
      {flag(d?.escalate_match, "escalate")}
      {flag(d?.payment_link_match, "link")}
      {d?.tag_leak_count != null && d.tag_leak_count > 0 && <Badge tone="red">{d.tag_leak_count} tag leaks</Badge>}
      {l?.llm_ttft_p50_ms != null && (
        <Badge>
          TTFT {fmtMs(l.llm_ttft_p50_ms)} / {fmtMs(l.llm_ttft_p90_ms)}
        </Badge>
      )}
      {j?.persona_verdict && (
        <span title={j.persona_reason ?? undefined}>
          <Badge tone={j.persona_verdict === "PASS" ? "green" : j.persona_verdict === "PARTIAL" ? "amber" : "red"}>persona {j.persona_verdict}</Badge>
        </span>
      )}
      {j?.tone_score != null && <Badge>tone {j.tone_score.toFixed(1)}</Badge>}
      {j?.guardrail_violations?.map((g) => (
        <Badge key={g} tone="red">
          {g.replace(/_/g, " ")}
        </Badge>
      ))}
    </div>
  );
}

const lastSeg = (s?: string | null) => (s ? s.split("/").filter(Boolean).pop() ?? s : null);

function CallHeader({ trace, back, selected, onSeekTurn, player }: { trace: CallTrace; back: ReactNode; selected: number | null; onSeekTurn: (turn: number) => void; player: RefObject<AudioPlayerHandle | null> }) {
  const o = trace.outcome_record;
  const isEval = !!trace.eval_run;
  const p = trace.pipeline;
  const engine = [p?.llm ? shortModel(p.llm) : null, lastSeg(p?.stt), lastSeg(p?.tts)].filter(Boolean).join(" · ");
  const markerTurns = trace.turns.filter((t) => t.start_sec != null);
  const lat = trace.latency_summary;
  return (
    <div className="shrink-0 space-y-2">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
        {back}
        <span className="h-4 w-px bg-ink-700" />
        <span className="font-mono text-[12px] text-zinc-300">{isEval ? `${trace.eval_run} · ${trace.call_id}` : trace.call_id}</span>
        <CopyButton text={trace.call_id} />
        <span className="text-[14px] font-semibold text-zinc-100">{isEval ? trace.scenario_title ?? trace.scenario_id : trace.borrower_name}</span>
        {trace.borrower_id && <span className="font-mono text-[11.5px] text-zinc-500">{trace.borrower_id}</span>}
        <span className="flex flex-wrap items-center gap-1.5">
          <OutcomeBadge outcome={o?.outcome} />
          {o && <Badge tone={o.verified ? "green" : "red"}>{o.verified ? "verified" : "not verified"}</Badge>}
          {o?.payment_link_sent && <Badge>link sent</Badge>}
          {o?.promise_to_pay_date && <Badge>PTP {o.promise_to_pay_date}</Badge>}
          {o?.escalate_to_human && <Badge tone="amber">escalated</Badge>}
        </span>
        <span className="ml-auto flex flex-wrap items-center gap-x-3 text-[11.5px] tabular-nums text-zinc-400">
          {lat?.median_ms != null && (
            <span>
              P50 {Math.round(lat.median_ms)} · P90 {lat.p90_ms != null ? Math.round(lat.p90_ms) : "—"} ms
            </span>
          )}
          {trace.duration_s > 0 && <span>{fmtSec(trace.duration_s)}</span>}
          {engine && <span className="font-mono text-zinc-500">{engine}</span>}
          <CallDownloads trace={trace} audioUrl={isEval ? null : trace.audio_url} />
        </span>
      </div>
      {trace.description && (
        <p className="text-[13px] text-zinc-300" title={o?.notes || undefined}>
          {trace.description}
        </p>
      )}
      {isEval && <LayersStrip layers={trace.layers} passed={trace.passed} />}
      {!isEval && (
        <AudioPlayer
          ref={player}
          src={trace.audio_url}
          markers={markerTurns.map((t) => ({ sec: t.start_sec!, label: t.user_text == null ? "Greeting" : `Turn #${t.turn_idx}`, active: t.turn_idx === selected }))}
          onMarker={(i) => onSeekTurn(markerTurns[i].turn_idx)}
        />
      )}
    </div>
  );
}

// ── page ─────────────────────────────────────────────────────────────────────
function AnalyzerBody({ state, back }: { state: TraceState; back: { href: string; label: string } }) {
  const { trace, loading, error, partial } = state;
  const { isDev } = useAppConfig();
  const [selected, setSelected] = useState<number | null>(null);
  const [focusTool, setFocusTool] = useState<number | null>(null);
  const [tab, setTab] = useState<IoTab>("io");
  const player = useRef<AudioPlayerHandle>(null);

  useEffect(() => {
    if (trace && selected == null) setSelected((trace.turns.find((t) => t.tool_calls.length) ?? trace.turns.find((t) => t.llm) ?? trace.turns[0])?.turn_idx ?? null);
  }, [trace, selected]);

  const turn = useMemo(() => trace?.turns.find((t) => t.turn_idx === selected) ?? null, [trace, selected]);

  const backLink = (
    <a href={back.href} className="inline-flex items-center gap-1 text-[12.5px] text-zinc-400 hover:text-zinc-100">
      <ArrowLeft size={14} /> {back.label}
    </a>
  );
  if (!trace) {
    return (
      <div className="space-y-3">
        {backLink}
        <Card>
          <EmptyState title={loading ? "Loading trace…" : "Trace not found"}>{error}</EmptyState>
        </Card>
      </div>
    );
  }

  const select = (i: number, tool: number | null = null, t?: IoTab) => {
    setSelected(i);
    setFocusTool(tool);
    if (t) setTab(t);
  };
  const selectAndSeek = (i: number, tool: number | null = null, t?: IoTab) => {
    select(i, tool, t);
    const st = trace.turns.find((x) => x.turn_idx === i)?.start_sec;
    if (st != null && !trace.eval_run) player.current?.seek(st, false);
  };

  return (
    <div className="flex flex-col gap-3 lg:h-full lg:min-h-0">
      <CallHeader trace={trace} back={backLink} selected={selected} onSeekTurn={(i) => select(i)} player={player} />
      {partial && <p className="text-[11.5px] text-zinc-500">Transcript only — no per-turn prompts or timings stored for this {trace.eval_run ? "trial" : "call"}.</p>}
      <div className="grid min-h-0 flex-1 grid-cols-1 gap-3 lg:grid-cols-[340px_minmax(0,1fr)] lg:grid-rows-[minmax(0,1fr)]">
        <Card
          title="Span timeline"
          right={<span className="text-[11px] tabular-nums text-zinc-500">{trace.turns.length} turns · ms</span>}
          className="flex min-h-0 flex-col"
          bodyClassName="scroll-thin min-h-0 flex-1 overflow-y-auto max-lg:max-h-[45vh] px-2"
        >
          <SpanTree trace={trace} selected={selected} onSelect={selectAndSeek} />
        </Card>
        {turn ? (
          <Inspector turn={turn} focusTool={focusTool} tab={tab} setTab={setTab} />
        ) : (
          <Card>
            <EmptyState title="Select a turn" />
          </Card>
        )}
      </div>
      {isDev && selected != null && <PlaygroundBar trace={trace} turnIdx={selected} />}
    </div>
  );
}

export function CallTraceAnalyzer({ callId }: { callId: string }) {
  const state = useCallTrace(callId);
  return <AnalyzerBody key={callId} state={state} back={{ href: "#/traces", label: "Traces" }} />;
}

export function EvalTrialAnalyzer({ runId, trialId }: { runId: string; trialId: string }) {
  const state = useEvalTrial(runId, trialId);
  return <AnalyzerBody key={`${runId}/${trialId}`} state={state} back={{ href: "#/evals", label: "Evals" }} />;
}
