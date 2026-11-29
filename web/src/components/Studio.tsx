import { LiveKitRoom, RoomAudioRenderer } from "@livekit/components-react";
import { Activity, ExternalLink, Pencil, Plus, Save, Search, ShieldCheck, Trash2 } from "lucide-react";
import { useCallback, useEffect, useReducer, useRef, useState } from "react";
import { ApiError, api, errorText } from "../api";
import { emptyTelemetry, telemetryReducer, type CallTelemetry } from "../telemetry";
import type { Borrower, Health, LinkError } from "../types";
import { CallControls, IdleVisual, LiveVisual, TelemetryListener, TransferBanner } from "./CallStage";
import { SpanLegend, TurnSpans, liveTurns } from "./TurnSpans";
import { Badge, Card, Field, OutcomeBadge, SlideOver, TranscriptView, btnCls, cx, fmtMs, inputCls, linkBtnCls, primaryBtnCls } from "./ui";

const LINK_ERRORS: (LinkError | "")[] = ["", "SMS_GATEWAY_TIMEOUT", "RATE_LIMITED", "INVALID_NUMBER", "UNKNOWN_ERROR"];
const inr = (n: number) => `₹${n.toLocaleString("en-IN")}`;

function statusOf(b: Borrower) {
  if (b.days_overdue > 0) return { label: `${b.days_overdue}d overdue`, tone: "red" };
  if (b.days_overdue === 0) return { label: "due today", tone: "amber" };
  return { label: `due in ${-b.days_overdue}d`, tone: "green" };
}

const daysBetween = (today: string, due: string) => Math.round((Date.parse(today) - Date.parse(due)) / 86_400_000);

// ── borrower roster ──────────────────────────────────────────────────────────
function BorrowerRoster({
  borrowers,
  selectedId,
  onSelect,
  onEdit,
  onCreate,
  locked,
}: {
  borrowers: Borrower[];
  selectedId: string | null;
  onSelect: (id: string) => void;
  onEdit: (b: Borrower) => void;
  onCreate: () => void;
  locked: boolean;
}) {
  const [q, setQ] = useState("");
  const list = borrowers.filter((b) => `${b.name} ${b.borrower_id} ${b.loan_type}`.toLowerCase().includes(q.toLowerCase()));
  return (
    <aside className="flex min-h-0 flex-col gap-2.5">
      <div className="flex items-center gap-2">
        <div className="relative flex-1">
          <Search size={13} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-slate-500" />
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search borrowers" className={cx(inputCls, "py-2 pl-7")} />
        </div>
        <button onClick={onCreate} disabled={locked} className={cx(btnCls, "py-2")} title="New borrower">
          <Plus size={14} /> New
        </button>
      </div>
      <div className="scroll-thin max-h-[34vh] space-y-1.5 overflow-y-auto pr-1 lg:max-h-[calc(100vh-170px)]">
        {list.map((b) => {
          const st = statusOf(b);
          const active = b.borrower_id === selectedId;
          return (
            <div
              key={b.borrower_id}
              role="button"
              tabIndex={0}
              onClick={() => !locked && onSelect(b.borrower_id)}
              onKeyDown={(e) => e.key === "Enter" && !locked && onSelect(b.borrower_id)}
              className={cx(
                "group cursor-pointer rounded-xl px-3 py-2 ring-1 transition",
                active ? "bg-lumen-500/10 ring-lumen-400/40" : "bg-ink-850/70 ring-ink-700/60 hover:bg-ink-800",
                locked && !active && "cursor-not-allowed opacity-50",
              )}
            >
              <div className="flex items-center gap-2">
                <span className="min-w-0 flex-1 truncate text-[13.5px] font-medium text-slate-100">{b.name}</span>
                <Badge tone={st.tone}>{st.label}</Badge>
                <button
                  onClick={(e) => {
                    e.stopPropagation();
                    onEdit(b);
                  }}
                  disabled={locked}
                  className="grid h-6 w-6 shrink-0 place-items-center rounded-md text-slate-500 hover:bg-ink-700 hover:text-slate-200 disabled:opacity-40"
                  title="Edit borrower"
                >
                  <Pencil size={12} />
                </button>
              </div>
              <div className="mt-0.5 flex items-center gap-1.5 text-[11.5px] text-slate-500">
                <span className="truncate">{b.loan_type}</span>·<span className="tabular-nums">{inr(b.emi_amount)}</span>
                <span className="ml-auto">{b.preferred_language === "hi-IN" ? "HI" : "EN"}</span>
                {b.simulate_link_error && <span className="text-amber-400" title={`simulated link error: ${b.simulate_link_error}`}>⚠</span>}
              </div>
            </div>
          );
        })}
        {!list.length && <p className="py-4 text-center text-[12.5px] text-slate-500">No borrowers.</p>}
      </div>
    </aside>
  );
}

