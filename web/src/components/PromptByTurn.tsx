import { ChevronDown, ChevronRight, Copy } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { useCallTrace, useEvalTrial } from "../hooks";
import { navigate } from "../router";
import type { ChatMessage, TraceLLM, TraceTurn } from "../types";
import { PlaygroundBar } from "./TraceAnalyzer";
import { TaggedText } from "./TraceText";
import { Badge, Card, ErrorNote, cx, fmtMs, fmtSec, hasDevanagari, linkBtnCls } from "./ui";

/** One LLM request of the call, in order, with the request before it (for "what changed"). */
interface Req {
  turnIdx: number;
  n: number; // 1-based within the turn
  of: number;
  llm: TraceLLM;
  prev: TraceLLM | null;
}

const phaseOf = (prompt: string | null) => (prompt && /CURRENT PHASE: VERIFIED/.test(prompt) ? "LOAN" : "AUTH");

function requestsOf(turns: TraceTurn[]): Req[] {
  const out: Req[] = [];
  let prev: TraceLLM | null = null;
  for (const t of turns) {
    const calls = [t.llm, ...(t.llm_followups ?? [])].filter((x): x is TraceLLM => !!x);
    calls.forEach((llm, i) => {
      out.push({ turnIdx: t.turn_idx, n: i + 1, of: calls.length, llm, prev });
      prev = llm;
    });
  }
  return out;
}

function Copyable({ text }: { text: string }) {
  const [done, setDone] = useState(false);
  return (
    <button
      onClick={() => navigator.clipboard?.writeText(text).then(() => {
        setDone(true);
        setTimeout(() => setDone(false), 1200);
      })}
      className={cx(linkBtnCls, "py-0.5")}
      title="Copy"
    >
      <Copy size={11} /> {done ? "Copied" : "Copy"}
    </button>
  );
}

/** The full system prompt, with lines that were not in the previous request highlighted. */
function SystemPrompt({ text, prev }: { text: string; prev: string | null }) {
  const [open, setOpen] = useState(true);
  const prevLines = useMemo(() => new Set((prev ?? "").split("\n")), [prev]);
  const lines = text.split("\n");
  const changed = prev == null ? 0 : lines.filter((l) => l.trim() && !prevLines.has(l)).length;
  return (
    <div>
      <div className="flex flex-wrap items-center gap-2">
        <button onClick={() => setOpen((v) => !v)} className="flex items-center gap-1 text-[12.5px] font-medium text-zinc-200">
          {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />} System prompt
        </button>
        <span className="text-[11px] text-zinc-500">{text.length.toLocaleString()} chars</span>
        {prev == null ? <Badge>first request</Badge> : changed ? <Badge tone="amber">{changed} line{changed === 1 ? "" : "s"} changed since the previous request</Badge> : <Badge>unchanged</Badge>}
        <span className="ml-auto">
          <Copyable text={text} />
        </span>
      </div>
      {open && (
        <pre className={cx("scroll-thin mt-1.5 max-h-[60vh] overflow-auto rounded-lg border border-ink-700 bg-ink-950 py-2 font-mono text-[11.5px] leading-relaxed text-zinc-300", hasDevanagari(text) && "devanagari")}>
          {lines.map((l, i) => {
            const isNew = prev != null && l.trim() !== "" && !prevLines.has(l);
            return (
              <div key={i} className={cx("whitespace-pre-wrap break-words px-3", isNew && "border-l-2 border-amber-400 bg-amber-500/10 text-zinc-100")}>
                {l || " "}
              </div>
            );
          })}
        </pre>
      )}
    </div>
  );
}

const ROLE_TONE: Record<string, string> = { user: "blue", assistant: "violet", tool_call: "amber", tool_output: "green" };

function bodyOf(m: ChatMessage): string {
  if (m.role === "tool_call") return `${m.name}(${m.arguments})`;
  if (m.role === "tool_output") return m.output;
  return m.content;
}

function Message({ m, i }: { m: ChatMessage; i: number }) {
  const body = bodyOf(m);
  return (
    <div className="flex gap-2.5 px-3 py-2">
      <span className="w-6 shrink-0 pt-0.5 text-right font-mono text-[10.5px] text-zinc-600">{i + 1}</span>
      <div className="min-w-0 flex-1">
        <div className="mb-0.5 flex items-center gap-1.5">
          <Badge tone={ROLE_TONE[m.role] ?? "slate"}>{m.role.replace("_", " ")}</Badge>
          {(m.role === "tool_call" || m.role === "tool_output") && <span className="font-mono text-[11px] text-zinc-400">{m.name}</span>}
        </div>
        <div className={cx("whitespace-pre-wrap break-words font-mono text-[11.5px] leading-relaxed text-zinc-300", hasDevanagari(body) && "devanagari")}>{body}</div>
      </div>
    </div>
  );
}

