import { Check, Loader2, Play, RotateCcw, Save } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api, errorText } from "../api";
import type { OutcomeConfig, OutcomeDoc, OutcomePreview, OutcomeRun } from "../types";
import { CodeEditor, lineOf } from "./CodeEditor";
import { Reference } from "./PromptView";
import { Badge, Card, ErrorNote, Segmented, btnCls, cx, inputCls, primaryBtnCls } from "./ui";

const LOGIC: [string, string][] = [
  ["{% if  %}\n  \n{% endif %}", "if / endif"],
  ["{% if  %}\n  \n{% elif  %}\n  \n{% else %}\n  \n{% endif %}", "if / elif / else"],
  ["{# comment #}", "comment"],
];

const fmt = (c: OutcomeConfig) => JSON.stringify(c, null, 2);
const fmtFact = (v: unknown) => (v === null || v === undefined || v === "" ? "empty" : typeof v === "string" ? v : JSON.stringify(v));

/** Parse the else-JSON; on a syntax error return the message with a line number. */
function parseConfig(text: string): { cfg: OutcomeConfig | null; error: string | null } {
  try {
    return { cfg: JSON.parse(text) as OutcomeConfig, error: null };
  } catch (e) {
    const msg = (e as Error).message;
    const pos = /position (\d+)/.exec(msg);
    const line = /line (\d+)/.exec(msg)?.[1] ?? (pos ? String(text.slice(0, Number(pos[1])).split("\n").length) : null);
    return { cfg: null, error: `JSON ${line ? `line ${line}: ` : ""}${msg}` };
  }
}

function Strip({ items, tone }: { items: string[]; tone: "error" | "warn" }) {
  if (!items.length) return null;
  return (
    <div className={cx("mt-1.5 space-y-0.5 rounded-md px-2.5 py-1.5 font-mono text-[11.5px]", tone === "error" ? "bg-rose-500/10 text-rose-200" : "bg-amber-500/10 text-amber-200")}>
      {items.map((m) => (
        <div key={m}>{m}</div>
      ))}
    </div>
  );
}

/** Dispositions: `if / elif` rules (rules.j2) run first and skip Jev when they name an id;
 *  otherwise the flat `else` JSON (config.json) runs in Jev. */