function BorrowerEditor({
  borrower,
  today,
  onClose,
  onSave,
  onDelete,
}: {
  borrower: Borrower | null;
  today: string;
  onClose: () => void;
  onSave: (b: Borrower) => Promise<void>;
  onDelete: (id: string) => Promise<void>;
}) {
  const [draft, setDraft] = useState<Borrower | null>(borrower);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    setDraft(borrower);
    setErr(null);
  }, [borrower]);
  const set = <K extends keyof Borrower>(k: K, v: Borrower[K]) => setDraft((d) => (d ? { ...d, [k]: v } : d));
  const dirty = !!draft && JSON.stringify(draft) !== JSON.stringify(borrower);

  const save = async () => {
    if (!draft) return;
    setBusy(true);
    try {
      await onSave(draft);
      onClose();
    } catch (e) {
      setErr(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <SlideOver
      open={!!borrower}
      onClose={onClose}
      title={borrower ? `${borrower.name} · ${borrower.borrower_id}` : ""}
      footer={
        <div className="flex items-center gap-2">
          <button onClick={save} disabled={!dirty || busy} className={primaryBtnCls}>
            <Save size={13} /> Save
          </button>
          <button onClick={onClose} className={btnCls}>
            Cancel
          </button>
          <button
            onClick={async () => {
              if (!draft || !confirm(`Delete ${draft.name}?`)) return;
              await onDelete(draft.borrower_id);
              onClose();
            }}
            className="ml-auto grid h-8 w-8 place-items-center rounded-lg text-slate-500 hover:bg-rose-500/10 hover:text-rose-300"
            title="Delete borrower"
          >
            <Trash2 size={14} />
          </button>
        </div>
      }
    >
      {draft && (
        <div className="grid grid-cols-2 gap-3">
          <Field label="Name" span>
            <input value={draft.name} onChange={(e) => set("name", e.target.value)} className={inputCls} />
          </Field>
          <Field label="Name (Devanagari)" span>
            <input value={draft.name_hi ?? ""} onChange={(e) => set("name_hi", e.target.value)} className={cx(inputCls, "devanagari")} />
          </Field>
          <Field label="Date of birth">
            <input type="date" value={draft.dob} onChange={(e) => set("dob", e.target.value)} className={inputCls} />
          </Field>
          <Field label="Language">
            <select value={draft.preferred_language} onChange={(e) => set("preferred_language", e.target.value as Borrower["preferred_language"])} className={inputCls}>
              <option value="en-IN">English</option>
              <option value="hi-IN">Hindi</option>
            </select>
          </Field>
          <Field label="Loan type" span>
            <input value={draft.loan_type} onChange={(e) => set("loan_type", e.target.value)} className={inputCls} />
          </Field>
          <Field label="EMI (₹)">
            <input type="number" value={draft.emi_amount} onChange={(e) => set("emi_amount", Number(e.target.value))} className={inputCls} />
          </Field>
          <Field label="Due date">
            <input
              type="date"
              value={draft.due_date}
              onChange={(e) => setDraft((d) => (d ? { ...d, due_date: e.target.value, days_overdue: daysBetween(today, e.target.value) } : d))}
              className={inputCls}
            />
          </Field>
          <Field label="Days overdue">
            <input type="number" value={draft.days_overdue} onChange={(e) => set("days_overdue", Number(e.target.value))} className={inputCls} />
          </Field>
          <Field label="Loan a/c last 4">
            <input value={draft.loan_account_last4} maxLength={4} onChange={(e) => set("loan_account_last4", e.target.value)} className={inputCls} />
          </Field>
          <Field label="Phone last 4">
            <input value={draft.registered_phone_last4} maxLength={4} onChange={(e) => set("registered_phone_last4", e.target.value)} className={inputCls} />
          </Field>
          <Field label="Simulate link error">
            <select value={draft.simulate_link_error ?? ""} onChange={(e) => set("simulate_link_error", (e.target.value || null) as LinkError)} className={inputCls}>
              {LINK_ERRORS.map((v) => (
                <option key={v || "none"} value={v ?? ""}>
                  {v || "none"}
                </option>
              ))}
            </select>
          </Field>
          {err && <p className="col-span-2 text-[12px] text-rose-300">{err}</p>}
        </div>
      )}
    </SlideOver>
  );
}

// ── call canvas ──────────────────────────────────────────────────────────────
function CallHeader({ borrower, telemetry }: { borrower: Borrower | null; telemetry: CallTelemetry }) {
  const s = telemetry.state;
  const lang = s?.active_language ?? borrower?.preferred_language ?? "en-IN";
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
      <div className="min-w-0">
        <div className="truncate text-[14px] font-semibold text-slate-100">{borrower?.name ?? "No borrower selected"}</div>
        {borrower && (
          <div className="font-mono text-[11px] text-slate-500">
            {borrower.borrower_id} · {borrower.loan_type} · {inr(borrower.emi_amount)}
          </div>
        )}
      </div>
      <div className="ml-auto flex flex-wrap items-center gap-1.5">
        <Badge tone={s?.context_phase === "LOAN" ? "green" : "violet"}>{s?.context_phase ?? "AUTH"}</Badge>
        <Badge tone="blue">{lang.toUpperCase()}</Badge>
        {s?.verified ? (
          <Badge tone="green">
            <ShieldCheck size={11} /> VERIFIED
          </Badge>
        ) : (
          s?.failed_auth_attempts ? <Badge tone="amber">{s.failed_auth_attempts} failed DOB</Badge> : null
        )}
        {s?.payment_link_sent && <Badge tone="green">link sent</Badge>}
        {s?.payment_link_error && <Badge tone="amber">link failed</Badge>}
        {s?.promise_to_pay_date && <Badge tone="blue">PTP {s.promise_to_pay_date}</Badge>}
        {s?.escalate_to_human && <Badge tone="amber">escalate</Badge>}
      </div>
    </div>
  );
}

