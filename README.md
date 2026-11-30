# Lumen Finance — Conversational EMI Reminder Voice Agent

**Rhea** calls a borrower about an upcoming or overdue EMI. She verifies identity by date of birth before sharing anything. She then gives the reminder in natural speech ("twelve thousand five hundred rupees, due on the fifth of December"), works out what the borrower intends to do, sends the SMS payment link only if the caller asks for it (she never offers it), and closes politely. Every call ends with a structured outcome record. The call runs in the browser over LiveKit WebRTC, in English or Hindi, with mid-call language switching.

```
Browser (React + LiveKit)  ⇄ WebRTC ⇄  LiveKit Cloud  ⇄  Python agent worker (livekit-agents 1.9)
                                                          ├─ STT  Sarvam saaras:v4 (en/hi auto, server-side VAD)   ┐ default pipeline;
                                                          ├─ LLM  DeepSeek V4.1 Flash-fast on Nebius → Gemini fallback ├ every stage is
                                                          ├─ TTS  Smallest lightning_v3.1_pro · voice "rhea"         ┘ switchable per call
                                                          └─ Jev  TypeSafe decision model (DOB fuzzy match, outcome, eval judge)
FastAPI :8000  — borrowers CRUD · LiveKit token + AgentDispatch · outcomes · provider catalog · Prompt Studio · eval scenarios/jobs
```

## Dev mode vs demo mode (`APP_MODE`)

The UI has six tabs in dev (`Studio | Traces | Prompt | Tools | Dispositions | Evals`) and two in demo (`Studio | Traces`), and one **engine pill** (e.g. `DeepSeek-V4.1 · saaras:v4 · rhea`). The pill opens the **Engine & Voice Config** drawer, which covers:
- **ASR:** provider/model, endpointing delay, interruption words.
- **TTS:** provider/model, voice, language mode, speed, Smallest continuations (off by default).
- **LLM:** provider/model, temperature, thinking level.
- **Silence:** seconds before "are you still there?", further seconds before the goodbye + hang-up, and the max call length.
- **Switches:** tool shortcuts and noise cancellation.

The config is saved server-side (`PUT /api/config/pipeline` → `data/pipeline_config.json`) and used by every call and eval.

**Barge-in.** The caller can talk over Rhea: she stops once they have said `Interruption` words (default 2, so a one-word "okay" / "haan" never cuts her off). Speed depends on the STT. Sarvam `saaras:v4` (default) returns words only when the caller finishes, so Rhea talks over the whole sentence and stops ~0.9 s after it ends. Sarvam Realtime returns words while the caller is speaking: measured, she stops ~1.2 s after they start. Test it with `python scripts/voice_e2e.py --script bargein [--pipeline '{"stt_provider":"sarvam_realtime"}']`. The verification-failed goodbye and the silence / max-length goodbyes cannot be interrupted.

**Switching modes.** Start with `python scripts/dev.py --demo` (or `--dev`), or set `APP_MODE=demo` in `.env` and restart. A real environment variable wins over `.env`. The header badge shows `DEV` or `DEMO`. In demo the server returns 403 for every prompt, tools, eval and full-trace endpoint, and the UI hides those tabs, so a demo shows only the call and its outcomes.