export function DispositionsView() {
  const [doc, setDoc] = useState<OutcomeDoc | null>(null);
  const [rules, setRules] = useState("");
  const [cfgText, setCfgText] = useState("");
  const [side, setSide] = useState<"ref" | "test">("ref");
  const [callId, setCallId] = useState("");
  const [preview, setPreview] = useState<OutcomePreview | null>(null);
  const [run, setRun] = useState<OutcomeRun | null>(null);
  const [running, setRunning] = useState(false);
  const [saving, setSaving] = useState(false);
  const [flash, setFlash] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const taRef = useRef<HTMLTextAreaElement>(null);

  const apply = (d: OutcomeDoc) => {
    setDoc((cur) => ({ ...d, calls: d.calls ?? cur?.calls }));
    setRules(d.rules.content);
    setCfgText(fmt(d.config));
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

  const parsed = parseConfig(cfgText);
  const rulesDirty = !!doc && rules !== doc.rules.content;
  const cfgDirty = !!doc && (parsed.cfg ? JSON.stringify(parsed.cfg) !== JSON.stringify(doc.config) : cfgText !== fmt(doc.config));
  const dirty = rulesDirty || cfgDirty;
  const modified = !!doc && (doc.rules.modified || doc.config_modified);

  useEffect(() => {
    if (!dirty) return;
    const h = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", h);
    return () => window.removeEventListener("beforeunload", h);
  }, [dirty]);

  // live preview on the chosen call: unsaved rules + the else-JSON (when it parses)
  const key = JSON.stringify([callId, rules, parsed.cfg]);
  useEffect(() => {
    if (!callId || !doc) return;
    setRun(null);
    const ctrl = new AbortController();
    const t = setTimeout(async () => {
      try {
        setPreview(await api.previewOutcome({ call_id: callId, rules, config: parsed.cfg ?? undefined }, ctrl.signal));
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

  const save = async () => {
    if (!dirty || saving) return;
    if (cfgDirty && !parsed.cfg) return setError(parsed.error);
    setSaving(true);
    try {
      let d: OutcomeDoc | null = null;
      if (rulesDirty) d = await api.saveOutcomeRules(rules);
      if (cfgDirty && parsed.cfg) d = await api.saveOutcomeConfig(parsed.cfg);
      if (d) apply(d);
      setError(null);
      setFlash(true);
      setTimeout(() => setFlash(false), 1500);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setSaving(false);
    }
  };
  const reset = async () => {
    if (!confirm("Reset rules.j2 and config.json to the shipped defaults?")) return;
    try {
      await api.resetOutcomeRules();
      apply(await api.resetOutcomeConfig());
      setError(null);
    } catch (e) {
      setError(errorText(e));
    }
  };
  const runJev = async () => {
    if (!callId) return;
    setRunning(true);
    try {
      setRun(await api.runOutcome({ call_id: callId, rules, config: parsed.cfg ?? undefined }));
      setError(null);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setRunning(false);
    }
  };

  const rulesErrors = [preview?.rule.error].filter((x): x is string => !!x);
  const cfgErrors = [parsed.error, parsed.cfg ? preview?.config_error : null].filter((x): x is string => !!x);
  const label = "text-[10.5px] font-medium uppercase tracking-[0.1em] text-zinc-500";

  return (
    <div className="grid grid-cols-1 gap-4 xl:h-full xl:grid-cols-[minmax(0,1fr)_340px]">
      <Card className="flex min-h-0 min-w-0 flex-col" bodyClassName="flex min-h-0 flex-1 flex-col">
        <div className="flex flex-wrap items-center gap-2 pt-3.5">
          <span className="font-mono text-[13px] text-zinc-200">Dispositions</span>
          {doc && (dirty ? <Badge tone="amber">unsaved</Badge> : modified ? <Badge>edited</Badge> : <Badge>original</Badge>)}
          <div className="ml-auto flex flex-wrap gap-1.5">
            <button onClick={reset} disabled={!modified} className={btnCls} title="Restore the shipped rules.j2 and config.json">
              <RotateCcw size={13} /> Reset
            </button>
            <button onClick={save} disabled={!dirty || saving || (cfgDirty && !parsed.cfg)} className={primaryBtnCls}>
              {saving ? <Loader2 size={13} className="animate-spin" /> : flash ? <Check size={13} /> : <Save size={13} />}
              {flash ? "Saved" : "Save"}
            </button>
          </div>
        </div>
        <p className="mt-1 text-[12px] text-zinc-500">Rules run first and skip Jev when matched; otherwise the JSON config below runs in Jev.</p>
        {error && (
          <div className="mt-2">
            <ErrorNote>{error}</ErrorNote>
          </div>
        )}

        <div className="mt-3 flex min-h-[260px] flex-1 flex-col xl:min-h-0">
          <div className="mb-1 flex items-baseline gap-2">
            <span className="font-mono text-[12px] text-zinc-300">if / elif</span>
            <span className="text-[11.5px] text-zinc-500">Rules (rules.j2): render one snake_case id to set the outcome; append +jev to still run the escalation check</span>
          </div>
          <CodeEditor value={rules} onChange={setRules} onSave={save} taRef={taRef} errorLine={lineOf(rulesErrors[0])} className="min-h-0 flex-1" />
          <Strip items={rulesErrors} tone="error" />
          <Strip items={preview?.rules_warnings ?? []} tone="warn" />
        </div>

        <div className="mt-4 flex min-h-[260px] flex-1 flex-col xl:min-h-0">
          <div className="mb-1 flex items-baseline gap-2">
            <span className="font-mono text-[12px] text-zinc-300">else</span>
            <span className="text-[11.5px] text-zinc-500">Jev (config.json): outcome id → when to pick it; escalation_prompt "" turns the escalation check off</span>
          </div>
          <CodeEditor value={cfgText} onChange={setCfgText} onSave={save} errorLine={lineOf(parsed.error)} className="min-h-0 flex-1" />
          <Strip items={cfgErrors} tone="error" />
        </div>
      </Card>

      <Card className="flex min-h-0 min-w-0 flex-col" bodyClassName="scroll-thin min-h-0 flex-1 overflow-y-auto">
        <div className="pt-3.5">
          <Segmented<"ref" | "test">
            value={side}
            onChange={setSide}
            options={[
              ["ref", "Reference"],
              ["test", "Test"],
            ]}
          />
        </div>
        <div className="mt-3">
          {side === "ref" ? (
            doc ? (
              <Reference doc={{ variables: [], helpers: [] }} onInsert={insert} extras={doc.facts} extrasLabel="Facts" snippets={LOGIC} />
            ) : (
              <p className="text-[12px] text-zinc-500">Loading…</p>
            )
          ) : (
            <div className="space-y-3">
              {(doc?.calls ?? []).length === 0 ? (
                <p className="text-[12px] text-zinc-500">No stored calls yet.</p>
              ) : (
                <select value={callId} onChange={(e) => setCallId(e.target.value)} className={cx(inputCls, "py-1 text-[12px]")} aria-label="Stored call">
                  {(doc?.calls ?? []).map((c) => (
                    <option key={c.call_id} value={c.call_id}>
                      {new Date((c.timestamp ?? 0) * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })} · {c.borrower_name} · {c.outcome}
                    </option>
                  ))}
                </select>
              )}
              {preview && (
                <>
                  <div className="font-mono text-[12px] text-zinc-200">
                    {preview.rule.outcome
                      ? `rule -> ${preview.rule.outcome} (${preview.will_call_jev ? "Jev escalation check runs" : "Jev skipped"})`
                      : "else -> Jev will run"}
                  </div>
                  <div>
                    <div className={cx(label, "mb-1")}>Facts</div>
                    <div className="divide-y divide-ink-800 rounded-md border border-ink-700">
                      {Object.entries(preview.facts).map(([k, v]) => (
                        <div key={k} className="flex items-baseline justify-between gap-3 px-2 py-1 font-mono text-[11.5px]">
                          <span className="text-zinc-500">{k}</span>
                          <span className="truncate text-right text-zinc-200">{fmtFact(v)}</span>
                        </div>
                      ))}
                    </div>
                  </div>
                  <div className="text-[11.5px] text-zinc-500">
                    saved: <span className="font-mono text-zinc-300">{preview.stored.outcome ?? "none"}</span> ({preview.stored.source}
                    {preview.stored.jev_skipped ? ", Jev skipped" : ""})
                  </div>
                  <button onClick={runJev} disabled={!callId || running} className={cx(btnCls, "py-1 text-[12px]")} title="Run the unsaved rules and config on this call (Jev only if the line above says so)">
                    {running ? <Loader2 size={12} className="animate-spin" /> : <Play size={12} />} Run Jev
                  </button>
                  {run && (
                    <div className="font-mono text-[11.5px] text-zinc-300">
                      {run.outcome ?? "no outcome"} · {run.source}
                      {run.confidence != null ? ` ${run.confidence.toFixed(2)}` : ""}
                      {run.escalation_p != null ? ` · escalation ${run.escalation_p.toFixed(2)}` : ""}
                      {run.escalate_to_human ? " · escalated" : ""}
                      {run.latency_ms != null ? ` · ${run.latency_ms} ms` : ""}
                    </div>
                  )}
                </>
              )}
            </div>
          )}
        </div>
      </Card>
    </div>
  );
}
