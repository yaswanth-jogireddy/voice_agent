import { TAG_RE } from "../traceUtils";
import type { ChatMessage } from "../types";
import { cx, hasDevanagari } from "./ui";

const IS_TAG = new RegExp(`^(?:${TAG_RE.source})$`);
const splitTags = (text: string) => text.split(new RegExp(`(${TAG_RE.source})`, "g")).filter((p) => p !== "");

/** Raw LLM text with control tags highlighted (block). */
export function TaggedText({ text, className }: { text: string; className?: string }) {
  return (
    <pre
      className={cx(
        "scroll-thin max-h-72 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-ink-950 p-3 font-mono text-[12px] leading-relaxed text-zinc-200 ring-1 ring-ink-700",
        hasDevanagari(text) && "devanagari",
        className,
      )}
    >
      {splitTags(text).map((p, i) =>
        IS_TAG.test(p) ? (
          <span key={i} className="rounded bg-zinc-500/20 px-0.5 text-zinc-200">
            {p}
          </span>
        ) : (
          <span key={i}>{p}</span>
        ),
      )}
    </pre>
  );
}

/** Spoken line with its control tags as small inline pills. */
export function TagInline({ text }: { text: string }) {
  return (
    <span className={cx(hasDevanagari(text) && "devanagari")}>
      {splitTags(text).map((p, i) =>
        IS_TAG.test(p) ? (
          <span
            key={i}
            className={cx(
              "mx-0.5 inline-block rounded px-1 align-[1px] font-mono text-[10px] ring-1 ring-inset",
              /HANGUP|TRANSFER/.test(p) ? "text-amber-200 ring-amber-400/40" : "text-zinc-400 ring-zinc-700",
            )}
          >
            {p}
          </span>
        ) : (
          <span key={i}>{p}</span>
        ),
      )}
    </span>
  );
}

const ROLE_TONE: Record<string, string> = { user: "text-zinc-300", assistant: "text-zinc-100", tool_call: "text-amber-200", tool_output: "text-amber-100/80", system: "text-zinc-400" };

export function MessageList({ messages }: { messages: ChatMessage[] }) {
  return (
    <div className="space-y-1.5">
      {messages.map((m, i) => (
        <div key={i} className="rounded-lg bg-ink-850 px-2.5 py-1.5 ring-1 ring-ink-700">
          <div className={cx("font-mono text-[10.5px] uppercase tracking-wider", ROLE_TONE[m.role] ?? "text-zinc-400")}>
            {m.role}
            {"name" in m && m.name ? ` · ${m.name}` : ""}
          </div>
          <div className={cx("mt-0.5 whitespace-pre-wrap break-words text-[12px] leading-relaxed text-zinc-300", "content" in m && hasDevanagari(m.content) && "devanagari")}>
            {"content" in m ? m.content : "arguments" in m ? m.arguments : m.output}
          </div>
        </div>
      ))}
    </div>
  );
}
