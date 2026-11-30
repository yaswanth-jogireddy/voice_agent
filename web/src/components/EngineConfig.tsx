import { AudioLines, Brain, Check, ChevronDown, Hourglass, Loader2, Mic, TriangleAlert } from "lucide-react";
import { useState } from "react";
import { findProvider, shortModel, useAppConfig, voicesFor } from "../appConfig";
import type { PipelineConfig, ProviderInfo } from "../types";
import { Field, SlideOver, Tip, cx, inputCls } from "./ui";

const LANG_MODES = [
  { id: "tag", label: "Follow <LANG> tag" },
  { id: "auto", label: "Auto" },
  { id: "hi", label: "Hindi" },
  { id: "en", label: "English" },
];
const THINKING = ["minimal", "low", "medium", "high"];

export function enginePillLabel(p: PipelineConfig | null) {
  if (!p) return "Engine";
  return [shortModel(p.llm_model), p.stt_model || p.stt_provider, p.tts_voice || p.tts_provider].filter(Boolean).join(" · ");
}

export function EnginePill({ onOpen }: { onOpen: () => void }) {
  const { pipeline, offline, pipelineStatus } = useAppConfig();
  return (
    <button
      onClick={onOpen}
      title="Engine & Voice Config"
      className="inline-flex min-w-0 max-w-full items-center gap-1.5 rounded-full bg-ink-850 px-2.5 py-1.5 text-[12px] text-slate-200 ring-1 ring-ink-700 hover:bg-ink-800 sm:max-w-[360px] sm:px-3"
    >
      <span className={cx("h-1.5 w-1.5 shrink-0 rounded-full", offline ? "bg-rose-400" : pipelineStatus === "error" ? "bg-amber-400" : "bg-lumen-400")} />
      <span className="truncate font-mono">{offline ? "API offline" : enginePillLabel(pipeline)}</span>
      <ChevronDown size={13} className="shrink-0 text-slate-500" />
    </button>
  );
}

function ProviderSelect({ list, value, onChange }: { list: ProviderInfo[]; value: string; onChange: (id: string) => void }) {
  return (
    <select value={value} onChange={(e) => onChange(e.target.value)} className={inputCls}>
      {list.map((p) => (
        <option key={p.id} value={p.id} disabled={!p.available} title={p.available ? p.note ?? undefined : p.reason ?? "unavailable"}>
          {p.label}
          {p.available ? "" : " — unavailable"}
        </option>
      ))}
      {!list.some((p) => p.id === value) && <option value={value}>{value || "—"}</option>}
    </select>
  );
}

function ModelSelect({ provider, value, onChange }: { provider?: ProviderInfo; value: string; onChange: (m: string) => void }) {
  const models = provider?.models ?? [];
  return (
    <select value={value} onChange={(e) => onChange(e.target.value)} className={cx(inputCls, "font-mono")}>
      {models.map((m) => (
        <option key={m.id} value={m.id} title={m.note ?? undefined}>
          {m.label}
        </option>
      ))}
      {!models.some((m) => m.id === value) && <option value={value}>{value || "—"}</option>}
    </select>
  );
}

const CUSTOM_VOICE = "__custom__";

/** Catalog voices as a real dropdown (all of them, whatever is selected). "Other voice ID…"
 *  switches to a text box for any voice the provider has that the catalog doesn't list. */
function VoiceSelect({ voices, value, onChange }: { voices: { id: string; label: string }[]; value: string; onChange: (v: string) => void }) {
  const known = voices.some((v) => v.id === value);
  const [typing, setTyping] = useState(false);
  if (typing || voices.length === 0) {
    return (
      <div className="flex gap-1.5">
        <input autoFocus value={value} placeholder="voice id" onChange={(e) => onChange(e.target.value.trim())} className={cx(inputCls, "min-w-0 flex-1 font-mono")} />
        {voices.length > 0 && (
          <button type="button" onClick={() => setTyping(false)} title="Back to the voice list" className="shrink-0 rounded-md px-2 text-[11.5px] text-slate-400 ring-1 ring-ink-700 hover:bg-ink-800 hover:text-slate-200">
            List
          </button>
        )}
      </div>
    );
  }
  return (
    <select
      value={value}
      onChange={(e) => (e.target.value === CUSTOM_VOICE ? setTyping(true) : onChange(e.target.value))}
      title={voices.find((v) => v.id === value)?.label}
      className={cx(inputCls, "font-mono")}
    >
      {voices.map((v) => (
        <option key={v.id} value={v.id}>
          {v.label && v.label !== v.id ? `${v.id} — ${v.label}` : v.id}
        </option>
      ))}
      {!known && <option value={value}>{value ? `${value} (custom)` : "—"}</option>}
      <option value={CUSTOM_VOICE}>Other voice ID…</option>
    </select>
  );
}

