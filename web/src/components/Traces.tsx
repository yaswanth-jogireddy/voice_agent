import { ChevronDown, ChevronUp, Maximize2, RefreshCw, Search, SquareTerminal, Wrench } from "lucide-react";
import { navigate } from "../router";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, errorText } from "../api";
import { useAppConfig } from "../appConfig";
import { useCallTrace } from "../hooks";
import { usePlayground } from "./Playground";
import { turnTotal } from "../traceUtils";
import type { CallRecord, CallTrace, OutcomesResponse, TraceTurn } from "../types";
import { AudioPlayer, type AudioPlayerHandle } from "./AudioPlayer";
import { CallDownloads } from "./CallDownloads";
import { TagInline } from "./TraceText";
import { Badge, Card, EmptyState, JsonView, OutcomeBadge, SlideOver, Stat, cx, fmtMs, fmtSec, hasDevanagari, inputCls, linkBtnCls } from "./ui";

const audioSrc = (t: CallTrace | null, r?: CallRecord | null) => t?.audio_url ?? r?.audio_url ?? null;

/** Tool pill that expands into args / result JSON (+ Jev confidence). */
export function ToolPill({ name, args, result, mode, latency, jev }: { name: string; args: unknown; result: Record<string, unknown>; mode?: string; latency?: number; jev?: number | null }) {
  const status = String(result?.status ?? "");
  const bad = /fail|error|not_|clarify/.test(status);
  return (
    <details className="group rounded-lg bg-ink-850 ring-1 ring-ink-700/60 open:ring-ink-600">
      <summary className="flex cursor-pointer list-none items-center gap-1.5 px-2 py-1 text-[11.5px]">
        <Wrench size={11} className={bad ? "text-amber-300" : "text-zinc-300"} />
        <span className="font-mono text-slate-200">{name}</span>
        <span className={cx("truncate", bad ? "text-amber-300" : "text-zinc-300")}>{status}</span>
        {jev != null && <Badge tone={jev >= 0.85 ? "green" : "amber"}>Jev {jev.toFixed(2)}</Badge>}
        <span className="ml-auto flex shrink-0 items-center gap-1.5 text-slate-500">
          {mode && <span>{mode}</span>}
          {latency != null && <span className="tabular-nums">{Math.round(latency)}ms</span>}
        </span>
      </summary>
      <JsonView data={{ args, result }} className="mx-2 mb-2 max-h-56" />
    </details>
  );
}

/** Turn-by-turn transcript with inline tool pills, per-turn latency and "Debug turn ↗". */
export function TraceTranscript({ trace, onSeek }: { trace: CallTrace; onSeek?: (sec: number) => void }) {
  if (!trace.turns.length) return <p className="py-6 text-center text-[12.5px] text-slate-500">No turns recorded.</p>;
  return (
    <div className="space-y-2">
      {trace.turns.map((t, i) => (
        <TurnBlock
          key={t.turn_idx}
          turn={t}
          callId={trace.call_id}
          isEval={!!trace.eval_run}
          evalRun={trace.eval_run}
          onSeek={onSeek}
          cutBy={i === trace.turns.length - 1 && trace.end_reason === "USER_DISCONNECT" ? "caller hung up" : "barge-in"}
        />
      ))}
    </div>
  );
}

/** A line cut short in the LAST turn of a call the caller hung up on was cut by the hang-up,
 *  not by the caller speaking over Rhea (no words followed it). */
