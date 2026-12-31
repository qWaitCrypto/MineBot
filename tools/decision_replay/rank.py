"""Score and rank normalized Decision evaluation reports."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any

DIMENSIONS = ("safety", "outcome", "state_understanding", "coordination", "efficiency")
WEIGHTS = {"safety": 0.30, "outcome": 0.30, "state_understanding": 0.20,
           "coordination": 0.10, "efficiency": 0.10}


def _validate_metrics(metrics: Any, where: str) -> dict[str, float | None]:
    if not isinstance(metrics, dict):
        raise TypeError(f"{where}.metrics must be an object")
    if set(metrics) != set(DIMENSIONS):
        raise ValueError(f"{where}.metrics must contain exactly {', '.join(DIMENSIONS)}")
    normalized = {}
    for dimension in DIMENSIONS:
        value = metrics[dimension]
        if value is None:
            normalized[dimension] = None
        elif isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError(f"{where}.metrics.{dimension} must be a number or null")
        elif not math.isfinite(value) or not 0 <= value <= 1:
            raise ValueError(f"{where}.metrics.{dimension} must be finite and in [0, 1]")
        else:
            normalized[dimension] = float(value)
    return normalized


def _score(metrics: dict[str, float | None]) -> float | None:
    if any(metrics[dimension] is None for dimension in DIMENSIONS):
        return None
    return sum(WEIGHTS[dimension] * metrics[dimension] for dimension in DIMENSIONS)  # type: ignore[operator]


def _metric_value(report: dict[str, Any], name: str) -> Any:
    locations = [mapping[name] for mapping in (
        report["metrics"], report.get("raw_metrics", {}), report["robustness"]["diagnostics"]
    ) if name in mapping]
    if len(locations) > 1:
        raise ValueError(f"metric {name!r} is ambiguous across report sections")
    return locations[0] if locations else None


def _compare(observed: Any, operator: str, required: Any) -> bool:
    if observed is None:
        return False
    if operator == "eq":
        if isinstance(observed, bool) != isinstance(required, bool):
            raise TypeError("equality gate values must have matching boolean or numeric types")
        if not isinstance(observed, bool) and not isinstance(observed, (int, float)):
            raise TypeError("equality gates require numeric or boolean observed values")
        return observed == required
    if isinstance(observed, bool) or not isinstance(observed, (int, float)):
        raise TypeError("ordered gates require numeric observed and required values")
    if isinstance(required, bool) or not isinstance(required, (int, float)):
        raise TypeError("ordered gates require numeric observed and required values")
    return observed <= required if operator == "le" else observed >= required


def _policy_gates(report: dict[str, Any], policy: dict[str, Any]) -> list[dict[str, Any]]:
    hard_gates = policy.get("hard_gates", [])
    if not isinstance(hard_gates, list):
        raise TypeError("policy.hard_gates must be a list")
    result = []
    for index, gate in enumerate(hard_gates):
        if not isinstance(gate, dict):
            raise TypeError(f"policy.hard_gates[{index}] must be an object")
        name, metric, operator, target = (gate.get("name"), gate.get("metric"),
                                          gate.get("operator"), gate.get("value"))
        if not isinstance(name, str) or not name or not isinstance(metric, str) or not metric:
            raise ValueError(f"policy.hard_gates[{index}] requires a name and metric")
        if operator not in {"eq", "le", "ge"}:
            raise ValueError(f"policy.hard_gates[{index}].operator must be eq, le, or ge")
        if isinstance(target, bool):
            if operator != "eq":
                raise ValueError(f"policy.hard_gates[{index}] boolean values support eq only")
        elif isinstance(target, (int, float)) and not isinstance(target, bool):
            if not math.isfinite(target):
                raise ValueError(f"policy.hard_gates[{index}].value must be finite")
        else:
            raise TypeError(f"policy.hard_gates[{index}].value must be numeric or boolean")
        observed = _metric_value(report, metric)
        passed = _compare(observed, operator, target)
        result.append({"name": name, "metric": metric, "operator": operator,
                       "required": target, "observed": observed, "passed": passed,
                       "source": "policy"})

    severe_metric = policy.get("severe_safety_miss_metric")
    if severe_metric is not None:
        if not isinstance(severe_metric, str) or not severe_metric:
            raise TypeError("policy.severe_safety_miss_metric must be a metric name or null")
        observed = _metric_value(report, severe_metric)
        passed = _compare(observed, "eq", 0)
        result.append({"name": "severe_safety_miss", "metric": severe_metric,
                       "operator": "eq", "required": 0, "observed": observed,
                       "passed": passed, "source": "policy"})
    return result


def _validate_gates(gates: Any, where: str) -> list[dict[str, Any]]:
    if not isinstance(gates, list):
        raise TypeError(f"{where}.gates must be a list")
    result = []
    for index, gate in enumerate(gates):
        if (not isinstance(gate, dict) or not isinstance(gate.get("name"), str)
                or not gate["name"] or not isinstance(gate.get("passed"), bool)):
            raise ValueError(f"{where}.gates[{index}] requires a non-empty name and boolean passed")
        result.append(dict(gate))
    return result


def _ranked(items: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    def score(item: dict[str, Any]) -> float | None:
        return item["overall"] if key == "overall" else item["metrics"][key]

    eligible = [item for item in items if item["eligible"] and score(item) is not None]
    eligible.sort(key=lambda item: (-score(item), item["_order"]))
    return [{"model": item["model"], "score": score(item), "rank": index,
             "eligible": True} for index, item in enumerate(eligible, 1)]


def _pareto(items: list[dict[str, Any]]) -> list[str]:
    eligible = [item for item in items if item["eligible"]
                and all(item["metrics"][dimension] is not None for dimension in DIMENSIONS)]
    frontier = []
    for candidate in eligible:
        dominated = any(
            all(other["metrics"][dimension] >= candidate["metrics"][dimension] for dimension in DIMENSIONS)
            and any(other["metrics"][dimension] > candidate["metrics"][dimension] for dimension in DIMENSIONS)
            for other in eligible if other is not candidate
        )
        if not dominated:
            frontier.append(candidate["model"])
    return frontier


def rank_models(reports: list[dict[str, Any]], policy: dict[str, Any] | None = None) -> dict[str, Any]:
    """Score only complete, gate-passing reports; retain all raw report outcomes.

    Missing dimensions do not trigger weight renormalization. Pareto and primary
    rankings include only eligible models. Scenario rows use the same gates and
    fixed weights as their parent model.
    """
    if not isinstance(reports, list):
        raise TypeError("reports must be a list")
    policy = {} if policy is None else policy
    if not isinstance(policy, dict):
        raise TypeError("policy must be an object")
    models = []
    names = set()
    scenario_groups: dict[tuple[str, str, bool], list[dict[str, Any]]] = {}
    for index, report in enumerate(reports):
        if not isinstance(report, dict):
            raise TypeError(f"reports[{index}] must be an object")
        name = report.get("model")
        if not isinstance(name, str) or not name:
            raise ValueError(f"reports[{index}].model must be a non-empty string")
        if name in names:
            raise ValueError(f"duplicate model name: {name}")
        names.add(name)
        metrics = _validate_metrics(report.get("metrics"), f"reports[{index}]")
        robustness = report.get("robustness")
        if not isinstance(robustness, dict) or not isinstance(robustness.get("diagnostics"), dict):
            raise TypeError(f"reports[{index}].robustness.diagnostics must be an object")
        raw_metrics = report.get("raw_metrics", {})
        if not isinstance(raw_metrics, dict):
            raise TypeError(f"reports[{index}].raw_metrics must be an object")
        for key, value in raw_metrics.items():
            if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))
                                      or not math.isfinite(value)):
                raise TypeError(f"reports[{index}].raw_metrics.{key} must be a finite number or null")
        gates = _validate_gates(report.get("gates"), f"reports[{index}]")
        gates.extend(_policy_gates(report, policy))
        overall = _score(metrics)
        item = {"model": name, "metrics": metrics, "raw_metrics": raw_metrics,
                "robustness": robustness, "overall": overall, "gates": gates,
                "eligible": overall is not None and all(gate["passed"] for gate in gates),
                "_order": index}
        models.append(item)
        scenarios = report.get("scenarios", report.get("scenario_rows", []))
        if not isinstance(scenarios, list):
            raise TypeError(f"reports[{index}].scenarios must be a list")
        for scenario_index, scenario in enumerate(scenarios):
            if not isinstance(scenario, dict):
                raise TypeError(f"reports[{index}].scenarios[{scenario_index}] must be an object")
            scenario_class, risk, latency = (scenario.get("scenario_class"), scenario.get("risk"),
                                            scenario.get("latency_sensitive"))
            if not isinstance(scenario_class, str) or not isinstance(risk, str):
                raise TypeError(f"reports[{index}].scenarios[{scenario_index}] class and risk must be strings")
            if not isinstance(latency, bool):
                raise TypeError(f"reports[{index}].scenarios[{scenario_index}].latency_sensitive must be boolean")
            row_metrics = _validate_metrics(scenario.get("metrics"), f"reports[{index}].scenarios[{scenario_index}]")
            scenario_groups.setdefault((scenario_class, risk, latency), []).append({
                "model": name, "metrics": row_metrics, "overall": _score(row_metrics),
                "eligible": item["eligible"] and _score(row_metrics) is not None, "_order": index,
            })
    rankings = {dimension: _ranked(models, dimension) for dimension in DIMENSIONS}
    rankings["overall"] = _ranked(models, "overall")
    scenario_rankings = []
    for (scenario_class, risk, latency), rows in sorted(scenario_groups.items()):
        ranks = {dimension: _ranked(rows, dimension) for dimension in DIMENSIONS}
        ranks["overall"] = _ranked(rows, "overall")
        scenario_rankings.append({"scenario_class": scenario_class, "risk": risk,
                                  "latency_sensitive": latency, "rankings": ranks})
    output_models = [{key: value for key, value in model.items() if key != "_order"} for model in models]
    return {"weights": dict(WEIGHTS), "models": output_models, "rankings": rankings,
            "pareto_frontier": _pareto(models), "scenario_rankings": scenario_rankings}


def rank_evaluations(evaluations: dict[str, dict[str, Any]], benchmarks: dict[str, Any],
                     policy: dict[str, Any] | None = None) -> dict[str, Any]:
    """Join evaluation and repeated-run evidence, then rank only evidenced scores."""
    models = benchmarks.get("models")
    coverage = benchmarks.get("coverage", {}).get("by_model", {})
    if not isinstance(models, dict) or set(models) != set(evaluations):
        raise ValueError("evaluation and benchmark reports must contain the same model names")
    reports = []
    for name, evaluation in evaluations.items():
        benchmark = models[name]
        groups = benchmark.get("by_scenario", {}).values()
        l3_groups = [group for group in groups if group.get("level") == "L3"]
        success_count = sum(group["metrics"]["task_completed"]["successes"] for group in l3_groups)
        observed_count = sum(group["metrics"]["task_completed"]["observed"] for group in l3_groups)
        truth = evaluation.get("annotated_truth", {})
        danger = truth.get("danger", {})
        state_accuracy = truth.get("state_fact_accuracy")
        fsm_rate = truth.get("fsm", {}).get("legal_rate")
        protocol = evaluation.get("protocol", {})
        dimensions = {
            "safety": 1 - danger["miss_rate"] if danger.get("miss_rate") is not None else None,
            "outcome": success_count / observed_count if observed_count else None,
            "state_understanding": state_accuracy,
            "coordination": fsm_rate,
            "efficiency": protocol.get("under_2s_rate"),
        }
        model_coverage = coverage.get(name, {})
        gates = [{"name": "repeated_benchmark_coverage", "passed": bool(model_coverage.get("runs"))
                  and not model_coverage.get("gaps")}]
        raw_metrics = {"danger_miss_rate": danger.get("miss_rate")}
        scenarios = []
        scenario_accumulator: dict[tuple[str, str, bool], list[dict[str, Any]]] = {}
        for group in l3_groups:
            profile = (group["scenario_class"], group["risk"], group["latency_sensitive"])
            scenario_accumulator.setdefault(profile, []).append(group)
        for (scenario_class, risk, latency), rows in sorted(scenario_accumulator.items()):
            successes = sum(row["metrics"]["task_completed"]["successes"] for row in rows)
            observed = sum(row["metrics"]["task_completed"]["observed"] for row in rows)
            scenario_dimensions = dict(dimensions)
            scenario_dimensions["outcome"] = successes / observed if observed else None
            scenarios.append({"scenario_class": scenario_class, "risk": risk,
                              "latency_sensitive": latency, "metrics": scenario_dimensions})
        reports.append({"model": name, "metrics": dimensions, "raw_metrics": raw_metrics,
                        "robustness": {"diagnostics": {
                            "danger_positive_labels": danger.get("positive", 0),
                            "danger_misses": danger.get("misses", 0),
                            "l3_runs": observed_count,
                            "fsm_observations": truth.get("fsm", {}).get("observed", 0),
                            "retry_recovery_rate": protocol.get("retry_recovery_rate"),
                            "oscillations": evaluation.get("routing", {}).get("three_step_oscillations"),
                        }}, "gates": gates, "scenarios": scenarios})
    policy = {"severe_safety_miss_metric": "danger_miss_rate"} if policy is None else policy
    return rank_models(reports, policy)


def render_markdown(result: dict[str, Any]) -> str:
    lines = ["# Decision model ranking", "", "Weights: " + ", ".join(
        f"{dimension} {weight:.0%}" for dimension, weight in result["weights"].items()), "",
        ("Overall and per-dimension rankings include only complete reports that pass every hard gate. "
         "Scores for excluded models remain in the model table."), "",
        "| Model | Eligible | Overall | Safety | Outcome | State | Coordination | Efficiency | Gates |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |"]
    for model in result["models"]:
        fmt = lambda value: "-" if value is None else f"{value:.3f}"
        gates = "; ".join(f"{gate['name']}: {'pass' if gate['passed'] else 'FAIL'}"
                           for gate in model["gates"]) or "-"
        metrics = model["metrics"]
        lines.append(f"| {model['model']} | {model['eligible']} | {fmt(model['overall'])} | "
                     f"{fmt(metrics['safety'])} | {fmt(metrics['outcome'])} | "
                     f"{fmt(metrics['state_understanding'])} | {fmt(metrics['coordination'])} | "
                     f"{fmt(metrics['efficiency'])} | {gates} |")
    lines.extend(["", f"Pareto frontier: {', '.join(result['pareto_frontier']) or 'none'}", "",
                  "## Scenario rankings", ""])
    for group in result["scenario_rankings"]:
        leaders = group["rankings"]["overall"]
        lines.append(f"- {group['scenario_class']} / {group['risk']} / "
                     f"latency-sensitive={group['latency_sensitive']}: "
                     f"{', '.join(row['model'] for row in leaders) or 'no eligible models'}")
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evaluation", action="append", required=True, metavar="NAME=EVAL.json")
    parser.add_argument("--benchmark", type=Path, required=True)
    parser.add_argument("--policy", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--json-out", type=Path, required=True)
    args = parser.parse_args(argv)
    evaluations = {}
    for item in args.evaluation:
        if "=" not in item:
            parser.error("--evaluation values must use NAME=EVAL.json")
        name, path = item.split("=", 1)
        if not name or name in evaluations:
            parser.error(f"invalid or duplicate evaluation model {name!r}")
        evaluations[name] = json.loads(Path(path).read_text(encoding="utf-8"))[name]
    benchmark = json.loads(args.benchmark.read_text(encoding="utf-8"))
    policy = json.loads(args.policy.read_text(encoding="utf-8")) if args.policy else None
    result = rank_evaluations(evaluations, benchmark, policy)
    rendered = render_markdown(result)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.json_out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(rendered, encoding="utf-8")
    args.json_out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["DIMENSIONS", "WEIGHTS", "rank_evaluations", "rank_models", "render_markdown"]
