import { Check, Loader2, Lock, Play, Plus, RotateCcw, Save, Trash2, TriangleAlert, Zap } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { api, errorText } from "../api";
import type { Disposition, OutcomeConfig, OutcomeDoc, OutcomePreview, OutcomeRun } from "../types";
import { CodeEditor } from "./CodeEditor";
import { AutoTextarea } from "./ToolsView";
import { Badge, ErrorNote, JsonView, OutcomeBadge, btnCls, cx, inputCls, primaryBtnCls } from "./ui";

const ID_RE = /^[a-z][a-z0-9_]{1,47}$/;

const PTP_PRESET: Disposition = {
  id: "ptp_1_7",
  label: "PTP in 1 to 7 days",
  description: "The borrower promised to pay 1 to 7 days after the call.",
  skip_jev: true,
  include_in_jev: false,
};
const PTP_RULE = "{% elif ptp_days_away is not none and ptp_days_away >= 1 and ptp_days_away <= 7 %}\n  ptp_1_7\n";

function Box({ n, title, hint, right, children }: { n: number; title: string; hint?: ReactNode; right?: ReactNode; children: ReactNode }) {
  return (
    <section className="rounded-xl border border-ink-700 bg-ink-900 px-4 py-3.5">
      <div className="flex flex-wrap items-center gap-2">
        <span className="flex h-5 w-5 items-center justify-center rounded-full bg-ink-800 text-[11px] font-semibold text-zinc-300 ring-1 ring-ink-700">{n}</span>
        <span className="text-[13.5px] font-semibold text-zinc-100">{title}</span>
        {right && <span className="ml-auto flex flex-wrap items-center gap-1.5">{right}</span>}
      </div>
      {hint && <p className="mt-1 text-[11.5px] leading-relaxed text-zinc-500">{hint}</p>}
      <div className="mt-3">{children}</div>
    </section>
  );
}

function SaveReset({ dirty, modified, saving, flash, onSave, onReset }: { dirty: boolean; modified: boolean; saving: boolean; flash: boolean; onSave: () => void; onReset: () => void }) {
  return (
    <>
      {dirty ? <Badge tone="amber">unsaved</Badge> : modified ? <Badge>edited</Badge> : <Badge>original</Badge>}
      <button onClick={onReset} disabled={!modified} className={cx(btnCls, "py-1 text-[12px]")}>
        <RotateCcw size={12} /> Reset
      </button>
      <button onClick={onSave} disabled={!dirty || saving} className={cx(primaryBtnCls, "py-1 text-[12px]")}>
        {saving ? <Loader2 size={12} className="animate-spin" /> : flash ? <Check size={12} /> : <Save size={12} />}
        {flash ? "Saved" : "Save"}
      </button>
    </>
  );
}

function Toggle({ checked, onChange, label, title }: { checked: boolean; onChange: (v: boolean) => void; label: string; title: string }) {
  return (
    <label className="flex cursor-pointer select-none items-center gap-2 text-[12px] text-zinc-300" title={title}>
      <button
        type="button"
        role="switch"
        aria-checked={checked}
        onClick={() => onChange(!checked)}
        className={cx("relative h-[18px] w-8 shrink-0 rounded-full transition-colors", checked ? "bg-sky-500" : "bg-ink-700")}
      >
        <span className={cx("absolute top-[2px] h-[14px] w-[14px] rounded-full bg-white transition-all", checked ? "left-[16px]" : "left-[2px]")} />
      </button>
      {label}
    </label>
  );
}

const fmtFact = (v: unknown) => (v === null || v === undefined || v === "" ? "empty" : typeof v === "string" ? v : JSON.stringify(v));

/** Dispositions tab: the outcome catalog, the Python/Jinja rules that settle a call
 *  without Jev, the Jev fallback prompts, and a live test on a stored call. */
