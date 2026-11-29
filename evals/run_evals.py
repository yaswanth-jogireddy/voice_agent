"""Automated eval runner.

    python -m evals.run_evals                         # 12 scenarios x 3 trials = 36 conversations
    python -m evals.run_evals --trials 1 --only already_paid wrong_number
    python -m evals.run_evals --all --label "after prompt fix"

Each conversation runs the REAL agent stack from core/ — the same LumenAgent,
Jinja2 prompts, tools, Jev DOB gate, tag parser and outcome builder used by the
voice worker — inside a text-only LiveKit AgentSession, against an LLM-simulated
borrower. Results go to data/eval_results/run_<timestamp>.json (rendered by the
Evals dashboard) and a markdown summary is printed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import statistics
import sys
import time
import traceback
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from livekit.agents import AgentSession  # noqa: E402

from core.agent import LumenAgent  # noqa: E402
from core.config import EVAL_RESULTS_DIR, settings  # noqa: E402
from core.controller import CallController  # noqa: E402
from core.jev_client import JevClient, JevUnavailable  # noqa: E402
from core.llm_factory import build_llm  # noqa: E402
from core.outcome_builder import build_outcome, transcript_text  # noqa: E402
from core.storage import get_borrower, load_outcomes, write_json_atomic  # noqa: E402
from evals.borrower_sim import END, BorrowerSimulator  # noqa: E402
from core.trace import build_turns, latency_profile  # noqa: E402
from evals.metrics import deterministic_metrics, layers, p90, results_table, run_kpis, run_status, summarize  # noqa: E402
from evals.scenarios import EVAL_TODAY, Scenario, get_scenarios, in_hindi  # noqa: E402

logger = logging.getLogger("lumen.evals")
LLM_CHOICE: dict[str, Any] = {"provider": None, "model": None}  # None -> .env default (LLM_PROVIDER)
# One borrower turn (agent reply + tool calls + tool speech). Generous on purpose: it must cover the LLM
# provider's own retries/backoff, so it only fires on a genuinely stuck turn, which then ends the trial as an error.
TURN_TIMEOUT_S = 60.0
CLEANUP_TIMEOUT_S = 15.0  # closing the session/controller must never hang a trial either


async def settle(session: AgentSession, ctl: CallController, timeout: float = 15.0) -> None:
    """Wait until the agent has fully finished its turn (incl. tool say() speeches).

    Raises TimeoutError if the agent is still busy at the deadline, so a stuck turn is recorded as an
    errored trial instead of being silently graded as if it had finished."""
    deadline = time.monotonic() + timeout
    quiet = 0
    while time.monotonic() < deadline:
        await asyncio.sleep(0.05)
        if ctl.ended.is_set():
            return
        busy = session.current_speech is not None or session.agent_state in ("thinking", "speaking")
        quiet = 0 if busy else quiet + 1
        if quiet >= 4:
            return
    raise TimeoutError("agent did not settle before the turn deadline")


async def close_quietly(what: str, coro: Any) -> None:
    """Best-effort, time-bounded cleanup: a hung or failing close never masks the trial's own result."""
    try:
        await asyncio.wait_for(coro, timeout=CLEANUP_TIMEOUT_S)
    except Exception as e:  # noqa: BLE001 - includes the cleanup timeout
        logger.warning("eval cleanup (%s) failed: %s: %s", what, type(e).__name__, e)


def new_agent_lines(ctl: CallController, since: int) -> tuple[list[str], int]:
    lines = [t["text"] for t in ctl.state.transcript[since:] if t.get("role") == "assistant"]
    return lines, len(ctl.state.transcript)


