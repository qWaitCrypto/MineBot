"""Deterministic history/safety plumbing, not model acceptance evidence."""
import asyncio
import copy
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from minebot.app import commit_next, reflex_question as rq
from minebot.app.body_control import BodyControl
from minebot.app.body_loop import BodyLoop
from minebot.app.wake_channel import DECIDE, attention
from minebot.app.execution_snapshot import ExecutionSnapshots
from minebot.game.real_client_body import RealClientBody
from tests.unit.frame_answers import answer, answering


def runtime():
    events = []
    return SimpleNamespace(
        trace=SimpleNamespace(emit=lambda event, **payload: events.append({"event": event, **payload})),
        agent_context=SimpleNamespace(goal_text="Have four logs"),
        last_known_body_state={}, direct_call_handoffs={},
        decision_client=SimpleNamespace(),
    ), events


def frame(loop, clock, **facts):
    with patch("time.monotonic", return_value=clock):
        return loop._frame({"facts": {"health": 20, "oxygen": 300, "food": 20,
                                      "position": [1, 64, 2], **facts}})


def test_new_raw_frame_replay_reproduces_the_frame():
    owner, _ = runtime()
    loop = BodyLoop(owner)
    frame(loop, 100, on_ground=True, head_in_liquid=False)
    frame(loop, 105, on_ground=True, head_in_liquid=False)
    original = frame(loop, 106, head_in_liquid=True, oxygen=200)
    saved = original["_frame_input"]
    replica = BodyLoop(owner)
    replica._ambient_facts = copy.deepcopy(saved["ambient_facts"])
    replica._vitals._samples = copy.deepcopy(saved["vital_samples"])
    with patch("time.monotonic", return_value=saved["monotonic_s"]):
        assert replica._frame(saved["execution"]) == original


@pytest.mark.parametrize("oxygen", [-10, 0, 139, 299])
def test_head_out_observation_is_not_overridden_by_a_falling_air_baseline(oxygen):
    body = rq._body_sentence({"health": 20, "food": 20, "head_in_liquid": False,
                              "oxygen": oxygen, "oxygen_before": 300, "oxygen_age_s": 5})
    assert "head is out of liquid" in body
    assert "under water" not in body and "drowning" not in body


def test_snapshot_preserves_native_ground_and_eye_contact_facts():
    snapshots = ExecutionSnapshots()
    snapshots.begin("call", "move_to")
    snapshots.observe("call", {"position": [1, 64, 2], "on_ground": True, "head_in_liquid": False})
    assert snapshots.current()["facts"]["on_ground"] is True
    assert snapshots.current()["facts"]["head_in_liquid"] is False


def test_idle_uses_unprojected_native_facts_through_the_existing_read_lane():
    async def run():
        owner, _ = runtime()
        raw = {"on_ground": True, "head_in_liquid": False, "health": 20, "food": 20,
               "oxygen": 300, "position": [1, 64, 2], "inventory": {}}
        native = RealClientBody(bot_name="Bot", ipc=SimpleNamespace(
            connect=lambda: None, state=lambda: copy.deepcopy(raw)))
        owner.body = SimpleNamespace(get_reflex_facts=native.get_reflex_facts,
                                    get_state=lambda: pytest.fail("projected reader used"))
        async def read(callback, *args):
            return callback(*args)
        owner._read_lane = SimpleNamespace(run=read)
        loop = BodyLoop(owner)
        with patch("time.monotonic", return_value=100):
            first = await loop._read_idle_facts()
        with patch("time.monotonic", return_value=105):
            second = await loop._read_idle_facts()
        assert first["on_ground"] and first["head_in_liquid"] is False
        assert "safe_standing_position" not in second
    asyncio.run(run())


