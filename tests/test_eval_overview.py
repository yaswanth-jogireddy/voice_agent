"""The Evals overview keeps the newest result per scenario, per language group."""

from evals.overview import build_overview


def _run(run_id, created, rows, lang=None):
    trials = [{"trial_id": t, "passed": ok} for _sid, ts in rows.items() for t, ok in ts]
    table = [{"scenario_id": sid, "title": sid, "trials_pass": sum(ok for _, ok in ts), "trials_total": len(ts), "trial_ids": [t for t, _ in ts]} for sid, ts in rows.items()]
    return {"run_id": run_id, "label": run_id, "created_at": created, "config": {"lang": lang} if lang else {}, "runs": trials, "results_table": table}


SCENARIOS = [("a", "A"), ("b", "B"), ("c", "C")]


def test_newest_run_wins_and_unrun_scenarios_still_show():
    old_full = _run("r1", 100, {"a": [("a1", False), ("a2", False)], "b": [("b1", True), ("b2", True)]})
    rerun_a = _run("r2", 200, {"a": [("a3", True), ("a4", True)]})
    ov = build_overview([rerun_a, old_full], SCENARIOS)  # order of the input doesn't matter
    rows = {r["scenario_id"]: r for r in ov["as_written"]["rows"]}
    assert [r["scenario_id"] for r in ov["as_written"]["rows"]] == ["a", "b", "c"]
    assert rows["a"]["run_id"] == "r2" and rows["a"]["trial_pass"] == [True, True]
    assert rows["b"]["run_id"] == "r1"
    assert rows["c"]["run_id"] is None and rows["c"]["trials_total"] == 0
    g = ov["as_written"]
    assert (g["scenarios_run"], g["scenarios_passing"], g["trials_pass"], g["trials_total"]) == (2, 2, 4, 4)
    assert ov["run_count"] == 2


def test_hindi_runs_are_a_separate_group():
    en = _run("r1", 100, {"a": [("a1", True)]})
    hi = _run("r2", 200, {"a": [("a2", False)]}, lang="hi")
    ov = build_overview([en, hi], SCENARIOS)
    assert ov["as_written"]["rows"][0]["run_id"] == "r1"
    assert ov["hi"]["rows"][0]["run_id"] == "r2" and ov["hi"]["scenarios_passing"] == 0


def test_scenarios_only_in_old_runs_go_last():
    ov = build_overview([_run("r1", 100, {"retired": [("x1", True)]})], SCENARIOS)
    assert [r["scenario_id"] for r in ov["as_written"]["rows"]] == ["a", "b", "c", "retired"]