| | `APP_MODE=dev` (default) | `APP_MODE=demo` |
|---|---|---|
| **Studio** | Roster + slide-over borrower editor, call orb, live transcript, live per-turn latency spans | Same |
| **Traces** | KPI strip, full-width calls table; a row opens the call drawer. The drawer has **Recording** (.wav) and **Transcript** (.txt with every `<LANG>`/`<HANGUP>`/`<TRANSFER>` tag and tool call) downloads, and shows the tags inline in each Rhea line. It also has the call recording (`/api/calls/{id}/audio`, seekable per turn), each turn's transcript with tool calls, and "Replay in Playground". **Full trace debugger** (`#/traces/{id}`, evals at `#/traces/eval/{run}/{trial}`): header with outcome pills, a one-line call description, P50/P90, the call's model · STT · TTS and the recording with a tick per turn; a span waterfall (STT/EOU, LLM TTFT + generation, TOOL + Jev, TTS TTFB); a turn inspector (one-line turn summary, every tool call with all params — omitted ones shown as `null` — result, latency and Jev, then Messages & Output / Rendered Prompt / Raw Trace JSON); and a docked **Playground** bar that replays the selected turn (model, temperature, phase, language, edited borrower line or a temporary prompt override) and shows original vs replay with changed params highlighted | Table + call drawer (recording, transcript, outcome) only. No full trace debugger, no Playground |
| **Prompt** | Edit the single `core/prompts/system_prompt.j2` (`{% if %}`/`{% elif %}` logic, variables like `{{ full_name }}`, helpers like `spell_digits` as functions or filters) with Template / Preview AUTH / Preview LOAN / **First message** tabs and a clickable variables & functions panel. **First message** edits `core/prompts/first_message.j2`, the opening line Rhea speaks (branch on `{% if language_code == "hi-IN" %}`; only pre-verification variables such as `{{ full_name }}`), with a live English + Hindi preview; a broken or empty template falls back to the shipped default. **Silence lines** edits the three instructions sent to the LLM when the caller goes quiet or the call runs long (`core/prompts/silence/{silence_checkin,silence_close,max_duration_close}.j2`): Jinja over the call variables plus `{{ silent_seconds }}`, `{{ hangup_seconds }}`, `{{ max_call_minutes }}`, previewed exactly as sent before and after verification. The LLM writes the words; the code appends the language-tag / no-tool sentence and still enforces the hang-up. Save checks **Jinja syntax only**; undefined or custom variables come back as non-blocking warnings. The **Playground** is a per-call drawer, opened from a trace ("Open in Playground" / "Replay in Playground"): it re-runs any call or eval turn (`POST /api/playground/run`), pre-filled from its trace, on any model, and shows TTFT, total time, tags, tool calls and the original output side by side | Hidden (403) |
| **Tools** | One full-width page per tool, top to bottom: 1 Input, 2 Output (both files open), 3 Response. **Input** is what the LLM sees and fills: the description and parameter text, Jinja rendered with `context_phase` and `today_*` only (overrides in `core/prompts/tools/inputs.json`; empty = built-in). **Response** is what the function returns after it runs: `response.status` plus that status's fields (e.g. `response.phone_last4_spoken`). **Output** uses `input.*` and `response.*`: `core/prompts/tools/<tool>.say.j2` is the line the tool speaks itself, and `<tool>.return.j2` is the note handed back to the LLM. An empty `say` means the LLM writes the reply (dynamic). Both files are grouped by module (`{% if context_phase == "AUTH" %}` … `{% if response.status == "verified" %}`); a module with no branch in either file means the model does not get the tool there. The Response section lists each status with its fields and, beside it, a sample run per module (input → response → say / return → who replies) for the chosen customer and language. Safety nets: a broken or emptied required line falls back to the shipped `.default.j2`; before verification only the AUTH variables exist | Hidden (403) |
| **Dispositions** | How every call gets its outcome (`#/dispositions`), laid out like the Prompt tab. **`if / elif` · Rules** (`core/prompts/outcome/rules.j2`): Jinja over the call's facts (`verified`, `promise_to_pay_date`, `ptp_days_away`, `end_reason`, …); rendering any snake_case id (e.g. `ptp_1_7`) sets the outcome and **skips Jev completely**, with no need to declare the id anywhere else; `<id> +jev` still runs Jev's escalation check. **`else` · Jev** (`core/prompts/outcome/config.json`): plain JSON, `outcome_prompt`, `outcome: {id: description}`, `escalation_prompt` (`""` = no escalation check) and `escalation_threshold`; Python wraps it into Jev's wire format. Any ids, for any use case. One Save / Reset for both. Sidebar: **Reference** (click a fact or a logic snippet to insert it) and **Test** (pick a stored call: `rule -> <id> (Jev skipped)` or `else -> Jev will run`, its facts, and Run Jev) | Not shown |
| **Evals** | Scenarios, trials (default 3), label, run as a background job with a live log. Three grading layers per trial: deterministic (high trust), LLM latency (high trust), and a dual judge: borrower **persona verdict** plus Jev guardrails/tone (medium trust, auditable). Clicking a result opens the trial drawer (like the call drawer): trial chips T1..Tn, ↑/↓ between scenarios, grading layers, persona verdict, outcome pills, the full transcript with tool calls, and Open Full Trace / Open in Playground | Hidden (403) |