def test_direct_interruptions_reach_the_actual_result_question_and_agent_handoff():
    async def run():
        owner, events = runtime()
        owner.registry = SimpleNamespace(get=lambda name: SimpleNamespace(name=name))
        stops, notifications, requests = [], [], []
        async def stop(*args, **kwargs):
            stops.append(kwargs)
            return {"settled": True}
        owner.cancel_active_execution_with_facts = stop
        owner.notify_reflex_fact = notifications.append
        owner.post_wake = notifications.append
        loop = BodyLoop(owner)
        record = {"call_id": "mine", "tool": "collect_resource", "params": {"item": "logs", "count": 4},
                  "supervision_context": {"intent": "Have four logs"}, "questions": 0,
                  "history": [], "history_total": 0, "started_at": 0, "timeout_s": None,
                  "result": {"success": False, "reason": "preempted", "canRetry": True}}
        execution = {"tool": "collect_resource", "facts": {"position": [1, 60, 2], "inventory": {}}}
        action = ("use_on_block", {"item": "water_bucket", "pos": [1, 60, 2]})
        async def protection(chosen, *args, **kwargs):
            loop._set_state("survival", "decision")
            return chosen, {"success": True, "reason": "used"}, "put_out_fire"
        loop._execute_protection = protection
        async def facts():
            return {"health": 20, "food": 20, "oxygen": 300, "on_fire": False,
                    "inventory": {"bucket": 1}, "position": [1, 65, 2]}
        loop._read_idle_facts = facts
        async def judge(call_id, tool, params, execution, idle_s, **kwargs):
            request = loop._question(call_id, tool, params, execution, idle_s=idle_s,
                                    purpose=kwargs["purpose"], options=kwargs["options"],
                                    supervision_context=kwargs["supervision_context"],
                                    decision_context=kwargs["decision_context"])
            requests.append(request)
            assert loop.loop_state == "survival"
            return "resume" if len(requests) < 7 else "call_agent"
        loop.judge = answering(judge)
        for _ in range(7):
            loop.current = record
            record["cancel_requested"] = record["settling"] = False
            await loop._run_default_action(record, execution, answer("put_out_fire", action=action))
        assert len(stops) == 7 and all(s["invalidate_generation"] is False for s in stops)
        # Six times back to the work, each told to the Agent as it happened; the
        # seventh ends with the handoff.
        # Each of the seven takes is told as protection takes the Body.
        took = [n for n in notifications if n.get("kind") == "body_taken_by_protection"]
        resumed = [n for n in notifications if n.get("kind") == "work_resumed_after_protection"]
        notifications = [n for n in notifications if n.get("status") == "default_action_completed"]
        assert len(took) == 7 and len(resumed) == 6 and len(notifications) == 1
        assert record["history_total"] == 7 and len(record["history"]) == 5
        # The interruption history goes to the Agent with the handoff; the
        # result question carries how protection ended and the protection facts.
        for request in requests:
            # The fire is out: the frame says no harmful place, and asks the one act question.
            assert "place" not in request["state"]
            assert set(request["questions"]) == {"act"}
        assert len(notifications[0]["history"]) == 5
        assert notifications[0]["history_earlier"] == 2
        assert len([e for e in events if e["event"] == "call_supervision_default_finished"]) == 7
    asyncio.run(run())


def test_protective_timeout_still_records_the_already_settled_original_attempt():
    async def run():
        owner, _ = runtime()
        async def stop(*args, **kwargs):
            return {"settled": True}
        owner.cancel_active_execution_with_facts = stop
        loop = BodyLoop(owner)
        record = {"call_id": "mine", "tool": "collect_resource", "params": {},
                  "supervision_context": {"intent": "Have four logs"},
                  "started_at": asyncio.get_running_loop().time(), "timeout_s": .02,
                  "cancel_requested": False, "result": {"success": False, "reason": "preempted"}}
        loop.current = record
        async def protection(*args, **kwargs):
            await asyncio.sleep(10)
        loop._execute_protection = protection
        await loop._protect_work(record, {"tool": "collect_resource", "facts": {
            "position": [1, 60, 2], "inventory": {}}}, answer("surface", action=("go_to_surface", {})))
        handoff = owner.direct_call_handoffs["mine"]["facts"]
        assert len(handoff["history"]) == record["history_total"] == 1
        assert handoff["history"][0]["result"]["reason"] == "preempted"
        assert handoff["default_action"]["then"] == "unknown"
        assert loop._suspended is None
    asyncio.run(run())


