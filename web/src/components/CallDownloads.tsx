import { Download } from "lucide-react";
import type { CallTrace } from "../types";
import { fmtSec, linkBtnCls } from "./ui";

/** The call as plain text, with every control tag and tool call left in, for checking what happened. */
export function transcriptText(trace: CallTrace): string {
  const out = [`Call ${trace.call_id}${trace.borrower_name ? ` · ${trace.borrower_name}` : ""}`, ""];
  trace.turns.forEach((t, i) => {
    const cutBy = i === trace.turns.length - 1 && trace.end_reason === "USER_DISCONNECT" ? "cut: caller hung up" : "barge-in";
    const at = t.start_sec != null ? `[${fmtSec(t.start_sec)}] ` : "";
    if (t.user_text) out.push(`${at}Borrower: ${t.user_text}`);
    for (const c of t.tool_calls) out.push(`    TOOL ${c.name}(${JSON.stringify(c.args ?? {})}) -> ${JSON.stringify(c.result ?? {})}`);
    for (const a of t.assistant) {
      const flags = [a.source === "static" ? "static" : "llm", a.interrupted ? cutBy : null].filter(Boolean).join(", ");
      out.push(`${t.user_text ? "" : at}Rhea (${flags}): ${a.raw_text || a.text}`);
    }
    out.push("");
  });
  if (trace.end_reason) out.push(`Call ended: ${trace.end_reason}`);
  return out.join("\n");
}

function save(name: string, text: string) {
  const url = URL.createObjectURL(new Blob([text], { type: "text/plain;charset=utf-8" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** Download the recording (.wav) and the transcript with its tags (.txt). */
export function CallDownloads({ trace, audioUrl }: { trace: CallTrace | null; audioUrl: string | null }) {
  if (!trace && !audioUrl) return null;
  const id = trace?.call_id ?? "call";
  return (
    <span className="inline-flex flex-wrap gap-1.5">
      {audioUrl && (
        <a href={audioUrl} download={`${id}.wav`} className={linkBtnCls} title="Download the call recording (stereo: caller left, Rhea right)">
          <Download size={11} /> Recording
        </a>
      )}
      {trace && (
        <button onClick={() => save(`${id}.txt`, transcriptText(trace))} className={linkBtnCls} title="Download the transcript with <LANG>, <HANGUP>, <TRANSFER> tags and tool calls">
          <Download size={11} /> Transcript
        </button>
      )}
    </span>
  );
}
