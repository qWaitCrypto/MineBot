"""Protection can act while a result is under review."""
import asyncio
import time
from types import SimpleNamespace

from minebot.app.body_loop import BodyLoop
from tests.unit.frame_answers import answering

ZOMBIE = {"id": "z1", "name": "Zombie", "hostile": True, "dist": 4.0, "pos": [14.0, 64.0, 10.0]}
AT_TERMINAL = {"position": [10.5, 64.0, 10.5], "start_position": [0.5, 64.0, 0.5],
               "inventory": {"oak_log": 4}, "inventory_delta": {"oak_log": 4},
               "health": 20, "food": 20, "oxygen": 300}


class _Lane:
    async def run(self, fn, *args):
        return fn(*args)


def _loop(body_now, answers, *, timeout_s=None):
    calls = {"stops": [], "protections": [], "told": [], "asked": []}
    snapshot = {"operation_id": "direct", "tool": "move_to", "state": "succeeded", "facts": dict(AT_TERMINAL)}

    def read():
        if body_now is None:
            raise RuntimeError("read failed")
        return dict(body_now)

    async def stop(reason, **kwargs):
        calls["stops"].append((reason, kwargs))
        return {"settled": True}

    runtime = SimpleNamespace(
        trace=SimpleNamespace(emit=lambda *a, **k: None),
        body=SimpleNamespace(get_reflex_facts=read),
        _read_lane=_Lane(),
        last_known_body_state=dict(AT_TERMINAL),
        execution_snapshots=SimpleNamespace(current=lambda: None, last=lambda: snapshot),
        registry=SimpleNamespace(get=lambda name: SimpleNamespace(name=name)),
        direct_call_handoffs={},
        cancel_active_execution_with_facts=stop,
        notify_reflex_fact=calls["told"].append,
    )
    loop = BodyLoop(runtime)

    async def judge(call_id, tool, params, execution, idle_s, *, purpose, options=None, **kwargs):
        calls["asked"].append((purpose, dict(options or {}), dict(execution["facts"])))
        return answers.pop(0)

    async def protect(chosen, record=None, *, call_id=None):
        calls["protections"].append((chosen.choice, chosen.bound_act))
        outcome = {"success": True, "reason": "moved_away"}
        record["protective_result"], record["protective_action"] = outcome, (chosen.choice, chosen.bound_act)
        return chosen, outcome, "reflex-default-1"

    loop._judge_terminal_frame = answering(judge)
    loop._execute_protection = protect
    record = {"call_id": "direct", "tool": "move_to", "params": {"pos": [10, 64, 10]}, "questions": 0,
              "unknown_answers": 0, "started_at": time.monotonic(),
              "timeout_s": timeout_s, "supervision_context": {"intent": "Reach the point"}}
    if timeout_s is None:
        record.pop("timeout_s")
    return loop, record, calls


RESULT = {"success": True, "reason": "arrived"}


def test_a_hostile_seen_only_by_the_fresh_read_is_in_the_result_question():
    loop, record, calls = _loop({**AT_TERMINAL, "nearby_entities": [ZOMBIE]}, ["next_step"])
    assert asyncio.run(loop._decide_result(record, SimpleNamespace(name="move_to"), record["params"], RESULT)) == "step_done"
    purpose, options, facts = calls["asked"][0]
    assert purpose == "result_frame" and "move_away" in options
    assert facts["position"] == AT_TERMINAL["position"]  # the call's own movement stays its own


def test_protection_chosen_in_a_result_question_runs_and_the_same_result_is_judged_again():
    loop, record, calls = _loop({**AT_TERMINAL, "nearby_entities": [ZOMBIE]},
                                ["move_away", "next_step"])
    choice = asyncio.run(loop._decide_result(record, SimpleNamespace(name="move_to"), record["params"], RESULT))
    assert [name for name, _ in calls["protections"]] == ["move_away"]
    tool, arguments = calls["protections"][0][1]
    assert tool == "move_away" and arguments["danger_pos"] == ZOMBIE["pos"]
    assert calls["stops"][0][1] == {"cancel_reflex": False, "invalidate_generation": False, "claim_id": None}
    assert [purpose for purpose, _, _ in calls["asked"]] == ["result_frame", "result_frame"]
    # Judged again, not run again: one history entry, the call's own result kept.
    assert choice == "step_done" and record["history_total"] == 1
    handoff = loop.runtime.direct_call_handoffs["direct"]["facts"]
    assert handoff["result"]["reason"] == "arrived"
    assert handoff["default_action"]["choice"] == "move_away" and handoff["default_action"]["then"] == "judge_again"


