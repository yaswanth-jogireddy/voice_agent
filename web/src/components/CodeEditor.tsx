import { useLayoutEffect, useRef, useState, type KeyboardEvent, type RefObject } from "react";
import { cx } from "./ui";

const FONT = "font-mono text-[12px] leading-[1.6]";

/**
 * Monospace textarea with a line-number gutter. Tab = 2 spaces, Ctrl/Cmd+S = save.
 * `wrap` (default on) soft-wraps long lines so the whole prompt is readable without
 * horizontal scrolling; a hidden mirror measures each logical line's wrapped height so
 * the line numbers stay aligned with the text.
 */
export function CodeEditor({
  value,
  onChange,
  onSave,
  taRef,
  errorLine,
  readOnly,
  wrap = true,
  className,
}: {
  value: string;
  onChange?: (v: string) => void;
  onSave?: () => void;
  taRef?: RefObject<HTMLTextAreaElement | null>;
  errorLine?: number | null;
  readOnly?: boolean;
  wrap?: boolean;
  className?: string;
}) {
  const gutter = useRef<HTMLDivElement>(null);
  const ownTa = useRef<HTMLTextAreaElement | null>(null);
  const mirror = useRef<HTMLDivElement>(null);
  const lines = value.split("\n");
  const [heights, setHeights] = useState<number[] | null>(null);

  // measure wrapped line heights (re-run on text change and on resize)
  useLayoutEffect(() => {
    if (!wrap) {
      setHeights(null);
      return;
    }
    const ta = ownTa.current;
    const m = mirror.current;
    if (!ta || !m) return;
    const measure = () => {
      const style = getComputedStyle(ta);
      const inner = ta.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
      m.style.width = `${Math.max(0, inner)}px`;
      setHeights(Array.from(m.children, (c) => (c as HTMLElement).offsetHeight));
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(ta);
    return () => ro.disconnect();
  }, [value, wrap]);

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
      e.preventDefault();
      onSave?.();
      return;
    }
    if (e.key === "Tab" && !e.shiftKey && !readOnly) {
      e.preventDefault();
      const ta = e.currentTarget;
      const { selectionStart: s, selectionEnd: end } = ta;
      onChange?.(value.slice(0, s) + "  " + value.slice(end));
      requestAnimationFrame(() => {
        ta.selectionStart = ta.selectionEnd = s + 2;
      });
    }
  };

  return (
    <div className={cx("relative flex min-h-0 overflow-hidden rounded-xl bg-ink-950/80 ring-1 ring-ink-700/60 focus-within:ring-lumen-500/40", className)}>
      <div ref={gutter} aria-hidden className={cx("select-none overflow-hidden border-r border-ink-800 bg-ink-900/60 py-3 pl-2 pr-2 text-right text-slate-600", FONT)}>
        {lines.map((_, i) => (
          <div
            key={i}
            style={heights?.[i] ? { height: heights[i] } : undefined}
            className={cx(errorLine === i + 1 && "rounded bg-rose-500/20 text-rose-300")}
          >
            {i + 1}
          </div>
        ))}
        <div className="h-6" />
      </div>
      <textarea
        ref={(el) => {
          ownTa.current = el;
          if (taRef) (taRef as { current: HTMLTextAreaElement | null }).current = el;
        }}
        value={value}
        readOnly={readOnly}
        onChange={(e) => onChange?.(e.target.value)}
        onKeyDown={onKeyDown}
        onScroll={(e) => {
          if (gutter.current) gutter.current.scrollTop = e.currentTarget.scrollTop;
        }}
        spellCheck={false}
        wrap={wrap ? "soft" : "off"}
        className={cx(
          "scroll-thin min-w-0 flex-1 resize-none bg-transparent px-3 py-3 text-slate-200 outline-none",
          FONT,
          wrap && "whitespace-pre-wrap break-words",
        )}
      />
      {/* hidden mirror: same font + width as the textarea, one block per logical line */}
      {wrap && (
        <div ref={mirror} aria-hidden className={cx("pointer-events-none invisible absolute left-0 top-0 whitespace-pre-wrap break-words", FONT)}>
          {lines.map((l, i) => (
            <div key={i}>{l || "​"}</div>
          ))}
        </div>
      )}
    </div>
  );
}

export const lineOf = (msg: string | null | undefined): number | null => {
  const m = msg?.match(/line\s+(\d+)/i);
  return m ? Number(m[1]) : null;
};