/** Outcome polling state of the call that just ended (null once it is saved, or when a new call starts). */
type OutcomeStatus = { callId: string; kind: "checking" | "pending"; error: string | null };

function LiveSpansCard({
  telemetry,
  active,
  outcomeStatus = null,
  onRetryOutcome,
}: {
  telemetry: CallTelemetry;
  active: boolean;
  outcomeStatus?: OutcomeStatus | null;
  onRetryOutcome?: (callId: string) => void;
}) {
  const turns = liveTurns(telemetry);
  const o = telemetry.outcome;
  return (
    <div className="flex min-h-0 flex-col gap-3">
      {!o && outcomeStatus && outcomeStatus.callId === telemetry.callId && (
        <Card title="Outcome">
          <div className="flex flex-wrap items-center gap-2 text-[12px] text-slate-400">
            {outcomeStatus.kind === "checking" ? (
              <span>Waiting for the outcome to be saved…</span>
            ) : (
              <>
                <span>Outcome still pending</span>
                <button onClick={() => onRetryOutcome?.(outcomeStatus.callId)} className={linkBtnCls}>
                  Retry
                </button>
              </>
            )}
          </div>
          {outcomeStatus.error && <p className="mt-2 text-[12px] text-rose-300">{outcomeStatus.error}</p>}
        </Card>
      )}
      {o && (
        <Card
          title="Outcome"
          right={
            telemetry.callId && (
              <a href={`#/traces/${encodeURIComponent(telemetry.callId)}`} className="inline-flex items-center gap-1 text-[11.5px] text-lumen-300 hover:underline">
                Open trace <ExternalLink size={11} />
              </a>
            )
          }
        >
          <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
            <OutcomeBadge outcome={o.outcome_record?.outcome} />
            {o.end_reason && <Badge>{o.end_reason}</Badge>}
            {o.latency_summary && (
              <Badge>
                p50 {fmtMs(o.latency_summary.median_ms)} · p90 {fmtMs(o.latency_summary.p90_ms)}
              </Badge>
            )}
          </div>
          {o.outcome_record?.notes && <p className="mt-2 text-[12px] leading-relaxed text-slate-400">{o.outcome_record.notes}</p>}
        </Card>
      )}
      <Card title="Live turn spans" icon={<Activity size={13} />} right={<SpanLegend />} className="min-h-0">
        <div className="scroll-thin max-h-[60vh] overflow-y-auto pr-1">
          <TurnSpans turns={turns} empty={active ? "Waiting for the first turn…" : "Start a call to see per-turn latency."} />
        </div>
      </Card>
    </div>
  );
}

