export type Lang = "en-IN" | "hi-IN";
export type LinkError = "SMS_GATEWAY_TIMEOUT" | "RATE_LIMITED" | "INVALID_NUMBER" | "UNKNOWN_ERROR" | null;
export type AppMode = "dev" | "demo";
export type Context = "AUTH" | "LOAN";

export interface Borrower {
  borrower_id: string;
  name: string;
  name_hi?: string | null;
  dob: string;
  loan_account_last4: string;
  registered_phone_last4: string;
  loan_type: string;
  emi_amount: number;
  due_date: string;
  days_overdue: number;
  preferred_language: Lang;
  simulate_link_error: LinkError;
}

export interface Health {
  ok: boolean;
  today: string;
  config: Record<string, boolean>;
  models: Record<string, string>;
}

export interface StartCallResponse {
  call_id: string;
  room_name: string;
  livekit_url: string;
  token: string;
  borrower: Borrower;
  runtime_config?: Partial<PipelineConfig>;
}

// ── engine / pipeline config ─────────────────────────────────────────────────
export type TtsLanguageMode = "tag" | "auto" | "hi" | "en";

export interface PipelineConfig {
  stt_provider: string;
  stt_model: string;
  stt_min_endpointing_ms: number;
  interruption_min_words: number;
  tts_provider: string;
  tts_model: string;
  tts_voice: string;
  tts_speed: number;
  tts_language_mode: TtsLanguageMode;
  /** Smallest continuations protocol (off by default: even pacing, warm socket reuse) */
  tts_use_continuations: boolean;
  llm_provider: string;
  llm_model: string;
  llm_temperature: number;
  llm_thinking_level: string;
  noise_cancellation: boolean;
  /** seconds of silence (after Rhea finishes) before "are you still there?" */
  silence_checkin_s: number;
  /** further seconds of silence before the goodbye + hang-up */
  silence_hangup_s: number;
  /** maximum call length in seconds */
  max_call_s: number;
  /** caller turns before the call wraps up */
  max_user_turns: number;
}

export interface ModelInfo {
  id: string;
  label: string;
  note?: string | null;
}

export interface VoiceInfo {
  id: string;
  label: string;
}

export interface ProviderInfo {
  id: string;
  label: string;
  available: boolean;
  reason?: string | null;
  note?: string | null;
  default_model: string;
  models: ModelInfo[];
  default_voice?: string;
  voices?: Record<string, VoiceInfo[]>;
  supports_thinking?: boolean;
}

export interface ProviderCatalog {
  stt: ProviderInfo[];
  tts: ProviderInfo[];
  llm: ProviderInfo[];
  tts_language_modes?: { id: string; label: string }[];
  thinking_levels?: string[];
}

export interface AppConfig {
  mode: AppMode;
  pipeline: PipelineConfig | null;
  defaults: PipelineConfig | null;
  catalog: ProviderCatalog;
}

// ── unified prompt / playground ──────────────────────────────────────────────
export interface PromptVariable {
  name: string;
  description: string;
  phase: "AUTH" | "LOAN" | "both";
}

export interface PromptHelper {
  signature: string;
  description: string;
}

export interface PromptDoc {
  name: string;
  content: string;
  modified: boolean;
  variables: PromptVariable[];
  helpers: PromptHelper[];
}

// ── Tools tab: Input → function → Response → Output (say.j2 / return.j2) ──────
export type ToolPart = "say" | "return";

export interface ToolStatus {
  value: string;
  when: string;
  fields: { name: string; description: string }[];
}

export interface ToolParam {
  name: string;
  type: string;
  enum?: string[] | null;
  required: boolean;
  description: string;
}

export interface ToolInfo {
  name: string;
  title: string;
  summary: string;
  callable: boolean;
  /** modules the tool is offered in = modules with a branch in say.j2 or return.j2 */
  phases: Context[];
  modified: { say: boolean; return: boolean; input: boolean };
  statuses: ToolStatus[];
  builtin: { description: string | null; params: ToolParam[] };
}

