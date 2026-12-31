"""Decision is told when the Agent is already planning, and then is not offered to call it: a call has no effect."""

from __future__ import annotations

from types import SimpleNamespace

from minebot.app import act_frame
from minebot.app.direct_call_supervision import CallSupervisor

CALM = {"health": 20.0, "food": 20, "position": [0.5, 64.0, 0.5], "hostiles": [],
        "exposure_here": {"cell": [0, 64, 0], "sources": []}, "inventory": {}}


def _acts(request):
    return list(request["questions"]["act"]["criteria"])


def test_while_the_agent_plans_the_frame_says_so_and_offers_no_call():
    request = act_frame.frame({**CALM, "agent_thinking": True, "agent_thinking_s": 12.4}, {}, go_on="stay").request
    assert request["state"]["agent"].startswith("The Agent has an open turn (10 s elapsed).")
    assert _acts(request) == ["continue"]


def test_with_no_agent_turn_open_the_agent_can_be_called():
    request = act_frame.frame({**CALM, "agent_thinking": False}, {}, go_on="stay").request
    assert "agent" not in request["state"]
    assert _acts(request) == ["continue", "call_agent"]


def test_a_harmful_place_is_still_left_while_the_agent_plans():
    facts = {**CALM, "agent_thinking": True, "hurting_place": {"inside": True, "block": "magma_block",
                                                              "health_a_second": 1}}
    request = act_frame.frame(facts, {}, go_on="stay").request
    assert request["state"]["agent"].startswith("The Agent has an open turn.")
    assert _acts(request) == ["continue", "move_away"]


def test_a_call_frame_reads_the_open_turn_from_the_runtime():
    def supervisor(thinking):
        return CallSupervisor(SimpleNamespace(
            agent_context=None, native_task_workspace=None, native_plan=None, decision_client=None,
            trace=SimpleNamespace(emit=lambda *args, **kwargs: None),
            agent_thinking=thinking, agent_thinking_s=31.0 if thinking else None))

    tool = SimpleNamespace(name="move_to", supervision_reader=None, supervision_explanation="Walk there.")
    execution = {"tool": "move_to", "state": "running", "phase": "moving", "elapsed_s": 3.0, "facts": CALM}

    def ask(thinking):
        return supervisor(thinking)._question("c1", tool, {"pos": [9, 64, 9]}, execution, idle_s=0.0,
                                              purpose="running_frame", supervision_context={"intent": "walk"},
                                              options={"keep_going": "go on", "call_agent": "ask the Agent"})

    planning = ask(True)
    assert planning["state"]["agent"].startswith("The Agent has an open turn (30 s elapsed).")
    assert "call_agent" not in _acts(planning)
    assert "call_agent" in _acts(ask(False))


def test_turn_age_is_not_planning_latency_or_a_reason_for_another_decision():
    from minebot.app.body_loop import _frame_words

    def show(seconds):
        return act_frame.frame({**CALM, "agent_thinking": True, "agent_thinking_s": seconds}, {}).request

    assert "planning" not in show(6130)["state"]["agent"]
    assert _frame_words(show(5)) == _frame_words(show(6130)) != _frame_words(act_frame.frame(CALM, {}).request)
