"""An old continuation gets no new authority from a conversation."""
import asyncio
from types import SimpleNamespace

import pytest

from minebot.app.decision_client import DecisionAnswer
from minebot.app.principals import PrincipalRegistry
from minebot.app.reflex_tools import ReflexManager
from minebot.app.session import AgentSession, SessionCommand
from minebot.brain.lifecycle import LifecycleState
from tests.unit.test_body_program_manager import _handoff, _program_runtime, _programs, _until


@pytest.mark.parametrize("reply,expected", [
    ("hand_back", [1]),
    ("resume", [1, 1, 2]),
    ("unknown", [1]),
    ("updated", [1]),
])
def test_check_the_later_request_on_return_from_protection(tmp_path, reply, expected):
    async def scenario():
        gate = asyncio.Event()
        resume = _handoff("repeat", default_action={"choice": "flee", "tool": "move_away", "then": "resume"})
        runtime, facts, calls, stops = _program_runtime(tmp_path, gates={1: gate}, script={1: [resume]})
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        requests = []

        async def answer(request, **kw):
            requests.append(request)
            choice = reply
            if reply == "updated":
                if len(requests) == 1:
                    manager.note_work_message("That job is over, leave it there.")
                    choice = "resume"
                else:
                    choice = "hand_back"
            result = {"answers": {"q": {"choice": choice}}}
            return DecisionAnswer(choice, result, .01, len(requests))

        runtime.decision_client.ask = answer
        try:
            manager.agent_program("step(1)\nstep(2)", "finish the east passage")
            assert await _until(lambda: len(calls) == 1)
            text = "How far are you?" if reply in ("resume", "updated") else "The round is over. Stay here."
            manager.note_work_message(text)
            assert not stops and not requests
            gate.set()
            assert await _until(lambda: len(_programs(facts)) == 1)
            assert [c["x"] for c in calls] == expected
            assert len(requests) == (2 if reply == "updated" else 1)
            assert text in str(requests[0]["state"])
            assert "east passage" in str(requests[0]["state"])
            assert set(requests[0]["questions"]["q"]["criteria"]) == {"resume", "hand_back"}
            assert bool(_programs(facts)[0]["program"].get("handoff")) == (reply != "resume")
            manager.agent_program("step(3)", "new work")
            assert await _until(lambda: len(_programs(facts)) == 2)
            assert calls[-1]["x"] == 3
            assert len(requests) == (2 if reply == "updated" else 1)
        finally:
            await manager.close()
    asyncio.run(scenario())


def test_a_new_request_still_matters_at_the_next_step_if_the_first_one_finished(tmp_path):
    async def scenario():
        gate = asyncio.Event()
        runtime, facts, calls, stops = _program_runtime(tmp_path, gates={1: gate})
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())

        async def answer(request, **kw):
            return DecisionAnswer("hand_back", {"answers": {"q": {"choice": "hand_back"}}}, 0., 1)

        runtime.decision_client.ask = answer
        try:
            manager.agent_program("step(1)\nstep(2)", "build west wall")
            assert await _until(lambda: len(calls) == 1)
            manager.agent_program("step(3)", "continue west")
            manager.note_work_message("Stop construction. I will change the site.")
            assert not stops and not _programs(facts)
            gate.set()
            assert await _until(lambda: _programs(facts))
            assert [c["x"] for c in calls] == [1]
            fact = _programs(facts)[0]
            assert fact["program"]["handoff"] and fact["dropped_programs"]
            assert fact["program"]["counts"]["ok"] == 1
        finally:
            await manager.close()
    asyncio.run(scenario())


@pytest.mark.parametrize("sender,seen", [("", True), ("owner", True), ("visitor", False), ("friend", False)])
def test_only_a_controller_can_put_the_current_authorization_in_question(sender, seen):
    messages = []
    runtime = SimpleNamespace(reflex_manager=SimpleNamespace(note_work_message=messages.append),
                              trace=SimpleNamespace(emit=lambda *a, **kw: None), weld_context=SimpleNamespace(goal_text=""))
    context = SimpleNamespace(set_goal=lambda *a, **kw: None, observe_user_message=lambda *a, **kw: None)
    parts = SimpleNamespace(context=context, runtime=runtime, lifecycle=SimpleNamespace(state=LifecycleState.ACTIVE))
    principals = PrincipalRegistry(owners=frozenset({"owner"}), friends=frozenset({"friend"}))
    session = AgentSession(lambda _goal: parts, parts=parts, principals=principals)
    asyncio.run(session._apply_command(SessionCommand.message("please wait", sender=sender)))
    assert messages == (["please wait"] if seen else [])


@pytest.mark.parametrize("choice,arrive", [("hand_back", False), ("resume", False), ("resume", True)])
def test_check_an_interrupted_destination_again_after_the_answer(tmp_path, choice, arrive):
    from tests.unit.test_body_program_manager import _register_move

    async def scenario():
        gate = asyncio.Event()
        resume = _handoff("repeat", default_action={"choice": "move_away", "tool": "move_away", "then": "resume"})
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates={None: gate}, script={None: [resume]})
        runtime.last_known_body_state.update(dimension="minecraft:the_nether", position=[-7.5, 100, -1.5])
        _register_move(runtime)
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        asked = []

        async def answer(request, **kw):
            asked.append(request)
            if arrive:
                runtime.last_known_body_state["position"] = [9.5, 100, 1.5]
            return DecisionAnswer(choice, {"answers": {"q": {"choice": choice}}}, 0., 1)

        runtime.decision_client.ask = answer
        try:
            manager.agent_program("move_to(pos=[9,100,1])", "reach the east end alive")
            assert await _until(lambda: calls)
            runtime.last_known_body_state["position"] = [11.56, 100, 0.5]
            manager.note_work_message("本轮结束，停手原地等候下一轮，不继续走。" if choice == "hand_back" else "还有多远？")
            gate.set()
            assert await _until(lambda: _programs(facts))
            assert len(asked) == 1
            assert len(calls) == (2 if choice == "resume" and not arrive else 1)
            assert bool(_programs(facts)[0]["program"].get("handoff")) == (choice == "hand_back")
        finally:
            await manager.close()
    asyncio.run(scenario())
