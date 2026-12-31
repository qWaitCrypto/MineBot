"""Offline paired requests from selected supervision frames.

Pass --runs with trial directories under ROOT and --selection with the frame manifest.
This writes requests locally. Use --report to compare completed responses.
"""
from __future__ import annotations

import argparse
import copy
import gzip
import json
from pathlib import Path
import random
from statistics import mean, median, quantiles
from types import SimpleNamespace

from minebot.app.body_loop import BodyLoop
from minebot.body.furnace import furnace_progress
from minebot.app.decision_client import settle_single_options
from minebot.app.trace_facts import read_trace
from tools.decision_replay.common import complete_answers

def samples(root: Path, runs: list[str], selection: dict):
    """Each manifest key is RUN_INDEX-SEQ, using one-based indexes into --runs."""
    groups = dict(selection)
    if not groups:
        raise ValueError("Expected at least one decision frame")
    for run, directory in enumerate(runs, 1):
        trace = root / directory / "session/trace.jsonl"
        with (trace.open("rb") if trace.is_file() else gzip.open(str(trace) + ".gz")) as lines:
            source = None
            for row in read_trace(line for line in lines if any(
                    word in line for word in (b'"frame_facts"', b'"call_supervision_request"', b'"decision_request"'))):
                if row["event"] == "call_supervision_request":
                    source = row
                key = f"{run}-{row['seq']}"
                if row["event"] == "decision_request" and key in groups:
                    assert source and settle_single_options(source["request"])[1] == row["payload"], key
                    spec = groups.pop(key)
                    yield spec["group"], key, source, row["payload"], spec.get("probe")
    assert not groups, groups


def compile_frame(row: dict) -> dict | None:
    data = row["compiler_input"]
    facts = data["facts"]
    loop = BodyLoop(SimpleNamespace(trace=SimpleNamespace(emit=lambda *a, **kw: None)))
    if row["tool"] == "__idle__":
        frame = loop._idle_frame(facts, data["options"])
        request = frame.request
    else:
        context = data["supervision_context"]
        execution = dict(row["frame_input"]["execution"], facts=facts)
        if "encounter" in row["request"]["questions"]:
            encounter = loop.encounter_controller.start(facts, mode=context["encounter_mode"],
                                                        target=data["params"].get("target"))
            encounter.encounter_id = context["encounter_id"]
        built = loop._question(row["tool_call_id"], SimpleNamespace(name=row["tool"]), data["params"],
                               execution, idle_s=row["idle_s"], purpose=row["purpose"],
                               supervision_context=context, decision_context=data["decision_context"],
                               options=data["options"])
        request = {k: v for k, v in built.items() if not k.startswith("_")}
        # The controller's mutable event history is not in compiler_input.
        # Restore the recorded observations only, never the old alternatives.
        for field in ("encounter", "recent_combat", "recent_choices"):
            if field in row["request"]["state"]:
                request["state"][field] = row["request"]["state"][field]
    return settle_single_options(request)[1]