function Section({ icon, title, children }: { icon: React.ReactNode; title: string; children: React.ReactNode }) {
  return (
    <section className="space-y-3 border-b border-ink-800 pb-4 last:border-0">
      <h4 className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-[0.12em] text-slate-400">
        {icon}
        {title}
      </h4>
      <div className="grid grid-cols-2 gap-3">{children}</div>
    </section>
  );
}

function Slider({ value, min, max, step, onChange, fmt }: { value: number; min: number; max: number; step: number; onChange: (v: number) => void; fmt: (v: number) => string }) {
  return (
    <div className="flex items-center gap-2">
      <input type="range" min={min} max={max} step={step} value={value} onChange={(e) => onChange(Number(e.target.value))} className="min-w-0 flex-1 accent-[var(--color-lumen-500)]" />
      <span className="w-14 shrink-0 text-right font-mono text-[11.5px] tabular-nums text-slate-300">{fmt(value)}</span>
    </div>
  );
}

function Toggle({ checked, onChange, label, hint }: { checked: boolean; onChange: (v: boolean) => void; label: string; hint?: string }) {
  return (
    <label className="col-span-2 flex cursor-pointer items-center gap-2 text-[12.5px] text-slate-300">
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} className="h-3.5 w-3.5 accent-[var(--color-lumen-500)]" />
      {label}
      {hint && <Tip text={hint} />}
    </label>
  );
}