def test_after_protection_the_agent_can_be_called_with_both_results():
    loop, record, calls = _loop({**AT_TERMINAL, "nearby_entities": [ZOMBIE]}, ["move_away", "call_agent"])
    assert asyncio.run(loop._decide_result(record, SimpleNamespace(name="move_to"), record["params"], RESULT)) == "call_agent"
    told = calls["told"][-1]
    assert told["status"] == "handoff_requested" and told["result"]["reason"] == "arrived"
    assert told["default_action"]["tool"] == "move_away"


def test_no_time_left_means_no_protection_and_no_answer():
    loop, record, calls = _loop({**AT_TERMINAL, "nearby_entities": [ZOMBIE]}, ["move_away"], timeout_s=0.0)
    assert asyncio.run(loop._decide_result(record, SimpleNamespace(name="move_to"), record["params"], RESULT)) == "unknown"
    assert calls["protections"] == [] and calls["stops"] == []


def test_a_failed_read_leaves_the_call_facts_not_the_cached_state():
    loop, record, calls = _loop(None, ["next_step"])
    loop.runtime.last_known_body_state = {**AT_TERMINAL, "nearby_entities": [ZOMBIE]}
    asyncio.run(loop._decide_result(record, SimpleNamespace(name="move_to"), record["params"], RESULT))
    assert "move_away" not in calls["asked"][0][1]


def test_a_protection_that_failed_on_an_unchanged_body_is_not_offered_again_in_the_same_question():
    # An empty bucket aimed at seagrass (a water source the bucket cannot
    # take) changed nothing; asked again, the result question offered the
    # same scoop and it was chosen and failed again and again.
    water = {**AT_TERMINAL, "inventory": {"bucket": 1, "oak_log": 4}, "selected_item": "bucket",
             "water_source_in_reach": [11, 63, 11]}
    loop, record, calls = _loop(water, [])

    async def judge(call_id, tool, params, execution, idle_s, *, purpose, options=None, **kwargs):
        calls["asked"].append((purpose, dict(options or {}), dict(execution["facts"])))
        return "scoop_water" if "scoop_water" in (options or {}) and len(calls["asked"]) < 10 else "next_step"

    async def run_tool(tool, execute, default_tool, params, weld, *, tool_call_id, claim_holder, supervision_context):
        calls["protections"].append((supervision_context["reflex_action_choice"], (tool.name, params)))
        ended = {"success": False, "reason": "nothing_changed"}
        loop.note_attempt((tool.name, dict(params)), water, ended)  # as the Body gateway does for every call
        return ended

    loop._judge_terminal_frame = answering(judge)
    del loop._execute_protection  # the real one, around the Body's run_tool
    loop.runtime.run_tool = run_tool
    choice = asyncio.run(loop._decide_result(record, SimpleNamespace(name="move_to"), record["params"], RESULT))
    assert [name for name, _ in calls["protections"]] == ["scoop_water"]
    assert "scoop_water" in calls["asked"][0][1] and "scoop_water" not in calls["asked"][1][1]
    assert choice == "step_done"


def test_a_protection_stopped_from_outside_or_on_a_changed_body_is_offered_again():
    water = {**AT_TERMINAL, "inventory": {"bucket": 1, "oak_log": 4}, "selected_item": "bucket",
             "water_source_in_reach": [11, 63, 11]}
    loop = _loop(water, [])[0]
    action = ("__reflex_use_item", {"item": "bucket", "look_at": [11.5, 63.4, 11.5]})
    offered = {"scoop_water": "Fill the bucket.", "next_step": "Go on."}
    loop._latest_facts = water
    for ended in ({"success": False, "reason": "preempted"}, {"success": True, "reason": "interaction_applied"}):
        loop.note_attempt(action, water, ended)
        assert "scoop_water" in loop._without_failed_repeat(water, dict(offered), frame="result")
    loop.note_attempt(action, water, {"success": False, "reason": "nothing_changed"})
    assert "scoop_water" not in loop._without_failed_repeat(water, dict(offered), frame="result")
    moved = {**water, "position": [12.5, 64.0, 10.5]}
    assert "scoop_water" in loop._without_failed_repeat(moved, dict(offered), frame="result")
    hurt = {**water, "health": 14}
    assert "scoop_water" in loop._without_failed_repeat(hurt, dict(offered), frame="result")
