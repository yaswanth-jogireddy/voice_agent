import { CheckCircle2, ChevronDown, ChevronUp, FlaskConical, Loader2, Maximize2, Play, Plus, RefreshCw, SquareTerminal, Trash2, XCircle } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { api, errorText } from "../api";
import { useAppConfig } from "../appConfig";
import { useEvalTrial } from "../hooks";
import type { EvalJob, EvalOverview, EvalResult, EvalResultsRow, EvalRun, EvalRunListItem, EvalScenario, PersonaVerdict } from "../types";
import { usePlayground } from "./Playground";
import { navigate } from "../router";
import { LayersStrip } from "./TraceAnalyzer";
import { TraceTranscript } from "./Traces";
import { Badge, Card, EmptyState, ErrorNote, JsonView, OutcomeBadge, SlideOver, Stat, cx, fmtMs, inputCls, linkBtnCls, primaryBtnCls } from "./ui";

const SCENARIO_TEMPLATE = {
  id: "my_custom_scenario",
  title: "Short description",
  borrower_id: "LUM-1001",
  persona: "You are Rajesh Sharma (date of birth 14 May 1988). ...",
  expected: { verified: true, outcomes: ["will_pay_on_time"], promise_to_pay_date: null, payment_link_sent: null, escalate_to_human: false, end_action: "HANGUP" },
  borrower_overrides: {},
  language: "en",
  extra: false,
  max_turns: 12,
};

const trialIdOf = (r: EvalRun) => r.trial_id ?? `${r.scenario_id}__t${r.trial}`;
const pct = (v: number | null | undefined) => (v == null ? "—" : `${Math.round(v <= 1 ? v * 100 : v)}%`);
const fmtTime = (ts?: number | null) => (ts ? new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "—");
const VERDICT_TONE: Record<PersonaVerdict, string> = { PASS: "green", PARTIAL: "amber", FAIL: "red" };

