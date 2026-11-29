import { Check, Loader2, Lock, RotateCcw, Save, TriangleAlert, WrapText, X } from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import { ApiError, api, errorText } from "../api";
import { useAppConfig } from "../appConfig";
import type { Borrower, Context, Lang, ToolDoc, ToolInputText, ToolPart, ToolPreview, ToolScenarioRow, ToolsList } from "../types";
import { CodeEditor, lineOf } from "./CodeEditor";
import { Reference } from "./PromptView";
import { Badge, Card, EmptyState, ErrorNote, Segmented, btnCls, cx, hasDevanagari, inputCls, primaryBtnCls } from "./ui";

/**
 * Tools tab: one full view per tool, top to bottom.
 *   1 Input     what the LLM reads and fills (description + parameters). Jinja, not per customer.
 *   2 Output    say.j2 (spoken by the tool; empty = the LLM replies) and return.j2 (note to the LLM),
 *               Jinja over {{ input.* }}, {{ response.* }} and the call variables.
 *   3 Response  what the function returns, per status, with what the Output renders for a sample run.
 */

const SNIPPETS: [string, string][] = [
  ['{% if context_phase == "AUTH" %}\n\n{% elif context_phase == "LOAN" %}\n\n{% endif %}', "AUTH / LOAN modules"],
  ['{% if response.status == "" %}\n  \n{% elif response.status == "" %}\n  \n{% endif %}', "branch on response.status"],
  ["{% if input.needs_dynamic_reply %}\n  \n{% else %}\n  \n{% endif %}", "branch on an input"],
  ['{% if language_code == "hi-IN" %}\n  \n{% else %}\n  \n{% endif %}', "Hindi / English"],
];

const PARTS: ToolPart[] = ["say", "return"];
const PART_HINT: Record<ToolPart, string> = {
  say: "Spoken by the tool itself. Empty for a status = nothing is spoken and the LLM writes the reply.",
  return: "Returned to the LLM with the response, as the result's note.",
};

function Box({ n, title, hint, right, children }: { n: number; title: string; hint?: ReactNode; right?: ReactNode; children: ReactNode }) {
  return (
    <section className="rounded-xl border border-ink-700 bg-ink-900 px-4 py-3.5">
      <div className="flex flex-wrap items-center gap-2">
        <span className="flex h-5 w-5 items-center justify-center rounded-full bg-ink-800 text-[11px] font-semibold text-zinc-300 ring-1 ring-ink-600">{n}</span>
        <span className="text-[13.5px] font-semibold text-zinc-100">{title}</span>
        {right && <span className="ml-auto flex flex-wrap items-center gap-1.5">{right}</span>}
      </div>
      {hint && <p className="mt-1 text-[11.5px] text-zinc-500">{hint}</p>}
      <div className="mt-3">{children}</div>
    </section>
  );
}

function PhaseBadges({ phases }: { phases: string[] }) {
  return phases.length ? (
    <span className="inline-flex gap-1">
      {phases.map((p) => (
        <Badge key={p}>{p}</Badge>
      ))}
    </span>
  ) : (
    <Badge tone="amber">not offered</Badge>
  );
}

const Chip = ({ children, onClick, title }: { children: ReactNode; onClick: () => void; title?: string }) => (
  <button onClick={onClick} title={title} className="rounded px-1 font-mono text-[11px] text-zinc-300 ring-1 ring-ink-700 hover:bg-ink-800 hover:text-white">
    {children}
  </button>
);

function SaveReset({ dirty, modified, saving, flash, onSave, onReset, label }: { dirty: boolean; modified: boolean; saving: boolean; flash: boolean; onSave: () => void; onReset: () => void; label: string }) {
  return (
    <>
      {dirty ? <Badge tone="amber">unsaved</Badge> : modified ? <Badge>edited</Badge> : <Badge>original</Badge>}
      <button onClick={onReset} disabled={!modified} className={cx(btnCls, "py-1 text-[12px]")} title="Restore the original">
        <RotateCcw size={12} /> Reset
      </button>
      <button onClick={onSave} disabled={!dirty || saving} className={cx(primaryBtnCls, "py-1 text-[12px]")}>
        {saving ? <Loader2 size={12} className="animate-spin" /> : flash ? <Check size={12} /> : <Save size={12} />}
        {flash ? "Saved" : label}
      </button>
    </>
  );
}

