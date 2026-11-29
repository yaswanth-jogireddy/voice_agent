import { Loader2, Play, Plus, X } from "lucide-react";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { api, errorText } from "../api";
import { useAppConfig } from "../appConfig";
import { useCallTrace, useEvalTrial } from "../hooks";
import { pickTurn, rebuildMessages } from "../traceUtils";
import type { CallTrace, ChatMessage, Context, Lang, PlaygroundRunResponse, TraceTurn } from "../types";
import { TaggedText } from "./TraceText";
import { Badge, ErrorNote, JsonView, Segmented, SlideOver, btnCls, cx, fmtMs, hasDevanagari, inputCls, primaryBtnCls } from "./ui";

/**
 * Playground: re-runs ONE turn of a recorded call (or eval trial) against the saved
 * system_prompt.j2 (or a temporary override) on any model. It only exists for a
 * specific call — the drawer opens from Traces, and the full trace page docks the same
 * replay as a bar at the bottom. Dev mode only.
 */
export interface PlaygroundTarget {
  call_id?: string;
  eval_run?: string;
  trial?: string;
  turn?: number | null;
}

const PlaygroundCtx = createContext<((t: PlaygroundTarget) => void) | null>(null);
/** Opens the Playground drawer for a call/turn; null in demo mode (hide the button). */
export const usePlayground = () => useContext(PlaygroundCtx);

export function PlaygroundProvider({ children }: { children: ReactNode }) {
  const { isDev } = useAppConfig();
  const [target, setTarget] = useState<PlaygroundTarget | null>(null);
  return (
    <PlaygroundCtx.Provider value={isDev ? setTarget : null}>
      {children}
      {isDev && <PlaygroundDrawer target={target} onClose={() => setTarget(null)} />}
    </PlaygroundCtx.Provider>
  );
}

// ── shared replay state ──────────────────────────────────────────────────────
export type Replay = ReturnType<typeof useReplay>;

/** Everything needed to replay one turn of `trace`: inputs prefilled from the turn, model, run(). */
export function useReplay(trace: CallTrace | null) {
  const { pipeline } = useAppConfig();
  const [turnIdx, setTurnIdx] = useState<number | null>(null);
  const [phase, setPhase] = useState<Context>("AUTH");
  const [lang, setLang] = useState<Lang>("en-IN");
  const [llmProvider, setLlmProvider] = useState("");
  const [llmModel, setLlmModel] = useState("");
  const [temperature, setTemperature] = useState<number | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  /** null = run the saved system_prompt.j2; a string = temporary override */
  const [templateSource, setTemplateSource] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const [result, setResult] = useState<PlaygroundRunResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const abort = useRef<AbortController | null>(null);

  // default model = the active engine config
  useEffect(() => {
    if (pipeline && !llmProvider) {
      setLlmProvider(pipeline.llm_provider);
      setLlmModel(pipeline.llm_model);
      setTemperature(pipeline.llm_temperature);
    }
  }, [pipeline, llmProvider]);

  const loadTurn = useCallback(
    (requested: number | null) => {
      if (!trace) return;
      const turn = pickTurn(trace.turns, requested);
      if (!turn) return;
      abort.current?.abort();
      setTurnIdx(turn.turn_idx);
      setMessages(turn.llm?.messages?.length ? turn.llm.messages : rebuildMessages(trace.turns, turn.turn_idx));
      setPhase(turn.context_phase_before ?? turn.state.context_phase);
      setLang(turn.state.language_code === "hi-IN" ? "hi-IN" : "en-IN");
      setResult(null);
      setError(null);
      setRunning(false);
    },
    [trace],
  );

  const run = async () => {
    if (!trace?.borrower_id || running || !messages.length) return;
    abort.current?.abort();
    const ac = (abort.current = new AbortController());
    setRunning(true);
    setError(null);
    try {
      const res = await api.runTurn(
        {
          borrower_id: trace.borrower_id,
          context_phase: phase,
          language_code: lang,
          messages,
          llm_provider: llmProvider || undefined,
          llm_model: llmModel || undefined,
          llm_temperature: temperature ?? undefined,
          template_source: templateSource ?? undefined,
        },
        ac.signal,
      );
      if (!ac.signal.aborted) setResult(res);
    } catch (e) {
      if (!ac.signal.aborted) setError(errorText(e));
    } finally {
      if (!ac.signal.aborted) setRunning(false);
    }
  };

  const turn: TraceTurn | null = trace?.turns.find((t) => t.turn_idx === turnIdx) ?? null;
  return {
    trace,
    turn,
    turnIdx,
    loadTurn,
    phase,
    setPhase,
    lang,
    setLang,
    llmProvider,
    setLlmProvider,
    llmModel,
    setLlmModel,
    temperature,
    setTemperature,
    messages,
    setMessages,
    templateSource,
    setTemplateSource,
    running,
    result,
    setResult,
    error,
    run,
  };
}

