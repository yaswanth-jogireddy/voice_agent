import type {
  AppConfig,
  Borrower,
  CallRecord,
  CallTrace,
  EvalJob,
  EvalJobRequest,
  EvalResult,
  EvalRunListItem,
  EvalOverview,
  EvalScenario,
  FirstMessageDoc,
  OutcomeConfig,
  OutcomeDoc,
  OutcomePreview,
  OutcomeRun,
  SilenceDoc,
  SilencePreview,
  FirstMessagePreview,
  Health,
  Lang,
  OutcomesResponse,
  PipelineConfig,
  PlaygroundRunRequest,
  PlaygroundRunResponse,
  PromptDoc,
  PromptPreviewRequest,
  PromptPreviewResponse,
  PromptSaveResponse,
  StartCallResponse,
  ToolDoc,
  ToolInputText,
  ToolPart,
  ToolPreview,
  ToolsList,
} from "./types";

export class ApiError extends Error {
  status: number;
  detail: string;
  constructor(status: number, detail: string) {
    super(`${status}: ${detail}`);
    this.status = status;
    this.detail = detail;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail ?? body);
    } catch {
      /* ignore */
    }
    throw new ApiError(res.status, detail);
  }
  if (res.status === 204) return undefined as T;
  return res.json() as Promise<T>;
}

const json = (body: unknown): RequestInit => ({ body: JSON.stringify(body) });
const enc = encodeURIComponent;

export const errorText = (e: unknown) => (e instanceof ApiError ? e.detail : e instanceof Error ? e.message : String(e));