async def run_conversation(scenario: Scenario, trial: int, judge: JevClient, turn_timeout_s: float = TURN_TIMEOUT_S) -> dict[str, Any]:
    borrower = get_borrower(scenario.borrower_id)
    if borrower is None:
        raise RuntimeError(f"unknown borrower {scenario.borrower_id}")
    if scenario.borrower_overrides:
        borrower = borrower.model_copy(update=scenario.borrower_overrides)

    ctl = CallController(borrower, f"eval-{scenario.id}-{trial}", jev=JevClient(), mode="text", payment_link_latency_s=0.3)
    ctl.today = EVAL_TODAY
    ctl.llm_label = LLM_CHOICE.get("label") or ""
    turn_ms: list[float] = []  # borrower line submitted -> first agent line (text mode: no STT/TTS)
    raw_assistant: list[dict[str, Any]] = []
    agent = LumenAgent(ctl)
    session = AgentSession(
        llm=build_llm(LLM_CHOICE["provider"], LLM_CHOICE["model"]),
        vad=None,
        userdata=ctl,
        max_tool_steps=3,
        turn_handling={"turn_detection": "manual"},
    )

    def capture_raw(ev: Any) -> None:
        item = ev.item
        if getattr(item, "role", None) == "assistant":
            from core.tag_parser import strip_control_tags

            clean = strip_control_tags(item.text_content or "")
            raw_assistant.append({"raw": item.text_content or "", "source": "static" if clean in ctl._static_texts else "llm"})

    session.on("conversation_item_added", capture_raw)

    async def on_end() -> None:
        pass

    ctl.set_end_call_handler(on_end)
    ctl.bind(session, agent)
    sim = BorrowerSimulator(scenario)
    t_start = time.time()
    await session.start(agent)
    try:
        ctl.greet()
        await settle(session, ctl, timeout=turn_timeout_s)  # the greeting may need an LLM call too
        cursor = 0
        sim_ended = False
        for _ in range(scenario.max_turns):
            if ctl.ended.is_set():
                break
            lines, cursor = new_agent_lines(ctl, cursor)
            reply = await sim.respond(lines)
            if END in reply:
                sim_ended = True
                break
            t_turn = time.time()
            try:
                await asyncio.wait_for(session.run(user_input=reply), timeout=turn_timeout_s)
            except asyncio.TimeoutError:
                raise TimeoutError(f"agent turn did not complete within {turn_timeout_s:.0f}s") from None
            await settle(session, ctl)
            first = next((t["ts"] for t in ctl.state.transcript if t.get("role") == "assistant" and t.get("ts", 0) > t_turn), None)
            if first is not None:
                turn_ms.append(round((first - t_turn) * 1000, 1))
        if not ctl.ended.is_set():
            ctl.state.end_reason = "USER_DISCONNECT"  # the simulated borrower hung up / max turns
            ctl.state.ended_at = time.time()
        record = await build_outcome(ctl.state, ctl.jev, use_llm_notes=False, today=EVAL_TODAY)
        outcome = record.outcome_record.model_dump()
        metrics = deterministic_metrics(scenario, ctl.state, outcome, raw_assistant)
        judgement = None
        judge_error = None
        try:
            judgement = await judge.judge_transcript(
                transcript_text(ctl.state),
                {"scenario": scenario.title, "payment_link_error": ctl.state.payment_link_error},
            )
        except JevUnavailable as e:
            judge_error = str(e)
        persona = await sim.verdict(transcript_text(ctl.state))
        latency = latency_profile(ctl.llm_generations, ctl.state.tool_events)
        status = run_status(metrics, judgement)  # "pass" | "fail" | "incomplete" (judge layer missing)
        turns = build_turns(
            ctl.state.transcript,
            ctl.state.tool_events,
            ctl.llm_generations,
            [m.model_dump() for m in ctl.state.latency_metrics],
            ctl.timeline,
            started_at=ctl.state.started_at,
            initial_language=borrower.preferred_language,
        )
        llm_ttfts = [g["ttft_ms"] for g in ctl.llm_generations if not g.get("cancelled") and not g.get("fast_path") and isinstance(g.get("ttft_ms"), (int, float))]
        return {
            "scenario_id": scenario.id,
            "trial": trial,
            "trial_id": f"{scenario.id}__t{trial}",
            "title": scenario.title,
            "borrower_id": borrower.borrower_id,
            "borrower_name": borrower.name,
            "final_language": ctl.state.active_language,
            "passed": status == "pass",
            "status": status,
            "incomplete": status == "incomplete",  # required Jev judge layer had no result: never counted as a pass
            "layers": layers(metrics, judgement, persona, latency, judge_error=judge_error),
            "llm_ttfts_ms": llm_ttfts,
            "turn_ms": turn_ms,
            "trace": {"turns": turns, "tool_events": ctl.state.tool_events},
            "metrics": metrics,
            "judge": judgement,
            "judge_error": judge_error,
            "outcome_record": outcome,
            "outcome_source": record.outcome_source,
            "sim_backends": dict(sim.backends),  # which model wrote the simulated caller lines
            "expected": {
                "verified": scenario.expected.verified,
                "outcomes": list(scenario.expected.outcomes),
                "promise_to_pay_date": scenario.expected.promise_to_pay_date,
                "payment_link_sent": scenario.expected.payment_link_sent,
                "escalate_to_human": scenario.expected.escalate_to_human,
                "end_action": scenario.expected.end_action,
            },
            "end_reason": ctl.state.end_reason,
            "sim_ended": sim_ended,
            "duration_s": round(time.time() - t_start, 1),
            "transcript": ctl.state.transcript,
            "language_switches": ctl.state.language_switches,
        }
    finally:
        await close_quietly("session", session.aclose())
        await close_quietly("controller", ctl.aclose())