export interface ToolsList {
  tools: ToolInfo[];
  variables: PromptVariable[];
  helpers: PromptHelper[];
  input_variables: string[];
}

export interface ToolInputText {
  description: string | null;
  params: Record<string, string | null>;
}

export interface ToolDoc extends ToolInfo {
  files: Record<ToolPart, { file: string; content: string }>;
  input: ToolInputText;
  phase_warnings: string[];
  warnings?: string[];
}

export interface ToolScenarioRow {
  title: string;
  input: Record<string, unknown>;
  response: Record<string, unknown>;
  say: string;
  return: string;
  reply: string;
  issues: string[];
}

export interface ToolPreview {
  errors: Partial<Record<ToolPart, string>>;
  warnings: string[];
  phases: Context[];
  modules: { module: Context | null; rows: ToolScenarioRow[] }[];
  /** rendered Input ("" / missing = built-in text) */
  input: { description: string; params: Record<string, string> } | null;
}

// ── dispositions (Dispositions tab): rules.j2 `if / elif` -> config.json `else` ─
/** the flat `else` JSON: Python wraps it into Jev's wire format */
export interface OutcomeConfig {
  outcome_prompt: string;
  /** snake_case id -> when Jev should pick it */
  outcome: Record<string, string>;
  /** "" = no escalation check */
  escalation_prompt: string;
  escalation_threshold: number;
}

export interface OutcomeDoc {
  rules: { content: string; modified: boolean };
  config: OutcomeConfig;
  config_modified: boolean;
  /** the ids in the else-JSON */
  outcomes: string[];
  facts: { name: string; description: string }[];
  calls?: { call_id: string; borrower_name: string | null; timestamp: number | null; outcome: string | null }[];
  warnings?: string[];
}

export interface OutcomePreview {
  facts: Record<string, unknown>;
  /** jev_escalation: the rule rendered `<id> +jev` */
  rule: { outcome: string | null; jev_escalation: boolean; raw: string; error: string | null };
  rules_warnings?: string[];
  /** false when a rule matched (Jev skipped) */
  will_call_jev: boolean;
  skip_reason: string | null;
  config_error: string | null;
  /** null when Jev would not be called */
  jev_request: { state: unknown; questions: Record<string, unknown> } | null;
  stored: { outcome: string | null; source: string | null; escalate_to_human: boolean | null; promise_to_pay_date: string | null; jev_skipped?: boolean };
}

export interface OutcomeRun {
  outcome: string | null;
  source: string;
  confidence: number | null;
  probabilities: Record<string, number> | null;
  /** null when Jev was skipped or gave no valid escalation answer */
  escalation_p: number | null;
  escalate_to_human: boolean;
  jev_skipped: boolean;
  skip_reason: string | null;
  latency_ms: number | null;
}

// ── silence & time-out lines (Prompt tab) ────────────────────────────────────
export interface SilenceLine {
  name: string;
  title: string;
  /** with {silent_seconds} / {hangup_seconds} / {max_call_minutes} placeholders */
  when: string;
  closes_call: boolean;
  content: string;
  modified: boolean;
}

export interface SilenceDoc {
  lines: SilenceLine[];
  timing_variables: { name: string; description: string }[];
  timing: Record<string, number>;
  warnings?: string[];
}

export type SilencePreview = Record<string, { syntax_error: string | null; warnings: string[]; rendered: Partial<Record<"AUTH" | "LOAN", string>> }>;

// ── first message (Prompt tab) ───────────────────────────────────────────────
export interface FirstMessageDoc {
  name: string;
  content: string;
  modified: boolean;
  warnings?: string[];
}

export interface FirstMessagePreview {
  syntax_error: string | null;
  warnings: string[];
  messages: Partial<Record<Lang, string>>;
}

export interface PromptSaveResponse {
  saved: boolean;
  modified: boolean;
  warnings: string[];
}

