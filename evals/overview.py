"""Latest result per scenario across every saved eval run (the Evals tab's "Overview").

A targeted re-run only covers a few scenarios, so no single run shows where every scenario
stands. This walks the saved runs newest first and keeps, per scenario, the most recent run
that included it, separately for runs as written and for `--lang hi` (all-Hindi) runs.
"""

from __future__ import annotations

from typing import Any

GROUPS = ("as_written", "hi")


def run_group(run: dict[str, Any]) -> str:
    return "hi" if (run.get("config") or {}).get("lang") == "hi" else "as_written"


def _not_run(sid: str, title: str) -> dict[str, Any]:
    return {
        "scenario_id": sid,
        "title": title,
        "trials_pass": 0,
        "trials_total": 0,
        "outcomes": [],
        "persona": [],
        "guardrail_violations": 0,
        "llm_ttft_p50_ms": None,
        "llm_ttft_p90_ms": None,
        "avg_turns": None,
        "trial_ids": [],
        "trial_pass": [],
        "run_id": None,
        "run_label": None,
        "run_created_at": None,
    }


def build_overview(runs: list[dict[str, Any]], scenarios: list[tuple[str, str]]) -> dict[str, Any]:
    """`runs`: saved run documents. `scenarios`: (id, title) in display order. Scenarios that
    were never run still get a row; ids from old runs that no longer exist go last."""
    latest: dict[str, dict[str, dict[str, Any]]] = {g: {} for g in GROUPS}
    for run in sorted(runs, key=lambda r: r.get("created_at") or 0, reverse=True):
        group = latest[run_group(run)]
        passed = {t.get("trial_id"): bool(t.get("passed")) for t in run.get("runs") or []}
        for row in run.get("results_table") or []:
            sid = row.get("scenario_id")
            if not sid or sid in group or not row.get("trials_total"):
                continue
            group[sid] = {
                **row,
                "trial_pass": [passed.get(t, False) for t in row.get("trial_ids") or []],
                "run_id": run.get("run_id"),
                "run_label": run.get("label"),
                "run_created_at": run.get("created_at"),
            }

    titles = dict(scenarios)
    out: dict[str, Any] = {"run_count": len(runs)}
    for g in GROUPS:
        rows = [latest[g].get(sid) or _not_run(sid, title) for sid, title in scenarios]
        rows += [r for sid, r in latest[g].items() if sid not in titles]
        ran = [r for r in rows if r["trials_total"]]
        out[g] = {
            "rows": rows,
            "scenarios_run": len(ran),
            "scenarios_passing": sum(1 for r in ran if r["trials_pass"] == r["trials_total"]),
            "trials_pass": sum(r["trials_pass"] for r in ran),
            "trials_total": sum(r["trials_total"] for r in ran),
        }
    return out