const fmtVal = (v: unknown) => (v === null || v === undefined ? "null" : JSON.stringify(v));
const kv = (o: Record<string, unknown>, skip: (k: string, v: unknown) => boolean) =>
  Object.entries(o)
    .filter(([k, v]) => !skip(k, v))
    .map(([k, v]) => `${k}=${fmtVal(v)}`)
    .join(" · ");

function RunCard({ module, row }: { module: Context | null; row: ToolScenarioRow }) {
  const inp = kv(row.input, (_, v) => v == null || v === "" || v === false);
  const res = kv(row.response, (k) => k === "status");
  return (
    <div className="rounded-lg bg-ink-850/60 px-3 py-2.5 text-[12px] ring-1 ring-ink-700">
      <div className="mb-1 flex flex-wrap items-center gap-1.5">
        {module && <Badge>{module}</Badge>}
        <span className="text-[12.5px] font-medium text-zinc-200">{row.title}</span>
        <span className="ml-auto text-[11px] text-zinc-400">{row.reply}</span>
      </div>
      {(inp || res) && (
        <div className="mb-2 font-mono text-[10.5px] leading-relaxed text-zinc-500">
          {inp && <div>input {inp}</div>}
          {res && <div>response {res}</div>}
        </div>
      )}
      <div className="grid grid-cols-[52px_minmax(0,1fr)] gap-x-2 gap-y-1">
        <span className="pt-1 text-[10px] uppercase tracking-wider text-zinc-600">say</span>
        <p className={cx("rounded-md px-2 py-1 leading-relaxed", row.say ? "bg-ink-900 text-[12.5px] text-zinc-100 ring-1 ring-ink-700" : "text-zinc-600", hasDevanagari(row.say) && "devanagari")}>
          {row.say || "(nothing spoken)"}
        </p>
        <span className="pt-0.5 text-[10px] uppercase tracking-wider text-zinc-600">return</span>
        <p className={cx("px-2 font-mono text-[11.5px] leading-relaxed", row.return ? "text-zinc-400" : "text-zinc-600")}>{row.return || "(nothing)"}</p>
      </div>
      {row.issues.map((w) => (
        <p key={w} className="mt-1 flex items-start gap-1.5 text-[11.5px] text-amber-200">
          <TriangleAlert size={12} className="mt-0.5 shrink-0" /> {w}
        </p>
      ))}
    </div>
  );
}

/** A textarea that grows to fit its text (re-measured on edit and on resize). */
export function AutoTextarea({ value, onChange, onFocus, className }: { value: string; onChange: (v: string) => void; onFocus: (ta: HTMLTextAreaElement) => void; className?: string }) {
  const ref = useRef<HTMLTextAreaElement>(null);
  useLayoutEffect(() => {
    const ta = ref.current;
    if (!ta) return;
    const fit = () => {
      ta.style.height = "auto";
      ta.style.height = `${ta.scrollHeight + 2}px`;
    };
    fit();
    const ro = new ResizeObserver(fit);
    ro.observe(ta);
    return () => ro.disconnect();
  }, [value]);
  return (
    <textarea
      ref={ref}
      value={value}
      rows={1}
      onChange={(e) => onChange(e.target.value)}
      onFocus={(e) => onFocus(e.target)}
      spellCheck={false}
      className={cx(inputCls, "resize-none overflow-hidden font-mono text-[12px] leading-relaxed", hasDevanagari(value) && "devanagari", className)}
    />
  );
}

/** Editor height from its text: grows with the template, then scrolls. */
const editorHeight = (text: string) => {
  const visual = text.split("\n").reduce((n, l) => n + Math.max(1, Math.ceil(l.length / 130)), 0);
  return Math.min(520, Math.max(140, visual * 19.2 + 36));
};

const inputFrom = (doc: ToolDoc): ToolInputText => ({
  description: doc.input.description ?? doc.builtin.description ?? "",
  params: Object.fromEntries(doc.builtin.params.map((p) => [p.name, doc.input.params[p.name] ?? p.description])),
});
const sameInput = (a: ToolInputText, b: ToolInputText) => JSON.stringify(a) === JSON.stringify(b);

