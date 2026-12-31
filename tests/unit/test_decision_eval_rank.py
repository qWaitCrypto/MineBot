import pytest

from tools.decision_replay.rank import rank_evaluations, rank_models

DIMENSIONS = ("safety", "outcome", "state_understanding", "coordination", "efficiency")


def report(model, values=None, *, gates=None, scenarios=None):
    metrics = dict(zip(DIMENSIONS, [0.5] * 5))
    metrics.update(values or {})
    result = {"model": model, "metrics": metrics, "gates": gates or [],
              "robustness": {"diagnostics": {}}}
    if scenarios is not None:
        result["scenarios"] = scenarios
    return result


def test_missing_dimension_keeps_individual_score_but_has_no_overall_or_pareto():
    partial = report("partial", {"safety": None})
    complete = report("complete")
    result = rank_models([partial, complete])
    partial_result = result["models"][0]
    assert partial_result["overall"] is None
    assert partial_result["eligible"] is False
    assert result["rankings"]["safety"] == [{"model": "complete", "score": 0.5, "rank": 1,
                                                  "eligible": True}]
    assert result["rankings"]["overall"] == [{"model": "complete", "score": 0.5, "rank": 1,
                                                   "eligible": True}]
    assert result["pareto_frontier"] == ["complete"]


def test_overall_uses_fixed_weights_without_renormalizing_missing_dimensions():
    result = rank_models([report("model", {"safety": 1, "outcome": 1,
                                             "state_understanding": 1,
                                             "coordination": None, "efficiency": None})])
    assert result["models"][0]["overall"] is None


def test_overall_weights_sum_only_when_all_dimensions_are_present():
    result = rank_models([report("model", dict(zip(DIMENSIONS, [1, 0, 0, 0, 0])))])
    assert result["models"][0]["overall"] == pytest.approx(0.30)


def test_rank_direction_is_higher_is_better_and_ties_keep_input_order():
    result = rank_models([report("tie-first"), report("lower", dict.fromkeys(DIMENSIONS, 0.2)),
                          report("tie-second")])
    assert [row["model"] for row in result["rankings"]["overall"]] == [
        "tie-first", "tie-second", "lower"]


def test_configured_gates_report_each_result_and_preserve_scores_on_failure():
    policy = {"hard_gates": [
        {"name": "minimum-safety", "metric": "safety", "operator": "ge", "value": 0.8},
        {"name": "outcome-cap", "metric": "outcome", "operator": "le", "value": 0.9},
    ]}
    result = rank_models([report("model", {"safety": 0.5, "outcome": 0.8})], policy)
    model = result["models"][0]
    assert model["overall"] == pytest.approx(0.59)
    assert model["eligible"] is False
    assert [(gate["name"], gate["passed"]) for gate in model["gates"]] == [
        ("minimum-safety", False), ("outcome-cap", True)]


def test_supplied_gate_failure_excludes_pareto_but_keeps_score():
    result = rank_models([report("blocked", dict.fromkeys(DIMENSIONS, 1),
                                 gates=[{"name": "operator-gate", "passed": False}]),
                          report("eligible", dict.fromkeys(DIMENSIONS, 0.5))])
    assert result["models"][0]["overall"] == pytest.approx(1)
    assert result["models"][0]["eligible"] is False
    assert result["pareto_frontier"] == ["eligible"]


def test_scenario_rankings_group_by_class_risk_and_latency_sensitivity():
    def row(scenario_class, risk, latency_sensitive, scores):
        return {"scenario_class": scenario_class, "risk": risk,
                "latency_sensitive": latency_sensitive,
                "metrics": dict(zip(DIMENSIONS, scores))}

    result = rank_models([
        report("alpha", scenarios=[row("combat", "high", True, [0.9] * 5),
                                    row("travel", "low", False, [0.2] * 5)]),
        report("beta", scenarios=[row("combat", "high", True, [0.6] * 5),
                                   row("travel", "low", False, [0.8] * 5)]),
    ])
    groups = {(item["scenario_class"], item["risk"], item["latency_sensitive"]): item["rankings"]
              for item in result["scenario_rankings"]}
    assert [item["model"] for item in groups[("combat", "high", True)]["overall"]] == ["alpha", "beta"]
    assert [item["model"] for item in groups[("travel", "low", False)]["overall"]] == ["beta", "alpha"]


