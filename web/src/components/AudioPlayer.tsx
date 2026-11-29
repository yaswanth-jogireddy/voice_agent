import { Pause, Play, VolumeX } from "lucide-react";
import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from "react";
import { cx, fmtSec } from "./ui";

export interface AudioPlayerHandle {
  seek: (sec: number, play?: boolean) => void;
}

export interface AudioMarker {
  sec: number;
  label: string;
  active?: boolean;
}

/**
 * Compact call-recording bar: play/pause, scrubber, time. `ref.seek()` jumps to a turn.
 * `markers` draws a tick per turn on the scrubber; clicking one seeks there.
 */
export const AudioPlayer = forwardRef<
  AudioPlayerHandle,
  { src: string | null | undefined; className?: string; markers?: AudioMarker[]; onMarker?: (index: number) => void }
>(function AudioPlayer({ src, className, markers, onMarker }, ref) {
  const el = useRef<HTMLAudioElement>(null);
  const [playing, setPlaying] = useState(false);
  const [t, setT] = useState(0);
  const [dur, setDur] = useState(0);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    setPlaying(false);
    setT(0);
    setDur(0);
    setFailed(false);
  }, [src]);

  useImperativeHandle(ref, () => ({
    seek: (sec: number, play = true) => {
      const a = el.current;
      if (!a || failed) return;
      a.currentTime = Math.max(0, sec);
      setT(a.currentTime);
      if (play) a.play().catch(() => {});
    },
  }));

  if (!src) {
    return (
      <div className={cx("flex items-center gap-2 rounded-xl bg-ink-850/70 px-3 py-2 text-[12px] text-slate-500 ring-1 ring-ink-700/60", className)}>
        <VolumeX size={14} /> No recording
      </div>
    );
  }

  const toggle = () => {
    const a = el.current;
    if (!a) return;
    if (a.paused) a.play().catch(() => setFailed(true));
    else a.pause();
  };

  return (
    <div className={cx("flex items-center gap-2.5 rounded-xl bg-ink-850/70 px-2.5 py-1.5 ring-1 ring-ink-700/60", className)}>
      <audio
        ref={el}
        src={src}
        preload="metadata"
        onPlay={() => setPlaying(true)}
        onPause={() => setPlaying(false)}
        onEnded={() => setPlaying(false)}
        onTimeUpdate={(e) => setT(e.currentTarget.currentTime)}
        onLoadedMetadata={(e) => setDur(Number.isFinite(e.currentTarget.duration) ? e.currentTarget.duration : 0)}
        onDurationChange={(e) => Number.isFinite(e.currentTarget.duration) && setDur(e.currentTarget.duration)}
        onError={() => setFailed(true)}
      />
      <button
        onClick={toggle}
        disabled={failed}
        className="grid h-7 w-7 shrink-0 place-items-center rounded-full bg-lumen-500 text-ink-950 hover:bg-lumen-400 disabled:bg-ink-700 disabled:text-slate-500"
        aria-label={playing ? "Pause" : "Play"}
      >
        {playing ? <Pause size={13} /> : <Play size={13} className="translate-x-px" />}
      </button>
      {failed ? (
        <span className="text-[12px] text-slate-500">Recording unavailable</span>
      ) : (
        <>
          <div className="relative min-w-0 flex-1">
            <input
              type="range"
              min={0}
              max={dur || 0}
              step={0.05}
              value={Math.min(t, dur || t)}
              onChange={(e) => {
                const a = el.current;
                if (a) a.currentTime = Number(e.target.value);
                setT(Number(e.target.value));
              }}
              className="block h-1 w-full accent-[var(--color-lumen-500)]"
              aria-label="Seek"
            />
            {dur > 0 &&
              markers?.map((m, i) =>
                m.sec <= dur ? (
                  <button
                    key={i}
                    title={`${m.label} · ${fmtSec(m.sec)}`}
                    onClick={() => {
                      const a = el.current;
                      if (a) a.currentTime = m.sec;
                      setT(m.sec);
                      onMarker?.(i);
                    }}
                    className="absolute -top-2.5 h-2 w-[3px] -translate-x-1/2 rounded-sm"
                    style={{ left: `${(m.sec / dur) * 100}%` }}
                  >
                    <span className={cx("block h-full w-full rounded-sm", m.active ? "bg-zinc-100" : "bg-zinc-500 hover:bg-zinc-300")} />
                  </button>
                ) : null,
              )}
          </div>
          <span className="shrink-0 font-mono text-[11px] tabular-nums text-slate-400">
            {fmtSec(t)} / {fmtSec(dur)}
          </span>
        </>
      )}
    </div>
  );
});