// ── studio ───────────────────────────────────────────────────────────────────
const OUTCOME_POLLS = 12;
const OUTCOME_POLL_MS = 1000;

export function Studio({ visible, onActiveChange }: { visible: boolean; onActiveChange?: (active: boolean) => void }) {
  const [health, setHealth] = useState<Health | null>(null);
  const [borrowers, setBorrowers] = useState<Borrower[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [editing, setEditing] = useState<Borrower | null>(null);
  const [call, setCall] = useState<Awaited<ReturnType<typeof api.startCall>> | null>(null);
  const [connecting, setConnecting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [ended, setEnded] = useState(false);
  const [telemetry, dispatch] = useReducer(telemetryReducer, undefined, emptyTelemetry);
  const lastCallId = useRef<string | null>(null);
  const pollToken = useRef(0); // bumped by every new poll / call: a superseded poll stops and never dispatches
  const [outcomeStatus, setOutcomeStatus] = useState<OutcomeStatus | null>(null);

  const today = health?.today ?? new Date().toISOString().slice(0, 10);

  const loadBorrowers = useCallback(async () => {
    const list = await api.borrowers();
    setBorrowers(list);
    setSelectedId((cur) => (cur && list.some((b) => b.borrower_id === cur) ? cur : list[0]?.borrower_id ?? null));
    return list;
  }, []);

  useEffect(() => {
    api.health().then(setHealth).catch(() => setHealth(null));
    loadBorrowers().catch((e) => setError(`API not reachable: ${errorText(e)}`));
  }, [loadBorrowers]);

  useEffect(() => onActiveChange?.(!!call), [call, onActiveChange]);

  const borrower = borrowers.find((b) => b.borrower_id === selectedId) ?? null;
  const active = !!call;

  async function startCall() {
    if (!borrower) return;
    setError(null);
    setConnecting(true);
    setEnded(false);
    try {
      const res = await api.startCall(borrower);
      lastCallId.current = res.call_id;
      pollToken.current++; // stop polling the previous call's outcome
      setOutcomeStatus(null);
      dispatch({ kind: "reset", callId: res.call_id, runtimeConfig: res.runtime_config ?? null });
      setCall(res);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setConnecting(false);
    }
  }

  /** Poll for the saved outcome of `id`. Only a 404 means "not saved yet"; any other error is shown. On expiry
   *  an explicit "pending" state with a Retry button is shown instead of giving up silently. */
  const pollOutcome = useCallback(async (id: string) => {
    const token = ++pollToken.current;
    let lastError: string | null = null;
    setOutcomeStatus({ callId: id, kind: "checking", error: null });
    for (let i = 0; i < OUTCOME_POLLS; i++) {
      try {
        const record = await api.outcome(id);
        if (token !== pollToken.current) return; // a newer call or retry took over
        dispatch({ kind: "outcome", record });
        setOutcomeStatus(null);
        return;
      } catch (e) {
        if (token !== pollToken.current) return;
        lastError = e instanceof ApiError && e.status === 404 ? null : errorText(e);
        setOutcomeStatus({ callId: id, kind: "checking", error: lastError });
        await new Promise((r) => setTimeout(r, OUTCOME_POLL_MS));
        if (token !== pollToken.current) return;
      }
    }
    setOutcomeStatus({ callId: id, kind: "pending", error: lastError });
  }, []);

  /** End/disconnect handler bound to the call id of the room it belongs to: a stale callback from an earlier
   *  call (already finished, or a different call now active) is ignored, so it can never clear the live call. */
  async function finishCall(callId: string | null) {
    if (!callId || lastCallId.current !== callId) return;
    lastCallId.current = null; // once, even if End-click and onDisconnected both fire
    setCall(null);
    setEnded(true);
    await pollOutcome(callId);
  }

  async function createBorrower() {
    const due = new Date(Date.parse(today) + 5 * 86_400_000).toISOString().slice(0, 10);
    try {
      const b = await api.createBorrower({
        name: "New Borrower",
        dob: "1990-01-01",
        loan_account_last4: "1234",
        registered_phone_last4: "5678",
        loan_type: "Personal Loan",
        emi_amount: 10000,
        due_date: due,
        days_overdue: -5,
        preferred_language: "en-IN",
        simulate_link_error: null,
      });
      await loadBorrowers();
      setSelectedId(b.borrower_id);
      setEditing(b);
    } catch (e) {
      setError(errorText(e));
    }
  }

  const center = (
    <div className="flex min-h-0 min-w-0 flex-col gap-3">
      <div className="space-y-4 rounded-2xl border border-ink-700/70 bg-ink-900/70 px-4 py-4">
        <CallHeader borrower={borrower} telemetry={telemetry} />
        <div className="flex flex-col items-center gap-3 py-1">
          {active ? <LiveVisual telemetry={telemetry} /> : <IdleVisual ended={ended} />}
          <CallControls borrower={borrower} active={active} connecting={connecting} onStart={startCall} onEnd={() => void finishCall(call?.call_id ?? null)} error={error} ready={!!health?.config?.livekit} />
        </div>
        {telemetry.transfer && <TransferBanner reason={telemetry.transfer.reason} />}
      </div>
      <Card
        title="Transcript"
        className="flex min-h-0 flex-1 flex-col"
        right={active && <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-rose-400" title="live" />}
      >
        <TranscriptView
          items={telemetry.transcript}
          liveAgent={active ? telemetry.liveAgent?.text : null}
          liveUser={active ? telemetry.liveUser : null}
          startedAt={telemetry.startedAt}
          className="h-[44vh] min-h-[260px]"
          emptyHint={active ? "Waiting for Rhea…" : "No call yet."}
        />
      </Card>
    </div>
  );

  return (
    <div className={cx(!visible && "hidden")}>
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-[280px_minmax(0,1fr)_340px]">
        <BorrowerRoster borrowers={borrowers} selectedId={selectedId} onSelect={setSelectedId} onEdit={setEditing} onCreate={createBorrower} locked={active || connecting} />
        {active && call ? (
          // display:contents keeps the centre + spans columns in the same grid
          <LiveKitRoom serverUrl={call.livekit_url} token={call.token} connect audio video={false} onDisconnected={() => void finishCall(call.call_id)} onError={(e) => setError(String(e))} className="contents">
            <RoomAudioRenderer />
            <TelemetryListener dispatch={dispatch} />
            {center}
            <LiveSpansCard telemetry={telemetry} active outcomeStatus={outcomeStatus} onRetryOutcome={pollOutcome} />
          </LiveKitRoom>
        ) : (
          <>
            {center}
            <LiveSpansCard telemetry={telemetry} active={false} outcomeStatus={outcomeStatus} onRetryOutcome={pollOutcome} />
          </>
        )}
      </div>
      <BorrowerEditor
        borrower={editing}
        today={today}
        onClose={() => setEditing(null)}
        onSave={async (b) => {
          const { borrower_id, ...rest } = b;
          await api.updateBorrower(borrower_id, { ...rest, clear_link_error: !b.simulate_link_error });
          await loadBorrowers();
        }}
        onDelete={async (id) => {
          await api.deleteBorrower(id);
          if (selectedId === id) setSelectedId(null);
          await loadBorrowers();
        }}
      />
    </div>
  );
}