function Request({ r }: { r: Req }) {
  const [showMsgs, setShowMsgs] = useState(true);
  const msgs = r.llm.messages ?? [];
  return (
    <Card className="min-w-0" bodyClassName="space-y-3 pb-3.5">
      <div className="flex flex-wrap items-center gap-2 pt-3.5">
        <span className="text-[13px] font-semibold text-zinc-100">
          LLM request {r.n}
          {r.of > 1 ? ` of ${r.of}` : ""}
        </span>
        {r.n > 1 && <span className="text-[11px] text-zinc-500">(after the tool result)</span>}
        <Badge>{phaseOf(r.llm.rendered_prompt)}</Badge>
        <span className="font-mono text-[11px] text-zinc-500">{r.llm.model}</span>
        <span className="ml-auto text-[11px] text-zinc-500">
          first token {fmtMs(r.llm.ttft_ms)} · total {fmtMs(r.llm.total_ms)}
        </span>
      </div>

      {r.llm.rendered_prompt ? <SystemPrompt text={r.llm.rendered_prompt} prev={r.prev?.rendered_prompt ?? null} /> : <p className="text-[12px] text-zinc-500">No system prompt was recorded for this request.</p>}

      <div>
        <button onClick={() => setShowMsgs((v) => !v)} className="flex items-center gap-1 text-[12.5px] font-medium text-zinc-200">
          {showMsgs ? <ChevronDown size={13} /> : <ChevronRight size={13} />} Messages sent ({msgs.length})
        </button>
        {showMsgs && (
          <div className="mt-1.5 divide-y divide-ink-800 rounded-lg border border-ink-700">
            {msgs.length ? msgs.map((m, i) => <Message key={i} m={m} i={i} />) : <p className="px-3 py-2 text-[12px] text-zinc-500">No messages.</p>}
          </div>
        )}
      </div>

      <div>
        <div className="mb-1 text-[12.5px] font-medium text-zinc-200">Output</div>
        {r.llm.raw_output ? <TaggedText text={r.llm.raw_output} /> : <p className="text-[12px] text-zinc-500">No text (tool call only).</p>}
        {r.llm.tool_calls?.length > 0 && (
          <div className="mt-1.5 space-y-1">
            {r.llm.tool_calls.map((c, i) => (
              <div key={i} className="rounded-md bg-ink-850 px-2.5 py-1.5 font-mono text-[11.5px] text-zinc-300 ring-1 ring-ink-700">
                <span className="text-amber-200">{c.name}</span>({JSON.stringify(c.arguments)})
              </div>
            ))}
          </div>
        )}
      </div>
    </Card>
  );
}

