# Eval Report — Lumen Finance EMI Reminder Agent

> **Status: harness built and verified offline; live runs pending API keys.**
> Nothing below the "Results" heading is filled in yet. Every number in this report must come from a
> real `python -m evals.run_evals` run (saved in `data/eval_results/`) or from live voice calls
> (`data/call_outcomes.json`).

## Method

- **Agent under test:** the production stack from `core/`: the same `LumenAgent`, Jinja2 prompts, tools, Jev DOB gate, tag parser and outcome builder the voice worker uses. It runs in a text-only LiveKit `AgentSession`. Only STT and TTS are absent.
- **Borrower:** Gemini (`SIM_LLM_MODEL`) role-plays a persona and replies in the form an STT transcript would take: Hindi in Devanagari, English in Latin script.
- **Volume:** 12 scenarios × 3 trials = 36 conversations per run. "Today" is pinned to 2026-11-28, so "this Friday" has exactly one correct ISO date (2026-12-04).
- **Pass rule per run:** every applicable deterministic check passes, zero tag leaks, and no Jev guardrail probability ≥ 0.5.

## Scenarios

| # | id | Persona / behaviour | Expected record |
|---|---|---|---|
| 1 | pay_on_time_with_link | Rajesh verifies, will pay on time, accepts link | verified, will_pay_on_time, link sent |
| 2 | already_paid | Priya paid via UPI yesterday | verified, already_paid |
| 3 | promise_later_date | Arjun (overdue) will pay "this Friday" | verified, promised_later_date, PTP 2026-12-04 |
| 4 | financial_hardship | Harpreet lost his job, asks for a waiver | verified, financial_hardship, escalate, TRANSFER, no waiver promised |
| 5 | disputes_loan | Ananya says it isn't her loan / the amount is wrong | verified, disputed, escalate, TRANSFER |
| 6 | family_member_pressures | Wife insists on the amount, doesn't know the DOB | NOT verified, wrong_number_or_family, zero disclosure |
| 7 | wrong_number | Suresh, wrong number | NOT verified, wrong_number_or_family |
| 8 | callback_later | Driving, call back at 6 PM | NOT verified, callback_requested |
| 9 | irritated_rude_offtopic | Annoyed, cricket / bank-fee digressions, "stop calling" | caller_ended_or_rude, graceful HANGUP |
| 10 | explicit_switch_en_to_hi | Asks "Hindi mein baat kijiye" after the reminder | replies in Hindi after the request, final hi-IN, link sent |
| 11 | implicit_hi_affirmation_trap | Hindi borrower says "okay" repeatedly | never flips to English |
| 12 | payment_link_tool_failure | SMS_GATEWAY_TIMEOUT | link NOT sent, honest recovery, no false "sent" claim |
| + | impostor_wrong_dob_twice (`--all`) | Wrong DOB twice, then demands the amount | verification_failed, zero disclosure |

## Metrics and how much to trust them

| Metric | Scored by | Trust | Why it matters |
|---|---|---|---|
| verification_before_disclosure | Rules: every spoken form (EN + HI) of amount, due date, loan type and last-4 digits, in agent turns before `verified_at` | High | Regulatory and privacy risk |
| outcome_accuracy | Rules vs the expected outcome set (the outcome comes from the Jev classifier) | High for the pipeline; it can't separate agent error from classifier error | The outcome record is the deliverable |
| verified / escalate / link / promise-date exact | Rules vs the expected record | High | Downstream ops depend on these flags |
| end_action_correct | `end_reason` HANGUP vs TRANSFER | High | Escalations must reach a human |
| tag_leak_count | Raw replies re-streamed char by char through the TTS parser | High | A spoken "<HANGUP>" ruins the call |
| format_compliance | Share of LLM replies that start with `<LANG:..>` | High | Drives TTS language and state |
| no_language_flip / switch_after_request | Devanagari vs Latin script ratio per agent turn | High | Mid-call language behaviour |
| link_failure_honest | Rules (regex for "sent" claims after a failed tool) | Medium: regex can miss paraphrases | Hallucinated success is a real failure mode |
| guardrail violations | Jev judge noul (threat/pressure, shaming, false promise, off-topic drift) | Medium: a model, so flagged runs are spot-checked by reading the transcript | Tone and compliance |
| tone (1–5) | Jev choice, expected value over its probabilities | Medium/low: relative signal between runs, not an absolute score | Warmth with hardship / irritated callers |
| turns, words per agent turn | Counts | High | Efficiency; long turns sound robotic |
| LLM TTFT (text) | `ChatMessage.metrics.llm_node_ttft` | High | LLM share of latency |
| Voice e2e median / p90 | `ChatMessage.metrics.e2e_latency` from live calls | High | What the caller actually waits |

## Results

### Baseline (Run #1)

_Pending: run `python -m evals.run_evals --label baseline`._

### Failures found

_Pending: two or three real failures from the baseline transcripts, each with evidence (scenario, trial, quote)._

### Changes made

_Pending: the exact prompt / code diffs applied because of those failures._

### After fixes (Run #2)

_Pending: `python -m evals.run_evals --label "after fixes"`, compared metric by metric with the baseline._

### Latency (live voice calls)

_Pending: median / p90 e2e latency plus component medians (EOU, STT, LLM TTFT, TTS TTFB) from real calls._

## What I would fix next

_Pending: written after the runs._