/** The recorded output of a turn, to compare a replay against. */
export function originalOutput(turn: TraceTurn | null) {
  if (!turn) return null;
  return turn.llm?.raw_output || turn.assistant.map((a) => a.raw_text || a.text).join("\n") || null;
}

// ── small shared controls ────────────────────────────────────────────────────
/** One select for provider + model (grouped by provider). */
export function ModelSelect({ replay, className }: { replay: Replay; className?: string }) {
  const { config } = useAppConfig();
  const { llmProvider, llmModel, setLlmProvider, setLlmModel } = replay;
  const current = `${llmProvider}::${llmModel}`;
  const known = config.catalog.llm.some((p) => p.id === llmProvider && p.models.some((m) => m.id === llmModel));
  return (
    <select
      value={current}
      onChange={(e) => {
        const [p, ...rest] = e.target.value.split("::");
        setLlmProvider(p);
        setLlmModel(rest.join("::"));
      }}
      className={cx(inputCls, "w-auto font-mono", className)}
      title={`${llmProvider} / ${llmModel}`}
    >
      {!known && llmModel && <option value={current}>{llmModel.split("/").pop()}</option>}
      {config.catalog.llm.map((p) => (
        <optgroup key={p.id} label={p.label}>
          {p.models.map((m) => (
            <option key={m.id} value={`${p.id}::${m.id}`} disabled={!p.available}>
              {(m.label || m.id).split("/").pop()}
            </option>
          ))}
        </optgroup>
      ))}
    </select>
  );
}

function newCallId() {
  return `call_${Math.random().toString(36).slice(2, 8)}`;
}