/** Every LLM request of one call, turn by turn: the exact prompt, messages and output. */
export function PromptByTurn({ callId, runId, trialId, turn }: { callId?: string; runId?: string; trialId?: string; turn?: number | null }) {
  const callState = useCallTrace(callId ?? null);
  const evalState = useEvalTrial(runId ?? null, trialId ?? null);
  const { trace, loading, error } = callId ? callState : evalState;
  const reqs = useMemo(() => requestsOf(trace?.turns ?? []), [trace]);
  const turnsWithLlm = useMemo(() => (trace?.turns ?? []).filter((t) => reqs.some((r) => r.turnIdx === t.turn_idx)), [trace, reqs]);
  const [sel, setSel] = useState<number | null>(turn ?? null);

  useEffect(() => {
    if (sel == null && turnsWithLlm.length) setSel(turnsWithLlm[0].turn_idx);
  }, [sel, turnsWithLlm]);

  // ↑ / ↓ move between turns
  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement)?.closest("input, textarea, select")) return;
      if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
      const i = turnsWithLlm.findIndex((t) => t.turn_idx === sel);
      const next = turnsWithLlm[i + (e.key === "ArrowDown" ? 1 : -1)];
      if (next) {
        e.preventDefault();
        setSel(next.turn_idx);
      }
    };
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, [sel, turnsWithLlm]);

  // keep the URL on the selected turn, so the tab can be reloaded or shared
  useEffect(() => {
    if (sel == null) return;
    const base = callId ? `/traces/${encodeURIComponent(callId)}/prompts` : `/traces/eval/${encodeURIComponent(runId ?? "")}/${encodeURIComponent(trialId ?? "")}/prompts`;
    navigate(`${base}?turn=${sel}`);
  }, [sel, callId, runId, trialId]);

  if (error) return <ErrorNote>{error}</ErrorNote>;
  if (!trace) return <p className="py-10 text-center text-[12.5px] text-zinc-500">{loading ? "Loading the call…" : "Call not found."}</p>;

  const selected = trace.turns.find((t) => t.turn_idx === sel) ?? null;
  const selReqs = reqs.filter((r) => r.turnIdx === sel);
  const traceHref = callId ? `#/traces/${encodeURIComponent(callId)}` : `#/traces/eval/${encodeURIComponent(runId ?? "")}/${encodeURIComponent(trialId ?? "")}`;

  return (
    <div className="grid grid-cols-1 gap-4 xl:h-full xl:grid-cols-[300px_minmax(0,1fr)]">
      <Card className="flex min-h-0 min-w-0 flex-col" bodyClassName="scroll-thin min-h-0 flex-1 overflow-y-auto pb-3">
        <div className="pt-3.5">
          <div className="text-[13px] font-semibold text-zinc-100">Prompt by turn</div>
          <div className="mt-0.5 text-[11.5px] text-zinc-500">
            {trace.borrower_name} · <span className="font-mono">{trace.call_id}</span>
          </div>
          <div className="mt-2 flex flex-wrap gap-1.5">
            <a href={traceHref} className={linkBtnCls}>Full trace</a>
          </div>
        </div>
        <div className="mt-3 space-y-1">
          {turnsWithLlm.map((t) => {
            const n = reqs.filter((r) => r.turnIdx === t.turn_idx).length;
            const tools = t.tool_calls.map((c) => c.name);
            return (
              <button
                key={t.turn_idx}
                onClick={() => setSel(t.turn_idx)}
                className={cx("w-full rounded-lg px-2.5 py-2 text-left ring-1", t.turn_idx === sel ? "bg-ink-800 ring-ink-600" : "ring-transparent hover:bg-ink-850")}
              >
                <div className="flex items-center gap-1.5 text-[11px] text-zinc-500">
                  <span className="font-medium text-zinc-300">Turn {t.turn_idx}</span>
                  {t.start_sec != null && <span>· {fmtSec(t.start_sec)}</span>}
                  <span className="ml-auto">
                    {n} LLM {n === 1 ? "call" : "calls"}
                  </span>
                </div>
                <div className={cx("mt-0.5 line-clamp-2 text-[12px] text-zinc-200", hasDevanagari(t.user_text ?? "") && "devanagari")}>{t.user_text ?? <span className="text-zinc-500">(no caller words)</span>}</div>
                <div className="mt-1 flex flex-wrap gap-1">
                  <Badge>{t.state?.context_phase}</Badge>
                  <Badge>{t.state?.language_code}</Badge>
                  {tools.map((x, i) => (
                    <Badge key={i} tone="amber">{x}</Badge>
                  ))}
                </div>
              </button>
            );
          })}
          {!turnsWithLlm.length && <p className="text-[12px] text-zinc-500">This call has no recorded LLM requests (only fixed lines).</p>}
        </div>
        <p className="mt-3 text-[11px] text-zinc-600">↑ / ↓ to move between turns</p>
      </Card>

      <div className="scroll-thin min-w-0 space-y-4 xl:min-h-0 xl:overflow-y-auto">
        {selected && (
          <Card className="min-w-0" bodyClassName="pb-3.5">
            <div className="flex flex-wrap items-center gap-2 pt-3.5">
              <span className="text-[13px] font-semibold text-zinc-100">Turn {selected.turn_idx}</span>
              <span className={cx("text-[12.5px] text-zinc-300", hasDevanagari(selected.user_text ?? "") && "devanagari")}>{selected.user_text ? `Caller: "${selected.user_text}"` : "(no caller words)"}</span>
            </div>
            <div className="mt-2 space-y-1">
              {selected.assistant.map((a, i) => (
                <div key={i} className="flex items-start gap-2 text-[12px]">
                  <Badge tone={a.source === "static" ? "slate" : "violet"}>{a.source === "static" ? `fixed line${a.static_kind ? ` · ${a.static_kind}` : ""}` : "LLM"}</Badge>
                  <span className={cx("text-zinc-300", hasDevanagari(a.text) && "devanagari")}>
                    Rhea: {a.text}
                    {a.interrupted ? " [cut off]" : ""}
                  </span>
                </div>
              ))}
            </div>
          </Card>
        )}
        {selected && selected.user_text != null && <PlaygroundBar trace={trace} turnIdx={selected.turn_idx} showPromptsLink={false} />}
        {selReqs.map((r) => (
          <Request key={`${r.turnIdx}-${r.n}`} r={r} />
        ))}
      </div>
    </div>
  );
}
