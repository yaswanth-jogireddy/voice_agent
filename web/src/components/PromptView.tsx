import { Check, Loader2, Lock, RotateCcw, Save, TriangleAlert, WrapText, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type MutableRefObject } from "react";
import { ApiError, api, errorText } from "../api";
import { useAppConfig } from "../appConfig";
import type { Borrower, FirstMessageDoc, FirstMessagePreview, Lang, PromptDoc, PromptHelper, PromptPreviewResponse, PromptVariable, SilenceDoc, SilencePreview } from "../types";
import { CodeEditor, lineOf } from "./CodeEditor";
import { usePlayground } from "./Playground";
import { Badge, Card, EmptyState, ErrorNote, Segmented, btnCls, cx, hasDevanagari, inputCls, linkBtnCls, primaryBtnCls } from "./ui";

type Tab = "template" | "AUTH" | "LOAN" | "first" | "silence";
type InsertRef = MutableRefObject<((snippet: string) => void) | null>;

const SILENCE_VARS: RefItem[] = [
  { name: "silent_seconds", description: "Seconds of silence before the check-in (Engine & Voice Config)" },
  { name: "hangup_seconds", description: "Further seconds of silence before the goodbye" },
  { name: "max_call_minutes", description: "Maximum call length in minutes" },
  { name: "max_user_turns", description: "Caller turns before the call wraps up" },
];

/** Insert at the caret of a textarea (or append), keeping the caret after the snippet. */
function insertAt(ta: HTMLTextAreaElement | null, value: string, snippet: string, apply: (v: string) => void) {
  if (!ta) return apply(value + snippet);
  const s = ta.selectionStart ?? value.length;
  const e = ta.selectionEnd ?? s;
  apply(value.slice(0, s) + snippet + value.slice(e));
  requestAnimationFrame(() => {
    ta.focus();
    ta.selectionStart = ta.selectionEnd = s + snippet.length;
  });
}

const PROMPT_SNIPPETS: [string, string][] = [
  ['{% if context_phase == "LOAN" %}\n\n{% endif %}', "if / endif"],
  ["{% if days_overdue > 15 %}\n\n{% elif days_overdue > 0 %}\n\n{% else %}\n\n{% endif %}", "if / elif / else"],
  ["{% for d in calendar %}{{ d.weekday }} {{ d.iso }}{% endfor %}", "for loop"],
  ["{# note to self — not sent to the model #}", "comment"],
];

type RefItem = { name: string; description: string };

/** Every variable and helper a template can use — click to insert at the cursor. */
export function Reference({
  doc,
  onInsert,
  extras,
  extrasLabel = "This response only",
  snippets = PROMPT_SNIPPETS,
}: {
  doc: { variables: PromptVariable[]; helpers: PromptHelper[] };
  onInsert: (snippet: string) => void;
  extras?: RefItem[];
  extrasLabel?: string;
  snippets?: [string, string][];
}) {
  const groups: [string, RefItem[]][] = [
    ...(extras?.length ? ([[extrasLabel, extras]] as [string, RefItem[]][]) : []),
    ["Always available", doc.variables.filter((v) => v.phase === "both")],
    ["LOAN phase only (empty before verification)", doc.variables.filter((v) => v.phase === "LOAN")],
  ];
  const item = "w-full rounded-md px-2 py-1.5 text-left hover:bg-ink-800";
  return (
    <div className="space-y-4">
      {groups.map(([label, vars]) =>
        vars.length ? (
          <div key={label}>
            <div className="mb-1 text-[10.5px] font-medium uppercase tracking-[0.1em] text-zinc-500">{label}</div>
            {vars.map((v) => (
              <button key={v.name} onClick={() => onInsert(`{{ ${v.name} }}`)} className={item}>
                <div className="font-mono text-[12px] text-zinc-200">{`{{ ${v.name} }}`}</div>
                <div className="text-[11.5px] text-zinc-500">{v.description}</div>
              </button>
            ))}
          </div>
        ) : null,
      )}
      <div className={cx(!doc.helpers.length && "hidden")}>
        <div className="mb-1 text-[10.5px] font-medium uppercase tracking-[0.1em] text-zinc-500">Functions</div>
        {doc.helpers.map((h) => (
          <button key={h.signature} onClick={() => onInsert(`{{ ${h.signature} }}`)} className={item}>
            <div className="font-mono text-[12px] text-zinc-200">{h.signature}</div>
            <div className="text-[11.5px] text-zinc-500">{h.description}</div>
          </button>
        ))}
        <p className="mt-1 px-2 text-[11.5px] leading-relaxed text-zinc-500">
          Also usable as filters: <span className="font-mono text-zinc-400">{"{{ emi_amount | spell_number(language_code) }}"}</span>
        </p>
      </div>
      <div>
        <div className="mb-1 text-[10.5px] font-medium uppercase tracking-[0.1em] text-zinc-500">Logic</div>
        {snippets.map(([snippet, label]) => (
          <button key={label} onClick={() => onInsert(snippet)} className={item}>
            <div className="font-mono text-[12px] text-zinc-200">{label}</div>
          </button>
        ))}
      </div>
    </div>
  );
}