def test_interruption_preserves_late_original_terminal_and_redirected_protective_retry():
    async def run():
        owner, _ = runtime()
        owner.registry = SimpleNamespace(get=lambda name: SimpleNamespace(name=name))
        notifications, requests, calls = [], [], []
        owner.notify_reflex_fact = notifications.append
        owner.post_wake = notifications.append
        async def stop(*args, **kwargs):
            return {"settled": True}
        owner.cancel_active_execution_with_facts = stop
        loop = BodyLoop(owner)
        record = {"call_id": "mine", "tool": "collect_resource", "params": {},
                  "supervision_context": {"intent": "Have four logs"}, "questions": 0,
                  "cancel_requested": False, "timeout_s": None}
        loop.current = record
        async def run_tool(tool, *args, **kwargs):
            calls.append(tool.name)
            record["result"] = {"success": False, "reason": "preempted", "canRetry": True}
            if len(calls) == 2:
                loop._protective_redirect = answer("move_away", action=("move_to", {"pos": [1, 65, 2]}))
            return {"success": len(calls) == 3,
                    "reason": "arrived" if len(calls) == 3 else "swim_up_blocked"}
        owner.run_tool = run_tool
        async def facts():
            return {"health": 20, "food": 20, "oxygen": 300, "position": [1, 65, 2]}
        loop._read_idle_facts = facts
        async def judge(*args, **kwargs):
            history = kwargs["decision_context"]["interrupted_history"]
            requests.append(copy.deepcopy(history))
            return "repeat" if len(requests) == 1 else "call_agent"
        loop.judge = answering(judge)
        await loop._run_default_action(record, {"tool": "collect_resource", "facts": {
            "position": [1, 60, 2], "inventory": {}}}, answer("surface", action=("go_to_surface", {})))
        assert calls == ["go_to_surface", "go_to_surface", "move_to"]
        assert all(h[0]["result"]["reason"] == "preempted" for h in requests)
        [took] = [n for n in notifications if n.get("kind") == "body_taken_by_protection"]
        assert took["fact"]["call"] == "go_to_surface()" and took["fact"]["work"].startswith("collect_resource(")
        notifications = [n for n in notifications if n is not took]
        default = notifications[0]["default_action"]
        assert default["tool"] == "move_to" and default["result"]["reason"] == "arrived"
        stored = notifications[0]["history"][0]["result"]["metrics"]["direct_call_handoff"]
        assert stored["facts"]["default_action"]["tool"] == "move_to"
        assert stored["facts"]["default_action"]["result"]["reason"] == "arrived"
    asyncio.run(run())


def test_interruption_history_keeps_five_recent_entries_and_reports_earlier_count():
    entry = {"result": {"success": False, "reason": "preempted", "metrics": {"direct_call_handoff": {
        "facts": {"default_action": {"tool": "go_to_surface", "result": {"success": True}}}}}},
        "body": {"position": [1, 60, 2], "inventory": {}}}
    lines = rq.interruption_lines([entry] * 5, earlier=7)
    assert lines[0] == "There were 7 earlier attempts before these."
    assert lines[1].startswith("Attempt 8:") and lines[-1].startswith("Attempt 12:")
    assert "call Agent" not in " ".join(lines)


def test_going_back_after_protection_tells_the_agent_while_the_work_goes_on():
    """The Agent is live and asynchronous: it hears that protection stopped its
    work and the Body went back, and may change the plan; the work is not stopped."""
    async def run():
        owner, _ = runtime()
        owner.registry = SimpleNamespace(get=lambda name: SimpleNamespace(name=name))
        notifications = []
        owner.post_wake = notifications.append
        async def stop(*args, **kwargs):
            return {"settled": True}
        owner.cancel_active_execution_with_facts = stop
        loop = BodyLoop(owner)
        record = {"call_id": "mine", "tool": "collect_resource", "params": {"item": "logs", "count": 4},
                  "supervision_context": {"intent": "Have four logs"}, "questions": 0,
                  "cancel_requested": False, "timeout_s": None}
        loop.current = record
        async def run_tool(tool, *args, **kwargs):
            record["result"] = {"success": False, "reason": "preempted", "canRetry": True}
            return {"success": True, "reason": "surface_reached"}
        owner.run_tool = run_tool
        async def facts():
            return {"health": 20, "food": 20, "oxygen": 300, "position": [1, 65, 2]}
        loop._read_idle_facts = facts
        async def judge(*args, **kwargs):
            return "resume"
        loop.judge = answering(judge)
        await loop._run_default_action(record, {"tool": "collect_resource", "facts": {
            "position": [1, 60, 2], "inventory": {}}}, answer("surface", action=("go_to_surface", {})))
        assert record["resume_original"] is True
        took, resumed = notifications
        assert took["kind"] == "body_taken_by_protection" and took["fact"]["call"] == "go_to_surface()"
        assert resumed["kind"] == "work_resumed_after_protection" and attention(resumed["kind"]) == DECIDE
        said = resumed["fact"]["said"]
    asyncio.run(run())