export function DispositionsView() {
  const [doc, setDoc] = useState<OutcomeDoc | null>(null);
  const [rules, setRules] = useState("");
  const [cfg, setCfg] = useState<OutcomeConfig | null>(null);
  const [callId, setCallId] = useState("");
  const [preview, setPreview] = useState<OutcomePreview | null>(null);
  const [run, setRun] = useState<OutcomeRun | null>(null);
  const [running, setRunning] = useState(false);
  const [saving, setSaving] = useState<null | "rules" | "config">(null);
  const [flash, setFlash] = useState<null | "rules" | "config">(null);
  const [error, setError] = useState<string | null>(null);
  const [warnings, setWarnings] = useState<string[]>([]);
  const taRef = useRef<HTMLTextAreaElement>(null);

  const apply = (d: OutcomeDoc) => {
    setDoc((cur) => ({ ...d, calls: d.calls ?? cur?.calls }));
    setRules(d.rules.content);
    setCfg(d.config);
  };
  useEffect(() => {
    api
      .outcomeConfig()
      .then((d) => {
        apply(d);
        setCallId(d.calls?.[0]?.call_id ?? "");
      })
      .catch((e) => setError(errorText(e)));
  }, []);

  const rulesDirty = !!doc && rules !== doc.rules.content;
  const cfgDirty = !!doc && !!cfg && JSON.stringify(cfg) !== JSON.stringify(doc.config);
  const anyDirty = rulesDirty || cfgDirty;
  useEffect(() => {
    if (!anyDirty) return;
    const h = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", h);
    return () => window.removeEventListener("beforeunload", h);
  }, [anyDirty]);

  // live preview for the chosen call (unsaved edits included)
  const key = JSON.stringify([callId, rules, cfg]);
  useEffect(() => {
    if (!callId || !doc) return;
    setRun(null);
    const ctrl = new AbortController();
    const t = setTimeout(async () => {
      try {
        setPreview(await api.previewOutcome({ call_id: callId, rules, config: cfg ?? undefined }, ctrl.signal));
      } catch (e) {
        if ((e as Error)?.name !== "AbortError") setError(errorText(e));
      }
    }, 300);
    return () => {
      clearTimeout(t);
      ctrl.abort();
    };
  }, [key]); // eslint-disable-line react-hooks/exhaustive-deps

  const insert = (snippet: string) => {
    const ta = taRef.current;
    if (!ta) return setRules((r) => r + snippet);
    const s = ta.selectionStart ?? rules.length;
    const e = ta.selectionEnd ?? s;
    setRules(rules.slice(0, s) + snippet + rules.slice(e));
    requestAnimationFrame(() => {
      ta.focus();
      ta.selectionStart = ta.selectionEnd = s + snippet.length;
    });
  };

  const flashFor = (what: "rules" | "config") => {
    setFlash(what);
    setTimeout(() => setFlash(null), 1500);
  };
  const saveRules = async () => {
    if (!rulesDirty || saving) return;
    setSaving("rules");
    try {
      const res = await api.saveOutcomeRules(rules);
      apply(res);
      setWarnings(res.warnings ?? []);
      setError(null);
      flashFor("rules");
    } catch (e) {
      setError(errorText(e));
    } finally {
      setSaving(null);
    }
  };
  const saveCfg = async () => {
    if (!cfgDirty || !cfg || saving) return;
    setSaving("config");
    try {
      apply(await api.saveOutcomeConfig(cfg));
      setError(null);
      flashFor("config");
    } catch (e) {
      setError(errorText(e));
    } finally {
      setSaving(null);
    }
  };
  const reset = async (what: "rules" | "config") => {
    if (!confirm(`Reset the ${what === "rules" ? "rules" : "dispositions and Jev prompts"} to the original?`)) return;
    try {
      apply(what === "rules" ? await api.resetOutcomeRules() : await api.resetOutcomeConfig());
      setWarnings([]);
    } catch (e) {
      setError(errorText(e));
    }
  };
  const tryRun = async () => {
    if (!callId) return;
    setRunning(true);
    try {
      setRun(await api.runOutcome({ call_id: callId, rules, config: cfg ?? undefined }));
      setError(null);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setRunning(false);
    }
  };

  if (!doc || !cfg) return error ? <ErrorNote>{error}</ErrorNote> : <p className="py-6 text-center text-[12.5px] text-zinc-500">Loading…</p>;

  const builtin = new Set(doc.builtin_ids);
  const ids = cfg.dispositions.map((d) => d.id);
  const setDisp = (i: number, patch: Partial<Disposition>) =>
    setCfg({ ...cfg, dispositions: cfg.dispositions.map((d, j) => (j === i ? { ...d, ...patch } : d)) });
  const removeDisp = (i: number) => setCfg({ ...cfg, dispositions: cfg.dispositions.filter((_, j) => j !== i) });
  const addDisp = () => {
    let n = 1;
    while (ids.includes(`custom_${n}`)) n++;
    setCfg({ ...cfg, dispositions: [...cfg.dispositions, { id: `custom_${n}`, label: "", description: "", skip_jev: true, include_in_jev: false }] });
  };
  const addPtpPreset = () => {
    if (!ids.includes(PTP_PRESET.id)) setCfg({ ...cfg, dispositions: [...cfg.dispositions, PTP_PRESET] });
    if (!rules.includes("ptp_1_7")) {
      const anchor = rules.indexOf("{% elif promise_to_pay_date %}");
      if (anchor >= 0) setRules(rules.slice(0, anchor) + PTP_RULE + rules.slice(anchor));
      else insert(PTP_RULE);
    }
  };
  const idIssue = (d: Disposition, i: number) =>
    !ID_RE.test(d.id) ? "lowercase letters, digits and _, starting with a letter" : ids.indexOf(d.id) !== i ? "used twice" : d.include_in_jev && !d.description.trim() ? "offered to Jev, so it needs a description" : null;
  const matched = preview?.rule.outcome ? cfg.dispositions.find((d) => d.id === preview.rule.outcome) : undefined;

  return (
    <div className="grid min-h-0 grid-cols-1 gap-4 xl:grid-cols-[minmax(0,1fr)_420px]">
      <div className="min-w-0 space-y-4">
        <div>
          <h1 className="text-[16px] font-semibold text-zinc-100">Dispositions</h1>
          <p className="mt-1 max-w-3xl text-[12px] leading-relaxed text-zinc-500">
            How every call's outcome is decided after it ends. The <span className="text-zinc-300">Python rules</span> run first. If they name a disposition with{" "}
            <span className="text-zinc-300">Skip Jev</span> on, that is the outcome and Jev is not called at all. Otherwise Jev answers the fallback prompts. A call that ends with{" "}
            <span className="font-mono text-zinc-400">&lt;TRANSFER&gt;</span> is always escalated.
          </p>
        </div>
        {error && <ErrorNote>{error}</ErrorNote>}
        {warnings.map((w) => (
          <p key={w} className="flex items-start gap-1.5 text-[11.5px] text-amber-200">
            <TriangleAlert size={12} className="mt-0.5 shrink-0" /> {w}
          </p>
        ))}

        <Box
          n={1}
          title="Dispositions catalog"
          hint={
            <>
              Built-in dispositions (<Lock size={10} className="inline" />) can be edited but not deleted. A Python-only bucket, for example a promise to pay within 1 to 7 days, has Skip Jev on and
              Include in Jev off, plus a rule in section 2 such as{" "}
              <span className="font-mono text-zinc-400">ptp_days_away &gt;= 1 and ptp_days_away &lt;= 7</span>.
            </>
          }
          right={<SaveReset dirty={cfgDirty} modified={doc.config_modified} saving={saving === "config"} flash={flash === "config"} onSave={saveCfg} onReset={() => reset("config")} />}
        >
          <div className="divide-y divide-ink-800 rounded-lg border border-ink-700">
            {cfg.dispositions.map((d, i) => {
              // built-in rows never change id, so a saved built-in at this index stays locked
              const locked = builtin.has(d.id) && doc.config.dispositions[i]?.id === d.id;
              const issue = idIssue(d, i);
              return (
                <div key={i} className="grid grid-cols-1 gap-2 px-3 py-2.5 lg:grid-cols-[210px_minmax(0,1fr)] lg:gap-4">
                  <div className="space-y-1.5">
                    <div className="flex items-center gap-1.5">
                      {locked ? (
                        <span className="flex min-w-0 items-center gap-1.5" title="Built-in id">
                          <Lock size={11} className="shrink-0 text-zinc-500" />
                          <OutcomeBadge outcome={d.id} />
                        </span>
                      ) : (
                        <>
                          <input
                            value={d.id}
                            onChange={(e) => setDisp(i, { id: e.target.value.trim() })}
                            className={cx(inputCls, "py-1 font-mono text-[12px]", issue?.startsWith("lowercase") || issue === "used twice" ? "ring-rose-500/60" : "")}
                            placeholder="disposition_id"
                            aria-label="Disposition id"
                          />
                          <button onClick={() => removeDisp(i)} className={cx(btnCls, "px-1.5 py-1")} title="Delete this disposition">
                            <Trash2 size={12} />
                          </button>
                        </>
                      )}
                    </div>
                    <input value={d.label} onChange={(e) => setDisp(i, { label: e.target.value })} className={cx(inputCls, "py-1 text-[12px]")} placeholder="Label" aria-label="Label" />
                    {issue && <p className="text-[11px] text-rose-300">{issue}</p>}
                  </div>
                  <div className="min-w-0 space-y-2">
                    <AutoTextarea value={d.description} onChange={(v) => setDisp(i, { description: v })} onFocus={() => {}} />
                    <div className="flex flex-wrap gap-x-5 gap-y-1.5">
                      <Toggle
                        checked={d.skip_jev}
                        onChange={(v) => setDisp(i, { skip_jev: v })}
                        label="Skip Jev when matched by Python rule"
                        title="If a rule in section 2 renders this id, Jev is not called at all (no outcome or escalation request)"
                      />
                      <Toggle
                        checked={d.include_in_jev}
                        onChange={(v) => setDisp(i, { include_in_jev: v })}
                        label="Include in Jev choices"
                        title="Offered to Jev as one of the outcomes when the rules decide nothing"
                      />
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
          <div className="mt-2.5 flex flex-wrap gap-2">
            <button onClick={addDisp} className={cx(btnCls, "py-1 text-[12px]")}>
              <Plus size={12} /> Add Disposition
            </button>
            <button onClick={addPtpPreset} className={cx(btnCls, "py-1 text-[12px]")} title="Adds the ptp_1_7 disposition and its rule (save both sections)">
              <Zap size={12} /> Example: PTP in 1 to 7 days
            </button>
          </div>
        </Box>

        <Box
          n={2}
          title="Deterministic rules (Python / Jinja)"
          hint="Jinja over the call's facts. Render ONE disposition id to decide the outcome, or nothing to let Jev decide. Click a fact or an id to insert it at the caret."
          right={<SaveReset dirty={rulesDirty} modified={doc.rules.modified} saving={saving === "rules"} flash={flash === "rules"} onSave={saveRules} onReset={() => reset("rules")} />}
        >
          <div style={{ height: Math.min(420, Math.max(180, rules.split("\n").length * 19.2 + 40)) }}>
            <CodeEditor value={rules} onChange={setRules} onSave={saveRules} taRef={taRef} className="h-full" />
          </div>
          <div className="mt-2.5 text-[11.5px] text-zinc-500">Facts</div>
          <div className="mt-1 flex flex-wrap gap-1.5">
            {doc.facts.map((f) => (
              <button
                key={f.name}
                onClick={() => insert(f.name)}
                title={f.description}
                className={cx(
                  "rounded-md bg-ink-850 px-2 py-0.5 font-mono text-[11px] ring-1 hover:bg-ink-800",
                  f.name.startsWith("ptp_") ? "ring-sky-700/70" : "ring-ink-700",
                )}
              >
                <span className="text-zinc-300">{f.name}</span>
                {preview && <span className="text-zinc-500"> = {fmtFact(preview.facts[f.name])}</span>}
              </button>
            ))}
          </div>
          <div className="mt-2.5 text-[11.5px] text-zinc-500">Disposition ids</div>
          <div className="mt-1 flex flex-wrap gap-1">
            {ids.map((o) => (
              <button key={o} onClick={() => insert(o)} className="rounded px-1.5 py-0.5 font-mono text-[11px] text-zinc-300 ring-1 ring-ink-700 hover:bg-ink-800">
                {o}
              </button>
            ))}
          </div>
        </Box>

        <Box
          n={3}
          title="Jev fallback prompts"
          hint="Used only when the rules do not settle a Skip Jev disposition. The outcome question is asked only when the rules render nothing; the escalation question whenever Jev runs. Saved with section 1."
          right={<SaveReset dirty={cfgDirty} modified={doc.config_modified} saving={saving === "config"} flash={flash === "config"} onSave={saveCfg} onReset={() => reset("config")} />}
        >
          <div className="mb-1 text-[12px] font-medium text-zinc-300">Outcome question</div>
          <AutoTextarea value={cfg.outcome_instructions} onChange={(v) => setCfg({ ...cfg, outcome_instructions: v })} onFocus={() => {}} />
          <p className="mt-1 text-[11px] text-zinc-500">
            Jev chooses among: {cfg.dispositions.filter((d) => d.include_in_jev).map((d) => d.id).join(", ") || "nothing (turn Include in Jev on for at least one)"}
          </p>
          <div className="mb-1 mt-3 text-[12px] font-medium text-zinc-300">Escalation question</div>
          <AutoTextarea value={cfg.escalation_instructions} onChange={(v) => setCfg({ ...cfg, escalation_instructions: v })} onFocus={() => {}} />
          <div className="mt-3 flex items-center gap-2 text-[12px] text-zinc-300">
            Escalate at or above
            <input
              type="number"
              min={0}
              max={1}
              step={0.05}
              value={cfg.escalation_threshold}
              onChange={(e) => setCfg({ ...cfg, escalation_threshold: Number(e.target.value) })}
              className={cx(inputCls, "w-24 py-1 text-[12px]")}
            />
          </div>
        </Box>
      </div>

      <div className="min-w-0 xl:sticky xl:top-0 xl:max-h-[calc(100vh-110px)] xl:overflow-y-auto scroll-thin">
        <Box n={4} title="Test on a stored call" hint="Your unsaved edits, applied to a past call. No model call until you press Run.">
          {(doc.calls ?? []).length === 0 ? (
            <p className="text-[12px] text-zinc-500">No stored calls yet. Make a call in Studio first.</p>
          ) : (
            <select value={callId} onChange={(e) => setCallId(e.target.value)} className={cx(inputCls, "py-1 text-[12px]")}>
              {(doc.calls ?? []).map((c) => (
                <option key={c.call_id} value={c.call_id}>
                  {new Date((c.timestamp ?? 0) * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })} · {c.borrower_name} · {c.outcome}
                </option>
              ))}
            </select>
          )}

          {preview && (
            <div className="mt-3 space-y-3">
              <div
                className={cx(
                  "flex items-center gap-2 rounded-lg px-3 py-2 text-[12.5px] font-medium ring-1",
                  preview.will_call_jev ? "bg-sky-500/10 text-sky-200 ring-sky-500/30" : "bg-emerald-500/10 text-emerald-200 ring-emerald-500/30",
                )}
              >
                {preview.will_call_jev ? (
                  <>
                    <Play size={13} /> Will call Jev
                  </>
                ) : (
                  <>
                    <Zap size={13} /> Python rule matched — Jev skipped (0 ms)
                  </>
                )}
              </div>
              <div className="flex flex-wrap items-center gap-2 text-[12px]">
                <span className="text-zinc-400">Rule result:</span>
                {preview.rule.outcome ? (
                  <>
                    <OutcomeBadge outcome={preview.rule.outcome} />
                    {matched?.label && <span className="text-zinc-500">{matched.label}</span>}
                  </>
                ) : (
                  <span className="text-zinc-300">nothing, so Jev decides the outcome</span>
                )}
              </div>
              {preview.skip_reason && <p className="text-[11.5px] text-zinc-500">{preview.skip_reason}</p>}
              {preview.rule.error && <ErrorNote>{preview.rule.error}</ErrorNote>}
              {preview.config_error && <ErrorNote>{preview.config_error}</ErrorNote>}

              <div className="rounded-lg border border-ink-700">
                {Object.entries(preview.facts).map(([k, v]) => (
                  <div key={k} className={cx("flex items-baseline justify-between gap-3 px-2.5 py-1 font-mono text-[11.5px]", k.startsWith("ptp_") && "bg-sky-500/5")}>
                    <span className="text-zinc-400">{k}</span>
                    <span className="truncate text-right text-zinc-200">{fmtFact(v)}</span>
                  </div>
                ))}
              </div>

              <div className="flex flex-wrap items-center gap-1.5 text-[12px] text-zinc-400">
                Saved outcome <OutcomeBadge outcome={preview.stored.outcome ?? undefined} />
                <span className="text-zinc-500">
                  ({preview.stored.source}
                  {preview.stored.jev_skipped ? ", Jev skipped" : ""})
                </span>
              </div>

              <button onClick={tryRun} disabled={!callId || running} className={cx(btnCls, "py-1 text-[12px]")} title="Run these (unsaved) settings on this call. Jev is called only if the pill above says so.">
                {running ? <Loader2 size={12} className="animate-spin" /> : <Play size={12} />} Run {preview.will_call_jev ? "with Jev" : "(no Jev call)"}
              </button>
              {run && (
                <div className="flex flex-wrap items-center gap-2 rounded-lg bg-ink-850/60 px-3 py-2 text-[12px] ring-1 ring-ink-700">
                  <OutcomeBadge outcome={run.outcome ?? undefined} />
                  <span className="text-zinc-500">
                    ({run.source}
                    {run.confidence != null ? ` ${run.confidence.toFixed(2)}` : ""}
                    {run.latency_ms != null ? `, ${run.latency_ms} ms` : ""})
                  </span>
                  {run.escalation_p != null && <span className="text-zinc-400">escalation P {run.escalation_p.toFixed(2)}</span>}
                  {run.escalate_to_human ? <Badge tone="amber">escalated</Badge> : <Badge>not escalated</Badge>}
                </div>
              )}

              {preview.jev_request && (
                <div>
                  <div className="mb-1 text-[11.5px] text-zinc-500">Sent to Jev for this call</div>
                  <JsonView data={preview.jev_request} className="max-h-72" />
                </div>
              )}
            </div>
          )}
        </Box>
      </div>
    </div>
  );
}