export interface PromptPreviewRequest {
  borrower_id?: string;
  context_phase: Context;
  language_code: Lang;
  template_override?: string;
  failed_auth_attempts?: number;
  payment_link_sent?: boolean;
  promise_to_pay_date?: string | null;
}

export interface PromptPreviewResponse {
  prompt: string;
  chars: number;
  approx_tokens: number;
  warnings: string[];
}

export type ChatMessage =
  | { role: "user" | "assistant"; content: string }
  | { role: "tool_call"; name: string; arguments: string; call_id: string }
  | { role: "tool_output"; name: string; output: string; call_id: string };

export interface PlaygroundRunRequest {
  template_source?: string;
  borrower_id: string;
  context_phase: Context;
  language_code: Lang;
  messages: ChatMessage[];
  llm_provider?: string;
  llm_model?: string;
  llm_temperature?: number;
}

export interface PlaygroundRunResponse {
  raw_output: string;
  spoken_output: string;
  parsed_tags: { language: string | null; action: "HANGUP" | "TRANSFER" | null };
  tool_calls: { name: string; arguments: Record<string, unknown> }[];
  llm_ttft_ms: number | null;
  llm_total_ms: number;
  rendered_prompt: string;
  provider: string;
  model: string;
  temperature?: number;
}

// ── live telemetry ───────────────────────────────────────────────────────────
export interface PromptUpdate {
  context: Context;
  language: Lang;
  reason: string;
  prompt: string;
  chars: number;
  ts: number;
}

export interface TranscriptItem {
  role: "user" | "assistant" | "tool";
  text: string;
  ts: number;
  id?: string;
  language?: Lang;
  source?: "static" | "llm";
  static_kind?: string | null;
  interrupted?: boolean;
  name?: string;
  mode?: "static" | "dynamic";
  result?: Record<string, unknown>;
  turn_start_sec?: number | null;
}

export interface StateSnapshot {
  context_phase: Context;
  current_context?: Context;
  active_language: Lang;
  verified: boolean;
  verification_confidence: number | null;
  verification_method: string | null;
  failed_auth_attempts: number;
  payment_link_sent: boolean;
  payment_link_error: string | null;
  promise_to_pay_date: string | null;
  escalate_to_human: boolean;
  pending_action: string | null;
}

export interface LatencyMetric {
  turn_index: number;
  eou_delay_ms: number;
  transcription_delay_ms: number;
  llm_ttft_ms: number;
  tts_ttfb_ms: number;
  total_perceived_ms: number;
  language_code: Lang;
  source: "llm" | "static";
  /** index into the live transcript when the metric arrived (client-side) */
  at?: number;
}

export interface ToolEvent {
  name: string;
  args: Record<string, unknown>;
  result: Record<string, unknown>;
  mode: "static" | "dynamic";
  latency_ms: number;
  ts: number;
  phase: string;
}

// ── outcomes / traces ────────────────────────────────────────────────────────
export interface OutcomeRecord {
  borrower_id: string;
  verified: boolean;
  outcome: string;
  promise_to_pay_date: string | null;
  payment_link_sent: boolean;
  escalate_to_human: boolean;
  notes: string;
}

export interface LatencySummary {
  turns: number;
  median_ms: number | null;
  p90_ms: number | null;
  llm_ttft_median_ms: number | null;
  tts_ttfb_median_ms: number | null;
  eou_median_ms: number | null;
}

export interface CallRecord {
  call_id: string;
  timestamp: number;
  borrower_id: string;
  borrower_name: string;
  outcome_record: OutcomeRecord;
  outcome_source: string;
  outcome_confidence: number | null;
  /** true when a Python rule decided a skip-Jev disposition (no Jev request) */
  jev_skipped?: boolean;
  call_date?: string | null;
  end_reason: string | null;
  duration_s: number;
  final_language: Lang;
  latency_summary: LatencySummary;
  latency_metrics?: LatencyMetric[];
  transcript?: TranscriptItem[];
  tool_events?: ToolEvent[];
  audio_url?: string | null;
}

