"""Execution and estimates must stay distinguishable in supervision."""
from types import SimpleNamespace

import pytest

from minebot.app import act_frame, guards, reflex_question as rq
from tests.unit.test_continuity import make_loop


def test_stock_is_not_the_gain_and_a_partial_bag_does_not_prove_absence():
    facts = dict(inventory={"obsidian": 7}, inventory_delta={"obsidian": 2}, inventory_complete=True)
    say = rq.work_effects(facts, {"item": "obsidian"})
    assert "Carried now: obsidian 7" in say and "obsidian +2" in say
    assert not rq.work_effects(dict(facts, stale=True), {"item": "obsidian"})
    assert not rq.work_effects(dict(facts, inventory_complete=False, inventory={}), {"item": "obsidian"})


def test_construction_effect_keeps_samples_and_newly_verified_cells_separate():
    loop = make_loop()
    facts = dict(construction=dict(matching_cells=8, expected_cells=12))
    result = dict(success=False, reason="interrupted",
                  metrics=dict(construction=dict(matched_cells=9, expected_cells=12,
                                                 newly_matching_cells=2, complete=False)))
    request = loop._question("build", SimpleNamespace(name="build_cells"), {}, {"facts": facts},
                             purpose="result", idle_s=0, supervision_context={"intent": "finish the wall"},
                             decision_context={"tool_result": result})
    said = request["state"]["work_effects"]
    assert "8/12" in said and "9/12" in said and "Newly matching: 2" in said and "unread" in said


@pytest.mark.parametrize(("slots", "remaining", "ready"), [({}, 0, False),
    ({"output": {"item": "iron_ingot", "count": 1}, "input": {"item": "raw_iron", "count": 3}}, 30, False),
    ({"output": {"item": "iron_ingot", "count": 4}}, 0, True)])
def test_wait_is_a_notification_decision_not_authority_to_finish(slots, remaining, ready):
    oven = dict(pos=[0, 64, 0], slots=slots, looked_s_ago=0, empty=not slots, progress_estimated=True,
                done_by_now=slots.get("output", {}).get("count", 0), ready_in_s=remaining)
    facts = dict(program_work=dict(wait={"condition": "facts.furnace_ready(p)", "meanwhile": "hold"}),
                 known_furnaces=[oven], health=20, food=20)
    frame = make_loop()._idle_frame(facts, {"stay": "wait", "call_agent": "ask"})
    shown, = frame.request["state"]["last_observed_furnaces"]
    assert shown["slots"] == slots and guards.furnace_ready(oven) is ready
    if slots:
        assert shown["estimated_at_normal_pace"]["ready_in_s"] == remaining
    choices = frame.request["questions"]["act"]["criteria"]
    assert "keeps waiting" in choices["call_agent"]
    assert act_frame.choice({"answers": {"act": {"choice": "continue"}}}, frame).choice == "stay"
