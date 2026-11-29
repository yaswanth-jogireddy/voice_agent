import { useEffect, useRef, type ReactNode } from "react";
import { Bot, HelpCircle, Phone, User, Wrench, X, Zap } from "lucide-react";
import type { TranscriptItem } from "../types";

export function cx(...xs: (string | false | null | undefined)[]) {
  return xs.filter(Boolean).join(" ");
}

export const hasDevanagari = (s: string) => /[ऀ-ॿ]/.test(s);

export const inputCls =
  "w-full rounded-lg bg-ink-850 px-2.5 py-1.5 text-[12.5px] text-slate-100 ring-1 ring-ink-700 focus:outline-none focus:ring-lumen-500/50 disabled:opacity-50 [color-scheme:dark]";
export const btnCls =
  "inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-[12.5px] font-medium text-slate-300 ring-1 ring-ink-700 hover:bg-ink-800 hover:text-white disabled:cursor-not-allowed disabled:opacity-40";
export const primaryBtnCls =
  "inline-flex items-center gap-1.5 rounded-lg bg-zinc-100 px-3 py-1.5 text-[12.5px] font-semibold text-zinc-900 hover:bg-white disabled:cursor-not-allowed disabled:bg-ink-700 disabled:text-zinc-500";
export const linkBtnCls =
  "inline-flex items-center gap-1 rounded-md px-2 py-1 text-[12px] font-medium text-zinc-300 ring-1 ring-ink-600 hover:bg-ink-800 hover:text-white";

/** Compact "?" hint — the only place explanatory text is allowed. */
export function Tip({ text, className }: { text: string; className?: string }) {
  return (
    <span title={text} aria-label={text} className={cx("inline-flex cursor-help text-slate-500 hover:text-slate-300", className)}>
      <HelpCircle size={12} />
    </span>
  );
}

export function Segmented<T extends string | number>({
  value,
  options,
  onChange,
  size = "sm",
}: {
  value: T;
  options: [T, string][];
  onChange: (v: T) => void;
  size?: "sm" | "xs";
}) {
  return (
    <div className="inline-flex shrink-0 rounded-lg bg-ink-850 p-0.5 ring-1 ring-ink-700">
      {options.map(([v, label]) => (
        <button
          key={String(v)}
          type="button"
          onClick={() => onChange(v)}
          className={cx(
            "rounded-md font-medium transition",
            size === "xs" ? "px-2 py-0.5 text-[11px]" : "px-2.5 py-1 text-[12px]",
            value === v ? "bg-ink-700 text-white" : "text-slate-400 hover:text-slate-200",
          )}
        >
          {label}
        </button>
      ))}
    </div>
  );
}

export function Field({ label, hint, span, children, className }: { label: string; hint?: string; span?: boolean; children: ReactNode; className?: string }) {
  return (
    <label className={cx("flex min-w-0 flex-col gap-1", span && "col-span-2", className)}>
      <span className="flex items-center gap-1 text-[10.5px] font-medium uppercase tracking-wider text-slate-500">
        {label}
        {hint && <Tip text={hint} />}
      </span>
      {children}
    </label>
  );
}

/** Right-side slide-over panel with backdrop; Esc / backdrop click closes. */
export function SlideOver({ open, title, onClose, children, footer, width = "w-[400px]" }: { open: boolean; title: ReactNode; onClose: () => void; children: ReactNode; footer?: ReactNode; width?: string }) {
  useEffect(() => {
    if (!open) return;
    const h = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, [open, onClose]);
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex justify-end">
      <div className="absolute inset-0 bg-black/50" onClick={onClose} />
      <aside className={cx("relative flex h-full max-w-full flex-col border-l border-ink-700 bg-ink-900", width)}>
        <header className="flex items-center gap-2 border-b border-ink-800 px-4 py-3">
          <div className="min-w-0 flex-1 truncate text-[13px] font-semibold text-slate-100">{title}</div>
          <button onClick={onClose} className="grid h-7 w-7 place-items-center rounded-lg text-slate-400 hover:bg-ink-800 hover:text-white" aria-label="Close">
            <X size={15} />
          </button>
        </header>
        <div className="scroll-thin min-h-0 flex-1 overflow-y-auto px-4 py-4">{children}</div>
        {footer && <footer className="border-t border-ink-800 px-4 py-3">{footer}</footer>}
      </aside>
    </div>
  );
}

export function SectionLabel({ children, right }: { children: ReactNode; right?: ReactNode }) {
  return (
    <div className="mb-2 flex items-center gap-2">
      <span className="text-[10.5px] font-semibold uppercase tracking-[0.12em] text-slate-500">{children}</span>
      {right && <span className="ml-auto">{right}</span>}
    </div>
  );
}

export function ErrorNote({ children }: { children: ReactNode }) {
  return <div className="whitespace-pre-wrap rounded-lg bg-rose-500/10 px-3 py-2 font-mono text-[11.5px] text-rose-200 ring-1 ring-rose-400/25">{children}</div>;
}