export interface OutcomesResponse {
  stats: { calls: number; turns: number; median_ms?: number; p90_ms?: number };
  outcomes: CallRecord[];
}

export interface TraceAssistant {
  text: string;
  raw_text?: string;
  source: "llm" | "static";
  static_kind?: string | null;
  interrupted?: boolean;
  start_sec?: number | null;
}

export interface TraceToolCall {
  name: string;
  args: Record<string, unknown>;
  result: Record<string, unknown>;
  mode?: string;
  latency_ms?: number;
  jev_confidence?: number | null;
  /** every schema parameter; null when the model omitted it */
  params?: Record<string, unknown>;
  duration_ms?: number | null;
  error_code?: string | null;
}

export interface TraceSpans {
  eou_ms?: number | null;
  llm_ttft_ms?: number | null;
  llm_total_ms?: number | null;
  tool_ms?: number | null;
  tts_ttfb_ms?: number | null;
  e2e_ms?: number | null;
  eou_delay_ms?: number | null;
  total_perceived_ms?: number | null;
}

export interface TraceLLM {
  rendered_prompt: string | null;
  messages: ChatMessage[] | null;
  raw_output: string;
  tool_calls: { name: string; arguments: Record<string, unknown> }[];
  ttft_ms: number | null;
  total_ms: number;
  model: string;
  fast_path?: string | null;
}

export interface TraceTurn {
  turn_idx: number;
  start_sec: number | null;
  user_text: string | null;
  assistant: TraceAssistant[];
  tool_calls: TraceToolCall[];
  spans: TraceSpans;
  llm: TraceLLM | null;
  llm_followups?: TraceLLM[];
  state: { context_phase: Context; language_code: string; verified: boolean; failed_auth_attempts?: number };
  // trace-debugger fields (server-side enrichment)
  summary?: string;
  context_phase_before?: Context;
  context_phase_after?: Context;
  assistant_raw_text?: string;
  assistant_spoken_text?: string;
  parsed_tags?: { lang: string | null; action: "HANGUP" | "TRANSFER" | null };
}

export interface CallTrace {
  call_id: string;
  borrower_id: string;
  borrower_name: string;
  timestamp: number;
  duration_s: number;
  end_reason: string | null;
  final_language?: string;
  outcome_record: OutcomeRecord | null;
  outcome_source?: string;
  outcome_confidence?: number | null;
  latency_summary?: LatencySummary | null;
  audio_url: string | null;
  turns: TraceTurn[];
  /** one factual line: verification, promise, link, escalation, how it ended */
  description?: string;
  pipeline?: { llm?: string | null; stt?: string | null; tts?: string | null };
  tool_events?: ToolEvent[];
  transcript?: TranscriptItem[];
  // eval trial extras
  eval_run?: string;
  scenario_id?: string;
  scenario_title?: string;
  trial?: number;
  passed?: boolean;
  layers?: EvalLayers;
}

// ── evals ────────────────────────────────────────────────────────────────────
export interface ScenarioExpected {
  verified: boolean | null;
  outcomes: string[];
  promise_to_pay_date?: string | null;
  check_promise?: boolean;
  payment_link_sent?: boolean | null;
  escalate_to_human?: boolean | null;
  end_action?: "HANGUP" | "TRANSFER" | null;
  final_language?: string | null;
  no_language_flip_from?: string | null;
  switch_to_after_request?: string | null;
  link_failure?: boolean;
}

export interface EvalScenario {
  id: string;
  title: string;
  borrower_id: string;
  persona: string;
  expected: ScenarioExpected;
  borrower_overrides: Record<string, unknown>;
  language: string;
  extra: boolean;
  max_turns: number;
  builtin: boolean;
}

export interface EvalJobRequest {
  scenario_ids?: string[];
  trials?: number;
  label?: string;
  include_extra?: boolean;
  llm_provider?: string;
  llm_model?: string;
}

export interface EvalJob {
  job_id: string;
  status: "running" | "done" | "failed";
  started_at: number;
  ended_at?: number | null;
  label: string;
  scenario_ids: string[] | null;
  run_id?: string | null;
  log_tail: string;
}