export function ToolsView() {
  const { isDev, loaded } = useAppConfig();
  const [list, setList] = useState<ToolsList | null>(null);
  const [selected, setSelected] = useState("verify_dob");
  const [docs, setDocs] = useState<Record<string, ToolDoc>>({});
  const [fileDrafts, setFileDrafts] = useState<Record<string, string>>({}); // `${tool}:${part}`
  const [inputDrafts, setInputDrafts] = useState<Record<string, ToolInputText>>({});
  const [forbidden, setForbidden] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saving, setSaving] = useState<null | "input" | ToolPart>(null);
  const [flash, setFlash] = useState<null | "input" | ToolPart>(null);
  const [saveError, setSaveError] = useState<{ what: "input" | ToolPart; text: string } | null>(null);
  const [warnings, setWarnings] = useState<string[]>([]);
  const [wrapLines, setWrapLines] = useState(true);
  const sayRef = useRef<HTMLTextAreaElement>(null);
  const returnRef = useRef<HTMLTextAreaElement>(null);
  const editors: Record<ToolPart, RefObject<HTMLTextAreaElement | null>> = { say: sayRef, return: returnRef };
  const focusedInput = useRef<{ ta: HTMLTextAreaElement; apply: (v: string) => void } | null>(null);
  const lastFocus = useRef<"output" | "input">("output");
  const lastPart = useRef<ToolPart>("say");

  const [borrowers, setBorrowers] = useState<Borrower[]>([]);
  const [borrowerId, setBorrowerId] = useState("");
  const [lang, setLang] = useState<Lang>("en-IN");
  const [preview, setPreview] = useState<ToolPreview | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);

  const loadList = useCallback(async () => {
    try {
      setList(await api.toolsList());
      setLoadError(null);
    } catch (e) {
      if (e instanceof ApiError && e.status === 403) setForbidden(true);
      else setLoadError(errorText(e));
    }
  }, []);

  useEffect(() => {
    if (!isDev) return;
    loadList();
    api
      .borrowers()
      .then((bs) => {
        setBorrowers(bs);
        setBorrowerId((cur) => cur || bs[0]?.borrower_id || "");
      })
      .catch(() => {});
  }, [isDev, loadList]);

  useEffect(() => {
    if (!isDev || forbidden || docs[selected]) return;
    api
      .toolDoc(selected)
      .then((d) => setDocs((m) => ({ ...m, [selected]: d })))
      .catch((e) => setLoadError(errorText(e)));
  }, [selected, isDev, forbidden, docs]);

  const doc = docs[selected] ?? null;
  const info = list?.tools.find((t) => t.name === selected) ?? null;
  const isTool = !!info?.callable;

  const fileOf = (tool: string, p: ToolPart) => fileDrafts[`${tool}:${p}`] ?? docs[tool]?.files[p].content ?? "";
  const setFile = (p: ToolPart, v: string) => setFileDrafts((d) => ({ ...d, [`${selected}:${p}`]: v }));
  const inputOf = (tool: string) => inputDrafts[tool] ?? (docs[tool] ? inputFrom(docs[tool]) : null);
  const dirtyPart = (tool: string, p: ToolPart) => {
    const d = fileDrafts[`${tool}:${p}`];
    return d != null && !!docs[tool] && d !== docs[tool].files[p].content;
  };
  const dirtyInput = (tool: string) => !!inputDrafts[tool] && !!docs[tool] && !sameInput(inputDrafts[tool], inputFrom(docs[tool]));
  const dirtyTool = (tool: string) => dirtyPart(tool, "say") || dirtyPart(tool, "return") || dirtyInput(tool);
  const anyDirty = Object.keys(docs).some(dirtyTool);

  const input = inputOf(selected);
  const setInput = (v: ToolInputText) => setInputDrafts((d) => ({ ...d, [selected]: v }));

  useEffect(() => {
    if (!anyDirty) return;
    const h = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", h);
    return () => window.removeEventListener("beforeunload", h);
  }, [anyDirty]);

  useEffect(() => {
    setWarnings([]);
    setSaveError(null);
    setPreview(null);
    lastPart.current = "say";
  }, [selected]);

  // live preview of the current drafts
  const previewKey = JSON.stringify([selected, borrowerId, lang, fileOf(selected, "say"), fileOf(selected, "return"), input]);
  useEffect(() => {
    if (!borrowerId || forbidden || !doc) return;
    const ctrl = new AbortController();
    const t = setTimeout(async () => {
      try {
        setPreview(
          await api.previewTool(
            selected,
            { sources: { say: fileOf(selected, "say"), return: fileOf(selected, "return") }, input: isTool && input ? input : undefined, borrower_id: borrowerId, language_code: lang },
            ctrl.signal,
          ),
        );
        setPreviewError(null);
      } catch (e) {
        if ((e as Error)?.name !== "AbortError") setPreviewError(errorText(e));
      }
    }, 300);
    return () => {
      clearTimeout(t);
      ctrl.abort();
    };
  }, [previewKey, forbidden, !!doc]); // eslint-disable-line react-hooks/exhaustive-deps

  const applyDoc = (d: ToolDoc, cleared: "input" | ToolPart) => {
    setDocs((m) => ({ ...m, [d.name]: d }));
    if (cleared === "input")
      setInputDrafts((m) => {
        const n = { ...m };
        delete n[d.name];
        return n;
      });
    else
      setFileDrafts((m) => {
        const n = { ...m };
        delete n[`${d.name}:${cleared}`];
        return n;
      });
    setList((l) => (l ? { ...l, tools: l.tools.map((t) => (t.name === d.name ? { ...t, phases: d.phases, modified: d.modified } : t)) } : l));
  };

  const save = async (what: "input" | ToolPart) => {
    if (!doc || saving) return;
    if (what === "input" ? !dirtyInput(selected) : !dirtyPart(selected, what)) return;
    setSaving(what);
    try {
      const res = what === "input" ? await api.saveToolInput(selected, input!) : await api.saveToolPart(selected, what, fileOf(selected, what));
      applyDoc(res, what);
      setWarnings(res.warnings ?? []);
      setSaveError(null);
      setFlash(what);
      setTimeout(() => setFlash(null), 1500);
    } catch (e) {
      setSaveError({ what, text: errorText(e) });
    } finally {
      setSaving(null);
    }
  };

  const reset = async (what: "input" | ToolPart) => {
    if (!doc) return;
    const label = what === "input" ? `${selected} input` : doc.files[what].file;
    if (!confirm(`Reset ${label} to the original? Saved edits will be lost.`)) return;
    try {
      applyDoc(what === "input" ? await api.resetToolInput(selected) : await api.resetToolPart(selected, what), what);
      setWarnings([]);
      setSaveError(null);
    } catch (e) {
      setSaveError({ what, text: errorText(e) });
    }
  };

  const placeCaret = (ta: HTMLTextAreaElement, pos: number, selectLen = 0) => {
    requestAnimationFrame(() => {
      ta.focus({ preventScroll: true });
      ta.setSelectionRange(pos, pos + selectLen);
      const before = ta.value.slice(0, pos).split("\n").length - 1;
      const lineH = parseFloat(getComputedStyle(ta).lineHeight) || 19;
      ta.scrollTop = Math.max(0, (before / Math.max(1, ta.value.split("\n").length)) * ta.scrollHeight - lineH * 3);
      ta.scrollIntoView({ block: "nearest", behavior: "smooth" });
    });
  };

  /** Insert into the Output editor focused last (default) or the Input field focused last. */
  const insert = (snippet: string, target?: "output" | "input") => {
    const where = target ?? lastFocus.current;
    const p = lastPart.current;
    const outTa = editors[p].current;
    const f = where === "input" && focusedInput.current ? focusedInput.current : outTa ? { ta: outTa, apply: (v: string) => setFile(p, v) } : null;
    if (!f) return;
    const value = f.ta.value;
    const s = f.ta.selectionStart ?? value.length;
    const e = f.ta.selectionEnd ?? s;
    f.apply(value.slice(0, s) + snippet + value.slice(e));
    placeCaret(f.ta, s + snippet.length);
  };

  /** Select the first line containing `needle` in say.j2, else return.j2; add a branch if neither has it. */
  const jump = (needle: string) => {
    for (const p of PARTS) {
      const text = fileOf(selected, p);
      const at = text.indexOf(needle);
      const ta = editors[p].current;
      if (at < 0 || !ta) continue;
      lastPart.current = p;
      const lineStart = text.lastIndexOf("\n", at) + 1;
      const lineEnd = text.indexOf("\n", at);
      placeCaret(ta, lineStart, (lineEnd < 0 ? text.length : lineEnd) - lineStart);
      return;
    }
    insert(`{% elif ${needle} %}\n  `, "output");
  };

  if (loaded && (!isDev || forbidden)) {
    return (
      <Card>
        <EmptyState icon={<Lock size={20} />} title="Tools are hidden in demo mode" />
      </Card>
    );
  }

  const inputField = (value: string, apply: (v: string) => void, rendered: string | undefined) => (
    <div>
      <AutoTextarea
        value={value}
        onChange={apply}
        onFocus={(ta) => {
          focusedInput.current = { ta, apply };
          lastFocus.current = "input";
        }}
      />
      {rendered && rendered !== value && <p className="mt-1 text-[11px] text-zinc-400">renders as → {rendered}</p>}
    </div>
  );

  const runs = (preview?.modules ?? []).flatMap((g) => g.rows.map((row) => ({ module: g.module, row })));
  const known = new Set(info?.statuses.map((s) => s.value));
  const otherRuns = runs.filter((r) => !known.has(String(r.row.response.status)));

  return (
    <div className="grid grid-cols-1 gap-4 xl:h-full xl:grid-cols-[190px_minmax(0,1fr)_260px] xl:grid-rows-[minmax(0,1fr)]">
      {/* tools */}
      <Card title="Tools" className="flex min-h-0 flex-col" bodyClassName="scroll-thin min-h-0 flex-1 overflow-y-auto px-2">
        <div className="space-y-0.5">
          {list?.tools.map((t) => (
            <button
              key={t.name}
              onClick={() => setSelected(t.name)}
              className={cx("w-full rounded-lg px-2.5 py-2 text-left transition", selected === t.name ? "bg-ink-800 ring-1 ring-ink-600" : "hover:bg-ink-850")}
            >
              <div className="flex items-center gap-1.5">
                <span className={cx("truncate text-[12.5px]", t.callable ? "font-mono text-zinc-100" : "font-medium text-zinc-200")}>{t.title}</span>
                {dirtyTool(t.name) && <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-amber-300" title="Unsaved changes" />}
              </div>
              <div className="mt-1 flex flex-wrap items-center gap-1">
                {t.callable ? <PhaseBadges phases={t.phases} /> : <span className="text-[11px] text-zinc-500">crash line</span>}
                {(t.modified.say || t.modified.return || t.modified.input) && <Badge>edited</Badge>}
              </div>
            </button>
          ))}
        </div>
      </Card>

      {/* the tool, one full view: 1 Input · 2 Output · 3 Response */}
      <div className="scroll-thin min-h-0 min-w-0 space-y-4 overflow-y-auto xl:pr-1">
        <div className="flex flex-wrap items-center gap-2 rounded-xl border border-ink-700 bg-ink-900 px-4 py-3">
          <span className={cx("text-[15px] text-zinc-100", isTool ? "font-mono" : "font-semibold")}>{info?.title ?? selected}</span>
          {isTool && info && (
            <span className="flex items-center gap-1.5 text-[11.5px] text-zinc-500">
              offered in <PhaseBadges phases={info.phases} />
            </span>
          )}
          {info && <span className="text-[12px] text-zinc-500">{info.summary}</span>}
        </div>

        {loadError && <ErrorNote>{loadError}</ErrorNote>}
        {saveError && <ErrorNote>{saveError.what === "input" ? "Input" : doc?.files[saveError.what].file}: {saveError.text}</ErrorNote>}
        {warnings.length > 0 && (
          <div className="rounded-lg border border-amber-400/30 px-3 py-2 text-[12px] text-amber-200">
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

        {!doc || !info ? (
          <p className="py-6 text-center text-[12.5px] text-zinc-500">Loading…</p>
        ) : (
          <>
            {/* 1 · Input */}
            <Box
              n={1}
              title="Input"
              hint={
                isTool ? (
                  <>
                    What the LLM reads and fills when it calls the tool. Jinja, the same for every customer:{" "}
                    {list?.input_variables.map((v) => (
                      <Chip key={v} onClick={() => insert(`{{ ${v} }}`, "input")}>
                        {v}
                      </Chip>
                    ))}
                  </>
                ) : (
                  "The LLM never calls this; it runs when another tool crashes. No input."
                )
              }
              right={
                isTool && input ? (
                  <SaveReset dirty={dirtyInput(selected)} modified={doc.modified.input} saving={saving === "input"} flash={flash === "input"} onSave={() => save("input")} onReset={() => reset("input")} label="Save Input" />
                ) : undefined
              }
            >
              {isTool && input ? (
                <div className="space-y-4">
                  <div>
                    <div className="mb-1 flex items-center gap-1.5 text-[12px] font-medium text-zinc-300">
                      Description {(input.description ?? "") !== (doc.builtin.description ?? "") && <Badge>edited</Badge>}
                    </div>
                    {inputField(input.description ?? "", (v) => setInput({ ...input, description: v }), preview?.input?.description || undefined)}
                  </div>
                  <div>
                    <div className="mb-1 text-[12px] font-medium text-zinc-300">Parameters</div>
                    <div className="divide-y divide-ink-800 rounded-lg border border-ink-700">
                      {doc.builtin.params.map((p) => (
                        <div key={p.name} className="grid grid-cols-1 gap-2 px-3 py-2.5 lg:grid-cols-[210px_minmax(0,1fr)] lg:gap-4">
                          <div className="space-y-1">
                            <Chip onClick={() => insert(`{{ input.${p.name} }}`, "output")} title="Insert into the Output template">
                              input.{p.name}
                            </Chip>
                            <div className="font-mono text-[10.5px] text-zinc-500">
                              {p.enum ? p.enum.join(" | ") : p.type}
                              {p.required && <span className="ml-1.5 font-sans text-zinc-400">required</span>}
                            </div>
                            {(input.params[p.name] ?? "") !== p.description && <Badge>edited</Badge>}
                          </div>
                          {inputField(input.params[p.name] ?? "", (v) => setInput({ ...input, params: { ...input.params, [p.name]: v } }), preview?.input?.params[p.name] || undefined)}
                        </div>
                      ))}
                    </div>
                  </div>
                </div>
              ) : null}
            </Box>

            {/* 2 · Output */}
            <Box
              n={2}
              title="Output"
              hint={
                <>
                  Jinja over <span className="font-mono text-zinc-400">{"{{ input.* }}"}</span>, <span className="font-mono text-zinc-400">{"{{ response.* }}"}</span> and the call variables. Grouped by module: a module with no branch in either
                  file means the model does not get the tool there.
                </>
              }
              right={
                <button onClick={() => setWrapLines((v) => !v)} className={cx(btnCls, "py-0.5 text-[11.5px]", wrapLines && "bg-ink-800 text-white")} title="Soft-wrap long lines">
                  <WrapText size={11} /> Wrap
                </button>
              }
            >
              {preview &&
                Object.entries(preview.errors).map(([p, e]) => (
                  <div key={p} className="mb-2">
                    <ErrorNote>
                      {p}.j2: syntax error, {e}
                    </ErrorNote>
                  </div>
                ))}
              {preview && isTool && !preview.modules.length && <p className="mb-2 text-[12px] text-amber-200">No AUTH or LOAN branch in say.j2 or return.j2: the model never gets this tool.</p>}
              <div className="space-y-4">
                {PARTS.map((p) => {
                  const text = fileOf(selected, p);
                  return (
                    <div key={p}>
                      <div className="mb-1.5 flex flex-wrap items-center gap-2">
                        <span className="font-mono text-[12.5px] text-zinc-100">{doc.files[p].file}</span>
                        <span className="text-[11.5px] text-zinc-500">{PART_HINT[p]}</span>
                        <span className="ml-auto flex items-center gap-1.5">
                          <SaveReset dirty={dirtyPart(selected, p)} modified={doc.modified[p]} saving={saving === p} flash={flash === p} onSave={() => save(p)} onReset={() => reset(p)} label="Save" />
                        </span>
                      </div>
                      <div
                        style={{ height: editorHeight(text) }}
                        onFocusCapture={() => {
                          lastFocus.current = "output";
                          lastPart.current = p;
                        }}
                      >
                        <CodeEditor
                          value={text}
                          onChange={(v) => setFile(p, v)}
                          onSave={() => save(p)}
                          taRef={editors[p]}
                          errorLine={saveError?.what === p ? lineOf(saveError.text) : null}
                          wrap={wrapLines}
                          className="h-full"
                        />
                      </div>
                    </div>
                  );
                })}
              </div>
            </Box>

            {/* 3 · Response */}
            <Box
              n={3}
              title="Response"
              hint="What the function returns after it runs, per status, and what the Output renders for a sample run. Click a status to jump to its branch, a field to insert it."
              right={
                <>
                  <select value={borrowerId} onChange={(e) => setBorrowerId(e.target.value)} className={cx(inputCls, "w-auto min-w-0 max-w-[220px] py-1 text-[12px]")} title="Customer for the sample runs">
                    {borrowers.map((b) => (
                      <option key={b.borrower_id} value={b.borrower_id}>
                        {b.borrower_id} · {b.name}
                      </option>
                    ))}
                  </select>
                  <Segmented<Lang> value={lang} onChange={setLang} size="xs" options={[["en-IN", "EN"], ["hi-IN", "HI"]]} />
                </>
              }
            >
              {previewError && (
                <div className="mb-2">
                  <ErrorNote>{previewError}</ErrorNote>
                </div>
              )}
              {preview?.warnings.map((w) => (
                <p key={w} className="mb-2 flex items-start gap-1.5 text-[11.5px] text-amber-200">
                  <TriangleAlert size={12} className="mt-0.5 shrink-0" /> {w}
                </p>
              ))}
              <div className="divide-y divide-ink-800 rounded-lg border border-ink-700">
                {info.statuses.map((s) => {
                  const mine = runs.filter((r) => String(r.row.response.status) === s.value);
                  return (
                    <div key={s.value} className="grid grid-cols-1 gap-3 px-3 py-3 lg:grid-cols-[minmax(0,280px)_minmax(0,1fr)] lg:gap-4">
                      <div>
                        <button onClick={() => jump(`response.status == "${s.value}"`)} className="break-all text-left font-mono text-[12px] text-zinc-100 hover:underline" title="Jump to this branch in the Output">
                          response.status == "{s.value}"
                        </button>
                        <p className="mt-0.5 text-[11.5px] text-zinc-500">{s.when}</p>
                        {s.fields.length > 0 && (
                          <div className="mt-2 space-y-1">
                            {s.fields.map((f) => (
                              <div key={f.name}>
                                <Chip onClick={() => insert(`{{ response.${f.name} }}`, "output")}>response.{f.name}</Chip>
                                <div className="text-[11px] text-zinc-500">{f.description}</div>
                              </div>
                            ))}
                          </div>
                        )}
                      </div>
                      <div className="space-y-2">
                        {!preview && !previewError ? (
                          <p className="text-[12px] text-zinc-500">Rendering…</p>
                        ) : mine.length ? (
                          mine.map((r) => <RunCard key={`${r.module}:${r.row.title}`} module={r.module} row={r.row} />)
                        ) : (
                          <p className="pt-1 text-[12px] text-zinc-600">No sample run: no branch for this status in an offered module.</p>
                        )}
                      </div>
                    </div>
                  );
                })}
                {otherRuns.length > 0 && (
                  <div className="space-y-2 px-3 py-3">
                    {otherRuns.map((r) => (
                      <RunCard key={`${r.module}:${r.row.title}`} module={r.module} row={r.row} />
                    ))}
                  </div>
                )}
              </div>
            </Box>
          </>
        )}
      </div>

      {/* call variables + functions for the Output templates */}
      <Card title="Variables & functions" className="flex min-h-0 min-w-0 flex-col" bodyClassName="scroll-thin min-h-0 flex-1 overflow-y-auto px-2">
        {list ? <Reference doc={list} onInsert={(s) => insert(s, "output")} snippets={SNIPPETS} /> : <p className="text-[12px] text-zinc-500">Loading…</p>}
      </Card>
    </div>
  );
}