def variants(probe, row):
    if probe not in (None, "stock", "no_gain", "armed", "furnace"):
        raise ValueError(f"Unknown probe: {probe}")
    yield "current", row
    if probe == "stock":
        for count in (0, 1, 2, 4):
            # Change both the latest sampled inventory and the report that describes it.
            raw = json.dumps(row).replace('"white_wool": 3', f'"white_wool": {count}')
            yield f"stock{count}", json.loads(raw.replace("'white': 3", f"'white': {count}"))
    if probe == "no_gain":
        test = copy.deepcopy(row)
        facts = test["compiler_input"]["facts"]
        facts["inventory"].pop("obsidian", None)
        facts["inventory_delta"].pop("obsidian", None)
        yield "no_gain", test
    if probe == "armed":
        test = copy.deepcopy(row)
        data = test["compiler_input"]
        facts = data["facts"]
        for name in ("inventory", "inventory_usable", "inventory_counts"):
            if isinstance(facts.get(name), dict):
                facts[name].update(bow=1, arrow=8)
        data["options"]["ranged"] = "Shoot from here."
        yield "armed", test
    if probe == "furnace":
        for variant in ("loaded", "empty", "partial"):
            test = copy.deepcopy(row)
            facts = test["compiler_input"]["facts"]
            # A new inspection supersedes the earlier load report in both conditions.
            facts["program_work"]["stage"] = {}
            old = (facts.get("known_furnaces") or [{}])[0]
            slots = old.get("slots") or {"input": {"item": "chicken", "count": 3},
                                         "fuel": {"item": "coal", "count": 1}, "output": None}
            if variant == "empty":
                slots = dict.fromkeys(slots)
            elif variant == "partial":
                if slots["input"]["count"] == 1:
                    continue
                slots["input"]["count"] -= 1
                slots["fuel"]["count"] -= 1
                if not slots["fuel"]["count"]:
                    slots["fuel"] = None
                slots["output"] = {"item": {"chicken": "cooked_chicken", "mutton": "cooked_mutton",
                                            "raw_iron": "iron_ingot"}[slots["input"]["item"]], "count": 1}
            done, remaining = furnace_progress("furnace", slots, 0, loaded=False)
            inspected = dict(pos=old.get("pos", [0, 64, 0]), looked_s_ago=0,
                             empty=variant == "empty", slots=slots, done_by_now=done, ready_in_s=remaining,
                             progress_estimated=True, not_looked_since=False)
            facts["known_furnaces"] = [inspected]
            yield variant, test


def build(root: Path, runs: list[str], selection: dict) -> list:
    batch = []
    for group, key, row, old, probe in samples(root, runs, selection):
        batch.append([group, key, "old", old])
        for version, sample in variants(probe, row):
            req = compile_frame(sample)
            if req:
                batch.append([group, key, version, req])
                rev = copy.deepcopy(req)
                for question in rev["questions"].values():
                    question["criteria"] = dict(reversed(list(question["criteria"].items())))
                batch.append([group, key, version + "_reverse", rev])
    random.Random(1229).shuffle(batch)
    return batch


def report(batch: Path, results: Path, model=None):
    """Review service JSONL rows [group, seq, version, elapsed_seconds, response]."""
    rows = json.loads(batch.read_text())
    decisions, metrics = {}, {}
    with results.open() as stream:
        for (group, key, version, request), line in zip(rows, stream, strict=True):
            g, k, v, elapsed, response = json.loads(line)
            assert (g, k, v) == (group, key, version)
            model = model or response.get("model")
            if not model or response.get("model") != model or not complete_answers(request, response):
                raise ValueError(f"Unexpected model or incomplete response for {g}/{k}/{v}")
            choices = tuple(response["answers"][q]["choice"] for q in request["questions"])
            decisions.setdefault((group, key), {})[version] = "/".join(choices)
            metrics.setdefault(version, []).append((elapsed, response["usage"]["input_tokens"]))
    for pair, selected in sorted(decisions.items()):
        print(*pair, " ".join(f"{name}={choice}" for name, choice in sorted(selected.items())))
    paired = [row["current"] == row["current_reverse"] for row in decisions.values() if "current" in row]
    print(len(rows), "valid responses,", sum(paired), "of", len(paired), "unchanged on reversal")
    for version in ("old", "current", "current_reverse"):
        if not metrics.get(version):
            continue
        seconds, tokens = zip(*metrics[version])
        print(version, "P50 %.3fs P95 %.3fs mean %.1f input tokens" % (
            median(seconds), quantiles(seconds, n=20, method="inclusive")[-1] if len(seconds) > 1 else seconds[0], mean(tokens)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--report", action="store_true", help="Read existing batch and JSONL responses instead")
    parser.add_argument("--runs", nargs="+", help="Run directories relative to root, in sample order")
    parser.add_argument("--selection", type=Path, help="Frame manifest, defaults to ROOT/selection.json")
    parser.add_argument("--model", help="Expected response model, defaults to the first response")
    args = parser.parse_args()
    if args.report:
        report(args.root, args.out, args.model)
        raise SystemExit
    if not args.runs:
        parser.error("--runs is required when compiling samples")
    rows = build(args.root, args.runs, json.loads((args.selection or args.root / "selection.json").read_text()))
    with args.out.open("x") as output:
        json.dump(rows, output, ensure_ascii=False)
    print(len(rows), "requests")
