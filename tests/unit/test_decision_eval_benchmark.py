import json

import pytest

from tools.decision_replay.benchmark import (
    SCHEMA,
    from_eval_report,
    read_runs,
    summarize,
    validate_run,
)


def run(model, run_id, *, level="L2", scenario_class="stuck_terrain", scenario_id="tile-1",
        checkpoint_id="cp-1", snapshot="a" * 64, seed=17, repeat=0, metrics=None):
    row = {
        "schema": SCHEMA, "type": "run", "level": level, "model": model,
        "run_id": run_id, "scenario_id": scenario_id, "scenario_class": scenario_class,
        "risk": "high" if scenario_class == "danger_combat" else "medium",
        "latency_sensitive": scenario_class in {"danger_combat", "stuck_terrain", "concurrent_events"},
        "seed": seed, "repeat": repeat,
        "metrics": {"task_completed": True, "progress_units": 3, "subtasks_completed": 2,
                    "subtasks_total": 3, "tool_successes": 4, "tool_attempts": 5,
                    "stuck_s": 2, "health_lost": 1, "deaths": 0, "invalid_repeats": 1,
                    "agent_calls": 2, "recovery_s": 6, "wall_clock_s": 30,
                    "decision_p50_ms": 100, "decision_p90_ms": 180, "decision_p99_ms": 200,
                    "queue_s": 1, "agent_inference_s": 5, "gpu_mem_mb": 1000,
                    "gpu_util_pct": 60} | (metrics or {}),
    }
    if level == "L2":
        row.update(checkpoint_id=checkpoint_id, snapshot_sha256=snapshot)
    return row


def test_l2_requires_same_snapshot_seed_and_three_distinct_repeats():
    rows = [run("a", f"a-{i}", repeat=i) for i in range(3)]
    result = summarize({"a": rows})
    assert result["coverage"]["complete"] is True
    assert result["models"]["a"]["overall"]["metrics"]["wall_clock_s"]["median"] == 30
    assert result["models"]["a"]["overall"]["metrics"]["subtask_completion_rate"] == pytest.approx(2 / 3)

    rows[2]["snapshot_sha256"] = "b" * 64
    result = summarize({"a": [validate_run(row) for row in rows]})
    assert result["coverage"]["complete"] is False
    assert result["coverage"]["coverage_gaps"][0]["snapshots"] == 2


def test_l3_requires_ten_runs_across_multiple_seeds():
    rows = [run("a", f"run-{i}", level="L3", scenario_class="long_chain", scenario_id="task-1",
                checkpoint_id=None, seed=5 if i < 5 else 9, repeat=i) for i in range(10)]
    result = summarize({"a": [validate_run(row) for row in rows]})
    assert result["coverage"]["complete"] is True
    rows = [run("a", f"run-{i}", level="L3", scenario_class="long_chain", scenario_id="task-1",
                checkpoint_id=None, seed=5, repeat=i) for i in range(10)]
    result = summarize({"a": [validate_run(row) for row in rows]})
    assert result["coverage"]["complete"] is False
    assert result["coverage"]["coverage_gaps"][0]["required_seeds"] == 2


def test_multi_model_summary_uses_paired_cells_and_keeps_missing_values_missing():
    a = [run("a", f"a-{i}", repeat=i) for i in range(3)]
    b = [run("b", f"b-{i}", repeat=i, metrics={"wall_clock_s": 25,
              "health_lost": None}) for i in range(3)]
    result = summarize({"a": a, "b": b})
    assert result["paired_cell_count"] == 3
    assert result["coverage"]["common_cells"] == 3
    metrics = result["models"]["b"]["overall"]["metrics"]
    assert metrics["health_lost"]["observed"] == 0
    assert metrics["health_lost"]["mean"] is None
    assert metrics["wall_clock_s"]["mean"] == 25