/** The first message: the opening line per language (first_message.j2), with a live preview. */
function FirstMessagePanel({ borrowerId, insertRef }: { borrowerId: string; insertRef: InsertRef }) {
  const [doc, setDoc] = useState<FirstMessageDoc | null>(null);
  const [content, setContent] = useState("");
  const [saving, setSaving] = useState(false);
  const [flash, setFlash] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [warnings, setWarnings] = useState<string[]>([]);
  const [preview, setPreview] = useState<FirstMessagePreview | null>(null);
  const taRef = useRef<HTMLTextAreaElement>(null);
  insertRef.current = (snippet) => insertAt(taRef.current, content, snippet, setContent);

  useEffect(() => {
    api
      .firstMessage()
      .then((d) => {
        setDoc(d);
        setContent(d.content);
      })
      .catch((e) => setError(errorText(e)));
  }, []);

  useEffect(() => {
    if (!doc) return;
    const ctrl = new AbortController();
    const t = setTimeout(async () => {
      try {
        setPreview(await api.previewFirstMessage({ content, borrower_id: borrowerId || undefined }, ctrl.signal));
      } catch (e) {
        if ((e as Error)?.name !== "AbortError") setError(errorText(e));
      }
    }, 250);
    return () => {
      clearTimeout(t);
      ctrl.abort();
    };
  }, [content, borrowerId, doc]);

  const dirty = !!doc && content !== doc.content;
  const save = async () => {
    if (!dirty || saving) return;
    setSaving(true);
    try {
      const res = await api.saveFirstMessage(content);
      setDoc(res);
      setWarnings(res.warnings ?? []);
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
    if (!doc?.modified || !confirm("Reset the first message to the original?")) return;
    try {
      const res = await api.resetFirstMessage();
      setDoc(res);
      setContent(res.content);
      setWarnings([]);
    } catch (e) {
      setError(errorText(e));
    }
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono text-[12.5px] text-zinc-300">first_message.j2</span>
        {dirty ? <Badge tone="amber">unsaved</Badge> : doc?.modified ? <Badge>edited</Badge> : doc ? <Badge>original</Badge> : null}
        <span className="text-[11.5px] text-zinc-500">The first thing the caller hears. Only the variables available before verification.</span>
        <div className="ml-auto flex gap-1.5">
          <button onClick={reset} disabled={!doc?.modified} className={btnCls}>
            <RotateCcw size={13} /> Reset
          </button>
          <button onClick={save} disabled={!dirty || saving} className={primaryBtnCls}>
            {saving ? <Loader2 size={13} className="animate-spin" /> : flash ? <Check size={13} /> : <Save size={13} />}
            {flash ? "Saved" : "Save First Message"}
          </button>
        </div>
      </div>
      {error && <ErrorNote>{error}</ErrorNote>}
      {[...warnings, ...(preview?.warnings ?? [])].filter((w, i, a) => a.indexOf(w) === i).map((w) => (
        <p key={w} className="flex items-start gap-1.5 text-[11.5px] text-amber-200">
          <TriangleAlert size={12} className="mt-0.5 shrink-0" /> {w}
        </p>
      ))}
      <CodeEditor value={content} onChange={setContent} onSave={save} taRef={taRef} className="min-h-[180px] flex-1" />
      <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
        {preview?.syntax_error ? (
          <ErrorNote>Syntax error, {preview.syntax_error}</ErrorNote>
        ) : (
          (["en-IN", "hi-IN"] as Lang[]).map((l) => (
            <div key={l} className="rounded-lg border border-ink-700 bg-ink-900 px-3 py-2.5">
              <div className="mb-1 text-[10.5px] font-medium uppercase tracking-[0.1em] text-zinc-500">{l === "en-IN" ? "English" : "Hindi"}</div>
              <p className={cx("text-[13.5px] leading-relaxed text-zinc-100", hasDevanagari(preview?.messages[l] ?? "") && "devanagari")}>{preview?.messages[l] ?? "Rendering…"}</p>
            </div>
          ))
        )}
      </div>
    </div>
  );
}

/** Silence & time-out: the instructions sent to the LLM when the caller goes quiet or the call runs long. */
function SilencePanel({ borrowerId, insertRef }: { borrowerId: string; insertRef: InsertRef }) {
  const { pipeline } = useAppConfig();
  const [doc, setDoc] = useState<SilenceDoc | null>(null);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState<string | null>(null);
  const [flash, setFlash] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [warnings, setWarnings] = useState<string[]>([]);
  const [preview, setPreview] = useState<SilencePreview | null>(null);
  const tas = useRef<Record<string, HTMLTextAreaElement | null>>({});
  const last = useRef("silence_checkin");

  useEffect(() => {
    api
      .silenceLines()
      .then(setDoc)
      .catch((e) => setError(errorText(e)));
  }, []);

  const saved = (name: string) => doc?.lines.find((l) => l.name === name)?.content ?? "";
  const textOf = (name: string) => drafts[name] ?? saved(name);
  const dirty = (name: string) => drafts[name] != null && drafts[name] !== saved(name);
  const setText = (name: string, v: string) => setDrafts((d) => ({ ...d, [name]: v }));
  insertRef.current = (snippet) => insertAt(tas.current[last.current] ?? null, textOf(last.current), snippet, (v) => setText(last.current, v));

  const times: Record<string, number> = {
    silent_seconds: pipeline?.silence_checkin_s ?? doc?.timing.silent_seconds ?? 8,
    hangup_seconds: pipeline?.silence_hangup_s ?? doc?.timing.hangup_seconds ?? 12,
    max_call_minutes: Math.round(((pipeline?.max_call_s ?? 300) / 60) * 10) / 10,
    max_user_turns: pipeline?.max_user_turns ?? 16,
  };
  const when = (s: string) => s.replace(/\{(\w+)\}/g, (_, k: string) => String(times[k] ?? k));

  const previewKey = JSON.stringify([drafts, borrowerId, times, !!doc]);
  useEffect(() => {
    if (!doc) return;
    const ctrl = new AbortController();
    const t = setTimeout(async () => {
      try {
        setPreview(await api.previewSilenceLines({ sources: Object.fromEntries(doc.lines.map((l) => [l.name, textOf(l.name)])), borrower_id: borrowerId || undefined }, ctrl.signal));
      } catch (e) {
        if ((e as Error)?.name !== "AbortError") setError(errorText(e));
      }
    }, 300);
    return () => {
      clearTimeout(t);
      ctrl.abort();
    };
  }, [previewKey]); // eslint-disable-line react-hooks/exhaustive-deps

  const clearDraft = (name: string) =>
    setDrafts((d) => {
      const n = { ...d };
      delete n[name];
      return n;
    });
  const save = async (name: string) => {
    if (!dirty(name) || saving) return;
    setSaving(name);
    try {
      const res = await api.saveSilenceLine(name, textOf(name));
      setDoc(res);
      clearDraft(name);
      setWarnings(res.warnings ?? []);
      setError(null);
      setFlash(name);
      setTimeout(() => setFlash(null), 1500);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setSaving(null);
    }
  };
  const reset = async (name: string, title: string) => {
    if (!confirm(`Reset "${title}" to the original?`)) return;
    try {
      setDoc(await api.resetSilenceLine(name));
      clearDraft(name);
      setWarnings([]);
    } catch (e) {
      setError(errorText(e));
    }
  };

  if (!doc) return error ? <ErrorNote>{error}</ErrorNote> : <p className="py-6 text-center text-[12.5px] text-zinc-500">Loading…</p>;

  return (
    <div className="scroll-thin min-h-0 flex-1 space-y-4 overflow-y-auto pr-1">
      <p className="text-[11.5px] leading-relaxed text-zinc-500">
        Each box is the instruction sent to the LLM; it writes the actual words in context, in the call language. The timing is set in Engine & Voice Config → Silence. Before verification only the
        AUTH variables have values. The code always adds: <span className="font-mono text-zinc-400">Start with the language tag for the current call language (…). Do not call any tool.</span>
      </p>
      {error && <ErrorNote>{error}</ErrorNote>}
      {warnings.map((w) => (
        <p key={w} className="flex items-start gap-1.5 text-[11.5px] text-amber-200">
          <TriangleAlert size={12} className="mt-0.5 shrink-0" /> {w}
        </p>
      ))}
      {doc.lines.map((l) => {
        const p = preview?.[l.name];
        const text = textOf(l.name);
        return (
          <section key={l.name} className="rounded-xl border border-ink-700 bg-ink-900 px-4 py-3.5">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-[13.5px] font-semibold text-zinc-100">{l.title}</span>
              <span className="font-mono text-[11px] text-zinc-500">silence/{l.name}.j2</span>
              {dirty(l.name) ? <Badge tone="amber">unsaved</Badge> : l.modified ? <Badge>edited</Badge> : <Badge>original</Badge>}
              <div className="ml-auto flex gap-1.5">
                <button onClick={() => reset(l.name, l.title)} disabled={!l.modified} className={cx(btnCls, "py-1 text-[12px]")}>
                  <RotateCcw size={12} /> Reset
                </button>
                <button onClick={() => save(l.name)} disabled={!dirty(l.name) || saving === l.name} className={cx(primaryBtnCls, "py-1 text-[12px]")}>
                  {saving === l.name ? <Loader2 size={12} className="animate-spin" /> : flash === l.name ? <Check size={12} /> : <Save size={12} />}
                  {flash === l.name ? "Saved" : "Save"}
                </button>
              </div>
            </div>
            <p className="mt-1 text-[11.5px] text-zinc-500">{when(l.when)}</p>
            <div
              className="mt-2.5"
              style={{ height: Math.min(260, Math.max(96, text.split("\n").length * 19.2 + 40)) }}
              onFocusCapture={() => {
                last.current = l.name;
              }}
            >
              <CodeEditor
                value={text}
                onChange={(v) => setText(l.name, v)}
                onSave={() => save(l.name)}
                taRef={{
                  get current() {
                    return tas.current[l.name] ?? null;
                  },
                  set current(el: HTMLTextAreaElement | null) {
                    tas.current[l.name] = el;
                  },
                }}
                className="h-full"
              />
            </div>
            {p?.syntax_error ? (
              <div className="mt-2">
                <ErrorNote>Syntax error, {p.syntax_error}</ErrorNote>
              </div>
            ) : (
              <>
                {p?.warnings.map((w) => (
                  <p key={w} className="mt-1.5 flex items-start gap-1.5 text-[11.5px] text-amber-200">
                    <TriangleAlert size={12} className="mt-0.5 shrink-0" /> {w}
                  </p>
                ))}
                <div className="mt-2.5 text-[10.5px] font-medium uppercase tracking-[0.1em] text-zinc-500">Sent to the LLM</div>
                <div className="mt-1 grid grid-cols-1 gap-2 lg:grid-cols-2">
                  {(["AUTH", "LOAN"] as const).map((ph) => (
                    <div key={ph} className="rounded-lg bg-ink-850/60 px-3 py-2 ring-1 ring-ink-700">
                      <div className="mb-1 text-[10.5px] text-zinc-500">{ph === "AUTH" ? "Before verification (AUTH)" : "After verification (LOAN)"}</div>
                      <p className="font-mono text-[11.5px] leading-relaxed text-zinc-300">{p?.rendered[ph] ?? "Rendering…"}</p>
                    </div>
                  ))}
                </div>
              </>
            )}
          </section>
        );
      })}
    </div>
  );
}

export function PromptView({ params }: { params: Record<string, string> }) {
  const { isDev, loaded } = useAppConfig();
  const openPlayground = usePlayground();

  const [doc, setDoc] = useState<PromptDoc | null>(null);
  const [content, setContent] = useState("");
  const [forbidden, setForbidden] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [warnings, setWarnings] = useState<string[]>([]);
  const [savedFlash, setSavedFlash] = useState(false);
  const [tab, setTab] = useState<Tab>("template");
  const [wrapLines, setWrapLines] = useState(true);
  const taRef = useRef<HTMLTextAreaElement>(null);
  const panelInsert = useRef<((snippet: string) => void) | null>(null);
  const subTab = tab === "first" || tab === "silence";

  // preview context (only for the Preview tabs — the template itself has no customer)
  const [borrowers, setBorrowers] = useState<Borrower[]>([]);
  const [borrowerId, setBorrowerId] = useState("");
  const [lang, setLang] = useState<Lang>("en-IN");
  const [preview, setPreview] = useState<PromptPreviewResponse | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const d = await api.prompt();
      setDoc(d);
      setContent(d.content);
      setLoadError(null);
    } catch (e) {
      if (e instanceof ApiError && e.status === 403) setForbidden(true);
      else setLoadError(errorText(e));
    }
  }, []);

  useEffect(() => {
    if (!isDev) return;
    load();
    api
      .borrowers()
      .then((bs) => {
        setBorrowers(bs);
        setBorrowerId((cur) => cur || bs[0]?.borrower_id || "");
      })
      .catch(() => {});
  }, [isDev, load]);

  // old deep links (#/playground?call_id=..&turn=..) open that call in the Playground drawer
  useEffect(() => {
    if (!openPlayground) return;
    if (params.call_id) openPlayground({ call_id: params.call_id, turn: params.turn ? Number(params.turn) : null });
    else if (params.eval_run && params.trial) openPlayground({ eval_run: params.eval_run, trial: params.trial, turn: params.turn ? Number(params.turn) : null });
  }, [openPlayground, params.call_id, params.eval_run, params.trial, params.turn]);

  const dirty = !!doc && content !== doc.content;

  useEffect(() => {
    if (!dirty) return;
    const h = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", h);
    return () => window.removeEventListener("beforeunload", h);
  }, [dirty]);

  // live preview of the current (unsaved) template for a chosen customer
  const previewKey = JSON.stringify([tab, borrowerId, lang, tab === "template" ? "" : content]);
  useEffect(() => {
    if (tab === "template" || subTab || !borrowerId || forbidden) return;
    const ctrl = new AbortController();
    const t = setTimeout(async () => {
      try {
        setPreview(await api.previewPrompt({ borrower_id: borrowerId, context_phase: tab, language_code: lang, template_override: content }, ctrl.signal));
        setPreviewError(null);
      } catch (e) {
        if ((e as Error)?.name !== "AbortError") setPreviewError(errorText(e));
      }
    }, 350);
    return () => {
      clearTimeout(t);
      ctrl.abort();
    };
  }, [previewKey, forbidden]); // eslint-disable-line react-hooks/exhaustive-deps

  const save = async () => {
    if (!dirty || saving) return;
    setSaving(true);
    try {
      const res = await api.savePrompt(content);
      setDoc((d) => (d ? { ...d, content, modified: res.modified } : d));
      setWarnings(res.warnings ?? []);
      setSaveError(null);
      setSavedFlash(true);
      setTimeout(() => setSavedFlash(false), 1500);
    } catch (e) {
      setSaveError(errorText(e));
    } finally {
      setSaving(false);
    }
  };

  const reset = async () => {
    if (!doc?.modified || !confirm("Reset system_prompt.j2 to the original? Saved edits will be lost.")) return;
    try {
      const res = await api.resetPrompt();
      setDoc((d) => (d ? { ...d, content: res.content, modified: false } : d));
      setContent(res.content);
      setWarnings([]);
      setSaveError(null);
    } catch (e) {
      setSaveError(errorText(e));
    }
  };

  const insert = (snippet: string) => {
    if (subTab && panelInsert.current) return panelInsert.current(snippet);
    setTab("template");
    const ta = taRef.current;
    if (!ta) return setContent((c) => c + snippet);
    const s = ta.selectionStart ?? content.length;
    const e = ta.selectionEnd ?? s;
    setContent(content.slice(0, s) + snippet + content.slice(e));
    requestAnimationFrame(() => {
      ta.focus();
      ta.selectionStart = ta.selectionEnd = s + snippet.length;
    });
  };

  if (loaded && (!isDev || forbidden)) {
    return (
      <Card>
        <EmptyState icon={<Lock size={20} />} title="The prompt is hidden in demo mode" />
      </Card>
    );
  }

  return (
    <div className="grid grid-cols-1 gap-4 xl:h-full xl:grid-cols-[minmax(0,1fr)_340px]">
      <Card className="flex min-h-0 min-w-0 flex-col" bodyClassName="flex min-h-0 flex-1 flex-col">
        <div className="flex flex-wrap items-center gap-2 pt-3.5">
          <span className="font-mono text-[13px] text-zinc-200">{tab === "first" ? "first message" : tab === "silence" ? "silence & time-out lines" : doc?.name ?? "system_prompt.j2"}</span>
          {!subTab && (dirty ? <Badge tone="amber">unsaved</Badge> : doc?.modified ? <Badge>edited</Badge> : doc ? <Badge>original</Badge> : null)}
          <div className={cx("ml-auto flex flex-wrap gap-1.5", subTab && "invisible")}>
            <button onClick={reset} disabled={!doc?.modified} className={btnCls} title="Restore the original prompt">
              <RotateCcw size={13} /> Reset
            </button>
            <button onClick={save} disabled={!dirty || saving} className={primaryBtnCls} title="Save (Ctrl/Cmd+S)">
              {saving ? <Loader2 size={13} className="animate-spin" /> : savedFlash ? <Check size={13} /> : <Save size={13} />}
              {savedFlash ? "Saved" : "Save Prompt"}
            </button>
          </div>
        </div>
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <Segmented<Tab>
            value={tab}
            onChange={setTab}
            options={[
              ["template", "Template (.j2)"],
              ["AUTH", "Preview: AUTH"],
              ["LOAN", "Preview: LOAN"],
              ["first", "First message"],
              ["silence", "Silence lines"],
            ]}
          />
          <a href="#/dispositions" className={linkBtnCls} title="Call outcomes, their Python rules and the Jev prompts have their own tab">
            Outcome rules: Dispositions tab
          </a>
          {subTab ? (
            <select value={borrowerId} onChange={(e) => setBorrowerId(e.target.value)} className={cx(inputCls, "w-auto min-w-0 max-w-[220px]")} title="Customer for the preview">
              {borrowers.map((b) => (
                <option key={b.borrower_id} value={b.borrower_id}>
                  {b.borrower_id} · {b.name}
                </option>
              ))}
            </select>
          ) : tab === "template" ? (
            <button onClick={() => setWrapLines((v) => !v)} className={cx(btnCls, "py-1", wrapLines && "bg-ink-800 text-white")} title="Soft-wrap long lines">
              <WrapText size={12} /> Wrap
            </button>
          ) : (
            <>
              <select value={borrowerId} onChange={(e) => setBorrowerId(e.target.value)} className={cx(inputCls, "w-auto min-w-0 max-w-[220px]")} title="Customer for this preview">
                {borrowers.map((b) => (
                  <option key={b.borrower_id} value={b.borrower_id}>
                    {b.borrower_id} · {b.name}
                  </option>
                ))}
              </select>
              <Segmented<Lang> value={lang} onChange={setLang} size="xs" options={[["en-IN", "EN"], ["hi-IN", "HI"]]} />
            </>
          )}
        </div>
        {loadError && (
          <div className="mt-2">
            <ErrorNote>{loadError}</ErrorNote>
          </div>
        )}
        {saveError && (
          <div className="mt-2">
            <ErrorNote>{saveError}</ErrorNote>
          </div>
        )}
        {warnings.length > 0 && (
          <div className="mt-2 rounded-lg border border-amber-400/30 px-3 py-2 text-[12px] text-amber-200">
            <div className="mb-1 flex items-center gap-1.5 font-medium">
              <TriangleAlert size={12} /> Saved with {warnings.length} warning{warnings.length > 1 ? "s" : ""}
              <button onClick={() => setWarnings([])} className="ml-auto text-amber-300/70 hover:text-amber-100" aria-label="Dismiss">
                <X size={12} />
              </button>
            </div>
            <ul className="list-disc space-y-0.5 pl-4 font-mono text-[11.5px]">
              {warnings.map((w, i) => (
                <li key={i}>{w}</li>
              ))}
            </ul>
          </div>
        )}
        <div className="mt-3 flex min-h-[480px] flex-1 flex-col xl:min-h-0">
          {tab === "silence" ? (
            <SilencePanel borrowerId={borrowerId} insertRef={panelInsert} />
          ) : tab === "first" ? (
            <FirstMessagePanel borrowerId={borrowerId} insertRef={panelInsert} />
          ) : tab === "template" ? (
            <CodeEditor value={content} onChange={setContent} onSave={save} taRef={taRef} errorLine={lineOf(saveError)} wrap={wrapLines} className="min-h-0 flex-1" />
          ) : (
            <>
              <div className="mb-1.5 flex flex-wrap items-center gap-1.5 text-[11px] text-zinc-500">
                {preview && (
                  <>
                    <span className="tabular-nums">{preview.chars.toLocaleString()} chars</span>
                    <span className="tabular-nums">≈{preview.approx_tokens.toLocaleString()} tokens</span>
                  </>
                )}
                {dirty && <Badge tone="amber">unsaved edits</Badge>}
                {preview?.warnings?.map((w, i) => (
                  <Badge key={i} tone="amber">
                    {w}
                  </Badge>
                ))}
              </div>
              {previewError && <ErrorNote>{previewError}</ErrorNote>}
              <pre
                className={cx(
                  "scroll-thin min-h-0 flex-1 overflow-auto whitespace-pre-wrap break-words rounded-xl border border-ink-700 bg-ink-950 p-3 font-mono text-[12px] leading-relaxed text-zinc-300",
                  previewError && "opacity-50",
                  preview && hasDevanagari(preview.prompt) && "devanagari",
                )}
              >
                {preview?.prompt ?? "Rendering…"}
              </pre>
            </>
          )}
        </div>
      </Card>

      <Card title="Variables & functions" className="flex min-h-0 min-w-0 flex-col" bodyClassName="scroll-thin min-h-0 flex-1 overflow-y-auto">
        {doc ? <Reference doc={doc} onInsert={insert} extras={tab === "silence" ? SILENCE_VARS : undefined} extrasLabel="Silence timing" /> : <p className="text-[12px] text-zinc-500">Loading…</p>}
      </Card>
    </div>
  );
}
