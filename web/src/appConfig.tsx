import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { api, errorText } from "./api";
import type { AppConfig, PipelineConfig, ProviderCatalog, ProviderInfo } from "./types";

const EMPTY_CATALOG: ProviderCatalog = { stt: [], tts: [], llm: [] };
const FALLBACK: AppConfig = { mode: "demo", pipeline: null, defaults: null, catalog: EMPTY_CATALOG };

/** Fill fields an older backend may not send yet, so the UI never sees undefined. */
export function normalizePipeline(p: Partial<PipelineConfig> | null | undefined, base?: PipelineConfig | null): PipelineConfig | null {
  const src = { ...(base ?? {}), ...(p ?? {}) } as Partial<PipelineConfig>;
  if (!src.llm_model && !src.stt_model && !src.tts_model) return base ?? null;
  return {
    stt_provider: src.stt_provider ?? "sarvam",
    stt_model: src.stt_model ?? "",
    stt_min_endpointing_ms: num(src.stt_min_endpointing_ms, 230),
    interruption_min_words: num(src.interruption_min_words, 2),
    tts_provider: src.tts_provider ?? "smallest",
    tts_model: src.tts_model ?? "",
    tts_voice: src.tts_voice ?? "",
    tts_speed: num(src.tts_speed, 0.9),
    tts_language_mode: (src.tts_language_mode as PipelineConfig["tts_language_mode"]) ?? "tag",
    tts_use_continuations: typeof src.tts_use_continuations === "boolean" ? src.tts_use_continuations : false,
    llm_provider: src.llm_provider ?? "",
    llm_model: src.llm_model ?? "",
    llm_temperature: num(src.llm_temperature, 1),
    llm_thinking_level: src.llm_thinking_level ?? "minimal",
    noise_cancellation: typeof src.noise_cancellation === "boolean" ? src.noise_cancellation : false,
    silence_checkin_s: num(src.silence_checkin_s, 8),
    silence_hangup_s: num(src.silence_hangup_s, 12),
    max_call_s: num(src.max_call_s, 300),
    max_user_turns: num(src.max_user_turns, 16),
  };
}

const num = (v: unknown, d: number) => (typeof v === "number" && Number.isFinite(v) ? v : d);

interface AppConfigState {
  config: AppConfig;
  loaded: boolean;
  /** /api/config unreachable → demo fallback */
  offline: boolean;
  isDev: boolean;
  /** the active, server-persisted engine config */
  pipeline: PipelineConfig | null;
  updatePipeline: (patch: Partial<PipelineConfig>) => void;
  pipelineStatus: "idle" | "saving" | "saved" | "error";
  pipelineError: string | null;
}

const Ctx = createContext<AppConfigState>({
  config: FALLBACK,
  loaded: false,
  offline: false,
  isDev: false,
  pipeline: null,
  updatePipeline: () => {},
  pipelineStatus: "idle",
  pipelineError: null,
});

export function AppConfigProvider({ children }: { children: ReactNode }) {
  const [config, setConfig] = useState<AppConfig>(FALLBACK);
  const [loaded, setLoaded] = useState(false);
  const [offline, setOffline] = useState(false);
  const [pipeline, setPipeline] = useState<PipelineConfig | null>(null);
  const [pipelineStatus, setStatus] = useState<AppConfigState["pipelineStatus"]>("idle");
  const [pipelineError, setPipelineError] = useState<string | null>(null);
  const pending = useRef<Partial<PipelineConfig>>({});
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    let alive = true;
    api
      .config()
      .then((c) => {
        if (!alive) return;
        const defaults = normalizePipeline(c?.defaults);
        const cfg: AppConfig = {
          mode: c?.mode === "dev" ? "dev" : "demo",
          defaults,
          pipeline: normalizePipeline(c?.pipeline, defaults),
          catalog: { ...EMPTY_CATALOG, ...(c?.catalog ?? {}) },
        };
        setConfig(cfg);
        setPipeline(cfg.pipeline);
        setLoaded(true);
      })
      .catch(() => {
        if (!alive) return;
        setConfig(FALLBACK);
        setOffline(true);
        setLoaded(true);
      });
    return () => {
      alive = false;
    };
  }, []);

  const flush = useCallback(async () => {
    const patch = pending.current;
    pending.current = {};
    if (!Object.keys(patch).length) return;
    setStatus("saving");
    try {
      const saved = await api.savePipeline(patch);
      // keep any edits made while the request was in flight
      setPipeline((cur) => normalizePipeline({ ...saved, ...pending.current }, cur));
      setPipelineError(null);
      setStatus("saved");
    } catch (e) {
      setPipelineError(errorText(e));
      setStatus("error");
    }
  }, []);

  const updatePipeline = useCallback(
    (patch: Partial<PipelineConfig>) => {
      setPipeline((cur) => (cur ? { ...cur, ...patch } : cur));
      pending.current = { ...pending.current, ...patch };
      if (timer.current) clearTimeout(timer.current);
      timer.current = setTimeout(flush, 300);
    },
    [flush],
  );

  return (
    <Ctx.Provider
      value={{ config, loaded, offline, isDev: config.mode === "dev", pipeline, updatePipeline, pipelineStatus, pipelineError }}
    >
      {children}
    </Ctx.Provider>
  );
}

export const useAppConfig = () => useContext(Ctx);

export const findProvider = (list: ProviderInfo[], id: string | undefined) => list.find((p) => p.id === id);

export function voicesFor(p: ProviderInfo | undefined, model: string) {
  if (!p?.voices) return [];
  return p.voices[model] ?? Object.values(p.voices)[0] ?? [];
}

/** "deepseek-ai/DeepSeek-V4.1-Flash-1017-fast" → "DeepSeek-V4.1"; "gemini-3.5-flash-lite" stays. */
export function shortModel(model: string | undefined | null) {
  if (!model) return "—";
  const last = model.split("/").pop() ?? model;
  const ds = last.match(/^(deepseek-v[\d.]+)/i);
  if (ds) return ds[1].replace(/^deepseek/i, "DeepSeek");
  return last.replace(/-(\d{4}|fast|instruct|preview)$/i, "");
}