export const api = {
  health: () => request<Health>("/api/health"),
  config: () => request<AppConfig>("/api/config"),
  pipeline: () => request<PipelineConfig>("/api/config/pipeline"),
  savePipeline: (patch: Partial<PipelineConfig>) => request<PipelineConfig>("/api/config/pipeline", { method: "PUT", ...json(patch) }),

  borrowers: () => request<Borrower[]>("/api/borrowers"),
  createBorrower: (b: Partial<Borrower>) => request<Borrower>("/api/borrowers", { method: "POST", ...json(b) }),
  updateBorrower: (id: string, patch: Partial<Borrower> & { clear_link_error?: boolean }) =>
    request<Borrower>(`/api/borrowers/${enc(id)}`, { method: "PUT", ...json(patch) }),
  deleteBorrower: (id: string) => request<void>(`/api/borrowers/${enc(id)}`, { method: "DELETE" }),

  startCall: (borrower: Borrower) =>
    request<StartCallResponse>("/api/calls/start", { method: "POST", ...json({ borrower_id: borrower.borrower_id, borrower }) }),
  outcomes: () => request<OutcomesResponse>("/api/outcomes"),
  outcome: (callId: string) => request<CallRecord>(`/api/outcomes/${enc(callId)}`),
  callTrace: (callId: string) => request<CallTrace>(`/api/calls/${enc(callId)}`),
  callAudioUrl: (callId: string) => `/api/calls/${enc(callId)}/audio`,

  // unified prompt + playground (dev only)
  prompt: () => request<PromptDoc>("/api/prompt"),
  savePrompt: (content: string) => request<PromptSaveResponse>("/api/prompt", { method: "PUT", ...json({ content }) }),
  resetPrompt: () => request<{ content: string; modified: boolean }>("/api/prompt/reset", { method: "POST" }),
  outcomeConfig: () => request<OutcomeDoc>("/api/outcome/config"),
  saveOutcomeRules: (content: string) => request<OutcomeDoc>("/api/outcome/rules", { method: "PUT", ...json({ content }) }),
  resetOutcomeRules: () => request<OutcomeDoc>("/api/outcome/rules/reset", { method: "POST" }),
  saveOutcomeConfig: (cfg: OutcomeConfig) => request<OutcomeDoc>("/api/outcome/config", { method: "PUT", ...json(cfg) }),
  resetOutcomeConfig: () => request<OutcomeDoc>("/api/outcome/config/reset", { method: "POST" }),
  previewOutcome: (req: { call_id: string; rules?: string; config?: OutcomeConfig }, signal?: AbortSignal) =>
    request<OutcomePreview>("/api/outcome/preview", { method: "POST", ...json(req), signal }),
  runOutcome: (req: { call_id: string; rules?: string; config?: OutcomeConfig }) => request<OutcomeRun>("/api/outcome/run", { method: "POST", ...json(req) }),
  silenceLines: () => request<SilenceDoc>("/api/prompt/silence"),
  saveSilenceLine: (name: string, content: string) => request<SilenceDoc>(`/api/prompt/silence/${encodeURIComponent(name)}`, { method: "PUT", ...json({ content }) }),
  resetSilenceLine: (name: string) => request<SilenceDoc>(`/api/prompt/silence/${encodeURIComponent(name)}/reset`, { method: "POST" }),
  previewSilenceLines: (req: { sources: Record<string, string>; borrower_id?: string }, signal?: AbortSignal) =>
    request<SilencePreview>("/api/prompt/silence/preview", { method: "POST", ...json(req), signal }),
  firstMessage: () => request<FirstMessageDoc>("/api/prompt/first-message"),
  saveFirstMessage: (content: string) => request<FirstMessageDoc>("/api/prompt/first-message", { method: "PUT", ...json({ content }) }),
  resetFirstMessage: () => request<FirstMessageDoc>("/api/prompt/first-message/reset", { method: "POST" }),
  previewFirstMessage: (req: { content?: string; borrower_id?: string }, signal?: AbortSignal) =>
    request<FirstMessagePreview>("/api/prompt/first-message/preview", { method: "POST", ...json(req), signal }),
  previewPrompt: (req: PromptPreviewRequest, signal?: AbortSignal) =>
    request<PromptPreviewResponse>("/api/prompt/preview", { method: "POST", ...json(req), signal }),
  runTurn: (req: PlaygroundRunRequest, signal?: AbortSignal) =>
    request<PlaygroundRunResponse>("/api/playground/run", { method: "POST", ...json(req), signal }),

  // Tools tab (dev only): per tool Input · Output · Response
  toolsList: () => request<ToolsList>("/api/tools/config"),
  toolDoc: (tool: string) => request<ToolDoc>(`/api/tools/config/${enc(tool)}`),
  saveToolPart: (tool: string, part: ToolPart, content: string) =>
    request<ToolDoc>(`/api/tools/config/${enc(tool)}/${part}`, { method: "PUT", ...json({ content }) }),
  resetToolPart: (tool: string, part: ToolPart) => request<ToolDoc>(`/api/tools/config/${enc(tool)}/${part}/reset`, { method: "POST" }),
  saveToolInput: (tool: string, input: ToolInputText) => request<ToolDoc>(`/api/tools/config/${enc(tool)}/input`, { method: "PUT", ...json(input) }),
  resetToolInput: (tool: string) => request<ToolDoc>(`/api/tools/config/${enc(tool)}/input/reset`, { method: "POST" }),
  previewTool: (
    tool: string,
    req: { sources?: Partial<Record<ToolPart, string>>; input?: ToolInputText; borrower_id?: string; language_code: Lang },
    signal?: AbortSignal,
  ) => request<ToolPreview>(`/api/tools/preview/${enc(tool)}`, { method: "POST", ...json(req), signal }),

  // evals
  evalRuns: () => request<EvalRunListItem[]>("/api/evals/runs"),
  evalRun: (id: string) => request<EvalResult>(`/api/evals/runs/${enc(id)}`),
  evalOverview: () => request<EvalOverview>("/api/evals/overview"),
  evalTrial: (runId: string, trialId: string) => request<CallTrace>(`/api/evals/runs/${enc(runId)}/trials/${enc(trialId)}`),
  evalScenarios: () => request<EvalScenario[]>("/api/evals/scenarios"),
  saveEvalScenario: (s: Omit<EvalScenario, "builtin">) => request<EvalScenario>("/api/evals/scenarios", { method: "POST", ...json(s) }),
  deleteEvalScenario: (id: string) => request<void>(`/api/evals/scenarios/${enc(id)}`, { method: "DELETE" }),
  evalJobs: () => request<EvalJob[]>("/api/evals/jobs"),
  startEvalJob: (req: EvalJobRequest) => request<EvalJob>("/api/evals/jobs", { method: "POST", ...json(req) }),
};