export function MessageEditor({ messages, onChange }: { messages: ChatMessage[]; onChange: (m: ChatMessage[]) => void }) {
  const set = (i: number, m: ChatMessage) => onChange(messages.map((x, j) => (j === i ? m : x)));
  const remove = (i: number) => onChange(messages.filter((_, j) => j !== i));
  const changeRole = (i: number, role: ChatMessage["role"]) => {
    const cur = messages[i];
    const text = "content" in cur ? cur.content : "arguments" in cur ? cur.arguments : cur.output;
    const name = "name" in cur ? cur.name : "";
    const id = "call_id" in cur ? cur.call_id : newCallId();
    if (role === "user" || role === "assistant") set(i, { role, content: text });
    else if (role === "tool_call") set(i, { role, name, arguments: text || "{}", call_id: id });
    else set(i, { role, name, output: text || "{}", call_id: id });
  };
  const add = (role: ChatMessage["role"]) => {
    const lastCall = [...messages].reverse().find((m) => m.role === "tool_call") as Extract<ChatMessage, { role: "tool_call" }> | undefined;
    const m: ChatMessage =
      role === "user" || role === "assistant"
        ? { role, content: "" }
        : role === "tool_call"
          ? { role, name: "", arguments: "{}", call_id: newCallId() }
          : { role, name: lastCall?.name ?? "", output: "{}", call_id: lastCall?.call_id ?? newCallId() };
    onChange([...messages, m]);
  };
  return (
    <div className="space-y-1.5">
      {messages.map((m, i) => (
        <div key={i} className="rounded-lg border border-ink-700 bg-ink-850 p-2">
          <div className="mb-1 flex items-center gap-1.5">
            <select value={m.role} onChange={(e) => changeRole(i, e.target.value as ChatMessage["role"])} className={cx(inputCls, "w-auto py-0.5 font-mono text-[11px]")}>
              <option value="user">user</option>
              <option value="assistant">assistant</option>
              <option value="tool_call">tool_call</option>
              <option value="tool_output">tool_output</option>
            </select>
            {(m.role === "tool_call" || m.role === "tool_output") && (
              <input value={m.name} onChange={(e) => set(i, { ...m, name: e.target.value })} placeholder="tool name" className={cx(inputCls, "w-40 py-0.5 font-mono text-[11px]")} />
            )}
            <button onClick={() => remove(i)} className="ml-auto grid h-6 w-6 place-items-center rounded-md text-zinc-500 hover:bg-ink-800 hover:text-zinc-200" title="Remove">
              <X size={12} />
            </button>
          </div>
          <textarea
            value={"content" in m ? m.content : m.role === "tool_call" ? m.arguments : m.output}
            onChange={(e) => {
              const v = e.target.value;
              if (m.role === "tool_call") set(i, { ...m, arguments: v });
              else if (m.role === "tool_output") set(i, { ...m, output: v });
              else set(i, { ...m, content: v });
            }}
            rows={Math.min(6, Math.max(1, ("content" in m ? m.content : m.role === "tool_call" ? m.arguments : m.output).split("\n").length))}
            spellCheck={false}
            className={cx(
              "w-full resize-y rounded-md border border-ink-700 bg-ink-950 px-2 py-1.5 text-[12px] leading-relaxed text-zinc-200 outline-none focus:border-ink-600",
              m.role !== "user" && m.role !== "assistant" && "font-mono",
              "content" in m && hasDevanagari(m.content) && "devanagari",
            )}
          />
        </div>
      ))}
      <div className="flex flex-wrap gap-1.5 pt-0.5">
        {(["user", "assistant", "tool_call", "tool_output"] as const).map((r) => (
          <button key={r} onClick={() => add(r)} className={cx(btnCls, "py-1 text-[11.5px]")}>
            <Plus size={11} /> {r}
          </button>
        ))}
      </div>
    </div>
  );
}

function RunResult({ res }: { res: PlaygroundRunResponse }) {
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-1.5 text-[11px]">
        <Badge>TTFT {fmtMs(res.llm_ttft_ms)}</Badge>
        <Badge>total {fmtMs(res.llm_total_ms)}</Badge>
        <Badge>
          {res.provider} · {res.model.split("/").pop()}
        </Badge>
        {res.parsed_tags.language && <Badge>{res.parsed_tags.language}</Badge>}
        {res.parsed_tags.action && <Badge tone={res.parsed_tags.action === "TRANSFER" ? "amber" : "red"}>{res.parsed_tags.action}</Badge>}
      </div>
      <p className={cx("rounded-lg border border-ink-700 bg-ink-850 px-3 py-2 text-[13px] leading-relaxed text-zinc-100", hasDevanagari(res.spoken_output) && "devanagari")}>
        {res.spoken_output || <span className="text-zinc-500">(no spoken text — tool call only)</span>}
      </p>
      {res.tool_calls.length > 0 && <JsonView data={res.tool_calls} className="max-h-44" />}
      <details>
        <summary className="cursor-pointer text-[11.5px] text-zinc-400 hover:text-zinc-200">Raw output</summary>
        <div className="mt-1.5">
          <TaggedText text={res.raw_output || "(no text)"} />
        </div>
      </details>
    </div>
  );
}

const Label = ({ children }: { children: ReactNode }) => <div className="mb-1.5 text-[10.5px] font-medium uppercase tracking-[0.1em] text-zinc-500">{children}</div>;