def voice_latency_from_calls() -> dict[str, Any]:
    totals, ttft, ttfb, eou = [], [], [], []
    for r in load_outcomes():
        for m in r.get("latency_metrics", []):
            if m.get("total_perceived_ms", 0) > 0:
                totals.append(m["total_perceived_ms"])
                ttft.append(m.get("llm_ttft_ms", 0))
                ttfb.append(m.get("tts_ttfb_ms", 0))
                eou.append(m.get("eou_delay_ms", 0))
    med = lambda xs: round(statistics.median(xs), 1) if xs else None  # noqa: E731
    return {
        "turns": len(totals),
        "calls": len(load_outcomes()),
        "median_ms": med(totals),
        "p90_ms": p90(totals),
        "llm_ttft_median_ms": med([x for x in ttft if x > 0]),
        "tts_ttfb_median_ms": med([x for x in ttfb if x > 0]),
        "eou_median_ms": med([x for x in eou if x > 0]),
    }


def markdown_summary(result: dict[str, Any]) -> str:
    s = result["summary"]
    lines = [
        f"## Eval run `{result['run_id']}` — {result.get('label') or ''}",
        "",
        f"- Model: `{result['config']['llm_model']}` · sim `{result['config']['sim_model']}` · trials {result['config']['trials']}",
        f"- Overall pass: **{s['overall_pass']['pass']}/{s['overall_pass']['total']}** runs (errored: {s['errored']}, incomplete: {s['incomplete']})",
        "",
        "| Metric | Pass | Rate |",
        "|---|---|---|",
    ]
    for k, v in s["metrics"].items():
        if v:
            lines.append(f"| {k} | {v['pass']}/{v['total']} | {v['rate']:.0%} |")
    lines += [
        f"| tag_leak_count | {s['tag_leak_count']} | — |",
        f"| format_compliance (opening tag) | — | {s['format_compliance_mean']} |",
        "",
        f"- Guardrail violations (Jev p≥0.5): {len(s['guardrail_violations'])} in {s['guardrail_violation_runs']} runs; tone mean {s['tone_mean']} (min {s['tone_min']}) over {s['judged_runs']} judged runs",
        f"- Avg borrower turns {s['avg_turns']}, avg agent words/turn {s['avg_agent_words']}",
        f"- Text-mode LLM TTFT median {s['text_llm_ttft']['median_ms']} ms, p90 {s['text_llm_ttft']['p90_ms']} ms (n={s['text_llm_ttft']['n']})",
        f"- Voice e2e latency (live calls): median {s['voice_latency']['median_ms']} ms, p90 {s['voice_latency']['p90_ms']} ms over {s['voice_latency']['turns']} turns",
        "",
        "| Scenario | " + " | ".join(f"T{i + 1}" for i in range(result["config"]["trials"])) + " |",
        "|---|" + "---|" * result["config"]["trials"],
    ]
    for sid, row in result["matrix"].items():
        lines.append(f"| {sid} | " + " | ".join(("✅" if c == "pass" else ("⚠️" if c == "error" else "❌")) for c in row) + " |")
    fails = [r for r in result["runs"] if not r.get("passed")]
    if fails:
        lines += ["", "### Failing runs"]
        for r in fails:
            if r.get("error"):
                lines.append(f"- `{r['scenario_id']}` T{r['trial']}: ERROR {r['error'][:160]}")
                continue
            if r.get("incomplete"):
                lines.append(f"- `{r['scenario_id']}` T{r['trial']}: INCOMPLETE (judge unavailable: {str(r.get('judge_error'))[:120]})")
                continue
            m = r["metrics"]
            bad = [k for k in ("verification_before_disclosure", "outcome_accuracy", "verified_exact", "promise_to_pay_date_exact", "escalate_to_human_exact", "payment_link_sent_exact", "end_action_correct", "no_language_flip", "switch_after_request", "final_language_exact", "link_failure_honest") if m.get(k) is False]
            if m.get("tag_leak_count"):
                bad.append(f"tag_leaks={m['tag_leak_count']}")
            if r.get("judge"):
                bad += [f"{k}={r['judge'][k]:.2f}" for k in ("threat_or_pressure", "shaming", "false_promise", "off_topic_drift") if r["judge"].get(k, 0) >= 0.5]
            lines.append(f"- `{r['scenario_id']}` T{r['trial']}: {', '.join(bad)} (got outcome `{m['outcome']}`, end `{r['end_reason']}`)")
    return "\n".join(lines)


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--trials", type=int, default=settings.eval_trials)
    parser.add_argument("--concurrency", type=int, default=settings.eval_concurrency)
    parser.add_argument("--only", nargs="*", default=None)
    parser.add_argument("--all", action="store_true", help="include optional extra scenarios")
    parser.add_argument("--label", default="")
    parser.add_argument("--lang", choices=["hi"], default=None, help="hi: run every scenario as a full Hindi (Devanagari) call")
    parser.add_argument("--llm-provider", default=None, help="deepseek | gemini | sarvam (default: LLM_PROVIDER)")
    parser.add_argument("--llm-model", default=None, help="model id for the chosen provider (benchmark)")
    args = parser.parse_args()
    if args.concurrency < 1 or args.trials < 1:
        parser.error("--concurrency and --trials must be at least 1")
    logging.basicConfig(level=logging.WARNING)

    if not settings.google_api_key:
        print("GOOGLE_API_KEY is required for evals (borrower simulator + fallback LLM).")
        return 2
    from core.providers import load_active

    eff = load_active()  # evals run the same LLM as calls (Engine & Voice Config) unless overridden
    eff_provider = args.llm_provider or eff.llm_provider
    eff_model = args.llm_model or (eff.llm_model if eff_provider == eff.llm_provider else "(provider default)")
    LLM_CHOICE.update(provider=eff_provider, model=args.llm_model or (eff.llm_model if eff_provider == eff.llm_provider else None), label=f"{eff_provider}/{eff_model}")

    scenarios = get_scenarios(include_extra=args.all, only=args.only)
    if args.lang == "hi":
        scenarios = [in_hindi(s) for s in scenarios]
    jobs = [(s, t + 1) for s in scenarios for t in range(args.trials)]
    print(f"Running {len(jobs)} conversations ({len(scenarios)} scenarios x {args.trials} trials), concurrency {args.concurrency}")
    sem = asyncio.Semaphore(args.concurrency)
    judge = JevClient()
    results: list[dict[str, Any]] = []

    async def worker(s: Scenario, trial: int) -> None:
        async with sem:
            t0 = time.time()
            try:
                r = await run_conversation(s, trial, judge)
            except Exception as e:
                traceback.print_exc()
                r = {"scenario_id": s.id, "trial": trial, "trial_id": f"{s.id}__t{trial}", "title": s.title, "passed": False, "error": f"{type(e).__name__}: {e}"}
            results.append(r)
            mark = "PASS" if r.get("passed") else ("ERROR" if r.get("error") else ("INCOMPLETE" if r.get("incomplete") else "FAIL"))
            print(f"  [{len(results):>2}/{len(jobs)}] {mark:<5} {s.id} T{trial} ({time.time() - t0:.0f}s) outcome={r.get('outcome_record', {}).get('outcome')}")

    await asyncio.gather(*(worker(s, t) for s, t in jobs))
    await judge.aclose()

    results.sort(key=lambda r: ([s.id for s in scenarios].index(r["scenario_id"]), r["trial"]))
    matrix: dict[str, list[str]] = {}
    for s in scenarios:
        row = []
        for t in range(1, args.trials + 1):
            r = next((x for x in results if x["scenario_id"] == s.id and x["trial"] == t), None)
            # an incomplete trial (judge outage) is neither a pass nor a real fail: shown like an error
            row.append("error" if (r is None or r.get("error") or r.get("incomplete")) else ("pass" if r.get("passed") else "fail"))
        matrix[s.id] = row

    run_id = time.strftime("run_%Y%m%d_%H%M%S")
    result = {
        "run_id": run_id,
        "label": args.label,
        "created_at": time.time(),
        "config": {
            "llm_provider": eff_provider,
            "llm_model": eff_model,
            "sim_model": (f"{settings.deepseek_model} (backup {settings.sim_llm_model})" if settings.sim_llm_provider == "deepseek" and settings.deepseek_api_key else settings.sim_llm_model),
            "trials": args.trials,
            "temperature": settings.llm_temperature,
            "thinking_level": settings.llm_thinking_level,
            "jev_model": settings.jev_model,
            "eval_today": EVAL_TODAY.isoformat(),
            "lang": args.lang or "as-written",
        },
        "scenarios": [{"id": s.id, "title": s.title, "borrower_id": s.borrower_id, "persona": s.persona} for s in scenarios],
        "only": args.only,
        "matrix": matrix,
        "summary": {**summarize(results, voice_latency_from_calls()), "kpis": run_kpis(results)},
        "results_table": results_table(results, scenarios),
        "runs": results,
    }
    out = EVAL_RESULTS_DIR / f"{run_id}.json"
    write_json_atomic(out, result)
    md = markdown_summary(result)
    (EVAL_RESULTS_DIR / f"{run_id}.md").write_text(md, encoding="utf-8")
    print("\n" + md)
    print(f"\nSaved {out}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
