"""What the Agent reads of a program parked in a long wait, and how its own wait() stands beside Decision."""
import asyncio

from minebot.app import fact_view, reflex_question as rq, wake_channel
from minebot.app.reflex_tools import ReflexManager
from tests.unit.test_body_program_manager import _program_runtime
from tests.unit.test_reflex_tools import _until

PARKED = "step(1)\nuntil(lambda: facts.time < 12000, timeout=600, meanwhile='free')\nstep(2)"


def _manager(runtime):
    manager = runtime.reflex_manager = ReflexManager(runtime)
    manager.bind_loop(asyncio.get_running_loop())
    return manager


def test_review_wakes_the_wait_with_both_the_missing_gain_and_its_local_evidence(tmp_path):
    from minebot.app.body_program import ProgramRun, StepRecord

    async def scenario():
        gate = asyncio.Event()
        runtime, _, _, _ = _program_runtime(tmp_path, gates={1: gate}, route="sdk")
        manager = _manager(runtime)
        try:
            manager.agent_program("step(1)", "gather supplies")
            runtime.agent_thinking = True
            waiting = asyncio.create_task(manager.agent_wait(30))
            assert await _until(manager.agent_waiting)
            prior = ProgramRun("p", "", "gather supplies")
            prior.steps = [
                StepRecord("mine_block_collect", False, "drop_not_recovered", 26, 13.9,
                           {"mining_observation": " (obsidian seen at break, lava below)"},
                           dimension="minecraft:overworld", inventory_delta={}),
                StepRecord("equip_item", True, "already_equipped", 25, .7,
                           dimension="minecraft:overworld", inventory_delta={})]
            recent = prior.recent_work(tool="mine_block_collect", line=26)
            record = {"tool": "mine_block_collect", "supervision_context": {"recent_work": recent}}
            runtime.body_loop._agent_call_called(record)
            runtime.body_loop._agent_call_called(record)
            answer = await asyncio.wait_for(waiting, 3)
            assert answer["reason"] == "result_arrived"
            text = " ".join(answer["metrics"]["results"])
            assert text.count("decision_called_agent") == 1
            assert "drop_not_recovered" in text and "lava below" in text
            assert "none" in text and "continues" in text
            assert not record.get("cancel_requested") and not gate.is_set()
        finally:
            gate.set()
            runtime.agent_thinking = False
            await manager.close()
    asyncio.run(scenario())


def test_the_queued_receipt_says_the_one_ahead_waits_suspended_and_how_long(tmp_path):
    from types import SimpleNamespace

    async def scenario():
        runtime, _, _, _ = _program_runtime(tmp_path, route="sdk")
        facts = runtime.body.get_reflex_facts
        runtime.body.get_reflex_facts = lambda: {**facts(), "time": 13000}
        manager = _manager(runtime)
        first = manager.agent_program(PARKED, "the Body slept and wakes on a day")["metrics"]["program_id"]
        assert await _until(lambda: runtime.work_records.suspended)
        queued = manager.agent_program("step(3)", "chop wood")
        said = queued["nextSuggestion"]
        # Not only the intent of the one ahead, whose goal may already hold: where it stands now.
        assert said.startswith(f"Queued behind {first} (the Body slept and wakes on a day), not running yet.")
        assert f"{first} is suspended in a free wait" in said and "until(" in said and "s left)" in said
        assert "facts.time < 12000" in said
        [ahead, behind] = manager.program_status()
        assert ahead.startswith(first) and "suspended in a free wait" in ahead and "s left)" in ahead
        assert behind.startswith(queued["metrics"]["program_id"]) and f"behind {first}" in behind
        context, _ = await runtime._live_context_item(SimpleNamespace(instruction_preamble=""))
        lines = context.splitlines()
        suspended = next(line for line in lines if line.startswith("Suspended:"))
        assert "waiting on" in suspended and "s left)" in suspended
        queue = next(line for line in lines if line.startswith("Queued:"))
        assert queued["metrics"]["program_id"] in queue and f"behind {first}" in queue
        await manager.close()

    asyncio.run(scenario())


