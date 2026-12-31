#!/usr/bin/env python3
"""Validate and summarize repeated Decision benchmark runs.

Each JSONL row is one completed L2 checkpoint or L3 task attempt. This tool
never replays a model or edits a world. Use ``from-report`` to import a real
``tools.eval.report`` artifact, then ``report`` to compare aligned runs.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

SCHEMA = "minebot-decision-benchmark/1"
SCENARIOS = {"long_chain", "danger_combat", "stuck_terrain", "concurrent_events"}
RISKS = {"low", "medium", "high"}
METRICS = (
    "task_completed", "progress_units", "subtasks_completed", "subtasks_total",
    "tool_successes", "tool_attempts", "stuck_s", "health_lost", "deaths",
    "invalid_repeats", "agent_calls", "recovery_s", "wall_clock_s",
    "decision_p50_ms", "decision_p90_ms", "decision_p99_ms", "queue_s",
    "agent_inference_s", "gpu_mem_mb", "gpu_util_pct",
)
NONNEGATIVE = set(METRICS) - {"task_completed"}
RUN_ID = re.compile(r"^[A-Za-z0-9_.:-]+$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _number(value: Any, name: str, *, integer: bool = False) -> float | int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number or null")
    if integer and not isinstance(value, int):
        raise ValueError(f"{name} must be an integer or null")
    return value


def validate_run(row: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(row, dict):
        raise TypeError("benchmark run row must be an object")
    if row.get("schema") != SCHEMA or row.get("type") != "run":
        raise ValueError("expected a minebot-decision-benchmark/1 run row")
    level = row.get("level")
    if not isinstance(level, str) or level not in {"L2", "L3"}:
        raise ValueError("level must be L2 or L3")
    for field in ("model", "scenario_id", "run_id"):
        if not isinstance(row.get(field), str) or not row[field].strip() or not RUN_ID.fullmatch(row[field]):
            raise ValueError(f"{field} must be a nonempty identifier using letters, digits, _, ., :, or -")
    scenario_class = row.get("scenario_class")
    if not isinstance(scenario_class, str) or scenario_class not in SCENARIOS:
        raise ValueError(f"scenario_class must be one of {', '.join(sorted(SCENARIOS))}")
    risk = row.get("risk")
    if not isinstance(risk, str) or risk not in RISKS:
        raise ValueError(f"risk must be one of {', '.join(sorted(RISKS))}")
    if not isinstance(row.get("latency_sensitive"), bool):
        raise TypeError("latency_sensitive must be boolean")
    for field in ("seed", "repeat"):
        value = row.get(field)
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"{field} must be an integer")
    if row["repeat"] < 0:
        raise ValueError("repeat must be nonnegative")
    if level == "L2":
        if not isinstance(row.get("checkpoint_id"), str) or not row["checkpoint_id"].strip():
            raise ValueError("L2 run requires checkpoint_id")
        if not isinstance(row.get("snapshot_sha256"), str) or not SHA256.fullmatch(row["snapshot_sha256"]):
            raise ValueError("L2 run requires a lowercase SHA256 snapshot_sha256")
    metrics = row.get("metrics")
    if not isinstance(metrics, dict):
        raise TypeError("metrics must be an object")
    unknown = set(metrics) - set(METRICS)
    if unknown:
        raise ValueError(f"unknown metrics: {', '.join(sorted(unknown))}")
    normalized = {}
    for name in METRICS:
        value = metrics.get(name)
        if name == "task_completed":
            if value is not None and not isinstance(value, bool):
                raise ValueError("task_completed must be boolean or null")
        else:
            value = _number(value, name, integer=name in {
                "subtasks_completed", "subtasks_total", "tool_successes", "tool_attempts",
                "deaths", "invalid_repeats", "agent_calls",
            })
            if value is not None and name in NONNEGATIVE and value < 0:
                raise ValueError(f"{name} must be nonnegative")
        normalized[name] = value
    for numerator, denominator in (("subtasks_completed", "subtasks_total"),
                                   ("tool_successes", "tool_attempts")):
        a, b = normalized[numerator], normalized[denominator]
        if a is not None and b is not None and a > b:
            raise ValueError(f"{numerator} cannot exceed {denominator}")
    return {**row, "metrics": normalized}


def read_runs(specs: list[str]) -> dict[str, list[dict[str, Any]]]:
    result: dict[str, list[dict[str, Any]]] = {}
    for spec in specs:
        if "=" not in spec:
            raise ValueError(f"input must be MODEL=PATH: {spec}")
        model, raw_path = spec.split("=", 1)
        if not model or not raw_path or model in result:
            raise ValueError(f"invalid or duplicate model input: {spec}")
        path = Path(raw_path)
        runs = []
        seen = set()
        seen_cells = set()
        with path.open(encoding="utf-8") as stream:
            for line_number, line in enumerate(stream, 1):
                if not line.strip():
                    continue
                try:
                    row = validate_run(json.loads(line))
                except (json.JSONDecodeError, ValueError) as exc:
                    raise ValueError(f"{path}:{line_number}: {exc}") from exc
                if row["model"] != model:
                    raise ValueError(f"{path}:{line_number}: model does not match {model!r}")
                if row["run_id"] in seen:
                    raise ValueError(f"{path}:{line_number}: duplicate run_id {row['run_id']!r}")
                cell = _cell(row)
                if cell in seen_cells:
                    raise ValueError(f"{path}:{line_number}: duplicate benchmark cell {cell!r}")
                seen.add(row["run_id"])
                seen_cells.add(cell)
                runs.append(row)
        result[model] = runs
    if not result:
        raise ValueError("provide at least one MODEL=RUNS.jsonl input")
    return result


def _cell(row: dict[str, Any]) -> tuple[Any, ...]:
    return (row["level"], row["scenario_class"], row["scenario_id"], row.get("checkpoint_id"),
            row["risk"], row["latency_sensitive"], row["seed"], row["repeat"],
            row.get("snapshot_sha256") if row["level"] == "L2" else None)


def coverage(runs_by_model: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    per_model: dict[str, Any] = {}
    all_gaps = []
    common_cells = None
    union = {_cell(row) for runs in runs_by_model.values() for row in runs}
    for model, runs in runs_by_model.items():
        cells = {_cell(row) for row in runs}
        common_cells = cells if common_cells is None else common_cells & cells
        model_gaps = []
        if not cells or cells != union:
            model_gaps.append({"level": "alignment", "missing_cells": len(union - cells),
                               "observed_cells": len(cells), "passed": False})
        l2_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        l3_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in runs:
            if row["level"] == "L2":
                l2_groups[row["checkpoint_id"]].append(row)
            else:
                l3_groups[row["scenario_class"]].append(row)
        for checkpoint, rows in sorted(l2_groups.items()):
            seeds = {row["seed"] for row in rows}
            snapshots = {row["snapshot_sha256"] for row in rows}
            if len(rows) < 3 or len(seeds) != 1 or len(snapshots) != 1:
                model_gaps.append({"level": "L2", "checkpoint_id": checkpoint,
                                   "runs": len(rows), "seeds": sorted(seeds),
                                   "snapshots": len(snapshots), "required_runs": 3,
                                   "passed": len(rows) >= 3 and len(seeds) == 1 and len(snapshots) == 1})
        for scenario, rows in sorted(l3_groups.items()):
            seeds = {row["seed"] for row in rows}
            if len(rows) < 10 or len(seeds) < 2:
                model_gaps.append({"level": "L3", "scenario_class": scenario,
                                   "runs": len(rows), "seeds": sorted(seeds),
                                   "required_runs": 10, "required_seeds": 2,
                                   "passed": len(rows) >= 10 and len(seeds) >= 2})
        all_gaps.extend({"model": model, **item} for item in model_gaps)
        per_model[model] = {"runs": len(runs), "l2_checkpoints": len(l2_groups),
                            "l3_scenarios": len(l3_groups), "gaps": model_gaps}
    return {"by_model": per_model, "common_cells": len(common_cells or set()),
            "coverage_gaps": all_gaps, "complete": not all_gaps}


def _quantile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * q
    low, high = math.floor(position), math.ceil(position)
    return ordered[low] if low == high else ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def _aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    metrics = {}
    for name in METRICS:
        values = [row["metrics"][name] for row in rows if row["metrics"][name] is not None]
        if name == "task_completed":
            metrics[name] = {"successes": sum(values), "observed": len(values),
                             "rate": sum(values) / len(values) if values else None}
        else:
            numeric = [float(value) for value in values]
            metrics[name] = {"observed": len(values), "missing": len(rows) - len(values),
                             "mean": statistics.fmean(numeric) if numeric else None,
                             "median": statistics.median(numeric) if numeric else None,
                             "p50": _quantile(numeric, .50), "p90": _quantile(numeric, .90),
                             "p99": _quantile(numeric, .99)}
    completed, total = sum(row["metrics"]["subtasks_completed"] or 0 for row in rows), sum(
        row["metrics"]["subtasks_total"] or 0 for row in rows)
    tool_ok, tool_total = sum(row["metrics"]["tool_successes"] or 0 for row in rows), sum(
        row["metrics"]["tool_attempts"] or 0 for row in rows)
    metrics["subtask_completion_rate"] = completed / total if total else None
    metrics["tool_success_rate"] = tool_ok / tool_total if tool_total else None
    return {"runs": len(rows), "metrics": metrics}


def summarize(runs_by_model: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    coverage_report = coverage(runs_by_model)
    models = {}
    for model, runs in runs_by_model.items():
        groups = {}
        keys = sorted({(r["level"], r["scenario_class"], r["scenario_id"], r.get("checkpoint_id"),
                        r["risk"], r["latency_sensitive"]) for r in runs},
                      key=lambda k: tuple("" if v is None else str(v) for v in k))
        for level, scenario_class, scenario_id, checkpoint_id, risk, latency_sensitive in keys:
            rows = [r for r in runs if (r["level"], r["scenario_class"], r["scenario_id"],
                    r.get("checkpoint_id"), r["risk"], r["latency_sensitive"])
                    == (level, scenario_class, scenario_id, checkpoint_id, risk, latency_sensitive)]
            group_key = "/".join(str(v) for v in (level, scenario_class, scenario_id, checkpoint_id,
                                                    risk, latency_sensitive) if v is not None)
            groups[group_key] = {"level": level, "scenario_class": scenario_class,
                                 "scenario_id": scenario_id, "checkpoint_id": checkpoint_id,
                                 "risk": risk, "latency_sensitive": latency_sensitive,
                                 "seed_count": len({r["seed"] for r in rows}), **_aggregate(rows)}
        models[model] = {"runs": len(runs), "by_scenario": groups,
                         "overall": _aggregate(runs)}
    common = defaultdict(dict)
    for model, runs in runs_by_model.items():
        for row in runs:
            common[_cell(row)][model] = row
    paired = []
    for cell, rows in sorted(common.items(), key=lambda item: tuple(str(v) for v in item[0])):
        if len(rows) < 2 or len(rows) != len(runs_by_model):
            continue
        paired.append({"cell": list(cell), "models": sorted(rows), "metrics": {
            name: {model: rows[model]["metrics"][name] for model in sorted(rows)}
            for name in METRICS if any(rows[model]["metrics"][name] is not None for model in rows)
        }})
    return {"schema": SCHEMA, "coverage": coverage_report, "models": models,
            "paired_cells": paired, "paired_cell_count": len(paired)}


def from_eval_report(report: dict[str, Any], *, model: str, run_id: str, scenario_id: str,
                     scenario_class: str, risk: str, latency_sensitive: bool,
                     seed: int, repeat: int, level: str = "L3",
                     checkpoint_id: str | None = None, snapshot_sha256: str | None = None) -> dict[str, Any]:
    """Map only evidence available in a tools.eval.report artifact."""
    run = report.get("run") or {}
    progress = report.get("progress") or {}
    decision = report.get("decision") or {}
    body = report.get("body") or {}
    tool_invocations = body.get("tool_invocations_by_tool")
    tool_attempts = (sum(tool_invocations.values()) if isinstance(tool_invocations, dict)
                     and all(isinstance(value, int) and not isinstance(value, bool) and value >= 0
                             for value in tool_invocations.values()) else None)
    tool_failures = body.get("tool_failures")
    failure_count = (sum(item.get("count", 0) for item in tool_failures)
                     if isinstance(tool_failures, list)
                     and all(isinstance(item, dict) and isinstance(item.get("count", 0), int)
                             and not isinstance(item.get("count", 0), bool) and item.get("count", 0) >= 0
                             for item in tool_failures) else None)
    tool_successes = (tool_attempts - failure_count if tool_attempts is not None
                      and failure_count is not None and failure_count <= tool_attempts else None)
    choices = decision.get("choices_by_purpose") or {}
    agent_calls = sum(count for distribution in choices.values()
                      for choice, count in distribution.items() if choice == "call_agent")
    latency = decision.get("decision_ms") or {}
    metrics = {
        "task_completed": report.get("task_completed") if isinstance(report.get("task_completed"), bool) else None,
        "progress_units": progress.get("advancement_count"),
        "tool_successes": tool_successes,
        "tool_attempts": tool_attempts,
        "deaths": len(report.get("deaths") or []),
        "agent_calls": agent_calls,
        "wall_clock_s": run.get("duration_s"),
        "decision_p50_ms": latency.get("p50"),
        "decision_p90_ms": latency.get("p90"),
        "decision_p99_ms": latency.get("p99"),
    }
    row = {"schema": SCHEMA, "type": "run", "level": level, "model": model,
           "run_id": run_id, "scenario_id": scenario_id, "scenario_class": scenario_class,
           "risk": risk, "latency_sensitive": latency_sensitive,
           "seed": seed, "repeat": repeat, "metrics": metrics,
           "source_report": run.get("input_dir")}
    if level == "L2":
        row["checkpoint_id"] = checkpoint_id
        row["snapshot_sha256"] = snapshot_sha256
    return validate_run(row)


def markdown(report: dict[str, Any]) -> str:
    lines = ["# Decision benchmark", "", "## Coverage", "",
             f"Complete: **{report['coverage']['complete']}**. Common paired cells: **{report['paired_cell_count']}**.", "",
             "| Model | Runs | L2 checkpoints | L3 scenario classes | Coverage gaps |",
             "| --- | ---: | ---: | ---: | ---: |"]
    for model, item in report["coverage"]["by_model"].items():
        lines.append(f"| {model} | {item['runs']} | {item['l2_checkpoints']} | {item['l3_scenarios']} | {len(item['gaps'])} |")
    if report["coverage"]["coverage_gaps"]:
        lines.extend(["", "### Incomplete groups", "", "| Model | Level | Group | Runs | Seeds | Passed |",
                      "| --- | --- | --- | ---: | --- | --- |"])
        for gap in report["coverage"]["coverage_gaps"]:
            group = gap.get("checkpoint_id", gap.get("scenario_class", ""))
            lines.append(f"| {gap['model']} | {gap['level']} | {group} | {gap['runs']} | {gap['seeds']} | {gap['passed']} |")
    for model, data in report["models"].items():
        lines.extend(["", f"## {model}", "", "| Level | Scenario | ID | Checkpoint | Risk | Latency sensitive | Runs | Complete | Progress/wall-clock | Tool success | Deaths | Stuck seconds |",
                      "| --- | --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |"])
        for group in data["by_scenario"].values():
            m = group["metrics"]
            complete = m["task_completed"]["rate"]
            progress = m["progress_units"]["mean"]
            wall = m["wall_clock_s"]["mean"]
            progress_rate = progress / wall if progress is not None and wall else None
            tool_rate = m["tool_success_rate"]
            deaths = m["deaths"]["mean"]
            stuck = m["stuck_s"]["mean"]
            fmt = lambda value: "-" if value is None else f"{value:.3f}"
            lines.append(f"| {group['level']} | {group['scenario_class']} | {group['scenario_id']} | "
                         f"{group['checkpoint_id'] or '-'} | {group['risk']} | {group['latency_sensitive']} | "
                         f"{group['runs']} | {fmt(complete)} | {fmt(progress_rate)} | "
                         f"{fmt(tool_rate)} | {fmt(deaths)} | {fmt(stuck)} |")
    lines.extend(["", "## Evidence limits", "",
                  "Missing metrics remain null and show their observed count in JSON. The importer does not infer health loss, recovery time, queue time, GPU use, or stuck time from aggregate trace reports.",
                  "L2 rows must come from an external checkpoint executor that restores the same snapshot before each attempt. This command validates that identity; it does not restore worlds or execute game actions.",
                  "L3 run reports imported from tools.eval cover only metrics that report can observe. Supply additional measurements in run JSONL rows for the remaining fields.", ""])
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    convert = sub.add_parser("from-report", help="import one tools.eval/report.json")
    convert.add_argument("report", type=Path)
    convert.add_argument("--model", required=True)
    convert.add_argument("--run-id", required=True)
    convert.add_argument("--scenario-id", required=True)
    convert.add_argument("--scenario-class", choices=sorted(SCENARIOS), required=True)
    convert.add_argument("--risk", choices=sorted(RISKS), required=True)
    convert.add_argument("--latency-sensitive", action="store_true")
    convert.add_argument("--seed", type=int, required=True)
    convert.add_argument("--repeat", type=int, required=True)
    convert.add_argument("--level", choices=("L2", "L3"), default="L3")
    convert.add_argument("--checkpoint-id")
    convert.add_argument("--snapshot-sha256")
    convert.add_argument("--out", type=Path, required=True)
    report_cmd = sub.add_parser("report", help="summarize MODEL=RUNS.jsonl inputs")
    report_cmd.add_argument("models", nargs="+", metavar="MODEL=RUNS.jsonl")
    report_cmd.add_argument("--out", type=Path, required=True)
    report_cmd.add_argument("--json-out", type=Path, required=True)
    report_cmd.add_argument("--strict", action="store_true", help="exit 1 when L2/L3 repeat requirements are unmet")
    args = parser.parse_args(argv)
    if args.command == "from-report":
        report = json.loads(args.report.read_text(encoding="utf-8"))
        row = from_eval_report(report, model=args.model, run_id=args.run_id,
                               scenario_id=args.scenario_id, scenario_class=args.scenario_class,
                               risk=args.risk, latency_sensitive=args.latency_sensitive,
                               seed=args.seed, repeat=args.repeat, level=args.level,
                               checkpoint_id=args.checkpoint_id, snapshot_sha256=args.snapshot_sha256)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
        print(json.dumps(row, ensure_ascii=False, indent=2))
        return 0
    result = summarize(read_runs(args.models))
    rendered = markdown(result)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.json_out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(rendered, encoding="utf-8")
    args.json_out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(rendered)
    return 1 if args.strict and not result["coverage"]["complete"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
