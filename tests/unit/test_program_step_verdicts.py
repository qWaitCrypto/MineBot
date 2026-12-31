"""Decision does not judge the Agent's own program step done: no "is the intent shown"
question is asked of it, so Decision neither stops it nor rewrites its result. A ladder item's step is still asked,
and a done verdict answers only for the stop it made, never for a failure the tool reported itself."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from minebot.app.direct_call_supervision import CallSupervisor
from minebot.app.reflex_tools import ReflexManager
from tests.unit.test_body_program_manager import _events, _program_runtime
from tests.unit.test_reflex_tools import _until


class ShownDecision:
    """Answers "continue" to the work question (act) and "shown" to the intent question."""

    def __init__(self):
        self.asked = []

    async def ask(self, request, **kwargs):
        self.asked.append(request)
        questions = request.get("questions") or {}
        answers = {name: {"choice": "continue" if name == "act" else "shown"} for name in questions}
        return SimpleNamespace(raw={"answers": answers})


def _judge(context):
    client = ShownDecision()
    supervisor = CallSupervisor(SimpleNamespace(decision_client=client, trace=SimpleNamespace(emit=lambda *a, **k: None)))
    tool = SimpleNamespace(name="collect_resource")
    execution = {"state": "running", "facts": {"health": 20, "food": 20, "inventory": {"oak_log": 8}}}
    options = {"keep_going": "Keep going", "call_agent": "Hand back"}
    answer = asyncio.run(supervisor.judge("call-1", tool, {"item": "oak_log", "count": 8}, execution, 0.0,
                                          supervision_context=context, options=options))
    return answer, client.asked


def test_the_agent_program_step_is_not_judged_done_by_decision():
    answer, asked = _judge({"intent": "eight oak logs", "is_plan": True, "is_agent_call": True})
    assert answer.choice == "keep_going" and len(asked) == 1


def test_a_ladder_item_step_is_still_asked_whether_its_intent_is_shown():
    answer, asked = _judge({"intent": "eight oak logs", "is_plan": True, "is_ladder_item": True})
    assert answer.choice == "next_step" and len(asked) == 2


def test_a_done_verdict_does_not_turn_a_ladder_step_the_tool_failed_into_success(tmp_path):
    async def scenario():
        handoff = {"facts": {"decision": {"choice": "step_done"}}}
        runtime, told, calls, _ = _program_runtime(tmp_path, script={0: [
            dict(success=False, reason="no_reachable_target", metrics={"direct_call_handoff": handoff})]})
        code = "r = step(0)\nif r:\n    step(1)\nelse:\n    report(r.reason)\n"
        project = dict(id="walk", intent="walk", status="active", standing=True, program=dict(code=code))
        runtime.life_store.update_project("upsert", project, expected_revision=0, reason="test")
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        assert manager.start_project(project)
        assert await _until(lambda: _events(runtime, "life_project_finished"))
        await manager.close()
        assert [call["x"] for call in calls] == [0]
        assert "no_reachable_target" in str(told) or "no_reachable_target" in str(
            _events(runtime, "life_project_finished"))

    asyncio.run(scenario())