def test_validation_rejects_invalid_counts_and_duplicate_cells(tmp_path):
    row = run("a", "r0", metrics={"tool_successes": 3, "tool_attempts": 2})
    with pytest.raises(ValueError, match="cannot exceed"):
        validate_run(row)
    rows = [run("a", "r0"), run("a", "r1")]
    path = tmp_path / "runs.jsonl"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate benchmark cell"):
        read_runs([f"a={path}"])


def test_import_from_real_run_report_uses_only_observed_fields():
    report = {
        "run": {"duration_s": 120},
        "task_completed": True,
        "progress": {"passed": True, "advancement_count": 4},
        "decision": {"decision_ms": {"p50": 22, "p90": 31},
                     "choices_by_purpose": {"running_frame": {"call_agent": 2, "resume": 3}}},
        "body": {"tool_invocations_by_tool": {"mine": 3}, "tool_failures": [{"count": 1}],
                 "body_terminal_failures": []},
        "agent": {"usage": {"total_tokens": 1200}},
        "deaths": [{"cause": "fell"}],
    }
    row = from_eval_report(report, model="meteor", run_id="r1", scenario_id="task-1",
                           scenario_class="long_chain", risk="medium", latency_sensitive=False,
                           seed=9, repeat=0, level="L3")
    assert row["metrics"]["task_completed"] is True
    assert row["metrics"]["decision_p99_ms"] is None
    assert row["metrics"]["agent_inference_s"] is None
    assert row["metrics"]["gpu_mem_mb"] is None
    assert row["metrics"]["tool_attempts"] == 3
    assert row["metrics"]["tool_successes"] == 2
    assert row["metrics"]["deaths"] == 1
    assert row["metrics"]["agent_calls"] == 2


def test_l2_import_requires_snapshot_identity():
    report = {"run": {}, "progress": {}, "decision": {}, "body": {}, "agent": {}, "deaths": []}
    with pytest.raises(ValueError, match="checkpoint_id"):
        from_eval_report(report, model="meteor", run_id="r1", scenario_id="tile-1",
                         scenario_class="stuck_terrain", risk="high", latency_sensitive=True,
                         seed=1, repeat=0, level="L2")
    row = from_eval_report(report, model="meteor", run_id="r1", scenario_id="tile-1",
                           scenario_class="stuck_terrain", risk="high", latency_sensitive=True,
                           seed=1, repeat=0, level="L2",
                           checkpoint_id="cp-1", snapshot_sha256="a" * 64)
    assert row["snapshot_sha256"] == "a" * 64
    assert row["metrics"]["task_completed"] is None


def test_each_scenario_class_is_checked_independently():
    rows = [run("a", f"one-{i}", level="L3", scenario_class="long_chain",
                scenario_id="one", checkpoint_id=None, seed=i % 2, repeat=i) for i in range(10)]
    rows += [run("a", f"two-{i}", level="L3", scenario_class="danger_combat",
                 scenario_id="two", checkpoint_id=None, seed=i % 2, repeat=i) for i in range(9)]
    result = summarize({"a": [validate_run(row) for row in rows]})
    assert result["coverage"]["complete"] is False
    gaps = result["coverage"]["coverage_gaps"]
    assert len(gaps) == 1 and gaps[0]["scenario_class"] == "danger_combat"


def test_l2_rows_reject_invalid_snapshot_digest():
    row = run("a", "r0", snapshot="not-a-digest")
    with pytest.raises(ValueError, match="snapshot_sha256"):
        validate_run(row)


def test_different_snapshots_never_pair_even_when_repeat_numbers_match():
    rows = {m: [validate_run(run(m, f"r{i}", snapshot=m * 64, repeat=i)) for i in range(3)]
            for m in ("a", "b")}
    report = summarize(rows)
    assert not report["coverage"]["complete"]
    assert report["coverage"]["common_cells"] == report["paired_cell_count"] == 0
    assert not summarize({"a": []})["coverage"]["complete"]
