"""Telling the Agent and stopping the work are two things. A hand-back of an item that repeats one the
Agent has not acted on yet is counted, not sent, and the count rides on the
next fact of that item; the frame after an action the Body chose on the way
says what it brought; danger stopping the work again at the same place is
said in the next frame instead of handing the work back by program."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from minebot.app import reflex_question as rq
from minebot.app.body_loop import BodyLoop
from minebot.app.reflex_tools import ReflexManager
from tests.unit.frame_answers import answering

def _manager(**runtime):
    events = []
    manager = ReflexManager.__new__(ReflexManager)
    manager.runtime = SimpleNamespace(trace=SimpleNamespace(emit=lambda event, **data: events.append((event, data))),
                                      agent_turns_ended=0, agent_thinking=False, **runtime)
    return manager, events


def _hand_back(item="wood", node="work", why="decision_call_agent", outcome="needs_agent"):
    return {"activity_id": f"a-{item}", "kind": "life_project", "item": item, "status": outcome, "wake": True,
            "ended": {"outcome": outcome, "stopped_at": {"node": node, "tool": "collect_resource", "why": why}}}


def test_a_repeated_hand_back_before_the_agent_acts_is_counted_and_rides_on_the_next_fact(monkeypatch):
    manager, events = _manager()
    first = _hand_back()
    assert manager._notice_merged(first) is False and "same_ending_not_sent" not in first
    assert manager._notice_merged(_hand_back()) is True
    assert manager._notice_merged(_hand_back()) is True
    assert [data["times"] for event, data in events if event == "notice_merged"] == [1, 2]
    # Another item is not merged with it.
    assert manager._notice_merged(_hand_back(item="iron")) is False
    # The same item ending at another step goes out, with the count of the merged ones.
    other = _hand_back(node="smelt")
    assert manager._notice_merged(other) is False
    assert other["same_ending_not_sent"] == [{"ended": "needs_agent", "reason": None, "times": 2, "stopped_at": {
        "node": "work", "tool": "collect_resource", "why": "decision_call_agent"}}]
    # A notice that wakes nobody (a completed run) also carries what was merged since.
    assert manager._notice_merged(_hand_back(node="smelt")) is True
    done = {**_hand_back(outcome="completed"), "wake": False}
    assert manager._notice_merged(done) is False and done["same_ending_not_sent"][0]["times"] == 1


def test_once_an_agent_turn_has_ended_the_same_hand_back_goes_out_again(monkeypatch):
    manager, _events = _manager()
    assert manager._notice_merged(_hand_back()) is False
    assert manager._notice_merged(_hand_back()) is True
    manager.runtime.agent_turns_ended += 1
    again = _hand_back()
    assert manager._notice_merged(again) is False
    assert again["same_ending_not_sent"][0]["times"] == 1


def test_a_turn_already_running_when_it_went_out_is_not_the_agent_acting_on_it(monkeypatch):
    manager, _events = _manager()
    manager.runtime.agent_thinking = True
    assert manager._notice_merged(_hand_back()) is False
    manager.runtime.agent_thinking = False
    manager.runtime.agent_turns_ended += 1    # the turn that was running ends
    assert manager._notice_merged(_hand_back()) is True
    manager.runtime.agent_turns_ended += 1    # a turn that read it ends
    assert manager._notice_merged(_hand_back()) is False


def test_the_after_frame_hands_back_with_its_true_meaning_under_open_endings(monkeypatch):
    kwargs = dict(original_call="collect_resource(item=\"logs\")", intent="logs", default_call="scoop_water()",
                  result={"success": True}, facts={"health": 20}, protective_choice="scoop_water")
    opened = rq.after_default_options(**kwargs)
    assert list(opened)[0] == "resume"
    assert opened["call_agent"] == ("Do not go back and hand control back to the Agent because the plan itself "
                                    "cannot work as it is; the Agent makes a new plan.")
    assert rq.on_the_way_sentence("scoop_water()", {"oak_log": 2}, {"oak_log": 2, "water_bucket": 1}) == (
        "The Body's own action on the way, scoop_water(), brought 1 water_bucket into the inventory.")
    assert rq.on_the_way_sentence("eat()", {"bread": 2}, {"bread": 1}).endswith("brought nothing into the inventory.")
    assert rq.on_the_way_sentence("eat()", None, {"bread": 1}) is None


def _interruption(pos, choice="move_away", inventory=None):
    facts = {"reason": "decision_default_tool", "decision": {"choice": choice},
             "default_action": {"choice": choice, "tool": choice}}
    return {"result": {"metrics": {"direct_call_handoff": {"facts": facts}}},
            "body": {"position": pos, "inventory": {"oak_log": 2} if inventory is None else inventory}}


class _Same:
    async def ask(self, payload, **kwargs):
        return SimpleNamespace(raw={"answers": {"r": {"choice": "same"}}})


def _loop(facts):
    runtime = SimpleNamespace(decision_client=_Same(), trace=SimpleNamespace(emit=lambda *a, **k: None),
                              registry=SimpleNamespace(get=lambda name: SimpleNamespace(name=name)))
    loop = BodyLoop(runtime)
    loop._client = runtime.decision_client
    judged = []

    async def judge(*args, **kwargs):
        judged.append(kwargs)
        return "resume"

    async def read():
        return dict(facts)

    loop._judge_terminal_frame = answering(judge)
    loop._read_idle_facts = read
    return loop, judged


def _record(history):
    return {"call_id": "work", "tool": "collect_resource", "params": {"item": "logs"}, "history": history,
            "questions": 0, "supervision_context": {"intent": "logs"}}


def test_same_place_is_said_in_the_next_frame_and_decision_chooses(monkeypatch):
    history = [_interruption([1, 64, 1]), _interruption([1, 64, 1])]
    loop, judged = _loop({"position": [1, 64, 1], "inventory": {"oak_log": 2}})
    assert asyncio.run(loop._after_default_action(
        _record(history), ("move_away", {}), {"success": True}, "id", protective_choice="move_away", episode=True)) == "resume"
    context = judged[0]["decision_context"]
    assert context["same_place"] == ("Before the Body last went back to collect_resource(item=\"logs\"), danger "
                                     "stopped it at about this same place ([1.0, 64.0, 1.0]); now danger has stopped it "
                                     "here again.")
    assert "on_the_way" not in context
    assert set(judged[0]["options"]) >= {"resume", "call_agent"}


def test_the_frame_after_scooping_water_says_what_it_brought(monkeypatch):
    history = [_interruption([1, 64, 1], choice="scoop_water", inventory={"oak_log": 2})]
    loop, judged = _loop({"position": [2, 64, 1], "inventory": {"oak_log": 2, "water_bucket": 1}})
    asyncio.run(loop._after_default_action(
        _record(history), ("__reflex_use_item", {"item": "bucket"}), {"success": True}, "id", protective_choice="scoop_water", episode=False))
    assert judged[0]["decision_context"]["on_the_way"].endswith("brought 1 water_bucket into the inventory.")