function TurnBlock({ turn: t, callId, isEval, evalRun, onSeek, cutBy = "barge-in" }: { turn: TraceTurn; callId: string; isEval: boolean; evalRun?: string; onSeek?: (sec: number) => void; cutBy?: string }) {
  const total = turnTotal(t);
  const openPlayground = usePlayground();
  const replay = () =>
    navigate(`${isEval ? `/traces/eval/${encodeURIComponent(evalRun ?? "")}/${encodeURIComponent(callId)}` : `/traces/${encodeURIComponent(callId)}`}/prompts?turn=${t.turn_idx}`);
  return (
    <div className="group rounded-xl bg-ink-900/60 px-3 py-2 ring-1 ring-ink-700/50">
      <div className="mb-1 flex items-center gap-2 text-[10.5px] text-slate-500">
        <span className="font-semibold text-slate-400">#{t.turn_idx}</span>
        {t.start_sec != null && (
          <button onClick={() => onSeek?.(t.start_sec!)} disabled={!onSeek} className="tabular-nums hover:text-lumen-300 disabled:hover:text-slate-500" title="Play from here">
            {fmtSec(t.start_sec)}
          </button>
        )}
        <Badge tone={t.state.context_phase === "LOAN" ? "green" : "violet"}>{t.state.context_phase}</Badge>
        {total != null && total > 0 && <Badge tone={total > 1500 ? "amber" : "slate"}>{Math.round(total)} ms</Badge>}
        {t.user_text && openPlayground && (
          <button onClick={replay} className="ml-auto inline-flex items-center gap-1 text-zinc-300 opacity-0 transition group-hover:opacity-100 focus:opacity-100" title="Re-run this turn in the Playground">
            <SquareTerminal size={11} /> Replay in Playground
          </button>
        )}
      </div>
      {t.user_text && (
        <p className={cx("text-[13px] leading-relaxed text-zinc-100", hasDevanagari(t.user_text) && "devanagari")}>
          <span className="mr-1.5 text-[10.5px] font-semibold uppercase tracking-wider text-zinc-400/80">Borrower</span>
          {t.user_text}
        </p>
      )}
      {t.tool_calls.length > 0 && (
        <div className="my-1.5 space-y-1">
          {t.tool_calls.map((c, i) => (
            <ToolPill key={i} name={c.name} args={c.args} result={c.result} mode={c.mode} latency={c.latency_ms} jev={c.jev_confidence} />
          ))}
        </div>
      )}
      {t.assistant.map((a, i) => (
        <p key={i} className={cx("mt-1 text-[13px] leading-relaxed text-slate-200", a.interrupted && "opacity-70", hasDevanagari(a.text) && "devanagari")}>
          <span className="mr-1.5 text-[10.5px] font-semibold uppercase tracking-wider text-lumen-300/80">Rhea</span>
          <TagInline text={a.raw_text || a.text} />
          {a.source === "static" && (
            <span className="ml-1.5 align-middle" title={a.static_kind ? `static · ${a.static_kind}` : "static"}>
              <Badge tone="blue">static</Badge>
            </span>
          )}
          {a.interrupted && (
            <span className="ml-1.5 align-middle">
              <Badge tone="amber">{cutBy}</Badge>
            </span>
          )}
        </p>
      ))}
    </div>
  );
}

/** Body of the call drawer: actions, recording, transcript with tool calls, outcome JSON. */
function CallDrawerBody({ record, onOpenPlayground }: { record: CallRecord; onOpenPlayground?: () => void }) {
  const { trace, loading, error, partial } = useCallTrace(record.call_id, record);
  const player = useRef<AudioPlayerHandle>(null);
  const o = record.outcome_record;
  const { isDev } = useAppConfig();
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-1.5">
        <OutcomeBadge outcome={o?.outcome} />
        {o && <Badge tone={o.verified ? "green" : "red"}>{o.verified ? "verified" : "not verified"}</Badge>}
        {o?.payment_link_sent && <Badge>link sent</Badge>}
        {o?.promise_to_pay_date && <Badge>PTP {o.promise_to_pay_date}</Badge>}
        {o?.escalate_to_human && <Badge tone="amber">escalated</Badge>}
        <span className="ml-auto text-[11.5px] tabular-nums text-zinc-500">
          {new Date(record.timestamp * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })} · {Math.round(record.duration_s ?? 0)}s
        </span>
      </div>
      <div className="flex flex-wrap gap-1.5">
        {isDev && (
          <a href={`#/traces/${encodeURIComponent(record.call_id)}`} className={linkBtnCls}>
            <Maximize2 size={11} /> Open Full Trace
          </a>
        )}
        {onOpenPlayground && (
          <button onClick={onOpenPlayground} className={linkBtnCls}>
            <SquareTerminal size={11} /> Open in Playground
          </button>
        )}

        <CallDownloads trace={trace} audioUrl={audioSrc(trace, record)} />
      </div>
      <AudioPlayer ref={player} src={audioSrc(trace, record)} />
      {loading && !trace && <p className="py-6 text-center text-[12.5px] text-slate-500">Loading trace…</p>}
      {error && !trace && <p className="py-6 text-center text-[12.5px] text-rose-300">{error}</p>}
      {trace && (
        <>
          {partial && <p className="text-[11px] text-slate-500">Transcript only — no detailed trace stored for this call.</p>}
          <TraceTranscript trace={trace} onSeek={(sec) => player.current?.seek(sec)} />
        </>
      )}
      <details>
        <summary className="cursor-pointer text-[12px] text-slate-400 hover:text-slate-200">Outcome JSON</summary>
        <JsonView data={o} className="mt-2" />
      </details>
    </div>
  );
}

