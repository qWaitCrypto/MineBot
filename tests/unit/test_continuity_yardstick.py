"""The continuity yardstick: the checker and the smoke gate say whether the Body kept to one thing at a time.

Legality alone (zero invariant violations) cannot see a Body dragged from its work. The report counts outside
interruptions by who stopped whom and why, the share after which the stopped work came back within 30 s,
dispatches sent with their premise gone, by holder (protection's by the exposure query, every other holder's by the
reading its dispatch carries), and throws without an open lane. It is report-only: no gate fails on it yet.
"""
import gzip
import json

from tools import check_trace_invariants as cti
from tools.levers import smoke_gate as gate
from tests.unit.test_levers_smoke_gate import trace


def control(op, ts, **fields):
    return (ts, "body_control", dict(op=op, **fields))


def frame(ts, sources):
    here = {"cell": [0, 64, 0], "sources": sources, "health_in_horizon": 2.0 if sources else 0.0}
    return (ts, "call_supervision_request", dict(frame_input={"execution": {"facts": {"exposure_here": here}}}))


def started(ts, tool, claim_id, **fields):
    return (ts, "body_action_started", dict(tool=tool, claim_id=claim_id, **fields))


ROWS = (
    control("claim", 0, holder="life", claim_id="project-iron-1"),
    # The Agent's program takes the Body from the ladder's borrow, which does not come back.
    control("stopping", 10, from_holder="life", from_claim_id="project-iron-1", cause="agent_call_arrived"),
    control("claim", 11, holder="agent_plan", claim_id="activity-a"),
    # Decision cuts the program's step; the program's claim is back 5 s later.
    control("stopping", 20, from_holder="agent_plan", from_claim_id="activity-a",
            cause="direct_call:decision_step_done"),
    control("claim", 25, holder="agent_plan", claim_id="activity-a"),
    # The Agent replacing its own program is not an outside interruption.
    control("stopping", 40, from_holder="agent_plan", from_claim_id="activity-a", cause="body_program_cancelled"),
    # Nor is a death, or protection ending on its own calm.
    control("stopping", 50, from_holder="threat", from_claim_id="reflex-0", cause="death_detected"),
    # Protection's every act and every holder's reactive step (a seal, a run from hostiles) are judged by the facts of
    # now: the dispatch's own calm_known, or for traces before it the last exposure query.
    control("claim", 99, holder="threat", role="protection", claim_id="reflex-default-1"),
    control("claim", 99, holder="agent_plan", role="agent_now", claim_id="activity-night"),
    frame(100, []),
    started(102, "shelter_in_place", "reflex-default-1"),
    started(102, "move_away", "reflex-default-1"),
    # The Agent's seal went out with a mob able to reach the Body; the ladder's run from hostiles went out on calm,
    # three seconds after a protection episode ended.
    started(103, "shelter_in_place", "activity-night", calm_known=False, since_e_end_s=None, handback=False),
    control("claim", 104, holder="life", role="body_work", claim_id="project-rule-1"),
    started(105, "move_away", "project-rule-1", calm_known=True, since_e_end_s=3.0, handback=False),
    # A step that is no reaction to danger is not judged.
    started(106, "craft_item", "project-rule-1"),
    frame(200, [{"name": "zombie", "way": "melee"}]),
    started(201, "engage_entity", "reflex-default-1"),
    started(400, "raise_shield", "reflex-default-1"),
    (500, "discard_settled", dict(item="granite", dropped_count=64,
                                   thrown_toward={"open_cells": 0, "cells_checked": 6, "direction": [1, -1]})),
    (501, "discard_settled", dict(item="dirt", dropped_count=8,
                                   thrown_toward={"open_cells": 6, "cells_checked": 6, "direction": [0, 1]})),
    (502, "discard_settled", dict(internal=True, thrown=[{"item": "granite", "success": True,
                                                          "thrown_toward": {"open_cells": 1, "cells_checked": 6}}])),
    (503, "tool_raw_result", dict(tool="craft_item", arguments={}, raw_result={
        "reason": "craft_plan_not_available", "metrics": {"made_room": {"reason": "no_landing_off_route"}}})),
    control("claim", 3600, holder="life", claim_id="project-food-1"),
)


def test_the_checker_reports_continuity_beside_legality(tmp_path):
    trace(tmp_path, *ROWS)
    report = cti.check_trace_file(tmp_path)["continuity"]
    assert report["hours"] == 1.0
    assert (report["outside_interruptions"], report["outside_per_hour"], report["other_stops"]) == (2, 2.0, 2)
    assert set(report["by_class"]) == {"agent>ladder:agent_call_arrived", "decision>agent:decision_step_done",
                                       "agent>agent:body_program_cancelled", "lifecycle>protection:death_detected"}
    assert report["by_class"]["decision>agent:decision_step_done"]["resumed_30s"] == 1
    assert report["resumed_within_30s_share"] == 0.5
    assert report["stale_premise"]["by_holder"] == {
        "protection": {"stale": 2, "held": 1, "unknown": 1},
        "agent": {"stale": 0, "held": 1, "unknown": 0},
        "ladder": {"stale": 1, "held": 0, "unknown": 0}}
    assert report["stale_premise"]["stale"] == 3
    assert report["stale_premise"]["by_cause"] == {"other": 2, "after_protection": 1}
    assert [(s["holder"], s["tool"]) for s in report["stale_premise"]["samples"]] == [
        ("protection", "shelter_in_place"), ("protection", "move_away"), ("ladder", "move_away")]
    assert {k: report["throws"][k] for k in ("thrown", "no_open_lane", "refused")} == {
        "thrown": 3, "no_open_lane": 2, "refused": 1}


def test_frames_written_interned_are_read_through_their_definitions(tmp_path):
    from minebot.app.trace_facts import TraceFactsWriter

    writer = TraceFactsWriter(min_bytes=0)
    here = {"cell": [0, 64, 0], "sources": [], "health_in_horizon": 0.0, "pad": "x" * 600}
    lines = writer.encode({"event": "call_supervision_request", "ts": 100,
                           "frame_input": {"execution": {"facts": {"exposure_here": here}}}})
    home = tmp_path / "session"
    home.mkdir()
    with gzip.open(home / "trace.jsonl.gz", "wt") as stream:
        # The definition line carries no time, as the writer emits it.
        for row in [{"event": "body_control", "ts": 0, "op": "claim", "holder": "threat", "role": "protection",
                     "claim_id": "reflex-default-1"}, *lines,
                    {"event": "body_action_started", "ts": 101, "tool": "shelter_in_place",
                     "claim_id": "reflex-default-1"}]:
            print(json.dumps(row), file=stream)
    assert cti.check_trace_file(tmp_path)["continuity"]["stale_premise"]["stale"] == 1


def test_the_smoke_gate_carries_continuity_per_run_and_pooled(tmp_path, capsys):
    runs = []
    for name in ("a", "b"):
        run = tmp_path / name
        trace(run, *ROWS)
        runs.append(str(run))
    result = gate.analyze(tmp_path / "a")
    # The gate's trimmed frames keep the exposure the premise is judged by.
    assert result["continuity"]["stale_premise"]["stale"] == 3
    gate.main([*runs, "--minutes", "120"])
    total = json.loads(capsys.readouterr().out)["total"]["continuity"]
    assert (total["outside_interruptions"], total["outside_per_hour"], total["resumed_within_30s_share"]) == (4, 2.0, 0.5)
    assert total["stale_premise"] == 6