export const fmtSec = (s?: number | null) => {
  if (s == null || !Number.isFinite(s)) return "—";
  const t = Math.max(0, Math.round(s));
  return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, "0")}`;
};

export function Card({
  title,
  icon,
  right,
  children,
  className,
  bodyClassName,
}: {
  title?: ReactNode;
  icon?: ReactNode;
  right?: ReactNode;
  children: ReactNode;
  className?: string;
  bodyClassName?: string;
}) {
  return (
    <section className={cx("rounded-xl border border-ink-700 bg-ink-900", className)}>
      {title && (
        <header className="flex items-center justify-between gap-2 px-4 pt-3.5 pb-2">
          <h3 className="flex items-center gap-2 text-[11px] font-semibold uppercase tracking-[0.12em] text-slate-400">
            {icon}
            {title}
          </h3>
          {right}
        </header>
      )}
      <div className={cx("px-4 pb-4", bodyClassName)}>{children}</div>
    </section>
  );
}

// Plain badges: a quiet outline. Colour only where it carries meaning
// (red = failure, amber = warning); every other tone is neutral grey.
const TONES: Record<string, string> = {
  red: "text-red-300 ring-red-400/35",
  amber: "text-amber-200 ring-amber-400/30",
  green: "text-zinc-200 ring-zinc-500/50",
  blue: "text-zinc-300 ring-zinc-600",
  violet: "text-zinc-300 ring-zinc-600",
  slate: "text-zinc-400 ring-zinc-700",
};

export function Badge({ tone = "slate", children, className }: { tone?: keyof typeof TONES | string; children: ReactNode; className?: string }) {
  return (
    <span className={cx("inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[11px] font-medium ring-1 ring-inset whitespace-nowrap", TONES[tone] ?? TONES.slate, className)}>
      {children}
    </span>
  );
}

export const OUTCOME_TONE: Record<string, string> = {
  will_pay_on_time: "green",
  already_paid: "green",
  promised_later_date: "blue",
  escalated: "amber",
  financial_hardship: "amber",
  disputed: "amber",
  wrong_number: "violet",
  related_party: "violet",
  wrong_number_or_family: "violet", // older stored calls
  callback_requested: "blue",
  caller_ended_or_rude: "red",
  no_response: "slate",
  verification_failed: "red",
};

export function OutcomeBadge({ outcome }: { outcome?: string | null }) {
  if (!outcome) return <Badge>pending</Badge>;
  return <Badge tone={OUTCOME_TONE[outcome] ?? "slate"}>{outcome.replace(/_/g, " ")}</Badge>;
}

export function JsonView({ data, className }: { data: unknown; className?: string }) {
  return (
    <pre className={cx("scroll-thin max-h-80 overflow-auto rounded-xl bg-ink-950/80 p-3 font-mono text-[11.5px] leading-relaxed text-slate-300 ring-1 ring-ink-700/60", className)}>
      {JSON.stringify(data, null, 2)}
    </pre>
  );
}

export function Stat({ label, value, sub, tone }: { label: string; value: ReactNode; sub?: ReactNode; tone?: "good" | "bad" | "warn" }) {
  return (
    <div className="rounded-xl border border-ink-700 bg-ink-900 px-3.5 py-3">
      <div className="text-[10.5px] font-medium uppercase tracking-[0.1em] text-zinc-500">{label}</div>
      <div className={cx("mt-1 text-xl font-semibold tabular-nums text-zinc-100", tone === "bad" && "text-red-300", tone === "warn" && "text-amber-200")}>{value}</div>
      {sub && <div className="mt-0.5 text-[11px] text-slate-500">{sub}</div>}
    </div>
  );
}

export const fmtMs = (v?: number | null) => (v == null ? "—" : `${Math.round(v)} ms`);

function clock(ts: number, t0: number) {
  const s = Math.max(0, Math.round(ts - t0));
  return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
}

/** The call transcript: agent/borrower bubbles, inline tool rows, live streaming text. */
export function TranscriptView({
  items,
  liveAgent,
  liveUser,
  startedAt,
  autoScroll = true,
  className,
  emptyHint,
}: {
  items: TranscriptItem[];
  liveAgent?: string | null;
  liveUser?: string | null;
  startedAt?: number | null;
  autoScroll?: boolean;
  className?: string;
  emptyHint?: ReactNode;
}) {
  const end = useRef<HTMLDivElement>(null);
  const t0 = startedAt ?? items[0]?.ts ?? Date.now() / 1000;
  useEffect(() => {
    if (autoScroll) end.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [items.length, liveAgent, liveUser, autoScroll]);

  if (!items.length && !liveAgent && !liveUser) {
    return <div className={cx("flex h-full items-center justify-center text-sm text-slate-500", className)}>{emptyHint ?? "No transcript yet."}</div>;
  }
  return (
    <div className={cx("scroll-thin space-y-3 overflow-y-auto pr-1", className)}>
      {items.map((it, i) => {
        if (it.role === "tool") {
          const status = String((it.result as any)?.status ?? "");
          const tone = /fail|error|not_|clarify/.test(status) ? "text-amber-300" : "text-zinc-300";
          return (
            <div key={`t${i}`} className="flex items-center justify-center gap-2 py-0.5 text-[11.5px] text-slate-400">
              <span className="h-px flex-1 bg-ink-700/70" />
              <span className="inline-flex max-w-full items-center gap-1.5 truncate rounded-full bg-ink-850 px-2 py-0.5 ring-1 ring-ink-700/70" title={it.mode ? `${it.mode} reply` : undefined}>
                <Wrench size={11} className={tone} />
                <span className="font-mono">{it.name}</span>
                <span className={cx("truncate", tone)}>{it.text.replace(/^.*?→\s*/, "→ ")}</span>
              </span>
              <span className="h-px flex-1 bg-ink-700/70" />
            </div>
          );
        }
        const agent = it.role === "assistant";
        return (
          <div key={it.id ?? `m${i}`} className={cx("flex gap-2.5", !agent && "flex-row-reverse")}>
            <div className={cx("mt-5 grid h-7 w-7 shrink-0 place-items-center rounded-full ring-1", agent ? "bg-lumen-500/15 text-lumen-300 ring-lumen-400/30" : "bg-zinc-500/10 text-zinc-300 ring-zinc-400/25")}>
              {agent ? <Bot size={14} /> : <User size={14} />}
            </div>
            <div className={cx("max-w-[82%]", !agent && "items-end text-right")}>
              <div className={cx("mb-1 flex flex-wrap items-center gap-1.5 text-[10.5px] text-slate-500", !agent && "justify-end")}>
                <span className="font-medium text-slate-400">{agent ? "Rhea" : "Borrower"}</span>
                <span className="tabular-nums">{clock(it.ts, t0)}</span>
                {agent && it.language && <Badge tone="slate">{it.language === "hi-IN" ? "HI" : "EN"}</Badge>}
                {agent && it.source === "static" && (
                  <span title={it.static_kind ? `static · ${it.static_kind.replace(/_/g, " ")}` : "static"}>
                    <Badge tone="blue">
                      <Zap size={10} />
                      static
                    </Badge>
                  </span>
                )}
                {agent && it.interrupted && <Badge tone="amber">barge-in</Badge>}
              </div>
              <div
                className={cx(
                  "inline-block rounded-2xl px-3.5 py-2 text-left text-[14px] leading-relaxed",
                  agent ? "rounded-tl-md bg-ink-800 text-slate-100 ring-1 ring-ink-700/80" : "rounded-tr-md bg-zinc-500/15 text-zinc-50 ring-1 ring-zinc-400/20",
                  it.interrupted && "opacity-75",
                  hasDevanagari(it.text) && "devanagari",
                )}
              >
                {it.text}
              </div>
            </div>
          </div>
        );
      })}
      {liveUser && (
        <div className="flex flex-row-reverse gap-2.5">
          <div className="mt-5 grid h-7 w-7 shrink-0 place-items-center rounded-full bg-zinc-500/10 text-zinc-300 ring-1 ring-zinc-400/25">
            <User size={14} />
          </div>
          <div className="max-w-[82%] text-right">
            <div className="mb-1 text-[10.5px] text-slate-500">Borrower · transcribing…</div>
            <div className={cx("inline-block rounded-2xl rounded-tr-md border border-dashed border-zinc-400/40 px-3.5 py-2 text-left text-[14px] text-zinc-100/80", hasDevanagari(liveUser) && "devanagari")}>{liveUser}</div>
          </div>
        </div>
      )}
      {liveAgent && (
        <div className="flex gap-2.5">
          <div className="mt-5 grid h-7 w-7 shrink-0 place-items-center rounded-full bg-lumen-500/15 text-lumen-300 ring-1 ring-lumen-400/30">
            <Bot size={14} />
          </div>
          <div className="max-w-[82%]">
            <div className="mb-1 text-[10.5px] text-slate-500">Rhea · speaking</div>
            <div className={cx("caret inline-block rounded-2xl rounded-tl-md bg-ink-800/70 px-3.5 py-2 text-[14px] leading-relaxed text-slate-200 ring-1 ring-lumen-400/30", hasDevanagari(liveAgent) && "devanagari")}>{liveAgent}</div>
          </div>
        </div>
      )}
      <div ref={end} />
    </div>
  );
}

export function EmptyState({ icon, title, children }: { icon?: ReactNode; title: string; children?: ReactNode }) {
  return (
    <div className="flex flex-col items-center justify-center gap-3 py-16 text-center">
      <div className="grid h-12 w-12 place-items-center rounded-2xl bg-ink-800 text-slate-400 ring-1 ring-ink-700">{icon ?? <Phone size={20} />}</div>
      <div className="text-sm font-medium text-slate-300">{title}</div>
      {children && <div className="max-w-md text-[13px] text-slate-500">{children}</div>}
    </div>
  );
}