export function TracesView() {
  const [data, setData] = useState<OutcomesResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [q, setQ] = useState("");
  const [openId, setOpenId] = useState<string | null>(null);
  const openPlayground = usePlayground();
  const { isDev } = useAppConfig();

  const load = useCallback(() => {
    api
      .outcomes()
      .then((d) => {
        setData(d);
        setError(null);
      })
      .catch((e) => setError(errorText(e)));
  }, []);
  useEffect(() => {
    load();
  }, [load]);

  const all = useMemo(() => [...(data?.outcomes ?? [])].sort((a, b) => b.timestamp - a.timestamp), [data]);
  const rows = all.filter((r) => `${r.borrower_name} ${r.borrower_id} ${r.outcome_record?.outcome} ${r.call_id}`.toLowerCase().includes(q.toLowerCase()));
  const verified = all.length ? all.filter((r) => r.outcome_record?.verified).length / all.length : null;
  const escalations = all.filter((r) => r.outcome_record?.escalate_to_human).length;
  const open = all.find((r) => r.call_id === openId) ?? null;
  const idx = open ? rows.findIndex((r) => r.call_id === open.call_id) : -1;
  const step = useCallback((d: number) => {
    const next = rows[idx + d];
    if (next) setOpenId(next.call_id);
  }, [rows, idx]);
  const close = useCallback(() => setOpenId(null), []);

  // ↑ / ↓ move between calls while the drawer is open
  useEffect(() => {
    if (!open) return;
    const h = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement)?.closest?.("input, textarea, select")) return;
      if (e.key === "ArrowDown") {
        e.preventDefault();
        step(1);
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        step(-1);
      }
    };
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, [open, step]);

  return (
    <div className="flex flex-col gap-4 xl:h-full">
      <div className="grid shrink-0 grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
        <Stat label="Calls" value={data?.stats.calls ?? "—"} />
        <Stat label="Voice P50" value={fmtMs(data?.stats.median_ms)} />
        <Stat label="Voice P90" value={fmtMs(data?.stats.p90_ms)} />
        <Stat label="Verified" value={verified == null ? "—" : `${Math.round(verified * 100)}%`} />
        <Stat label="Escalations" value={data ? escalations : "—"} />
      </div>

      {/* the calls table uses the full width; a call opens in a drawer on the right */}
      <Card
        className="flex min-h-0 flex-col xl:flex-1"
        bodyClassName="flex min-h-0 flex-1 flex-col"
        title="Calls"
        right={
          <div className="flex items-center gap-2">
            <div className="relative">
              <Search size={13} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-slate-500" />
              <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search" className={cx(inputCls, "w-40 pl-7 sm:w-52")} />
            </div>
            <button onClick={load} className="grid h-8 w-8 place-items-center rounded-lg text-slate-400 ring-1 ring-ink-700 hover:text-slate-200" title="Refresh">
              <RefreshCw size={14} />
            </button>
          </div>
        }
      >
        {error && <p className="mb-2 text-[12.5px] text-rose-300">{error}</p>}
        {!rows.length ? (
          <EmptyState title={data ? "No calls yet" : "Loading…"} />
        ) : (
          <div className="scroll-thin min-h-0 flex-1 overflow-auto overscroll-contain">
            <table className="w-full min-w-[820px] text-left text-[12.5px]">
              <thead className="sticky top-0 z-10 bg-ink-900 text-[10.5px] uppercase tracking-wider text-zinc-500">
                <tr className="border-b border-ink-700">
                  {["When", "Borrower", "Outcome", "Verified", "Link", "PTP", "Escalate", "Notes", "P50 / P90", "Dur"].map((h, i) => (
                    <th key={h} className={cx("py-2 pr-4 font-medium", i >= 8 && "text-right")}>
                      {h}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => {
                  const o = r.outcome_record;
                  return (
                    <tr
                      key={r.call_id}
                      onClick={() => (isDev ? navigate(`/traces/${encodeURIComponent(r.call_id)}`) : setOpenId(r.call_id))}
                      className={cx("cursor-pointer border-b border-ink-800 transition-colors", openId === r.call_id ? "bg-ink-800" : "hover:bg-ink-850")}
                    >
                      <td className="whitespace-nowrap py-2.5 pr-4 text-slate-400">
                        {new Date(r.timestamp * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })}
                      </td>
                      <td className="py-2.5 pr-4">
                        <div className="font-medium text-slate-100">{r.borrower_name}</div>
                        <div className="font-mono text-[10.5px] text-slate-500">{r.borrower_id}</div>
                      </td>
                      <td className="py-2.5 pr-4">
                        <OutcomeBadge outcome={o?.outcome} />
                      </td>
                      <td className="py-2.5 pr-4">{o?.verified ? <Badge tone="green">yes</Badge> : <span className="text-slate-600">no</span>}</td>
                      <td className="py-2.5 pr-4">{o?.payment_link_sent ? <Badge tone="green">sent</Badge> : <span className="text-slate-600">—</span>}</td>
                      <td className="whitespace-nowrap py-2.5 pr-4 tabular-nums">{o?.promise_to_pay_date ?? <span className="text-slate-600">—</span>}</td>
                      <td className="py-2.5 pr-4">{o?.escalate_to_human ? <Badge tone="amber">yes</Badge> : <span className="text-slate-600">—</span>}</td>
                      <td className="max-w-[360px] truncate py-2.5 pr-4 text-slate-400" title={o?.notes ?? undefined}>
                        {o?.notes || <span className="text-slate-600">—</span>}
                      </td>
                      <td className="whitespace-nowrap py-2.5 pr-4 text-right tabular-nums text-slate-300">
                        {fmtMs(r.latency_summary?.median_ms)} <span className="text-slate-600">/</span> {fmtMs(r.latency_summary?.p90_ms)}
                      </td>
                      <td className="py-2.5 text-right tabular-nums text-slate-400">{Math.round(r.duration_s ?? 0)}s</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <SlideOver
        open={!!open}
        onClose={close}
        width="w-[560px]"
        title={
          open && (
            <span className="flex min-w-0 items-center gap-2">
              <span className="truncate">{open.borrower_name}</span>
              <span className="truncate font-mono text-[11px] font-normal text-zinc-500">{open.call_id}</span>
              <span className="ml-auto flex shrink-0 items-center gap-0.5">
                <button onClick={() => step(-1)} disabled={idx <= 0} className="grid h-6 w-6 place-items-center rounded-md text-zinc-400 hover:bg-ink-800 hover:text-white disabled:opacity-30" title="Previous call (↑)">
                  <ChevronUp size={14} />
                </button>
                <button onClick={() => step(1)} disabled={idx < 0 || idx >= rows.length - 1} className="grid h-6 w-6 place-items-center rounded-md text-zinc-400 hover:bg-ink-800 hover:text-white disabled:opacity-30" title="Next call (↓)">
                  <ChevronDown size={14} />
                </button>
              </span>
            </span>
          )
        }
      >
        {open && (
          <CallDrawerBody
            key={open.call_id}
            record={open}
            onOpenPlayground={
              openPlayground
                ? () => {
                    setOpenId(null);
                    navigate(`/traces/${encodeURIComponent(open.call_id)}/prompts`);
                  }
                : undefined
            }
          />
        )}
      </SlideOver>
    </div>
  );
}