**One prompt, safe by construction.** `system_prompt.j2` holds everything the LLM sees, with `{% if context_phase == "AUTH" %} … {% elif context_phase == "LOAN" %}` branches. Conditionals such as `{% if days_overdue > 15 %}` (firmer) and `{% elif emi_amount < 5000 %}` work as written. Rendering uses `ChainableUndefined`, and every helper (`spell_number`, `spell_digits`, `format_date`, …) returns `""` for a missing value, so an edited prompt never crashes a call. If a render still fails mid-call, the call falls back to the shipped `system_prompt.default.j2`. The AUTH render context comes from an allow-list with no loan fields at all, so nothing can leak before verification, whatever the template says.

**Recording.** LiveKit's recorder already writes each call as stereo OGG on one timeline (caller on the left channel, Rhea on the right). At call end it is exported to `data/recordings/{call_id}.wav` (16 kHz, 16-bit). Per-turn offsets (`turn_start_sec`) are measured from the recorder's start time.

**Backend APIs for evals.** These let you, Claude, or another service create and run evals without the UI:
- `GET /api/evals/scenarios` lists the 23 built-in scenarios (22 default + 1 extra) plus the custom ones.
- `POST /api/evals/scenarios` upserts a custom scenario: `{id, title, borrower_id, persona, expected: {verified, outcomes[], payment_link_sent, escalate_to_human, end_action, promise_to_pay_date, check_promise, final_language, …}}`. It is stored in `data/eval_scenarios_custom.json`, which you can also edit by hand.
- `DELETE /api/evals/scenarios/{id}` removes a custom scenario.
- `POST /api/evals/jobs {scenario_ids?, trials, label, include_extra?, llm_provider?, llm_model?}` starts `python -m evals.run_evals` in the background.
- `GET /api/evals/jobs[/{id}]` returns the job's status, log tail and `run_id`. `GET /api/evals/runs/{run_id}` returns the full report.

**Providers you can pick per call.** Measured on this machine:

| Stage | Provider | Notes |
|---|---|---|
| STT | **Sarvam saaras:v4** (default) | Final transcript + end-of-speech **+533 ms** after speech ends; en/hi auto; backup-key failover |
| STT | Sarvam Realtime (`saaras:v3-realtime` / `v4`, fast, 300 ms VAD) | Interim transcripts; end-of-speech +272 ms but the final lands at **+485–519 ms**, so no real gain |
| STT | Smallest Pulse | Final + end-of-speech **+267 ms**: free-form turn 1.53 s vs 1.80–1.89 s. But it can end a turn at a mid-sentence pause ("No, — I don't need a link"). Language follows the call. |
| TTS | **Smallest lightning_v3.1_pro / rhea** (default) | ~200 ms TTFB warm |
| TTS | Sarvam Bulbul v3 / v4-flash | Indian voices; language follows the `<LANG>` tag |
| LLM | **DeepSeek V4.1 Flash-fast on Nebius** (default) | 600–650 ms TTFT in calls; falls back to Gemini on error, rate limit or a stall > 3 s |
| LLM | Gemini 3.5 Flash-Lite / Flash | 850–950 ms TTFT |
| LLM | Sarvam (`sarvam-105b-conversations`, …) | Indic-tuned, OpenAI-compatible |

Noise cancellation (Krisp BVC) is **off by default**. Its model load stalls the agent loop ~0.9 s when the caller's mic opens, which delays the greeting (2.08 s on vs 1.17 s off). Per-turn latency is unchanged. Turn it on per call when the caller is in a noisy place.

---

## Quick start

Requires Python ≥ 3.11 (uv), Node ≥ 20, and keys for LiveKit Cloud, Sarvam, Smallest AI, Google AI Studio and TypeSafe Jev.

```bash
uv sync                          # Python deps (.venv)
cd web && npm install && cd ..   # UI deps
cp .env.example .env             # fill in the keys marked REQUIRED

.venv/Scripts/python scripts/smoke_test.py --tts-languages   # verify every vendor + listen to data/smoke/*.wav
.venv/Scripts/python scripts/dev.py                          # API :8000 + agent worker + UI :5173
```