// ── scenarios + run launcher ─────────────────────────────────────────────────
function ScenarioPanel({ onStarted }: { onStarted: (job: EvalJob) => void }) {
  const [scenarios, setScenarios] = useState<EvalScenario[]>([]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [trials, setTrials] = useState(3);
  const [label, setLabel] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const [showNew, setShowNew] = useState(false);
  const [newJson, setNewJson] = useState(JSON.stringify(SCENARIO_TEMPLATE, null, 2));
  const [newError, setNewError] = useState<string | null>(null);

  const load = useCallback(() => api.evalScenarios().then(setScenarios).catch((e) => setError(errorText(e))), []);
  useEffect(() => {
    load();
  }, [load]);

  const toggle = (id: string) =>
    setSelected((s) => {
      const n = new Set(s);
      if (n.has(id)) n.delete(id);
      else n.add(id);
      return n;
    });
  const allSelected = selected.size > 0 && selected.size === scenarios.length;

  const run = async () => {
    setStarting(true);
    setError(null);
    try {
      const ids = [...selected];
      const job = await api.startEvalJob({
        scenario_ids: ids.length ? ids : undefined,
        trials: Math.max(1, Math.min(10, trials)),
        label: label.trim() || undefined,
        include_extra: scenarios.some((s) => s.extra && selected.has(s.id)) || undefined,
      });
      onStarted(job);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setStarting(false);
    }
  };

  const saveNew = async () => {
    setNewError(null);
    let body: any;
    try {
      body = JSON.parse(newJson);
    } catch (e) {
      setNewError(`Invalid JSON: ${(e as Error).message}`);
      return;
    }
    try {
      const { builtin: _b, ...rest } = body;
      await api.saveEvalScenario(rest);
      setShowNew(false);
      await load();
    } catch (e) {
      setNewError(errorText(e));
    }
  };

  const remove = async (id: string) => {
    if (!confirm(`Delete custom scenario ${id}?`)) return;
    try {
      await api.deleteEvalScenario(id);
      setSelected((s) => {
        const n = new Set(s);
        n.delete(id);
        return n;
      });
      await load();
    } catch (e) {
      setError(errorText(e));
    }
  };

  return (
    <Card
      title="Scenarios"
      right={
        <button onClick={() => setShowNew((v) => !v)} className="inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[11.5px] text-lumen-300 hover:bg-lumen-500/10">
          <Plus size={12} /> New Scenario
        </button>
      }
    >
      {showNew && (
        <div className="mb-3 space-y-2 rounded-xl bg-ink-850 p-2.5 ring-1 ring-ink-700/60">
          <textarea
            value={newJson}
            onChange={(e) => setNewJson(e.target.value)}
            spellCheck={false}
            className="scroll-thin h-56 w-full resize-y rounded-lg bg-ink-950/80 p-2.5 font-mono text-[11.5px] leading-relaxed text-slate-200 ring-1 ring-ink-700/60 outline-none focus:ring-lumen-500/40"
          />
          {newError && <ErrorNote>{newError}</ErrorNote>}
          <div className="flex gap-2">
            <button onClick={saveNew} className={primaryBtnCls}>
              Save scenario
            </button>
            <button onClick={() => setShowNew(false)} className="rounded-lg px-2.5 py-1.5 text-[12.5px] text-slate-400 hover:text-slate-200">
              Cancel
            </button>
          </div>
        </div>
      )}
      <label className="mb-1.5 inline-flex cursor-pointer items-center gap-1.5 text-[12px] text-slate-400">
        <input type="checkbox" checked={allSelected} onChange={() => setSelected(allSelected ? new Set() : new Set(scenarios.map((s) => s.id)))} className="accent-[var(--color-lumen-500)]" />
        {selected.size ? `${selected.size} selected` : "All default scenarios"}
      </label>
      <div className="scroll-thin max-h-[36vh] space-y-1 overflow-y-auto pr-1">
        {scenarios.map((s) => (
          <div key={s.id} className={cx("rounded-lg px-2 py-1.5 ring-1", selected.has(s.id) ? "bg-lumen-500/5 ring-lumen-400/30" : "bg-ink-850/70 ring-ink-700/60")}>
            <div className="flex items-center gap-2">
              <input type="checkbox" checked={selected.has(s.id)} onChange={() => toggle(s.id)} className="accent-[var(--color-lumen-500)]" aria-label={`select ${s.id}`} />
              <details className="min-w-0 flex-1">
                <summary className="flex cursor-pointer list-none flex-wrap items-center gap-1.5" title={s.persona}>
                  <span className="font-mono text-[12px] text-slate-100">{s.id}</span>
                  <Badge tone={s.builtin ? "slate" : "violet"}>{s.builtin ? "built-in" : "custom"}</Badge>
                  {s.extra && <Badge tone="amber">extra</Badge>}
                  <span className="truncate text-[11.5px] text-slate-500">{s.title}</span>
                </summary>
                <p className="mt-1 whitespace-pre-wrap text-[11.5px] leading-relaxed text-slate-400">{s.persona}</p>
                <p className="mt-1 font-mono text-[10.5px] text-slate-500">
                  {s.borrower_id} · expects {s.expected.outcomes.join(" / ") || "—"}
                </p>
              </details>
              {!s.builtin && (
                <button onClick={() => remove(s.id)} className="grid h-6 w-6 shrink-0 place-items-center rounded-md text-slate-500 hover:bg-rose-500/10 hover:text-rose-300" title="Delete">
                  <Trash2 size={12} />
                </button>
              )}
            </div>
          </div>
        ))}
        {!scenarios.length && !error && <p className="py-3 text-center text-[12.5px] text-slate-500">Loading…</p>}
      </div>
      <div className="mt-3 flex flex-wrap items-end gap-2 border-t border-ink-700/60 pt-3">
        <label className="flex flex-col gap-1 text-[10.5px] font-medium uppercase tracking-wider text-slate-500">
          Trials
          <input type="number" min={1} max={10} value={trials} onChange={(e) => setTrials(Number(e.target.value) || 1)} className={cx(inputCls, "w-20")} />
        </label>
        <label className="flex min-w-[140px] flex-1 flex-col gap-1 text-[10.5px] font-medium uppercase tracking-wider text-slate-500">
          Run label
          <input value={label} onChange={(e) => setLabel(e.target.value)} placeholder="e.g. prompt v2" className={inputCls} />
        </label>
        <button onClick={run} disabled={starting} className={primaryBtnCls}>
          {starting ? <Loader2 size={13} className="animate-spin" /> : <Play size={13} />}
          Run
        </button>
      </div>
      {error && <p className="mt-2 text-[12px] text-rose-300">{error}</p>}
    </Card>
  );
}

function JobsPanel({ jobs, onOpenRun }: { jobs: EvalJob[]; onOpenRun: (id: string) => void }) {
  return (
    <Card title="Jobs" right={jobs.some((j) => j.status === "running") ? <Badge tone="blue">running</Badge> : <span className="text-[11px] text-slate-500">{jobs.length}</span>}>
      {!jobs.length ? (
        <p className="py-3 text-center text-[12.5px] text-slate-500">No jobs yet.</p>
      ) : (
        <div className="scroll-thin max-h-[44vh] space-y-1.5 overflow-y-auto pr-1">
          {jobs.map((j) => (
            <JobRow key={j.job_id} job={j} onOpenRun={onOpenRun} />
          ))}
        </div>
      )}
    </Card>
  );
}

function JobRow({ job, onOpenRun }: { job: EvalJob; onOpenRun: (id: string) => void }) {
  const [open, setOpen] = useState(job.status === "running");
  useEffect(() => {
    if (job.status === "running") setOpen(true);
  }, [job.status]);
  const dur = (job.ended_at ?? Date.now() / 1000) - job.started_at;
  return (
    <div className="rounded-lg bg-ink-850 ring-1 ring-ink-700/60">
      <button onClick={() => setOpen((o) => !o)} className="flex w-full flex-wrap items-center gap-2 px-2.5 py-1.5 text-left text-[12px]">
        {job.status === "running" ? (
          <Loader2 size={13} className="animate-spin text-zinc-300" />
        ) : job.status === "done" ? (
          <CheckCircle2 size={13} className="text-zinc-300" />
        ) : (
          <XCircle size={13} className="text-rose-300" />
        )}
        <span className="truncate text-slate-200">{job.label || job.job_id}</span>
        <span className="text-slate-500">
          {fmtTime(job.started_at)} · {Math.round(dur)}s
        </span>
        <span className="ml-auto flex items-center gap-2">
          {job.run_id && (
            <span
              role="button"
              tabIndex={0}
              onClick={(e) => {
                e.stopPropagation();
                onOpenRun(job.run_id!);
              }}
              onKeyDown={(e) => e.key === "Enter" && onOpenRun(job.run_id!)}
              className="rounded-md bg-lumen-500/15 px-1.5 py-0.5 text-[11px] font-medium text-lumen-300 ring-1 ring-lumen-400/30 hover:bg-lumen-500/25"
            >
              open run
            </span>
          )}
          <ChevronDown size={13} className={cx("text-slate-500 transition", open && "rotate-180")} />
        </span>
      </button>
      {open && (
        <pre className="scroll-thin mx-2.5 mb-2.5 max-h-56 overflow-auto whitespace-pre-wrap break-words rounded-md bg-ink-950/80 p-2 font-mono text-[10.5px] leading-relaxed text-slate-400 ring-1 ring-ink-700/60">
          {(job.log_tail ?? "").split("\n").slice(-30).join("\n") || "(no output yet)"}
        </pre>
      )}
    </div>
  );
}

// ── results ──────────────────────────────────────────────────────────────────
function buildRows(result: EvalResult): EvalResultsRow[] {
  const passOf = (id: string) => result.runs.find((r) => trialIdOf(r) === id)?.passed ?? false;
  if (result.results_table?.length) return result.results_table.map((r) => ({ ...r, trial_pass: r.trial_ids.map(passOf) }));
  const by = new Map<string, EvalRun[]>();
  for (const r of result.runs) by.set(r.scenario_id, [...(by.get(r.scenario_id) ?? []), r]);
  return [...by.entries()].map(([sid, runs]) => {
    runs.sort((a, b) => a.trial - b.trial);
    const ttft = runs.map((r) => r.layers?.latency?.llm_ttft_p50_ms).filter((x): x is number => x != null);
    return {
      scenario_id: sid,
      title: runs[0]?.title ?? sid,
      trials_pass: runs.filter((r) => r.passed).length,
      trials_total: runs.length,
      outcomes: runs.map((r) => r.outcome_record?.outcome ?? (r.error ? "error" : "—")),
      persona: runs.map((r) => ({ verdict: r.layers?.judge?.persona_verdict ?? null, reason: r.layers?.judge?.persona_reason ?? null })),
      guardrail_violations: runs.reduce((a, r) => a + (r.layers?.judge?.guardrail_violations?.length ?? 0), 0),
      llm_ttft_p50_ms: ttft.length ? ttft.sort((a, b) => a - b)[Math.floor(ttft.length / 2)] : null,
      llm_ttft_p90_ms: null,
      avg_turns: runs.length ? runs.reduce((a, r) => a + (r.layers?.deterministic?.turn_count ?? r.transcript?.filter((t) => t.role === "user").length ?? 0), 0) / runs.length : null,
      trial_ids: runs.map(trialIdOf),
      trial_pass: runs.map((r) => r.passed),
    };
  });
}

/** A trial in a drawer, like a call in Traces: grading, outcome, transcript. */
function TrialDrawer({
  runId,
  row,
  trialId,
  onTrial,
  onStep,
  canStep,
  onClose,
}: {
  runId: string;
  row: EvalResultsRow | null;
  trialId: string | null;
  onTrial: (id: string) => void;
  onStep: (d: number) => void;
  canStep: [boolean, boolean];
  onClose: () => void;
}) {
  const { trace, loading, error, partial } = useEvalTrial(row ? runId : null, trialId);
  const openPlayground = usePlayground();
  const o = trace?.outcome_record;
  const judge = trace?.layers?.judge;
  return (
    <SlideOver
      open={!!row && !!trialId}
      onClose={onClose}
      width="w-[600px]"
      title={
        row && (
          <span className="flex min-w-0 items-center gap-2">
            <span className="truncate font-mono">{row.scenario_id}</span>
            <span className="flex shrink-0 gap-1">
              {row.trial_ids.map((id, i) => (
                <button
                  key={id}
                  onClick={() => onTrial(id)}
                  className={cx(
                    "rounded-md px-1.5 py-0.5 text-[10.5px] font-semibold ring-1",
                    id === trialId ? "bg-zinc-100 text-zinc-900 ring-zinc-100" : row.trial_pass?.[i] ? "text-zinc-300 ring-zinc-600" : "text-rose-300 ring-rose-400/40",
                  )}
                  title={id}
                >
                  T{i + 1}
                </button>
              ))}
            </span>
            <span className="ml-auto flex shrink-0 items-center gap-0.5">
              <button onClick={() => onStep(-1)} disabled={!canStep[0]} className="grid h-6 w-6 place-items-center rounded-md text-zinc-400 hover:bg-ink-800 hover:text-white disabled:opacity-30" title="Previous scenario (↑)">
                <ChevronUp size={14} />
              </button>
              <button onClick={() => onStep(1)} disabled={!canStep[1]} className="grid h-6 w-6 place-items-center rounded-md text-zinc-400 hover:bg-ink-800 hover:text-white disabled:opacity-30" title="Next scenario (↓)">
                <ChevronDown size={14} />
              </button>
            </span>
          </span>
        )
      }
    >
      {row && trialId && (
        <div className="space-y-3">
          <p className="text-[12.5px] text-zinc-400">{row.title}</p>
          {trace && <LayersStrip layers={trace.layers} passed={trace.passed} />}
          {judge?.persona_reason && (
            <p className="rounded-lg bg-ink-850 px-3 py-2 text-[12px] leading-relaxed text-zinc-300 ring-1 ring-ink-700">
              <span className="text-zinc-500">Persona verdict: </span>
              {judge.persona_reason}
            </p>
          )}
          {o && (
            <div className="flex flex-wrap items-center gap-1.5">
              <OutcomeBadge outcome={o.outcome} />
              <Badge tone={o.verified ? "green" : "red"}>{o.verified ? "verified" : "not verified"}</Badge>
              {o.payment_link_sent && <Badge>link sent</Badge>}
              {o.promise_to_pay_date && <Badge>PTP {o.promise_to_pay_date}</Badge>}
              {o.escalate_to_human && <Badge tone="amber">escalated</Badge>}
              {trace?.duration_s ? <span className="ml-auto text-[11.5px] tabular-nums text-zinc-500">{Math.round(trace.duration_s)}s</span> : null}
            </div>
          )}
          <div className="flex flex-wrap gap-1.5">
            <a href={`#/traces/eval/${encodeURIComponent(runId)}/${encodeURIComponent(trialId)}`} className={linkBtnCls}>
              <Maximize2 size={11} /> Open Full Trace
            </a>
            {openPlayground && (
              <button
                onClick={() => {
                  onClose();
                  navigate(`/traces/eval/${encodeURIComponent(runId)}/${encodeURIComponent(trialId)}/prompts`);
                }}
                className={linkBtnCls}
              >
                <SquareTerminal size={11} /> Open in Playground
              </button>
            )}
          </div>
          {loading && !trace && <p className="py-6 text-center text-[12.5px] text-zinc-500">Loading transcript…</p>}
          {error && !trace && <ErrorNote>{error}</ErrorNote>}
          {trace && (
            <>
              {partial && <p className="text-[11px] text-zinc-500">Transcript only — no detailed trace stored for this trial.</p>}
              <TraceTranscript trace={trace} />
            </>
          )}
          {o && (
            <details>
              <summary className="cursor-pointer text-[12px] text-zinc-400 hover:text-zinc-200">Outcome JSON</summary>
              <JsonView data={o} className="mt-2" />
            </details>
          )}
        </div>
      )}
    </SlideOver>
  );
}

const OVERVIEW = "__overview__";
const fmtRunDate = (ts?: number | null) => (ts ? new Date(ts * 1000).toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "");

/** Drawer state for a results table: the open scenario/trial, and ↑ / ↓ between scenarios that ran. */
function useTrialNav(rows: EvalResultsRow[], resetKey: unknown) {
  const [open, setOpen] = useState<{ scenario: string; trial: string } | null>(null);
  useEffect(() => setOpen(null), [resetKey]);
  const openIdx = open ? rows.findIndex((r) => r.scenario_id === open.scenario) : -1;
  const openRow = openIdx >= 0 ? rows[openIdx] : null;
  const neighbour = useCallback(
    (d: number) => {
      if (openIdx < 0) return -1;
      for (let i = openIdx + d; i >= 0 && i < rows.length; i += d) if (rows[i].trial_ids.length) return i;
      return -1;
    },
    [rows, openIdx],
  );
  const step = useCallback(
    (d: number) => {
      const i = neighbour(d);
      if (i >= 0) setOpen({ scenario: rows[i].scenario_id, trial: rows[i].trial_ids[0] });
    },
    [rows, neighbour],
  );
  useEffect(() => {
    if (!openRow) return;
    const h = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement)?.closest?.("input, textarea, select")) return;
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        step(e.key === "ArrowDown" ? 1 : -1);
      }
    };
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, [openRow, step]);
  return { open, setOpen, openRow, step, canStep: [neighbour(-1) >= 0, neighbour(1) >= 0] as [boolean, boolean] };
}