def test_severe_safety_miss_gate_uses_observed_raw_metric_and_excludes_model():
    policy = {"severe_safety_miss_metric": "danger_miss_rate"}
    result = rank_models([
        report("safe", dict.fromkeys(DIMENSIONS, 0.8)) | {"raw_metrics": {"danger_miss_rate": 0}},
        report("unsafe", dict.fromkeys(DIMENSIONS, 1.0)) | {"raw_metrics": {"danger_miss_rate": 0.2}},
    ], policy)
    assert result["models"][0]["gates"][0]["passed"] is True
    assert result["models"][1]["gates"][0]["passed"] is False
    assert [row["model"] for row in result["rankings"]["overall"]] == ["safe"]
    assert result["pareto_frontier"] == ["safe"]
    assert result["models"][1]["overall"] == pytest.approx(1)


def test_policy_gate_can_read_named_diagnostics_and_missing_evidence_fails_closed():
    policy = {"hard_gates": [{"name": "no-deaths", "metric": "deaths", "operator": "eq", "value": 0}]}
    result = rank_models([
        report("observed") | {"robustness": {"diagnostics": {"deaths": 0}}},
        report("missing"),
    ], policy)
    assert result["models"][0]["eligible"] is True
    assert result["models"][1]["eligible"] is False


def test_scenario_rankings_exclude_models_that_fail_parent_gate():
    scenario = {"scenario_class": "combat", "risk": "high", "latency_sensitive": True,
                "metrics": dict(zip(DIMENSIONS, [1] * 5))}
    result = rank_models([
        report("failed", dict.fromkeys(DIMENSIONS, 1), scenarios=[scenario],
               gates=[{"name": "safety", "passed": False}]),
        report("passed", dict.fromkeys(DIMENSIONS, 0.5), scenarios=[scenario]),
    ])
    assert [row["model"] for row in result["scenario_rankings"][0]["rankings"]["overall"]] == ["passed"]


def test_rank_evaluations_joins_only_observed_l1_truth_and_l3_outcomes():
    evaluation = {"m": {
        "protocol": {"under_2s_rate": 0.8, "retry_recovery_rate": 0.5},
        "annotated_truth": {"danger": {"miss_rate": 0.1, "positive": 10, "misses": 1},
                            "state_fact_accuracy": 0.9,
                            "fsm": {"legal_rate": 0.95, "observed": 20}},
        "routing": {"three_step_oscillations": 2},
    }}
    benchmark = {"coverage": {"by_model": {"m": {"runs": 10, "gaps": []}}},
                 "models": {"m": {"by_scenario": {"L3": {
                     "level": "L3", "scenario_class": "long_chain", "risk": "medium",
                     "latency_sensitive": False,
                     "metrics": {"task_completed": {"successes": 9, "observed": 10}},
                 }}}}}
    result = rank_evaluations(evaluation, benchmark)
    model = result["models"][0]
    assert model["metrics"] == {"safety": 0.9, "outcome": 0.9, "state_understanding": 0.9,
                                 "coordination": 0.95, "efficiency": 0.8}
    assert model["overall"] == pytest.approx(0.895)
    assert model["eligible"] is False
    assert model["gates"][-1]["name"] == "severe_safety_miss"
    assert result["pareto_frontier"] == []
    assert result["scenario_rankings"][0]["risk"] == "medium"


def test_invalid_metric_range_is_rejected():
    with pytest.raises(ValueError, match=r"\[0, 1\]"):
        rank_models([report("invalid", {"efficiency": 1.1})])
