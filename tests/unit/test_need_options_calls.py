"""Needs on offer: the Agent's state as a fact in place of the
deterring sentence, and the need's gap said in the questions of its run."""
from types import SimpleNamespace

import pytest

from minebot.app import reflex_question as rq
from minebot.app.life_profile import LifeStore
from minebot.app.reflex_tools import ReflexManager
from minebot.app.runtime_state import RuntimeScope

PROGRAM = {"code": "collect_resource(item='logs', count=8)", "timeout_s": 60}


def _need(need_id, program=PROGRAM, **extra):
    return {"id": need_id, "status": "active", "intent": f"{need_id} is done", "program": program, **extra}


# -- what the frame says of the Agent ------------------------------------------------------


def test_the_agent_state_is_a_fact_and_does_not_deter():
    said = rq.agent_state_sentence({"agent_thinking": True, "agent_commanding": True})
    assert said == "The Agent is thinking about its next step and does not need the Body to wait for it."
    assert rq.agent_state_sentence({}) == "The Agent is not directing the Body right now; the Body acts on its own."
    assert "takes the Body" not in said


def test_a_need_option_says_its_gap_and_tries_and_no_consequence():
    zombie = {"id": "z", "name": "Zombie", "type": "zombie", "hostile": True, "dist": 6.0, "in_sight": True,
              "pos": [6, 64, 0]}
    facts = {"position": [0.5, 64.0, 0.5], "dimension": "minecraft:overworld", "time": 1000, "health": 20.0,
             "food": 20, "inventory": {"oak_log": 3}, "nearby_entities": [zombie],
             "life_profile": {"projects": [_need("logs", measure={"count": "logs", "target": 8})]},
             "ladder_tries": {"logs": [{"way": "move_to", "outcome": "failed", "fact": "It failed.", "by": "agent_call"}]}}
    options = rq.ladder_options(facts, facts["life_profile"])
    assert options["need_logs"] == ("Leave what I am doing and work on my project “logs”: logs is done. "
                                    "Counted: 3 logs of 8, 5 short. Tried: move_to: It failed.")


# -- a call attached to a need ------------------------------------------------------------


def _manager(tmp_path, projects):
    store = LifeStore(tmp_path, RuntimeScope("s", "w", "CallBot"))
    for item in projects:
        store.update_project("upsert", item, expected_revision=store.read()["revision"], reason="t")
    manager = ReflexManager.__new__(ReflexManager)
    manager.runtime = SimpleNamespace(life_store=store)
    return manager


@pytest.mark.parametrize("route", ["sdk", "responses"])
def test_a_program_names_the_need_it_serves_and_each_of_its_ends_is_one_try_on_it(tmp_path, route):
    import asyncio

    from tests.unit.test_body_program_manager import _handoff, _program_runtime, _programs
    from tests.unit.test_reflex_tools import _until

    async def scenario():
        runtime, facts, calls, _ = _program_runtime(
            tmp_path, route=route, script={2: [_handoff("call_agent", reason="decision_call_agent")]})
        runtime.life_store.update_project("upsert", _need("logs", measure={"count": "logs", "target": 8}),
                                          expected_revision=0, reason="t")
        posted = []
        runtime.post_wake = posted.append
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        receipt = manager.agent_program("step(1)", "step 1 done", need="logs", goal="facts.health == 20")
        assert receipt["success"] and receipt["metrics"]["need"] == "logs"
        assert await _until(lambda: len(_programs(facts)) == 1)
        assert _programs(facts)[0]["need"] == "logs" and _programs(facts)[0]["status"] == "completed"
        # It ran as the need's own item: its end row is the try, logged once.
        [entry] = runtime.life_store.tries("logs")
        assert "by" not in entry and entry["way"] == "step" and entry["outcome"] == "completed"
        assert runtime.life_store.project_results("logs")[-1]["outcome"] == "completed"
        assert [(row["need_id"], row["kind"]) for row in posted] == [("logs", "step_ended")]
        # A program whose step Decision judged ends by itself: one more try, with how it ended.
        manager.agent_program("step(2)", "step 2 done", need="logs")
        assert await _until(lambda: len(_programs(facts)) == 2)
        assert _programs(facts)[1]["status"] == "not_completed"
        tries = runtime.life_store.tries("logs")
        assert len(tries) == 2 and tries[1]["outcome"] not in ("completed", "needs_agent")
        # A need not on the ladder is made by the program that takes the Body for it, with the program as its how.
        unknown = manager.agent_program("step(3)", "step 3 done", need="no-such")
        assert unknown["metrics"]["need"] == "no-such" and "not on your ladder yet" in unknown["metrics"]["need_note"]
        assert await _until(lambda: len(_programs(facts)) == 3)
        assert _programs(facts)[2]["need"] == "no-such" and len(runtime.life_store.tries("logs")) == 2
        made = next(row for row in runtime.life_store.profile()["projects"] if row["id"] == "no-such")
        assert made["program"]["code"] == "step(3)" and made["intent"] == "step 3 done"
        assert [call["x"] for call in calls] == [1, 2, 3]
        await manager.close()

    asyncio.run(scenario())
