import { useEffect, useState } from "react";
import { api, errorText } from "./api";
import { normalizeTrace, traceFromEvalRun, traceFromRecord } from "./traceUtils";
import type { CallRecord, CallTrace } from "./types";

const cache = new Map<string, CallTrace>();

export interface TraceState {
  trace: CallTrace | null;
  loading: boolean;
  error: string | null;
  /** true when built client-side from the outcome record / run JSON (no backend trace) */
  partial: boolean;
}

/** /api/calls/{id}; falls back to the outcome record (transcript only) if the trace is missing. */
export function useCallTrace(callId: string | null, record?: CallRecord | null): TraceState {
  const [s, setS] = useState<TraceState>({ trace: null, loading: false, error: null, partial: false });
  useEffect(() => {
    if (!callId) {
      setS({ trace: null, loading: false, error: null, partial: false });
      return;
    }
    const hit = cache.get(`call:${callId}`);
    if (hit) {
      setS({ trace: hit, loading: false, error: null, partial: false });
      return;
    }
    let alive = true;
    setS((p) => ({ ...p, loading: true, error: null }));
    api
      .callTrace(callId)
      .then((t) => {
        const n = normalizeTrace(t);
        cache.set(`call:${callId}`, n);
        if (alive) setS({ trace: n, loading: false, error: null, partial: false });
      })
      .catch(async (e) => {
        let rec = record ?? null;
        if (!rec) rec = await api.outcome(callId).catch(() => null);
        if (!alive) return;
        if (rec) setS({ trace: traceFromRecord(rec), loading: false, error: null, partial: true });
        else setS({ trace: null, loading: false, error: errorText(e), partial: false });
      });
    return () => {
      alive = false;
    };
  }, [callId]); // eslint-disable-line react-hooks/exhaustive-deps
  return s;
}

/** /api/evals/runs/{run}/trials/{trial}; falls back to the run JSON's transcript. */
export function useEvalTrial(runId: string | null, trialId: string | null): TraceState {
  const [s, setS] = useState<TraceState>({ trace: null, loading: false, error: null, partial: false });
  useEffect(() => {
    if (!runId || !trialId) return;
    const key = `eval:${runId}:${trialId}`;
    const hit = cache.get(key);
    if (hit) {
      setS({ trace: hit, loading: false, error: null, partial: false });
      return;
    }
    let alive = true;
    setS((p) => ({ ...p, loading: true, error: null }));
    api
      .evalTrial(runId, trialId)
      .then((t) => {
        const n = normalizeTrace({ ...t, eval_run: t.eval_run ?? runId });
        cache.set(key, n);
        if (alive) setS({ trace: n, loading: false, error: null, partial: false });
      })
      .catch(async (e) => {
        try {
          const run = await api.evalRun(runId);
          const r = run.runs.find((x) => (x.trial_id ?? `${x.scenario_id}__t${x.trial}`) === trialId);
          if (!alive) return;
          if (r) setS({ trace: traceFromEvalRun(r, runId), loading: false, error: null, partial: true });
          else setS({ trace: null, loading: false, error: errorText(e), partial: false });
        } catch {
          if (alive) setS({ trace: null, loading: false, error: errorText(e), partial: false });
        }
      });
    return () => {
      alive = false;
    };
  }, [runId, trialId]);
  return s;
}
