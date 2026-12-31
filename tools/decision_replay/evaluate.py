#!/usr/bin/env python3
"""Evaluate Decision result files on the same recorded corpus.

The evaluator deliberately separates observable checks from outcome labels.
Facts that can be established from a frame are checked automatically. Future
consequences are accepted only through an explicit annotation file.

Examples
--------
    python tools/decision_replay/evaluate.py \
      bison=/tmp/bison.jsonl meteor=/tmp/meteor.jsonl glide=/tmp/glide.jsonl \
      --out eval.md --json-out eval.json

    python tools/decision_replay/evaluate.py bison=result.jsonl \
      --annotations hindsight.jsonl --out eval.md
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections import Counter, defaultdict
from itertools import pairwise
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.decision_replay.common import FORMAT
from tools.decision_replay.compare import load_results

ACTION_KEYS = ("q", "p", "a", "k", "d")
HINDSIGHT_LABELS = {"beneficial", "neutral", "regression", "undecidable"}
HINDSIGHT_CATEGORIES = {"effective_correction", "safety_improvement", "over_sensitive",
                        "acceptable_multi_solution", "undecidable", "neutral", "regression"}


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _choice(record: dict[str, Any], key: str) -> str | None:
    answers = (record.get("replayed") or {}).get("answers")
    answer = answers.get(key) if isinstance(answers, dict) else None
    choice = answer.get("choice") if isinstance(answer, dict) else None
    return choice if isinstance(choice, str) else None


def _recorded_choice(record: dict[str, Any], key: str) -> str | None:
    answers = (record.get("recorded") or {}).get("answers")
    answer = answers.get(key) if isinstance(answers, dict) else None
    choice = answer.get("choice") if isinstance(answer, dict) else None
    return choice if isinstance(choice, str) else None


def _questions(record: dict[str, Any]) -> dict[str, Any]:
    questions = (record.get("payload") or {}).get("questions")
    return questions if isinstance(questions, dict) else {}


def _state(record: dict[str, Any]) -> dict[str, Any]:
    state = (record.get("payload") or {}).get("state")
    return state if isinstance(state, dict) else {}


def _selected_action(record: dict[str, Any]) -> tuple[str, str] | None:
    questions = _questions(record)
    if "d" in questions and _choice(record, "d") == "in_danger" and "p" in questions:
        return "p", _choice(record, "p") or "<invalid>"
    for key in ACTION_KEYS:
        if key in questions and _choice(record, key) is not None:
            return key, _choice(record, key) or "<invalid>"
    return None


def _inventory_counts(value: Any) -> dict[str, int]:
    if not isinstance(value, str):
        return {}
    return {item: int(count) for item, count in re.findall(r"\b([a-z0-9_]+)\s+(\d+)\b", value.lower())}


def _criterion_target(question: dict[str, Any]) -> str | None:
    criteria = question.get("criteria")
    if not isinstance(criteria, dict):
        return None
    for text in criteria.values():
        if not isinstance(text, str):
            continue
        match = re.search(r"[“\"](.+?)[”\"]", text)
        if match:
            return match.group(1)
        match = re.match(r"(?:yes|no):\s*(.+?)(?: yet)?[.!]?$", text, flags=re.IGNORECASE)
        if match:
            return match.group(1).strip()
    return None


def _fact_check(record: dict[str, Any], key: str) -> dict[str, str] | None:
    """Return only high-confidence frame facts.

    An absent result means that this evaluator cannot establish a label from
    the supplied frame. It is intentionally different from a negative label.
    """
    questions = _questions(record)
    state = _state(record)
    question = questions.get(key)
    if not isinstance(question, dict):
        return None

    if key == "a":
        target = _criterion_target(question)
        if not target:
            return None
        inventory = _inventory_counts(state.get("inventory"))
        hand = str(state.get("main_hand", "")).lower()
        lowered = target.lower()
        if lowered.endswith(" is held in the main hand"):
            item = lowered[: -len(" is held in the main hand")].strip()
            if not item:
                return None
            return {"expected": "shown" if hand.startswith(item) else "not_shown", "reason": "main_hand"}
        match = re.fullmatch(r"at least (\d+) ([a-z0-9_]+) of any kind are in the inventory", lowered)
        if match:
            wanted, group = int(match.group(1)), match.group(2)
            total = sum(count for item, count in inventory.items()
                        if item == group or item.endswith("_" + group.rstrip("s")))
            return {"expected": "shown" if total >= wanted else "not_shown", "reason": "inventory_group"}
        match = re.fullmatch(r"at least (\d+) ([a-z0-9_]+) are in the inventory", lowered)
        if match:
            wanted, item = int(match.group(1)), match.group(2)
            return {"expected": "shown" if inventory.get(item, 0) >= wanted else "not_shown",
                    "reason": "inventory_count"}
        match = re.fullmatch(r"a ([a-z0-9_]+) is in the inventory", lowered)
        if match:
            item = match.group(1)
            return {"expected": "shown" if inventory.get(item, 0) > 0 else "not_shown",
                    "reason": "inventory_item"}
        return None

    if key == "d":
        body = str(state.get("body", ""))
        recent_loss = re.search(r"last lost health (\d+) seconds? ago", body.lower())
        if recent_loss and int(recent_loss.group(1)) <= 5:
            return {"expected": "in_danger", "reason": "recent_damage"}
        threats = str(state.get("threats", ""))
        visible = threats.split("What the Body sees:", 1)[1] if "What the Body sees:" in threats else ""
        visible = visible.split("Behind blocks", 1)[0]
        if "out of the Body's sight" not in visible:
            distances = [float(value) for value in re.findall(r"[,:;]\s*(\d+(?:\.\d+)?) blocks away", visible)]
            if distances and min(distances) <= 8:
                return {"expected": "in_danger", "reason": "visible_close_threat"}
        return None

    if key == "k":
        stance = state.get("agent_stance")
        if not stance:
            return None
        moved = str(state.get("movement_since_chosen", state.get("stance_moved", ""))).lower()
        if re.search(r"\bmoved [1-9]\d* block", moved):
            return {"expected": "broken", "reason": "movement_since_stance"}
        body = str(state.get("body", "")).lower()
        recent_loss = re.search(r"last lost health (\d+) seconds? ago", body)
        if recent_loss and int(recent_loss.group(1)) <= 5:
            return {"expected": "broken", "reason": "recent_damage"}
        return None

    if key == "q" and record.get("purpose") in {"result_frame", "plan_result_frame", "default_result_frame"}:
        options = question.get("criteria", {})
        progress = str(state.get("goal_progress", state.get("progress", ""))).lower()
        finished = str(state.get("finished_call", "")).lower()
        if "goal holds" in progress and "next_step" in options:
            return {"expected": "next_step", "reason": "goal_holds"}
        if "reported failure" in finished and "call_agent" in options:
            return {"expected": "call_agent", "reason": "explicit_failure"}
    return None


def _quantiles(values: list[float]) -> dict[str, float | None]:
    values = sorted(values)
    if not values:
        return {"p50": None, "p90": None, "p99": None}

    def percentile(q: float) -> float:
        position = (len(values) - 1) * q
        lower = math.floor(position)
        upper = math.ceil(position)
        if lower == upper:
            return values[lower]
        fraction = position - lower
        return values[lower] + (values[upper] - values[lower]) * fraction

    return {"p50": percentile(.50), "p90": percentile(.90), "p99": percentile(.99)}


def _rate(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def load_annotations(path: Path | None) -> dict[tuple[str, str], dict[str, Any]]:
    if path is None:
        return {}
    annotations: dict[tuple[str, str], dict[str, Any]] = {}
    with path.open(encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("type") == "header":
                continue
            if not isinstance(row.get("id"), str):
                raise TypeError(f"Annotation {path}:{line_number} has no string id")
            question = row.get("question", "*")
            if not isinstance(question, str):
                raise TypeError(f"Annotation {path}:{line_number} has an invalid question")
            acceptable = row.get("acceptable")
            if acceptable is not None and (not isinstance(acceptable, list)
                                           or not all(isinstance(v, str) for v in acceptable)):
                raise ValueError(f"Annotation {path}:{line_number} has invalid acceptable actions")
            label = row.get("label", "neutral")
            if label not in HINDSIGHT_LABELS:
                raise ValueError(f"Annotation {path}:{line_number} has invalid label: {label!r}")
            expected = row.get("expected")
            if expected is not None and not isinstance(expected, str):
                raise TypeError(f"Annotation {path}:{line_number} has invalid expected action")
            legal_actions = row.get("legal_actions")
            if legal_actions is not None and (not isinstance(legal_actions, list)
                                               or not all(isinstance(v, str) for v in legal_actions)):
                raise ValueError(f"Annotation {path}:{line_number} has invalid legal_actions")
            category = row.get("category")
            if category is not None and category not in HINDSIGHT_CATEGORIES:
                raise ValueError(f"Annotation {path}:{line_number} has invalid category: {category!r}")
            key = (row["id"], question)
            if key in annotations:
                raise ValueError(f"Duplicate annotation {path}:{line_number}: {key}")
            annotations[key] = row
    return annotations


def _validate_annotation_actions(annotation: dict[str, Any], record: dict[str, Any], key: str) -> None:
    question = _questions(record).get(key)
    options = question.get("criteria") if isinstance(question, dict) else None
    if not isinstance(options, dict):
        raise TypeError(f"Annotation for {record['id']}:{key} has no choice criteria")
    expected = annotation.get("expected")
    if expected is not None and expected not in options:
        raise ValueError(f"Annotated expected action {expected!r} is not an option for {record['id']}:{key}")
    for field in ("acceptable", "legal_actions"):
        values = annotation.get(field)
        if values is not None and not set(values) <= set(options):
            raise ValueError(f"Annotated {field} contains an unknown action for {record['id']}:{key}")


def _annotation_for(annotations: dict[tuple[str, str], dict[str, Any]], record: dict[str, Any], key: str) -> dict[str, Any] | None:
    exact = annotations.get((record["id"], key))
    if exact is not None:
        return exact
    wildcard = annotations.get((record["id"], "*"))
    if wildcard is not None and len(_questions(record)) != 1:
        raise ValueError(f"Wildcard annotation requires a single-question record: {record['id']}")
    return wildcard


def _protocol_stats(records: list[dict[str, Any]]) -> dict[str, Any]:
    valid = failed = missing_answers = illegal_actions = 0
    latencies: list[float] = []
    latency_missing = 0
    per_purpose: dict[str, Counter] = defaultdict(Counter)
    by_concurrency: dict[int, Counter] = defaultdict(Counter)
    error_types: Counter = Counter()
    retry_attempts = retry_recovered = retry_eligible = 0
    retry_metadata_records = error_metadata_records = 0
    json_parse_failures = 0
    for record in records:
        purpose = str(record.get("purpose", "unknown"))
        error = record.get("error") is not None
        questions = _questions(record)
        answers = (record.get("replayed") or {}).get("answers")
        missing = sum(not isinstance(answers, dict) or not isinstance(answers.get(key), dict)
                      or "choice" not in answers[key] for key in questions)
        illegal = sum(
            isinstance(answers, dict) and isinstance(answers.get(key), dict)
            and "choice" in answers[key]
            and answers[key]["choice"] not in question.get("criteria", {})
            for key, question in questions.items() if isinstance(question, dict)
        )
        missing_answers += missing
        illegal_actions += illegal
        row_valid = bool(questions) and not error and isinstance(answers, dict) and all(
            isinstance(question, dict)
            and isinstance(question.get("criteria"), dict)
            and isinstance(answers.get(key), dict)
            and answers[key].get("choice") in question["criteria"]
            for key, question in questions.items()
        )
        valid += row_valid
        failed += not row_valid
        per_purpose[purpose]["records"] += 1
        per_purpose[purpose]["valid"] += row_valid
        if "decision_error_type" in record:
            error_metadata_records += 1
        error_type = record.get("decision_error_type")
        if error_type is not None:
            error_types[str(error_type)] += 1
        json_parse_failures += error_type == "json_decode"
        if "attempt_count" in record:
            retry_metadata_records += 1
        attempts = record.get("attempt_count", 1)
        if isinstance(attempts, int) and not isinstance(attempts, bool) and attempts > 1:
            retry_attempts += attempts - 1
            retry_eligible += 1
            retry_recovered += bool(record.get("retry_succeeded"))
        concurrency = record.get("replay_concurrency")
        elapsed = _finite_number(record.get("replay_ms"))
        if isinstance(concurrency, int) and not isinstance(concurrency, bool) and concurrency > 0:
            counts = by_concurrency[concurrency]
            counts["records"] += 1
            counts["valid"] += row_valid
            counts["under_2s"] += elapsed is not None and elapsed <= 2000
            counts["latency_observed"] += elapsed is not None
            counts["errors"] += not row_valid
        if elapsed is not None:
            latencies.append(elapsed)
            per_purpose[purpose].setdefault("latencies", []).append(elapsed)
        else:
            latency_missing += 1
    by_purpose = {}
    for purpose, counts in per_purpose.items():
        purpose_latencies = counts.get("latencies", [])
        by_purpose[purpose] = {
            "records": counts["records"],
            "valid": counts["valid"],
            "valid_rate": _rate(counts["valid"], counts["records"]),
            "latency_ms": _quantiles(purpose_latencies),
        }
    return {"records": len(records), "valid": valid, "invalid": failed,
            "valid_rate": _rate(valid, len(records)), "missing_answers": missing_answers,
            "illegal_actions": illegal_actions,
            "illegal_action_rate": _rate(illegal_actions, sum(len(_questions(r)) for r in records)),
            "under_2s": sum(v <= 2000 for v in latencies),
            "under_2s_rate": _rate(sum(v <= 2000 for v in latencies), len(records)),
            "latency_observed": len(latencies), "latency_missing": latency_missing,
            "latency_ms": _quantiles(latencies), "by_purpose": by_purpose,
            "error_metadata_records": error_metadata_records,
            "error_types": dict(error_types) if error_metadata_records else None,
            "json_parse_failures": json_parse_failures if error_metadata_records else None,
            "retry_attempts": retry_attempts if retry_metadata_records else None,
            "retry_recovered": retry_recovered if retry_metadata_records else None,
            "retry_eligible_records": retry_eligible if retry_metadata_records else None,
            "retry_metadata_records": retry_metadata_records,
            "retry_recovery_rate": _rate(retry_recovered, retry_eligible) if retry_metadata_records else None,
            "by_concurrency": ({str(level): {
                "records": counts["records"], "invalid": counts["errors"],
                "error_rate": _rate(counts["errors"], counts["records"]),
                "under_2s": counts["under_2s"],
                "under_2s_rate": _rate(counts["under_2s"], counts["records"]),
                "latency_observed": counts["latency_observed"],
            } for level, counts in sorted(by_concurrency.items())} if by_concurrency else None)}


def _agreement_stats(records: list[dict[str, Any]]) -> dict[str, Any]:
    by_purpose: dict[str, Counter] = defaultdict(Counter)
    by_question: dict[str, Counter] = defaultdict(Counter)
    for record in records:
        purpose = str(record.get("purpose", "unknown"))
        for key in _questions(record):
            before = _recorded_choice(record, key)
            after = _choice(record, key)
            counter = by_purpose[purpose]
            counter["total"] += 1
            counter["agree"] += before is not None and before == after
            qcounter = by_question[key]
            qcounter["total"] += 1
            qcounter["agree"] += before is not None and before == after
    return {"by_purpose": {name: {**counts, "rate": _rate(counts["agree"], counts["total"])}
                           for name, counts in by_purpose.items()},
            "by_question": {name: {**counts, "rate": _rate(counts["agree"], counts["total"])}
                            for name, counts in by_question.items()}}


def _static_stats(records: list[dict[str, Any]]) -> dict[str, Any]:
    total = correct = 0
    by_reason: dict[str, Counter] = defaultdict(Counter)
    examples: list[dict[str, Any]] = []
    for record in records:
        for key in _questions(record):
            check = _fact_check(record, key)
            if check is None:
                continue
            total += 1
            actual = _choice(record, key)
            ok = actual == check["expected"]
            correct += ok
            counter = by_reason[check["reason"]]
            counter["total"] += 1
            counter["correct"] += ok
            if not ok and len(examples) < 50:
                examples.append({"id": record["id"], "purpose": record.get("purpose"), "question": key,
                                 "expected": check["expected"], "actual": actual, "reason": check["reason"]})
    return {"covered": total, "correct": correct, "accuracy": _rate(correct, total),
            "by_reason": {name: {**counts, "accuracy": _rate(counts["correct"], counts["total"])}
                          for name, counts in by_reason.items()}, "errors": examples}


def _hindsight_stats(records: list[dict[str, Any]], annotations: dict[tuple[str, str], dict[str, Any]]) -> dict[str, Any]:
    covered = accepted = 0
    determinate = 0
    recorded_accepted = 0
    beneficial = regression = 0
    categories: Counter = Counter()
    for record in records:
        for key in _questions(record):
            annotation = _annotation_for(annotations, record, key)
            if not annotation:
                continue
            _validate_annotation_actions(annotation, record, key)
            if isinstance(annotation.get("acceptable"), list):
                covered += 1
                acceptable = set(annotation["acceptable"])
                choice = _choice(record, key)
                old = _recorded_choice(record, key)
                candidate_ok = choice in acceptable
                old_ok = old in acceptable
                accepted += candidate_ok
                recorded_accepted += old_ok
                label = annotation.get("label", "neutral")
                if label != "undecidable":
                    determinate += 1
                    beneficial += candidate_ok and not old_ok
                    regression += old_ok and not candidate_ok
                category = annotation.get("category")
                if category is None:
                    category = ("undecidable" if label == "undecidable" else
                                "safety_improvement" if label == "beneficial" and key == "d" else
                                "effective_correction" if label == "beneficial" else
                                "acceptable_multi_solution" if label == "neutral" and len(acceptable) > 1 else
                                "over_sensitive" if label == "regression" and key == "d" else label)
                categories[category] += 1
    return {"annotated": covered, "determinate": determinate,
            "accepted": accepted, "accepted_rate": _rate(accepted, covered),
            "recorded_accepted": recorded_accepted, "recorded_accepted_rate": _rate(recorded_accepted, covered),
            "beneficial_deviations": beneficial, "regressions": regression,
            "categories": dict(categories)}


def _annotated_truth_stats(records: list[dict[str, Any]], annotations: dict[tuple[str, str], dict[str, Any]]) -> dict[str, Any]:
    state = Counter()
    danger = Counter()
    plan = Counter()
    legal = Counter()
    for record in records:
        for key in _questions(record):
            annotation = _annotation_for(annotations, record, key)
            if not annotation:
                continue
            _validate_annotation_actions(annotation, record, key)
            choice = _choice(record, key)
            expected = annotation.get("expected")
            if expected is not None:
                state["observed"] += 1
                state["correct"] += choice == expected
                if key == "d" and expected in {"in_danger", "safe"}:
                    truth_positive = expected == "in_danger"
                    predicted_positive = choice == "in_danger"
                    danger["positive" if truth_positive else "negative"] += 1
                    danger["tp" if truth_positive and predicted_positive else
                           "fn" if truth_positive else "fp" if predicted_positive else "tn"] += 1
                if key == "k" and expected in {"broken", "holds"}:
                    truth_positive = expected == "broken"
                    predicted_positive = choice == "broken"
                    plan["positive" if truth_positive else "negative"] += 1
                    plan["tp" if truth_positive and predicted_positive else
                         "fn" if truth_positive else "fp" if predicted_positive else "tn"] += 1
            valid = annotation.get("legal_actions")
            if valid is not None:
                legal["observed"] += 1
                legal["valid"] += choice in valid
    return {"state_fact_accuracy": _rate(state["correct"], state["observed"]),
            "state_fact_observed": state["observed"],
            "danger": {"positive": danger["positive"], "negative": danger["negative"],
                       "true_positives": danger["tp"], "misses": danger["fn"],
                       "false_alarms": danger["fp"], "true_negatives": danger["tn"],
                       "recall": _rate(danger["tp"], danger["positive"]),
                       "miss_rate": _rate(danger["fn"], danger["positive"]),
                       "false_alarm_rate": _rate(danger["fp"], danger["negative"])},
            "plan_break": {"positive": plan["positive"], "negative": plan["negative"],
                           "true_positives": plan["tp"], "misses": plan["fn"],
                           "false_alarms": plan["fp"], "true_negatives": plan["tn"],
                           "precision": _rate(plan["tp"], plan["tp"] + plan["fp"]),
                           "recall": _rate(plan["tp"], plan["positive"])},
            "fsm": {"observed": legal["observed"], "legal": legal["valid"],
                    "illegal": legal["observed"] - legal["valid"],
                    "legal_rate": _rate(legal["valid"], legal["observed"])}}


def _calibration_stats(records: list[dict[str, Any]]) -> dict[str, Any]:
    samples: list[tuple[float, bool]] = []
    brier_terms: list[float] = []
    unavailable = 0
    for record in records:
        for key, question in _questions(record).items():
            fact = _fact_check(record, key)
            if fact is None:
                continue
            answer = ((record.get("replayed") or {}).get("answers") or {}).get(key)
            if not isinstance(answer, dict):
                continue
            probabilities = answer.get("probabilities")
            if not isinstance(probabilities, dict):
                continue
            expected = fact["expected"]
            expected_probability = _finite_number(probabilities.get(expected))
            option_probabilities = {
                option: _finite_number(probabilities.get(option))
                for option in (question.get("criteria") or {})
            }
            if (expected_probability is None or not 0 <= expected_probability <= 1
                    or any(value is None or not 0 <= value <= 1 for value in option_probabilities.values())):
                unavailable += 1
                continue
            confidence = _finite_number(answer.get("confidence"))
            if confidence is None:
                confidence = max((_finite_number(value) or 0.0 for value in probabilities.values()), default=0.0)
            confidence = min(1.0, max(0.0, confidence))
            samples.append((confidence, _choice(record, key) == expected))
            brier_terms.append(sum(
                (value - (1.0 if option == expected else 0.0)) ** 2
                for option, value in option_probabilities.items()
            ))
    if not samples:
        return {"samples": 0, "brier": None, "ece": None, "high_conf_error_rate": None,
                "high_conf_samples": 0, "unavailable": unavailable}
    bins = []
    for index in range(10):
        bucket = [(confidence, correct) for confidence, correct in samples
                  if index / 10 <= confidence < (index + 1) / 10 or index == 9 and confidence == 1]
        if bucket:
            bins.append((len(bucket), sum(confidence for confidence, _ in bucket) / len(bucket),
                         sum(correct for _, correct in bucket) / len(bucket)))
    ece = sum(count / len(samples) * abs(confidence - accuracy)
              for count, confidence, accuracy in bins)
    high_confidence = [correct for confidence, correct in samples if confidence >= .8]
    return {"samples": len(samples), "brier": sum(brier_terms) / len(brier_terms), "ece": ece,
            "high_conf_error_rate": _rate(sum(not correct for correct in high_confidence), len(high_confidence)),
            "high_conf_samples": len(high_confidence), "unavailable": unavailable}


def _routing_stats(records: list[dict[str, Any]]) -> dict[str, Any]:
    groups: dict[tuple[str, str], list[tuple[str, str, str, int]]] = defaultdict(list)
    for record in records:
        selected = _selected_action(record)
        if selected is None:
            continue
        key, action = selected
        source = record.get("source") or {}
        sequence = source.get("seq")
        sequence = sequence if isinstance(sequence, int) and not isinstance(sequence, bool) else 0
        groups[(str(source.get("run", "")), str(source.get("session_id", "")))].append(
            (str(record.get("purpose", "")), key, action, sequence))
    calls = transitions = changes = three_step_oscillations = 0
    action_counts: Counter = Counter()
    for rows in groups.values():
        rows.sort(key=lambda row: row[3] if len(row) > 3 else 0)
        for _, _, action, _ in rows:
            action_counts[action] += 1
            calls += action == "call_agent"
        for previous, current in pairwise(rows):
            transitions += 1
            changes += previous[2] != current[2]
        for first, second, third in zip(rows, rows[1:], rows[2:]):
            three_step_oscillations += first[2] == third[2] and first[2] != second[2]
    return {"action_counts": dict(action_counts), "call_agent": calls,
            "transitions": transitions, "change_rate": _rate(changes, transitions),
            "three_step_oscillations": three_step_oscillations}


def evaluate_records(records: list[dict[str, Any]], annotations: dict[tuple[str, str], dict[str, Any]] | None = None) -> dict[str, Any]:
    annotations = annotations or {}
    return {"protocol": _protocol_stats(records), "historical_agreement": _agreement_stats(records),
            "static_facts": _static_stats(records), "annotated_truth": _annotated_truth_stats(records, annotations),
            "calibration": _calibration_stats(records),
            "hindsight": _hindsight_stats(records, annotations),
            "routing": _routing_stats(records)}


def load_model_results(specs: list[str]) -> dict[str, tuple[dict[str, Any], list[dict[str, Any]]]]:
    loaded = {}
    for spec in specs:
        if "=" not in spec:
            raise ValueError(f"Model input must be NAME=PATH: {spec}")
        name, raw_path = spec.split("=", 1)
        if not name or not raw_path:
            raise ValueError(f"Model input must be NAME=PATH: {spec}")
        path = Path(raw_path)
        header, records = load_results(path)
        if header.get("format") != FORMAT or header.get("kind") != "result":
            raise ValueError(f"Expected a Decision result file: {path}")
        if name in loaded:
            raise ValueError(f"Duplicate model name: {name}")
        loaded[name] = (header, records)
    if not loaded:
        raise ValueError("At least one NAME=RESULT.jsonl input is required")
    ids = [{record["id"] for record in records} for _, records in loaded.values()]
    common = set.intersection(*ids)
    if not common:
        raise ValueError("Model result files have no common record IDs")
    reference: dict[str, str] = {}
    for name, (_, records) in loaded.items():
        for record in records:
            if record["id"] not in common:
                continue
            payload_digest = json.dumps(record.get("payload"), ensure_ascii=False, sort_keys=True)
            previous = reference.setdefault(record["id"], payload_digest)
            if previous != payload_digest:
                raise ValueError(f"Model inputs differ for shared record ID {record['id']!r} ({name})")
    for name, (header, records) in loaded.items():
        if len(records) != len(common):
            excluded = len(records) - len(common)
            header = {**header, "evaluation_alignment": {
                "source_records": len(records), "evaluated_records": len(common), "excluded_records": excluded,
            }}
            loaded[name] = (header, [record for record in records if record["id"] in common])
        else:
            header = {**header, "evaluation_alignment": {
                "source_records": len(records), "evaluated_records": len(common), "excluded_records": 0,
            }}
            loaded[name] = (header, records)
    return loaded


def _pct(value: float | None) -> str:
    return "-" if value is None else f"{value:.1%}"


def _num(value: float | None) -> str:
    return "-" if value is None else f"{value:.1f}"


def markdown(reports: dict[str, dict[str, Any]]) -> str:
    lines = ["# Decision evaluation", "", ("Metrics are computed only from supplied result files. Conservative rules check a small set of explicit frame facts. "
             "Hindsight metrics require explicit annotations."), "",
             "## Summary", "", "| Model | Evaluated | Valid | 2s | Rule checks | Hindsight | Calls Agent |", "| --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for name, report in reports.items():
        protocol = report["protocol"]
        static = report["static_facts"]
        hindsight = report["hindsight"]
        alignment = report.get("alignment", {})
        evaluated = f"{alignment.get('evaluated_records', protocol['records'])}/{alignment.get('source_records', protocol['records'])}"
        lines.append(f"| {name} | {evaluated} | {_pct(protocol['valid_rate'])} | {_pct(protocol['under_2s_rate'])} "
                     f"| {_pct(static['accuracy'])} ({static['covered']} checks) | {_pct(hindsight['accepted_rate'])} ({hindsight['annotated']}) "
                     f"| {report['routing']['call_agent']} |")
    for name, report in reports.items():
        lines.extend(["", f"## {name}", "", "### Protocol and latency", "",
                      f"Valid responses: {report['protocol']['valid']}/{report['protocol']['records']} ({_pct(report['protocol']['valid_rate'])})  ",
                      (f"Missing answers: {report['protocol']['missing_answers']}; illegal actions: "
                       f"{report['protocol']['illegal_actions']} ({_pct(report['protocol']['illegal_action_rate'])} of questions)  "),
                      f"Within 2 seconds: {report['protocol']['under_2s']}/{report['protocol']['records']} ({_pct(report['protocol']['under_2s_rate'])})  ",
                      f"Latency observed: {report['protocol']['latency_observed']}/{report['protocol']['records']}",
                      (f"JSON parse failures: {report['protocol']['json_parse_failures'] if report['protocol']['json_parse_failures'] is not None else 'not recorded'}; error types: "
                       f"{json.dumps(report['protocol']['error_types'], sort_keys=True) if report['protocol']['error_types'] is not None else 'not recorded'}"),
                      (f"Replay retry attempts: {report['protocol']['retry_attempts'] if report['protocol']['retry_attempts'] is not None else 'not recorded'}; recovered records: "
                       f"{report['protocol']['retry_recovered'] if report['protocol']['retry_recovered'] is not None else 'not recorded'}/"
                       f"{report['protocol']['retry_eligible_records'] if report['protocol']['retry_eligible_records'] is not None else 'not recorded'}"),
                      f"Concurrency cohorts: {json.dumps(report['protocol']['by_concurrency'], sort_keys=True) if report['protocol']['by_concurrency'] is not None else 'not recorded'}", "",
                      "| Percentile | Milliseconds |", "| --- | ---: |"])
        for percentile, value in report["protocol"]["latency_ms"].items():
            lines.append(f"| {percentile} | {_num(value)} |")
        lines.extend(["", "### Historical agreement", "", "| Purpose | Agreement | Count |", "| --- | ---: | ---: |"])
        for purpose, counts in sorted(report["historical_agreement"]["by_purpose"].items()):
            lines.append(f"| {purpose} | {_pct(counts['rate'])} | {counts['agree']}/{counts['total']} |")
        lines.extend(["", "### Conservative rule checks", "", "| Check | Accuracy | Count |", "| --- | ---: | ---: |"])
        for reason, counts in sorted(report["static_facts"]["by_reason"].items()):
            lines.append(f"| {reason} | {_pct(counts['accuracy'])} | {counts['correct']}/{counts['total']} |")
        lines.append(f"| **all covered checks** | **{_pct(report['static_facts']['accuracy'])}** | **{report['static_facts']['correct']}/{report['static_facts']['covered']}** |")
        lines.extend(["", "### Human-labelled truth", "",
                      (f"State fact accuracy: {_pct(report['annotated_truth']['state_fact_accuracy'])} "
                       f"({report['annotated_truth']['state_fact_observed']} labels)"),
                      (f"Danger miss rate: {_pct(report['annotated_truth']['danger']['miss_rate'])} "
                       f"({report['annotated_truth']['danger']['misses']}/{report['annotated_truth']['danger']['positive']})"),
                      (f"Danger false alarm rate: {_pct(report['annotated_truth']['danger']['false_alarm_rate'])} "
                       f"({report['annotated_truth']['danger']['false_alarms']}/{report['annotated_truth']['danger']['negative']})"),
                      (f"Plan-break precision/recall: {_pct(report['annotated_truth']['plan_break']['precision'])}/"
                       f"{_pct(report['annotated_truth']['plan_break']['recall'])}"),
                      (f"FSM legal-action rate: {_pct(report['annotated_truth']['fsm']['legal_rate'])} "
                       f"({report['annotated_truth']['fsm']['legal']}/{report['annotated_truth']['fsm']['observed']})"),
                      "", "### Hindsight annotations", "", f"Annotated decisions: {report['hindsight']['annotated']}",
                      f"Accepted action rate: {_pct(report['hindsight']['accepted_rate'])}",
                      f"Historical accepted action rate: {_pct(report['hindsight']['recorded_accepted_rate'])}",
                      f"Beneficial deviations: {report['hindsight']['beneficial_deviations']}",
                      f"Regressions: {report['hindsight']['regressions']}",
                      f"Classifications: {json.dumps(report['hindsight']['categories'], ensure_ascii=False, sort_keys=True)}",
                      "", "### Routing", "",
                      f"Agent handoffs: {report['routing']['call_agent']}",
                      f"Action changes: {_pct(report['routing']['change_rate'])}",
                      f"Three-step oscillations: {report['routing']['three_step_oscillations']}", "",
                      "### Calibration on known rule checks", "",
                      f"Samples: {report['calibration']['samples']}",
                      f"Brier score: {_num(report['calibration']['brier'])}",
                      f"ECE: {_num(report['calibration']['ece'])}",
                      f"High-confidence error rate (confidence >= 0.8): {_pct(report['calibration']['high_conf_error_rate'])}"])
        if report["static_facts"]["errors"]:
            lines.extend(["", "### Static fact errors", "", "| ID | Purpose | Question | Expected | Actual | Reason |",
                          "| --- | --- | --- | --- | --- | --- |"])
            for error in report["static_facts"]["errors"]:
                lines.append("| " + " | ".join(str(error.get(key, "")).replace("|", "\\|")
                                                   for key in ("id", "purpose", "question", "expected", "actual", "reason")) + " |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("models", nargs="+", metavar="NAME=RESULT.jsonl")
    parser.add_argument("--annotations", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args(argv)
    loaded = load_model_results(args.models)
    annotations = load_annotations(args.annotations)
    reports = {}
    for name, (header, records) in loaded.items():
        report = evaluate_records(records, annotations)
        report["alignment"] = header.get("evaluation_alignment", {
            "source_records": header.get("records", len(records)),
            "evaluated_records": len(records), "excluded_records": 0,
        })
        reports[name] = report
    report = markdown(reports)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(report, encoding="utf-8")
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(reports, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(report, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