// ── the drawer (from Traces) ─────────────────────────────────────────────────
function PlaygroundDrawer({ target, onClose }: { target: PlaygroundTarget | null; onClose: () => void }) {
  const callTrace = useCallTrace(target?.call_id ?? null);
  const evalTrace = useEvalTrial(target?.eval_run ?? null, target?.eval_run ? target?.trial ?? null : null);
  const linked = target?.call_id ? callTrace : target?.eval_run ? evalTrace : null;
  const trace = linked?.trace ?? null;
  const replay = useReplay(trace);
  const { loadTurn, turnIdx, phase, setPhase, lang, setLang, messages, setMessages, running, result, error, run } = replay;
  const loadedKey = useRef<string | null>(null);

  // prefill from the trace whenever a new call / turn is opened
  useEffect(() => {
    if (!trace || !target) return;
    const key = `${target.eval_run ?? ""}:${trace.call_id}:${target.turn ?? ""}`;
    if (loadedKey.current === key) return;
    loadedKey.current = key;
    loadTurn(target.turn ?? null);
  }, [trace, target, loadTurn]);

  useEffect(() => {
    if (!target) loadedKey.current = null;
  }, [target]);

  const original = originalOutput(replay.turn);
  const llmTurns = useMemo(() => trace?.turns.filter((t) => t.user_text) ?? [], [trace]);

  return (
    <SlideOver
      open={!!target}
      onClose={onClose}
      width="w-[680px]"
      title={
        <span className="flex min-w-0 items-center gap-2">
          Playground
          {trace && (
            <span className="truncate font-normal text-zinc-400">
              {trace.borrower_name ?? trace.scenario_id} · <span className="font-mono text-[11.5px]">{trace.call_id}</span>
            </span>
          )}
        </span>
      }
      footer={
        <div className="flex items-center gap-2">
          <span className="text-[11.5px] text-zinc-500">Runs the saved system_prompt.j2 for this call's customer</span>
          <button onClick={run} disabled={running || !trace || !messages.length} className={cx(primaryBtnCls, "ml-auto")}>
            {running ? <Loader2 size={13} className="animate-spin" /> : <Play size={13} />}
            Run Turn
          </button>
        </div>
      }
    >
      {linked?.loading && !trace && <p className="py-8 text-center text-[12.5px] text-zinc-500">Loading call…</p>}
      {linked?.error && !trace && <ErrorNote>{linked.error}</ErrorNote>}
      {trace && (
        <div className="space-y-4">
          <div className="grid grid-cols-2 gap-2">
            <label className="col-span-2 flex flex-col gap-1">
              <span className="text-[10.5px] font-medium uppercase tracking-[0.1em] text-zinc-500">Turn</span>
              <select value={turnIdx ?? ""} onChange={(e) => loadTurn(Number(e.target.value))} className={inputCls}>
                {llmTurns.map((t) => (
                  <option key={t.turn_idx} value={t.turn_idx}>
                    #{t.turn_idx} · {(t.user_text ?? "").slice(0, 70)}
                  </option>
                ))}
              </select>
            </label>
            <div className="col-span-2 flex flex-wrap items-center gap-2">
              <Segmented<Context> value={phase} onChange={setPhase} size="xs" options={[["AUTH", "AUTH"], ["LOAN", "LOAN"]]} />
              <Segmented<Lang> value={lang} onChange={setLang} size="xs" options={[["en-IN", "EN"], ["hi-IN", "HI"]]} />
              <ModelSelect replay={replay} className="min-w-0 flex-1" />
            </div>
          </div>

          <div>
            <Label>Messages sent to the model · {messages.length}</Label>
            <MessageEditor messages={messages} onChange={setMessages} />
          </div>

          {error && <ErrorNote>{error}</ErrorNote>}
          <div className="grid gap-3">
            <div>
              <Label>New run</Label>
              {result ? <RunResult res={result} /> : <p className="text-[12px] text-zinc-500">Run the turn to compare with what happened on the call.</p>}
            </div>
            {original && (
              <div>
                <Label>Original (recorded on the call)</Label>
                <TaggedText text={original} />
              </div>
            )}
          </div>
        </div>
      )}
    </SlideOver>
  );
}