export function EngineDrawer({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { config, pipeline: p, updatePipeline, pipelineStatus, pipelineError, loaded } = useAppConfig();
  const cat = config.catalog;
  const stt = findProvider(cat.stt, p?.stt_provider);
  const tts = findProvider(cat.tts, p?.tts_provider);
  const llm = findProvider(cat.llm, p?.llm_provider);
  const voices = voicesFor(tts, p?.tts_model ?? "");
  const langModes = cat.tts_language_modes?.length ? cat.tts_language_modes : LANG_MODES;
  const thinking = cat.thinking_levels?.length ? cat.thinking_levels : THINKING;

  const pick = (kind: "stt" | "tts" | "llm", id: string) => {
    const prov = findProvider(cat[kind], id);
    const patch: Partial<PipelineConfig> = { [`${kind}_provider`]: id, [`${kind}_model`]: prov?.default_model ?? prov?.models[0]?.id ?? "" } as Partial<PipelineConfig>;
    if (kind === "tts") patch.tts_voice = prov?.default_voice ?? voicesFor(prov, patch.tts_model as string)[0]?.id ?? "";
    updatePipeline(patch);
  };

  const status =
    pipelineStatus === "saving" ? (
      <span className="inline-flex items-center gap-1.5 text-slate-400">
        <Loader2 size={12} className="animate-spin" /> Saving
      </span>
    ) : pipelineStatus === "error" ? (
      <span className="inline-flex items-center gap-1.5 text-amber-300" title={pipelineError ?? undefined}>
        <TriangleAlert size={12} /> Not saved — {pipelineError}
      </span>
    ) : pipelineStatus === "saved" ? (
      <span className="inline-flex items-center gap-1.5 text-zinc-300">
        <Check size={12} /> Saved · used by the next call
      </span>
    ) : (
      <span className="text-slate-500">Changes save automatically</span>
    );

  return (
    <SlideOver open={open} onClose={onClose} title="Engine & Voice Config" footer={<div className="truncate text-[12px]">{status}</div>}>
      {!p ? (
        <p className="py-8 text-center text-[12.5px] text-slate-500">{loaded ? "Engine config unavailable — is the API running?" : "Loading…"}</p>
      ) : (
        <div className="space-y-4">
          <Section icon={<Mic size={12} />} title="ASR (STT)">
            <Field label="Provider" span>
              <ProviderSelect list={cat.stt} value={p.stt_provider} onChange={(id) => pick("stt", id)} />
            </Field>
            <Field label="Model" span>
              <ModelSelect provider={stt} value={p.stt_model} onChange={(m) => updatePipeline({ stt_model: m })} />
            </Field>
            <Field label="Endpointing" hint="Minimum delay after end-of-speech before the turn is committed." span>
              <Slider value={p.stt_min_endpointing_ms} min={0} max={1000} step={10} onChange={(v) => updatePipeline({ stt_min_endpointing_ms: v })} fmt={(v) => `${v} ms`} />
            </Field>
            <Field label="Interruption" hint="Words the caller must say before Rhea stops talking (filters backchannels)." span>
              <Slider value={p.interruption_min_words} min={1} max={5} step={1} onChange={(v) => updatePipeline({ interruption_min_words: v })} fmt={(v) => `${v} word${v > 1 ? "s" : ""}`} />
            </Field>
          </Section>

          <Section icon={<AudioLines size={12} />} title="Voice (TTS)">
            <Field label="Provider" span>
              <ProviderSelect list={cat.tts} value={p.tts_provider} onChange={(id) => pick("tts", id)} />
            </Field>
            <Field label="Model" span>
              <ModelSelect
                provider={tts}
                value={p.tts_model}
                onChange={(m) => {
                  const vs = voicesFor(tts, m);
                  updatePipeline({ tts_model: m, tts_voice: vs.some((v) => v.id === p.tts_voice) ? p.tts_voice : tts?.default_voice ?? vs[0]?.id ?? p.tts_voice });
                }}
              />
            </Field>
            <Field label="Voice" span>
              <VoiceSelect voices={voices} value={p.tts_voice} onChange={(v) => updatePipeline({ tts_voice: v })} />
            </Field>
            <Field label="Language mode" hint="Follow <LANG> tag switches the TTS language with each reply; the others pin it." span>
              <select value={p.tts_language_mode} onChange={(e) => updatePipeline({ tts_language_mode: e.target.value as PipelineConfig["tts_language_mode"] })} className={inputCls}>
                {langModes.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.label}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Speed" span>
              <Slider value={p.tts_speed} min={0.6} max={1.3} step={0.05} onChange={(v) => updatePipeline({ tts_speed: v })} fmt={(v) => `${v.toFixed(2)}×`} />
            </Field>
            {p.tts_provider === "smallest" && (
              <div className="col-span-2 space-y-1">
                <Toggle checked={p.tts_use_continuations} onChange={(v) => updatePipeline({ tts_use_continuations: v })} label="TTS Continuations" />
                <p className="pl-[22px] text-[11px] leading-snug text-slate-500">Off (default): even pacing and warm socket reuse. On: streams mid-sentence chunks earlier, but first clause can rush.</p>
              </div>
            )}
          </Section>

          <Section icon={<Brain size={12} />} title="LLM">
            <Field label="Provider" span>
              <ProviderSelect list={cat.llm} value={p.llm_provider} onChange={(id) => pick("llm", id)} />
            </Field>
            <Field label="Model" span>
              <ModelSelect provider={llm} value={p.llm_model} onChange={(m) => updatePipeline({ llm_model: m })} />
            </Field>
            <Field label="Temperature" span>
              <Slider value={p.llm_temperature} min={0} max={2} step={0.1} onChange={(v) => updatePipeline({ llm_temperature: Math.round(v * 10) / 10 })} fmt={(v) => v.toFixed(1)} />
            </Field>
            {llm?.supports_thinking && (
              <Field label="Thinking" span>
                <select value={p.llm_thinking_level} onChange={(e) => updatePipeline({ llm_thinking_level: e.target.value })} className={inputCls}>
                  {thinking.map((t) => (
                    <option key={t} value={t}>
                      {t}
                    </option>
                  ))}
                </select>
              </Field>
            )}
          </Section>

          <Section icon={<Hourglass size={12} />} title="Silence & limits">
            <Field label="Are you still there?" hint="Silence after Rhea finishes before she checks in. What she is told to say is in Prompt → Silence lines." span>
              <Slider value={p.silence_checkin_s} min={3} max={30} step={1} onChange={(v) => updatePipeline({ silence_checkin_s: v })} fmt={(v) => `${v} s`} />
            </Field>
            <Field label="Hang up after" hint="More silence after the check-in before the goodbye and hang-up." span>
              <Slider value={p.silence_hangup_s} min={3} max={30} step={1} onChange={(v) => updatePipeline({ silence_hangup_s: v })} fmt={(v) => `${v} s`} />
            </Field>
            <Field label="Max call length" hint="The call wraps up and hangs up at this length." span>
              <Slider value={p.max_call_s} min={60} max={900} step={30} onChange={(v) => updatePipeline({ max_call_s: v })} fmt={(v) => `${(v / 60).toFixed(v % 60 ? 1 : 0)} min`} />
            </Field>
            <Field label="Max caller turns" hint="The call wraps up and hangs up after this many caller turns, so no call loops forever." span>
              <Slider value={p.max_user_turns} min={4} max={40} step={1} onChange={(v) => updatePipeline({ max_user_turns: v })} fmt={(v) => `${v} turns`} />
            </Field>
          </Section>

          <section className="grid grid-cols-2 gap-2.5">
            <Toggle checked={p.noise_cancellation} onChange={(v) => updatePipeline({ noise_cancellation: v })} label="Noise cancellation" hint="Krisp BVC on the caller's mic; adds ~0.9 s before the greeting." />
          </section>
        </div>
      )}
    </SlideOver>
  );
}