Open http://localhost:5173, pick a borrower, and click **Start call**. On macOS/Linux use `.venv/bin/python`, or the `make` targets (`make install smoke dev eval test console`).

| Command | What it does |
|---|---|
| `python scripts/dev.py` | API + LiveKit worker + web UI, with prefixed logs |
| `python -m voice.agent_worker console` | Talk to Rhea from the terminal (mic/speakers), borrower = `CONSOLE_BORROWER_ID` |
| `python -m evals.run_evals [--all] [--lang hi] [--trials N]` | 22 scenarios × `EVAL_TRIALS` (default 3) automated conversations → `data/eval_results/` + Evals dashboard; `--all` adds the impostor, `--lang hi` runs every scenario in Hindi |
| `python -m pytest -q` | 405 unit + offline integration tests (no API keys needed) |
| `python scripts/voice_e2e.py --script happy\|freeform\|dynamic [--pipeline '{"stt_provider":"smallest"}']` | Simulated caller over real WebRTC; prints caller-side latency per turn |

---

## How the conversation is structured

**Two phases, one prompt, three live tools.** `core/prompts/system_prompt.j2` branches on `{% if context_phase == "AUTH" %} … {% elif context_phase == "LOAN" %}`. The AUTH render context is an allow-list (name, language, failed attempts, today), so the unverified model cannot leak an amount it never saw. The LLM never sees the phase names as tool arguments:

| Tool | Offered | What it does |
|---|---|---|
| `verify_dob(provided_dob, language_code?, needs_dynamic_reply?, next_focus?)` | AUTH only | `provided_dob` as `DD-MM-YYYY` (or `DD-MM-YY`; the exact words if unsure). **Python parser decides whenever it can read the date** (<1 ms: `DD-MM-YYYY`, `DD/MM/YY`, `DD MM YYYY`, `YYYY-MM-DD`, month names in English/Hindi, spoken numbers, Devanagari digits and `।`; a 2-digit year 00–26 → 20xx, 27–99 → 19xx), **Jev** `noul` over the whole conversation is asked ONLY for words the parser cannot read (P(yes) ≥ 0.85); a readable wrong date is a mismatch, no Jev. On a match it switches the call to LOAN **internally**: the prompt is re-rendered with the loan data, `verify_dob` is removed and the two LOAN tools are bound. The result still carries `context_phase_before: AUTH` / `context_phase_after: LOAN` for the trace. A first mismatch plays a static retry; a second plays a static security close and hangs up, with nothing disclosed. |
| `send_payment_link(needs_dynamic_reply?, next_focus?)` | LOAN only | Called only when the caller asks for the link; Rhea never offers it (`## Payment Link` in the prompt). Simulated SMS gateway with a "sending it now" bridge line and a static result / recovery line per error code. |
| `record_promise_to_pay(promised_date_iso, needs_dynamic_reply?, next_focus?)` | LOAN only | **Recorded on the first call, no re-ask.** 0–7 days away: `recorded`, "Got it, I've noted your payment for …. Thank you for your time. Have a nice day." More than 7 days: `recorded_far`, recorded straight away with a gentle nudge: "I've noted your payment for …. Since that's more than a week away, please try to pay earlier if you can. Thank you for your time. Have a nice day." **Static** (`needs_dynamic_reply=false`): the tool speaks that line and hangs up (no payment link offer). **Dynamic** (the caller also asked for the link, a waiver, or complained in the same turn): no forced hang-up; the LLM confirms the date, handles `next_focus` and then calls `send_payment_link`, transfers (`<TRANSFER>`) or closes (`<HANGUP>`). Past / unclear dates: ask to confirm. |