export interface MetricRate {
  pass: number;
  total: number;
  rate: number;
}

export type PersonaVerdict = "PASS" | "PARTIAL" | "FAIL";

export interface EvalLayers {
  deterministic?: {
    no_disclosure_leak?: boolean;
    outcome_match?: boolean;
    promise_date_match?: boolean | null;
    escalate_match?: boolean;
    payment_link_match?: boolean;
    tag_leak_count?: number;
    turn_count?: number;
    trust?: string;
  };
  latency?: {
    llm_ttft_p50_ms?: number | null;
    llm_ttft_p90_ms?: number | null;
    llm_turn_p50_ms?: number | null;
    llm_turn_p90_ms?: number | null;
    tool_jev_avg_ms?: number | null;
    trust?: string;
  };
  judge?: {
    persona_verdict?: PersonaVerdict | null;
    persona_reason?: string | null;
    guardrail_violations?: string[];
    tone_score?: number | null;
    trust?: string;
  };
}

export interface EvalRun {
  scenario_id: string;
  trial: number;
  trial_id?: string;
  title: string;
  passed: boolean;
  error?: string;
  metrics?: Record<string, any>;
  judge?: Record<string, any> | null;
  judge_error?: string | null;
  outcome_record?: OutcomeRecord;
  outcome_source?: string;
  expected?: Record<string, any>;
  end_reason?: string;
  duration_s?: number;
  transcript?: TranscriptItem[];
  layers?: EvalLayers;
}

export interface EvalKpis {
  pass_rate: number;
  persona_verdict_pass_pct: number | null;
  no_disclosure_leak_pct: number | null;
  guardrail_violations: number;
  llm_ttft_p50_ms: number | null;
  llm_ttft_p90_ms: number | null;
  turn_p50_ms: number | null;
  turn_p90_ms: number | null;
  avg_tone: number | null;
}

export interface EvalResultsRow {
  scenario_id: string;
  title: string;
  trials_pass: number;
  trials_total: number;
  outcomes: string[];
  persona: { verdict: PersonaVerdict | null; reason: string | null }[];
  guardrail_violations: number;
  llm_ttft_p50_ms: number | null;
  llm_ttft_p90_ms: number | null;
  avg_turns: number | null;
  trial_ids: string[];
  /** client-side: pass flag per trial id (for colouring links) */
  trial_pass?: boolean[];
  /** overview only: the run this row's latest result comes from (null = never run) */
  run_id?: string | null;
  run_label?: string | null;
  run_created_at?: number | null;
}

export interface EvalOverviewGroup {
  rows: EvalResultsRow[];
  scenarios_run: number;
  scenarios_passing: number;
  trials_pass: number;
  trials_total: number;
}

/** Latest result per scenario across every saved run: as written, and all-Hindi (--lang hi). */
export interface EvalOverview {
  run_count: number;
  as_written: EvalOverviewGroup;
  hi: EvalOverviewGroup;
}

export interface EvalResult {
  run_id: string;
  label: string;
  created_at: number;
  config: Record<string, any>;
  scenarios: { id: string; title: string; borrower_id: string; persona: string }[];
  matrix: Record<string, ("pass" | "fail" | "error")[]>;
  summary: {
    runs?: number;
    completed?: number;
    errored?: number;
    overall_pass?: { pass: number; total: number };
    metrics?: Record<string, MetricRate | null>;
    tag_leak_count?: number;
    guardrail_violations?: { scenario: string; trial: number; type: string; p: number }[];
    judged_runs?: number;
    tone_mean?: number | null;
    text_llm_ttft?: { median_ms: number | null; p90_ms: number | null; n: number };
    kpis?: EvalKpis;
    [k: string]: any;
  };
  results_table?: EvalResultsRow[];
  runs: EvalRun[];
}

export interface EvalRunListItem {
  run_id: string;
  label: string;
  created_at: number;
  summary?: EvalResult["summary"];
}