def test_a_wait_beside_only_a_parked_program_answers_at_once_when_nothing_is_workable(tmp_path):
    async def scenario():
        runtime, _, _, _ = _program_runtime(tmp_path, route="sdk")
        facts = runtime.body.get_reflex_facts
        runtime.body.get_reflex_facts = lambda: {**facts(), "time": 13000}
        manager = _manager(runtime)
        program = manager.agent_program(PARKED, "wake on a day")["metrics"]["program_id"]
        assert await _until(lambda: runtime.work_records.suspended)
        assert runtime.work_now() == fact_view.FREE_WAIT
        answer = await asyncio.wait_for(manager.agent_wait(300), 2)
        assert answer["reason"] == "nothing_workable"
        assert program in answer["metrics"]["answer"] and "s left)" in answer["metrics"]["answer"]
        # Something else works the Body meanwhile: the parked wait is worth waiting on.
        runtime.work_now = lambda: fact_view.WORKING
        held = asyncio.ensure_future(manager.agent_wait(0.6))
        await asyncio.sleep(0.3)
        assert not held.done()
        assert (await asyncio.wait_for(held, 3))["reason"] == "no_news"
        await manager.close()

    asyncio.run(scenario())


def test_repeating_wait_on_the_same_parked_work_listens_for_news(tmp_path):
    from tests.unit.test_agent_wait import _queue

    async def scenario():
        runtime, delivered, _, _ = _program_runtime(tmp_path, route="sdk")
        _queue(runtime, delivered)
        facts = runtime.body.get_reflex_facts
        runtime.body.get_reflex_facts = lambda: {**facts(), "time": 13000}
        manager = _manager(runtime)
        try:
            manager.agent_program(PARKED, "wake on a day")
            assert await _until(lambda: runtime.work_records.suspended)
            # Frames publish the same idle opening before or after the manager
            # observes the suspended program. It still gets one turn.
            runtime.agent_thinking = True
            runtime.post_wake(wake_channel.event(None, wake_channel.NOTHING_WORKABLE, "No work."))
            assert (await manager.agent_wait(30))["reason"] == "nothing_workable"
            runtime.post_wake(wake_channel.event(None, wake_channel.NOTHING_WORKABLE, "No work."))
            again = asyncio.create_task(manager.agent_wait(30))
            await asyncio.sleep(.1)
            assert not again.done()
            runtime.post_wake(wake_channel.event(None, wake_channel.DECISION_CALLED, "A new threat."))
            result = await asyncio.wait_for(again, 2)
            assert result["reason"] == "result_arrived"
            assert "A new threat." in " ".join(result["metrics"]["results"])
            assert "No work." in " ".join(result["metrics"]["results"])
            assert (await manager.agent_wait(.05))["reason"] == "no_news"
            runtime.body.get_reflex_facts = lambda: {**facts(), "time": 5000}
            manager.poke_waits()
            assert (await asyncio.wait_for(manager.agent_wait(30), 4))["reason"] == "result_arrived"
        finally:
            await manager.close()
    asyncio.run(scenario())


def test_an_agent_in_its_wait_is_not_planning_and_decision_can_call_it(tmp_path):
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, _, _, _ = _program_runtime(tmp_path, gates=gates, route="sdk")
        manager = _manager(runtime)
        manager.agent_program("step(1)", "a long step")
        runtime.agent_thinking = True
        profile = {"projects": []}
        frame = {"facts": {"health": 20.0, "food": 20, "life_profile": profile}}
        thinking = runtime.body_loop._frame(frame)["facts"]
        assert thinking["agent_thinking"] is True
        assert "call_agent" not in rq.idle_options({**thinking, "life_profile": profile})
        waiting = asyncio.ensure_future(manager.agent_wait(30))
        await asyncio.sleep(0.3)
        facts = runtime.body_loop._frame(frame)["facts"]
        assert facts["agent_thinking"] is False and facts["agent_thinking_s"] is None
        assert "call_agent" in rq.idle_options({**facts, "life_profile": profile})
        # Decision's call reaches the Agent through the wait it sits in.
        runtime.post_wake(wake_channel.event(None, wake_channel.DECISION_CALLED, "Decision chose to call you."))
        answer = await asyncio.wait_for(waiting, 3)
        assert answer["reason"] == "result_arrived"
        assert "Decision chose to call you." in " ".join(answer["metrics"]["results"])
        gates[1].set()
        runtime.agent_thinking = False
        await manager.close()

    asyncio.run(scenario())
