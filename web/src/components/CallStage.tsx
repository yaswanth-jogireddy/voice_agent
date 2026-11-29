import { BarVisualizer, useConnectionState, useDataChannel, useVoiceAssistant } from "@livekit/components-react";
import { ConnectionState } from "livekit-client";
import { Headset, Loader2, Mic, PhoneCall, PhoneOff } from "lucide-react";
import type { Dispatch, ReactNode } from "react";
import type { CallTelemetry, TelemetryAction } from "../telemetry";
import type { Borrower } from "../types";
import { Badge, cx } from "./ui";

/** Inside <LiveKitRoom>: pipes DataChannel telemetry into the reducer. */
export function TelemetryListener({ dispatch }: { dispatch: Dispatch<TelemetryAction> }) {
  useDataChannel("telemetry", (msg) => {
    try {
      dispatch({ kind: "event", data: JSON.parse(new TextDecoder().decode(msg.payload)) });
    } catch {
      /* ignore malformed packets */
    }
  });
  return null;
}

function Orb({ state, children }: { state: string; children?: ReactNode }) {
  const color = state === "speaking" ? "text-zinc-200" : state === "thinking" || state === "listening" ? "text-zinc-400" : "text-zinc-600";
  return (
    <div className={cx("relative grid h-36 w-36 place-items-center rounded-full", color)}>
      <div className="absolute inset-0 rounded-full border border-current/40" />
      <div className="relative h-20 w-32">{children}</div>
    </div>
  );
}

/** Visualizer + agent state while connected (must render inside <LiveKitRoom>). */
export function LiveVisual({ telemetry }: { telemetry: CallTelemetry }) {
  const { state, audioTrack } = useVoiceAssistant();
  const conn = useConnectionState();
  const label =
    conn !== ConnectionState.Connected ? "connecting…" : state === "connecting" || state === "initializing" || state === "pre-connect-buffering" ? "waiting for Rhea…" : state;
  return (
    <div className="flex flex-col items-center gap-2.5">
      <Orb state={state}>
        <BarVisualizer state={state} barCount={7} track={audioTrack} className="h-full w-full" options={{ minHeight: 10 }} />
      </Orb>
      <div className="flex items-center gap-2 text-[13px]">
        <span className={cx("h-2 w-2 rounded-full", state === "speaking" ? "bg-lumen-400" : state === "thinking" ? "bg-zinc-300" : "bg-zinc-300")} />
        <span className="capitalize text-slate-300">{label}</span>
        {telemetry.userState === "speaking" && (
          <Badge tone="blue">
            <Mic size={11} /> caller speaking
          </Badge>
        )}
      </div>
    </div>
  );
}

export function IdleVisual({ ended }: { ended: boolean }) {
  return (
    <div className="flex flex-col items-center gap-2.5">
      <Orb state="idle">
        <div className="grid h-full w-full place-items-center text-slate-600">
          <Headset size={32} />
        </div>
      </Orb>
      <div className="text-[13px] text-slate-500">{ended ? "Call ended" : "Ready"}</div>
    </div>
  );
}

export function CallControls({
  borrower,
  active,
  connecting,
  onStart,
  onEnd,
  error,
  ready,
}: {
  borrower: Borrower | null;
  active: boolean;
  connecting: boolean;
  onStart: () => void;
  onEnd: () => void;
  error: string | null;
  ready: boolean;
}) {
  return (
    <div className="flex flex-col items-center gap-2">
      {active ? (
        <button onClick={onEnd} className="inline-flex items-center gap-2 rounded-lg bg-red-600 px-5 py-2 text-sm font-semibold text-white hover:bg-red-500">
          <PhoneOff size={16} /> End call
        </button>
      ) : (
        <button
          onClick={onStart}
          disabled={!borrower || connecting || !ready}
          title={!ready ? "LiveKit is not configured on the API" : undefined}
          className="inline-flex items-center gap-2 rounded-lg bg-zinc-100 px-5 py-2 text-sm font-semibold text-zinc-900 hover:bg-white disabled:cursor-not-allowed disabled:bg-ink-700 disabled:text-zinc-500"
        >
          {connecting ? <Loader2 size={16} className="animate-spin" /> : <PhoneCall size={16} />}
          {connecting ? "Dialling…" : "Start call"}
        </button>
      )}
      {error && <p className="max-w-md text-center text-[12px] text-rose-300">{error}</p>}
    </div>
  );
}

export function TransferBanner({ reason }: { reason: string }) {
  return (
    <div className="flex items-center gap-2.5 rounded-xl bg-amber-500/10 px-3 py-2 text-[12.5px] text-amber-100 ring-1 ring-amber-400/30">
      <Headset size={15} className="text-amber-300" />
      Transferred to a human specialist
      <span className="text-amber-200/70">· {reason.replace(/_/g, " ")}</span>
    </div>
  );
}