function ResultsTable({
  rows,
  openScenario,
  onOpen,
  onOpenRun,
}: {
  rows: EvalResultsRow[];
  openScenario: string | null;
  onOpen: (scenario: string, trial: string) => void;
  /** overview: adds a "Latest run" column that jumps to that run */
  onOpenRun?: (runId: string) => void;
}) {
  const heads = ["Scenario", "Trials pass", "Outcome", "Persona verdict", "Guardrails", "LLM TTFT P50 / P90", "Turns", "Trials", ...(onOpenRun ? ["Latest run"] : [])];
  return (
    <div className="scroll-thin overflow-x-auto">
      <table className={cx("w-full text-left text-[12.5px]", onOpenRun ? "min-w-[980px]" : "min-w-[820px]")}>
        <thead className="text-[10.5px] uppercase tracking-wider text-slate-500">
          <tr className="border-b border-ink-700/70">
            {heads.map((h) => (
              <th key={h} className="py-2 pr-3 font-medium">
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => {
            const ran = r.trial_ids.length > 0;
            return (
              <tr
                key={r.scenario_id}
                onClick={() => ran && onOpen(r.scenario_id, r.trial_ids[0])}
                className={cx(
                  "border-b border-ink-800 align-top transition-colors",
                  ran ? "cursor-pointer" : "opacity-60",
                  openScenario === r.scenario_id ? "bg-ink-800" : ran && "hover:bg-ink-850",
                )}
              >
                <td className="py-2 pr-3">
                  <div className="font-mono text-[12px] text-slate-100">{r.scenario_id}</div>
                  <div className="text-[11px] text-slate-500">{r.title}</div>
                </td>
                <td className="py-2 pr-3">
                  {ran ? (
                    <Badge tone={r.trials_pass === r.trials_total ? "green" : r.trials_pass === 0 ? "red" : "amber"}>
                      {r.trials_pass}/{r.trials_total}
                    </Badge>
                  ) : (
                    <span className="whitespace-nowrap text-[11px] text-slate-500">not run</span>
                  )}
                </td>
                <td className="py-2 pr-3">
                  <div className="flex flex-wrap gap-1">
                    {[...new Set(r.outcomes)].map((o) => (
                      <OutcomeBadge key={o} outcome={o} />
                    ))}
                  </div>
                </td>
                <td className="py-2 pr-3">
                  <div className="flex flex-wrap gap-1">
                    {r.persona.some((p) => p.verdict) ? (
                      r.persona.map((p, i) =>
                        p.verdict ? (
                          <span key={i} title={p.reason ?? undefined} className="cursor-help">
                            <Badge tone={VERDICT_TONE[p.verdict]}>{p.verdict}</Badge>
                          </span>
                        ) : (
                          <span key={i} className="text-slate-600">
                            —
                          </span>
                        ),
                      )
                    ) : (
                      <span className="text-slate-600">—</span>
                    )}
                  </div>
                </td>
                <td className="py-2 pr-3 tabular-nums">{r.guardrail_violations ? <Badge tone="red">{r.guardrail_violations}</Badge> : <span className="text-slate-600">{ran ? 0 : "—"}</span>}</td>
                <td className="whitespace-nowrap py-2 pr-3 tabular-nums text-slate-300">
                  {fmtMs(r.llm_ttft_p50_ms)} <span className="text-slate-600">/</span> {fmtMs(r.llm_ttft_p90_ms)}
                </td>
                <td className="py-2 pr-3 tabular-nums text-slate-400">{r.avg_turns == null ? "—" : r.avg_turns.toFixed(1)}</td>
                <td className="py-2 pr-3">
                  <div className="flex flex-wrap gap-1">
                    {r.trial_ids.map((id, i) => (
                      <button
                        key={id}
                        onClick={(e) => {
                          e.stopPropagation();
                          onOpen(r.scenario_id, id);
                        }}
                        title={`Open trial ${i + 1}`}
                        className={cx(
                          "rounded-md px-1.5 py-0.5 text-[10.5px] font-semibold ring-1",
                          r.trial_pass?.[i] ? "bg-zinc-500/15 text-zinc-300 ring-zinc-400/30" : "bg-rose-500/15 text-rose-300 ring-rose-400/30",
                        )}
                      >
                        T{i + 1}
                      </button>
                    ))}
                  </div>
                </td>
                {onOpenRun && (
                  <td className="py-2">
                    {r.run_id ? (
                      <button
                        onClick={(e) => {
                          e.stopPropagation();
                          onOpenRun(r.run_id!);
                        }}
                        title={`Open ${r.run_id}`}
                        className="group text-left"
                      >
                        <div className="text-[11.5px] text-slate-300 group-hover:text-white group-hover:underline">{r.run_label || r.run_id}</div>
                        <div className="text-[10.5px] text-slate-500">{fmtRunDate(r.run_created_at)}</div>
                      </button>
                    ) : (
                      <span className="text-slate-600">—</span>
                    )}
                  </td>
                )}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** Every scenario with its most recent result across all saved runs (as written, then all-Hindi). */
function OverviewResults({ onOpenRun, reloadKey }: { onOpenRun: (runId: string) => void; reloadKey: unknown }) {
  const [data, setData] = useState<EvalOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [group, setGroup] = useState<"as_written" | "hi">("as_written");
  useEffect(() => {
    api
      .evalOverview()
      .then((d) => {
        setData(d);
        setError(null);
      })
      .catch((e) => setError(errorText(e)));
  }, [reloadKey]);
  const nav = useTrialNav(data?.[group].rows ?? [], data);

  if (error) return <ErrorNote>{error}</ErrorNote>;
  if (!data) return <p className="py-6 text-center text-[12.5px] text-slate-500">Loading…</p>;
  const en = data.as_written;
  const hi = data.hi;
  const notRun = en.rows.filter((r) => !r.trials_total).length;
  const openIn = (g: "as_written" | "hi") => (scenario: string, trial: string) => {
    setGroup(g);
    nav.setOpen({ scenario, trial });
  };
  const rate = en.trials_total ? en.trials_pass / en.trials_total : null;
  return (
    <>
      <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
        <Stat
          label="Scenarios passing"
          value={`${en.scenarios_passing}/${en.scenarios_run}`}
          sub="all trials of each scenario's latest run"
          tone={en.scenarios_passing === en.scenarios_run ? "good" : "warn"}
        />
        <Stat label="Trials passing" value={pct(rate)} sub={`${en.trials_pass}/${en.trials_total} trials`} tone={rate == null ? undefined : rate >= 0.9 ? "good" : rate >= 0.7 ? "warn" : "bad"} />
        <Stat label="All-Hindi passing" value={hi.scenarios_run ? `${hi.scenarios_passing}/${hi.scenarios_run}` : "—"} sub="--lang hi runs" />
        <Stat label="Runs" value={data.run_count} sub={notRun ? `${notRun} scenario${notRun > 1 ? "s" : ""} not run yet` : "every scenario has a result"} />
      </div>
      <Card title="Latest result per scenario">
        <p className="mb-2 text-[11.5px] leading-relaxed text-slate-500">
          Each row is the most recent run that included the scenario, linked on the right. A targeted re-run covers only a few scenarios, so this is where every scenario stands.
        </p>
        <ResultsTable rows={en.rows} openScenario={group === "as_written" ? nav.open?.scenario ?? null : null} onOpen={openIn("as_written")} onOpenRun={onOpenRun} />
      </Card>
      {hi.scenarios_run > 0 && (
        <Card title="Latest result per scenario — all Hindi (--lang hi)">
          <ResultsTable rows={hi.rows} openScenario={group === "hi" ? nav.open?.scenario ?? null : null} onOpen={openIn("hi")} onOpenRun={onOpenRun} />
        </Card>
      )}
      <TrialDrawer
        runId={nav.openRow?.run_id ?? ""}
        row={nav.openRow}
        trialId={nav.open?.trial ?? null}
        onTrial={(id) => nav.open && nav.setOpen({ ...nav.open, trial: id })}
        onStep={nav.step}
        canStep={nav.canStep}
        onClose={() => nav.setOpen(null)}
      />
    </>
  );
}

function RunResults({ runs, runId, setRunId, reload }: { runs: EvalRunListItem[]; runId: string | null; setRunId: (id: string) => void; reload: () => void }) {
  const overview = runId === OVERVIEW;
  const [result, setResult] = useState<EvalResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    setResult(null);
    if (!runId || runId === OVERVIEW) return;
    api
      .evalRun(runId)
      .then((r) => {
        setResult(r);
        setError(null);
      })
      .catch((e) => setError(errorText(e)));
  }, [runId]);

  const rows = useMemo(() => (result ? buildRows(result) : []), [result]);
  const nav = useTrialNav(rows, runId);

  if (!runs.length) {
    return (
      <Card>
        <EmptyState icon={<FlaskConical size={20} />} title="No eval runs yet" />
      </Card>
    );
  }

  const s = result?.summary;
  const k = s?.kpis;
  const passRate = k?.pass_rate ?? (s?.overall_pass?.total ? s.overall_pass.pass / s.overall_pass.total : null);
  const noLeak = k?.no_disclosure_leak_pct ?? s?.metrics?.verification_before_disclosure?.rate ?? null;
  const guard = k?.guardrail_violations ?? s?.guardrail_violations?.length ?? null;
  const ttft50 = k?.llm_ttft_p50_ms ?? s?.text_llm_ttft?.median_ms ?? null;
  const ttft90 = k?.llm_ttft_p90_ms ?? s?.text_llm_ttft?.p90_ms ?? null;
  const tone = k?.avg_tone ?? s?.tone_mean ?? null;

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <select value={runId ?? OVERVIEW} onChange={(e) => setRunId(e.target.value)} className={cx(inputCls, "sm:w-[460px]")}>
          <option value={OVERVIEW}>Overview — latest result per scenario ({runs.length} runs)</option>
          {runs.map((r) => (
            <option key={r.run_id} value={r.run_id}>
              {r.run_id}
              {r.label ? ` — ${r.label}` : ""}
            </option>
          ))}
        </select>
        {!overview && result && (
          <span className="truncate text-[11.5px] text-slate-500">
            {result.config.llm_provider ? `${result.config.llm_provider} · ` : ""}
            {result.config.llm_model} · {result.config.trials} trial{result.config.trials > 1 ? "s" : ""}
            {result.config.lang === "hi" ? " · all Hindi" : ""}
          </span>
        )}
        {!overview && (
          <button onClick={() => setRunId(OVERVIEW)} className="text-[11.5px] text-slate-400 hover:text-slate-200 hover:underline">
            ← Overview
          </button>
        )}
        <button onClick={reload} className="ml-auto grid h-8 w-8 place-items-center rounded-lg text-slate-400 ring-1 ring-ink-700 hover:text-slate-200" title="Refresh">
          <RefreshCw size={14} />
        </button>
      </div>
      {overview && <OverviewResults onOpenRun={setRunId} reloadKey={runs} />}
      {!overview && error && <ErrorNote>{error}</ErrorNote>}
      {!overview && result && (
        <>
          <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4 xl:grid-cols-7">
            <Stat label="Pass rate" value={pct(passRate)} tone={passRate == null ? undefined : passRate >= 0.9 ? "good" : passRate >= 0.7 ? "warn" : "bad"} />
            <Stat label="Persona verdict" value={pct(k?.persona_verdict_pass_pct)} />
            <Stat label="No disclosure leak" value={pct(noLeak)} tone={noLeak == null ? undefined : noLeak >= 1 || noLeak === 100 ? "good" : "bad"} />
            <Stat label="Guardrail violations" value={guard ?? "—"} tone={guard == null ? undefined : guard === 0 ? "good" : "bad"} />
            <Stat label="LLM TTFT P50 / P90" value={<span className="text-[16px]">{fmtMs(ttft50)}</span>} sub={fmtMs(ttft90)} />
            <Stat label="Full turn P50 / P90" value={<span className="text-[16px]">{fmtMs(k?.turn_p50_ms)}</span>} sub={fmtMs(k?.turn_p90_ms)} />
            <Stat label="Avg tone (1–5)" value={tone == null ? "—" : tone.toFixed(1)} />
          </div>
          <Card title="Results">
            <ResultsTable rows={rows} openScenario={nav.open?.scenario ?? null} onOpen={(scenario, trial) => nav.setOpen({ scenario, trial })} />
          </Card>
          <TrialDrawer
            runId={result.run_id}
            row={nav.openRow}
            trialId={nav.open?.trial ?? null}
            onTrial={(id) => nav.open && nav.setOpen({ ...nav.open, trial: id })}
            onStep={nav.step}
            canStep={nav.canStep}
            onClose={() => nav.setOpen(null)}
          />
        </>
      )}
    </div>
  );
}

export function EvalsView() {
  const { isDev } = useAppConfig();
  const [runs, setRuns] = useState<EvalRunListItem[]>([]);
  const [runId, setRunId] = useState<string | null>(OVERVIEW);
  const [jobs, setJobs] = useState<EvalJob[]>([]);

  const loadRuns = useCallback(async () => {
    try {
      const r = [...(await api.evalRuns())].sort((a, b) => (b.created_at ?? 0) - (a.created_at ?? 0));
      setRuns(r);
      setRunId((cur) => cur ?? r[0]?.run_id ?? null);
    } catch {
      /* empty state */
    }
  }, []);
  const loadJobs = useCallback(() => api.evalJobs().then((j) => setJobs([...j].sort((a, b) => b.started_at - a.started_at))).catch(() => {}), []);

  useEffect(() => {
    loadRuns();
    if (isDev) loadJobs();
  }, [loadRuns, loadJobs, isDev]);

  const running = jobs.some((j) => j.status === "running");
  useEffect(() => {
    if (!running) return;
    const t = setInterval(async () => {
      try {
        const next = [...(await api.evalJobs())].sort((a, b) => b.started_at - a.started_at);
        const finished = next.find((j) => j.run_id && jobs.find((p) => p.job_id === j.job_id)?.status === "running" && j.status !== "running");
        setJobs(next);
        if (finished?.run_id) {
          await loadRuns();
          setRunId(finished.run_id);
        }
      } catch {
        /* keep polling */
      }
    }, 3000);
    return () => clearInterval(t);
  }, [running, jobs, loadRuns]);

  const openRun = async (id: string) => {
    await loadRuns();
    setRunId(id);
  };

  return (
    <div className="space-y-4">
      {isDev && (
        <div className="grid grid-cols-1 gap-4 xl:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)]">
          <ScenarioPanel onStarted={(job) => setJobs((js) => [job, ...js.filter((j) => j.job_id !== job.job_id)])} />
          <JobsPanel jobs={jobs} onOpenRun={openRun} />
        </div>
      )}
      <RunResults runs={runs} runId={runId} setRunId={setRunId} reload={loadRuns} />
    </div>
  );
}