@pytest.mark.parametrize("result_frame", [False, True])
@pytest.mark.parametrize("evidence", [False, True])
def test_decision_default_asks_admission_before_stopping_work(result_frame, evidence):
    async def run():
        owner, events = runtime()
        owner.body_control = control = BodyControl()
        claim = commit_next.commit_claim(control, "test", "work", holder="life")
        held = control.claim("work", holder="life", commit=claim)
        loop = BodyLoop(owner)
        record = {"call_id": "work", "tool": "move_to", "params": {}, "claim_id": "work",
                  "cancel_requested": False, "supervision_context": {"is_reflex_action": result_frame}}
        loop.current = record
        stops, acts = [], []

        async def stop(reason, **kwargs):
            stops.append(reason)
            return {"settled": True}

        async def act(chosen, *_):
            acts.append(chosen.bound_act)
            return chosen, {"success": True}, "default"

        async def stay_after_default(*args, **kwargs):
            return "stay"

        owner.cancel_active_execution_with_facts = stop
        loop._execute_protection = act
        loop._after_default_action = stay_after_default
        execution = {"tool": "move_to", "facts": {"food_item": "bread"}}
        action = loop._default_action("eat", execution)
        chosen = answer("eat", branch="p" if evidence else "q", action=action)
        if result_frame:
            await loop._protect_result(record, execution, chosen)
        else:
            await loop._run_default_action(record, execution, chosen)

        refusals = [row for row in events if row["event"] == "decision_default_refused"]
        if evidence:
            assert stops == ["direct_call:decision_default_tool"]
            assert acts == [action]
            assert refusals == []
        else:
            assert stops == acts == []
            assert record["cancel_requested"] is False and control.snapshot() == held
            assert refusals == [{"event": "decision_default_refused", "tool_call_id": "work", "choice": "eat",
                                 "newcomer": "body_work", "held": "body_work"}]


    asyncio.run(run())


def test_bend176_protection_keeps_water_location_and_separates_consumables():
    from minebot.app.reflex_tools import ReflexActivity

    async def run():
        owner, _ = runtime()
        owner.registry = SimpleNamespace(get=lambda name: SimpleNamespace(name=name))
        notifications = []
        owner.post_wake = notifications.append
        loop = BodyLoop(owner)
        record = {"call_id": "cast", "tool": "use_on_block", "params": {"item": "water_bucket"},
                  "supervision_context": {"intent": "Cool lava"}, "questions": 0,
                  "cancel_requested": False, "timeout_s": None}
        loop.current = record
        start = {"lava_bucket": 1, "water_bucket": 1, "cooked_beef": 2}
        paused = {"bucket": 1, "water_bucket": 1, "cooked_beef": 2}
        end = {"bucket": 2, "cooked_beef": 1}
        owner.last_known_body_state = {"inventory_counts": start}

        async def stop(*args, **kwargs):
            owner.last_known_body_state = {"inventory_counts": paused}
            return {"settled": True}

        async def run_tool(tool, *args, **kwargs):
            record["result"] = {"success": False, "reason": "preempted", "canRetry": True}
            owner.last_known_body_state = {"inventory_counts": end}
            return {"success": True, "reason": "water_poured", "metrics": {"block_contact": {
                "after": {"block": "water", "source": True, "pos": [130, 181, 122]}}}}

        async def facts():
            return {"health": 20, "food": 20, "oxygen": 300, "position": [130, 181, 122]}

        async def judge(*args, **kwargs):
            return "resume"

        owner.cancel_active_execution_with_facts = stop
        owner.run_tool = run_tool
        loop._read_idle_facts, loop.judge = facts, answering(judge)
        await loop._run_default_action(record, {"tool": "use_on_block", "facts": {
            "position": [128, 182, 127], "inventory": start}},
            answer("put_out_fire", action=("__reflex_put_out_fire", {})))
        handoff = owner.direct_call_handoffs["cast"]["facts"]
        assert handoff["protection_change"] == {"bucket": 1, "water_bucket": -1, "cooked_beef": -1}
        note = notifications[-1]["fact"]["said"]
        assert "water_bucket -1" in note and "[130, 181, 122]" in note
        work = ReflexActivity("cast", {})
        offset = work.borrowed
        work.exclude_inventory(handoff["protection_change"])
        assert work.owned_change(start, end) == {"bucket": 1, "lava_bucket": -1}
        assert work.owned_change(paused, end, offset) == {}

    asyncio.run(run())