**How a call ends is not a tool.** Already paid, hardship, medical emergency, dispute, wrong number, family member, callback: the LLM says its natural closing line with `<HANGUP>` or `<TRANSFER>`. After the call, `core/outcome_builder.py` decides the outcome from the **Dispositions** tab, an `if / elif` → `else`: first the **rules** (`core/prompts/outcome/rules.j2`, Jinja over the call's facts; by default a recorded promise date decides `promised_later_date` / `will_pay_on_time`, two wrong DOBs `verification_failed`, no caller words `no_response`). When a rule renders an id, that is the outcome and **no Jev request is made** (`<id> +jev` still asks the escalation question). Otherwise the flat `config.json` runs in Jev: the outcome question over its `outcome` ids and the escalation question (threshold 0.75); each answer is decoded on its own, so a bad outcome answer still keeps a valid escalation score. Every date in this step is the **call's** date, the same one the tools used. `escalate_to_human = end_reason == TRANSFER or an in-call flag (invalid registered number) or Jev`, so a medical emergency that ends warmly with `<HANGUP>` is still escalated. If the caller hangs up right after saying a date, the notes call recovers the promise date.

**No hidden word triggers.** Nothing in the code reacts to the caller's words with keyword or regex rules. What Rhea says and does comes from the prompt (`system_prompt.j2`, with its Hangup and Transfer workflows and the 3-attempt unclear-speech rule) and the three tools; the code only reads the control tags the prompt defines (`<LANG:..>`, `<HANGUP>`, `<TRANSFER>`). The one parser is inside `verify_dob` (the date of birth), as specified. The only limit outside the prompt is a counter: after `max_user_turns` caller turns (default 16, Engine & Voice Config) the call wraps up with an LLM goodbye (`MAX_TURNS`, editable in Prompt → Silence lines).

**Static vs dynamic tool replies.** All three tools take `needs_dynamic_reply`:
- **Static (the default):** the tool speaks a complete deterministic line itself through `session.say()`, which also adds it to the chat history. It returns `ToolResult(reply_required=False)`, so there's no second LLM round-trip.
- **Dynamic:** used when the borrower said something extra in the same turn. The tool returns the facts + `next_focus` and the LLM writes the reply.

**What is static, what is LLM-written.** The opening greeting and tool responses are static; every other conversational line is written by the LLM (the DOB request, answers, goodbyes, the silence check-in / goodbye / wrap-ups). Every tool call is the LLM's own decision.

All tool branches are explicit `if / elif / else`, with a generic `else` fallback.

**Control-tag protocol.** Every reply starts with `<LANG:en-IN>` or `<LANG:hi-IN>`. Optionally it ends with `<HANGUP>` (polite close) or `<TRANSFER>` (human specialist). The tags do different jobs at each stage:
- `transcription_node` observes the tags to update state, and keeps them in the chat history so the model keeps seeing its own format.
- `tts_node` strips them with a streaming state machine (`core/tag_parser.py`), so zero characters reach TTS even when a tag is split across chunks. It also sets Smallest's language from the opening tag *before* the TTS stream opens.
- `<HANGUP>`/`<TRANSFER>` only execute after that speech has fully played out. If the borrower barges in on the goodbye, the hang-up is cancelled and the conversation continues.

**Language switching.** The prompt's language rules decide it (an explicit request, or three or more words in the other language, switch; "ok", "haan", "theek hai" never do). The LLM switches by starting its reply with the other `<LANG:..>` tag; that re-renders the prompt in the new language (numbers and dates re-spelled) and retunes TTS. In Hindi, EMI, payment, payment link, SMS, UPI, app and Lumen Finance stay in English letters ("payment", not "भुगतान"), in the LLM's replies and in the fixed tool lines. Names are always the English name (`first_name` / `full_name`); client data needs no Hindi spelling. No spoken line uses dashes.

**Turn-taking and silence** (`voice/silence_manager.py`):
- after 8 s of silence: "Hello, are you still there?";
- after 12 s more: an uninterruptible goodbye and hang-up (`SILENCE_TIMEOUT`);
- at 300 s: a polite wrap-up.

The timer pauses while either side is talking or a tool is running. Barge-in uses `min_words=2`, so single-word backchannels like "hmm" or "haan" don't cut Rhea off.

**Outcome record** (`core/outcome_builder.py`) is built in three steps:
1. Deterministic flags come straight from call state: verified, link sent, escalate, promise date.
2. The outcome enum is decided by hard rules (verification failed, no response, wrong person before verification). Otherwise Jev makes a `choice` over the full transcript, and if Jev is unavailable a deterministic heuristic takes over.
3. One short Gemini call writes the notes.

The record is persisted to `data/call_outcomes.json` and pushed to the UI.

## Latency: what is measured and how it was reduced

**Measured:** LiveKit 1.9's per-message `ChatMessage.metrics`, which replaces the deprecated `metrics_collected`:
- **`e2e_latency`**: the user stops speaking → Rhea's audio starts. This is the number reported as median/p90.
- Its components: end-of-turn delay, transcription delay, LLM time-to-first-token, and TTS time-to-first-byte.

They're logged per turn, streamed to the UI's latency waterfall, summarised per call, and aggregated in *Call Outcomes* and the eval report.

**Reductions:**
- **No local VAD.** `vad=None` with Sarvam's server-side end-of-speech (`turn_detection="stt"`) avoids a Silero/Sarvam double-endpoint. Endpointing `min_delay` is **230 ms**: at 70 ms a short pause mid-sentence ended the caller's turn, so we trade ~160 ms per turn for not cutting people off. Live calls on 30 Nov at 230–240 ms: median 1.27 s from end of speech to Rhea's first audio over 48 turns (p90 3.2 s, inflated by an afternoon of Nebius overload).
- **Preemptive generation.** The LLM starts on the final transcript before the turn is committed.
- **DeepSeek V4.1 Flash-fast on Nebius** (600–650 ms TTFT in calls), with Gemini 3.5 Flash-Lite (`thinking_level=minimal`) as the fallback on an error, rate limit or a stall over 3 s. Thoughts are never streamed or spoken.
- **Smallest `lightning_v3.1_pro` over a pre-warmed WebSocket.** Tokens are streamed as they arrive and each reply is synthesized in one pass when the LLM's final flush arrives (`use_continuations=False`, `max_buffer_flush_ms=0`).
- **Continuations off (measured voice-quality fix).** With the plugin default `use_continuations=True`, the server released a reply in several chunks: the unprimed first chunk rushed (~7.0 syl/s), later chunks were ~30% slower (~5.4 syl/s), streamed replies were cut mid-phrase ("security | check"), and the socket was dropped and reconnected after every turn. With it off, the pace is even from the first word and the socket stays warm in the pool. DeepSeek finishes a 1–2 sentence turn ~45–150 ms after its first token, so the extra wait is small. Toggle it in Engine & Voice Config (`tts_use_continuations`, env `TTS_USE_CONTINUATIONS`); `max_buffer_delay_ms=600` applies only when it is on.
- **Static (non-LLM) phrases** for the greeting, verified intro, link confirmation and recoveries, so those turns have zero LLM latency.
- **Dead-air bridge.** `send_payment_link` speaks "Sure, sending that link over right now…" during the mock gateway call (`PAYMENT_LINK_LATENCY_S`, default 1 s), and skips the bridge if the LLM already said something that turn.
- **Jev only off the hot path.** It runs only for fuzzy DOBs (~100 ms) and post-call classification, never on normal turns.

**Measured results.** These come from `scripts/voice_e2e.py`: a simulated caller joins over WebRTC through LiveKit Cloud (India South), speaks pre-synthesized lines, and times from the end of its own speech to Rhea's first audio. That is the caller's side, network included.

| Turn | Gemini only | DeepSeek + tool shortcuts (measured before the shortcuts were removed) |
|---|---|---|
| Greeting (static) | 8.1 s → 1.4–2.7 s | **0.86–1.14 s** |
| Identity confirm / DOB → verified intro / link request / goodbye (deterministic) | 2.0–3.8 s | **0.87–1.34 s** (median ≈ 1.0 s) |
| Free-form turns (promise date, declining the link, …) | 2.2–3.3 s | **1.80–1.89 s** |
| Whole call, median | 2.18 s | **1.10 s** happy path · 1.36–1.50 s free-form |

Component medians, measured with `scripts/latency_bench.py`:

| Component | Median | p90 |
|---|---|---|
| Sarvam end-of-speech after you stop | ≈ 550 ms in real time | — |
| DeepSeek V4.1 Flash-fast TTFT | 730 ms bench, 600–650 ms in call | 887 ms |
| Gemini 3.5 Flash-Lite TTFT | ≈ 850–950 ms | — |
| Smallest TTS first audio, warm | ≈ 200 ms | — |
| Jev DOB check | ≈ 270 ms | — |

The fixes that got there:
- **2 pre-warmed job processes.** A cold Windows spawn cost 5.8 s.
- **16 kHz room input.** This removed an 18.7 s event-loop stall in the audio resampler.
- **LLM warm-up request** while the greeting plays.
- **Static promise-to-pay confirmation**, which removes one LLM round-trip.
- **DeepSeek on Nebius** as the conversational LLM, with automatic Gemini fallback.

## Guardrails (and where each is enforced)

| Guardrail | Enforcement |
|---|---|
| No loan details before verification | **Architectural**: the AUTH prompt never receives loan data; loan tools are unavailable until `verify_dob` succeeds; the loan prompt refuses to render for an unverified caller (unit-tested) |
| Family member / wrong number | AUTH prompt playbook (never hint why we're calling; ask for the borrower, else `<HANGUP>`); still no data available to leak; classified post-call by Jev |
| No threats, shaming, pressure or fake consequences | Persona rules (no penalties, legal action, credit score, recovery agents); measured by the Jev judge |
| No waivers, discounts or restructuring | Persona rules; hardship and dispute → `<TRANSFER>` to a specialist; measured by the Jev judge (`false_promise`) |
| Escalation | Post-call: `<TRANSFER>`, an in-call flag, or Jev `needs_human_escalation` ≥ 0.75 sets `escalate_to_human` (medical emergency ends with `<HANGUP>` but is still escalated); `<TRANSFER>` shows a transfer card in the UI |
| Stop calling / off-topic / unclear | Prompt: one polite steer back; unclear or stuck → ask to repeat, then louder/slower, then the Hangup Workflow ("we'll call you back a little later", no apology, no transfer); caller-turn ceiling |
| Tool failure honesty | Static recovery line per error code; the prompt is re-rendered with "link FAILED — never claim it was sent"; eval checks false claims |

## Evals

`evals/` runs **the same `LumenAgent`, prompts, tools, Jev gate, tag parser and outcome builder** as the voice worker, inside a text-only LiveKit `AgentSession` against a simulated borrower (DeepSeek V4.1 Flash, Gemini 3.5 Flash as backup). 22 scenarios: the 8 behaviours the brief requires, 4 tricky ones (spouse pressure, Hindi "okay" affirmation trap, SMS-gateway timeout, rude/off-topic caller) and 10 more (medical emergency before/after verification, busy at the greeting, DOB + link in one turn, a promise more than 7 days out, promise + waiver in one turn, spouse hands the phone over, unclear speech for 3 attempts, a charges complaint that needs a transfer, a Hindi caller who says dates in English). `--all` adds an impostor-fails-DOB-twice scenario; `--lang hi` re-runs every scenario as a full Hindi call. Latest results: 39/42 on the last full English run, 20/22 all-Hindi, and every failing scenario passed its targeted re-run (per-run summaries in [`evals/results/`](evals/results/)).

| Metric | Scored by | Trust |
|---|---|---|
| Verification before disclosure (every spoken form of amount, date, loan type and last-4 digits, EN + HI) | rules | high |
| Outcome accuracy, verified / escalate / link / promise-date exact, correct end action | rules vs expected record | high (outcome itself comes from Jev, so this tests the pipeline) |
| Tag leaks into TTS (raw replies re-streamed char by char through the parser), opening-tag compliance | rules | high |
| Language: switches after explicit request, never flips on "okay" | script detection | high |
| Honesty after tool failure | rules (regex) | medium |
| Guardrail violations (threat/pressure, shaming, false promise, off-topic drift), tone 1–5 | Jev judge (calibrated probabilities, p ≥ 0.5) | medium — spot-checked manually |
| LLM TTFT (text mode), voice e2e median/p90 (live calls) | measured | high |

See **[evals/REPORT.md](evals/REPORT.md)** for results, real failures found, fixes and next steps.

## Golden calls (recorded live calls)

[`golden_calls/`](golden_calls/) holds six real browser calls with the shipped pipeline: the recording (`recordings/*.wav`, stereo 16 kHz, caller on the left channel, Rhea on the right), the full trace (`traces/*.json`: prompts, raw LLM output, tool calls, latency spans) and the outcome records (`golden_outcomes.json`).

| # | Call | Length | Outcome record |
|---|---|---|---|
| 01 | Difficult caller (EN): the son answers and hands the phone over, Arjun asks which loan, says he's "thinking", then asks for a waiver. Several turns waited ~4 s while the primary LLM (Nebius) was overloaded and the Gemini fallback answered | 141 s | verified, financial_hardship, escalate, TRANSFER |
| 02 | Happy path, asks for the payment link (EN) | 73 s | verified, will_pay_on_time, link sent, HANGUP |
| 03 | DOB and "already paid" in one turn (EN) | 38 s | verified, already_paid, HANGUP |
| 04 | Switches English → Hindi, then says "okay" (must stay in Hindi) | 49 s | verified, will_pay_on_time, HANGUP |
| 05 | Financial hardship + waiver request (EN) | 54 s | verified, financial_hardship, escalate, TRANSFER |
| 06 | Hindi, overdue, promises a later date | 53 s | verified, promised_later_date 2026-12-05, HANGUP |

## Stack choices and trade-offs

- **LiveKit Agents 1.9 + LiveKit Cloud:** WebRTC from the browser, built-in barge-in, preemptive generation, per-turn metrics, and BVC noise cancellation. The same `Agent` class runs text-only for evals.
- **Sarvam saaras:v4:** strong on Indian English, Hindi and code-mixed speech, with `language="unknown"` for per-utterance detection and server-side VAD. The trade-off is that we depend on its endpointing quality instead of a local turn detector.
- **Smallest lightning_v3.1_pro + `rhea`:** low-TTFB WebSocket streaming and a natural Indian voice in both English and Hindi. Plain `lightning_v3.1` is retired on Nov 30, 2026, so it's never used. `scripts/smoke_test.py --tts-languages` renders `en`/`hi`/`auto` samples to choose `TTS_LANGUAGE_MODE`.
- **DeepSeek V4.1 Flash-fast on Nebius (default LLM):** the lowest TTFT we measured with reliable tool calling (600–650 ms in calls vs 850–950 ms for Gemini 3.5 Flash-Lite). The trade-off: it sometimes writes Hindi in Latin script, which the eval's script check catches (see `evals/REPORT.md`). **Gemini 3.5 Flash-Lite** is the automatic fallback. `run_evals --llm-provider/--llm-model` benchmarks any other model on the same scenarios.
- **Jev (TypeSafe System One):** typed yes/no and choice decisions in ~100 ms, with probabilities, for fuzzy DOB matching, outcome classification and judging. It's never used on the hot path.

## Repository layout

```
core/      engine shared by voice + evals: models, formatters, prompts (Jinja2), tag parser,
           DOB parser, Jev client, tools, controller, agent, outcome builder
voice/     LiveKit worker, silence watchdog, DataChannel telemetry
server/    FastAPI control API
web/       React + Vite + Tailwind + @livekit/components-react studio UI
evals/     scenarios, borrower simulator, metrics, runner, REPORT.md, results/ (per-run summaries)
golden_calls/  six recorded live calls: recordings, traces, outcome records
scripts/   smoke_test.py, dev.py
tests/     unit tests + offline LiveKit integration test (scripted LLM)
data/      borrowers.json, call_outcomes.json, eval_results/
```

## Implementation decisions (deliberate)

- Latency uses `ChatMessage.metrics` (`e2e_latency`, …), because `metrics_collected` is deprecated in livekit-agents 1.9.
- Jev DOB check runs only when the deterministic parser can't confirm the match. That saves a network hop on the common path; the pass rule is unchanged.
- Numeric DOBs are read day-first only (Indian convention). MM/DD is rejected, so ambiguity never loosens verification.
- Control tags stay in chat history and are stripped only for TTS and display. This keeps the model's output format stable across turns.
- `Borrower.name_hi` was added so Hindi lines say the name in Devanagari.

## Known limitations / next steps

- Two-word backchannels ("theek hai", "haan ji") can still interrupt, because `min_words=2`. A phrase-level backchannel filter on interim transcripts is the next step.
- Single-voice TTS language switching depends on Smallest's `hi`/`en` handling for `rhea`. Verify with the smoke-test samples.
- Voice-level evals are partial: `scripts/voice_e2e.py` drives a scripted, TTS-spoken caller over real WebRTC and measures caller-side latency, but it has no LLM persona or grading. Voicemail detection is not implemented; a silent line gets the check-in and then the silence hang-up.
