"""A ladder item whose how is a program: the reflex layer runs it when it picks the item, and its end is the
item's try (positioning plan B: the Agent's ledger is the Body's work queue)."""
from minebot.app import commit_next
import asyncio

import pytest

from minebot.app.life_profile import LifeProfileError, normalize_project, register_life_tools
from minebot.app.reflex_tools import ReflexManager
from tests.unit.test_body_program_manager import _program_runtime, _programs, _until

WOOD = {"id": "wood", "intent": "at least 4 oak_log in the inventory", "status": "active", "standing": True,
        "program": {"code": "r = step(1)\nreport(got=r.reason)", "timeout_s": 60}}


def _manager(runtime):
    manager = ReflexManager(runtime)
    manager.bind_loop(asyncio.get_running_loop())
    return manager


def _ends(runtime, item):
    return runtime.life_store.project_results(item)


@pytest.mark.parametrize("count", [0, 4])
def test_zero_step_item_settles_on_its_measure_without_inventing_a_failed_operation(tmp_path, count):
    async def scenario():
        runtime, _, calls, _ = _program_runtime(tmp_path)
        runtime.last_known_body_state = {"inventory_counts": {"oak_log": count}, "inventory_complete": True}
        item = {**WOOD, "measure": {"count": "oak_log", "target": 4}, "program": {"code": "report('done')"}}
        runtime.life_store.update_project("upsert", item, expected_revision=0, reason="t")
        manager = _manager(runtime)
        try:
            for attempt in range(1 if count == 4 else 2):
                assert manager.start_project(item) is not None
                assert await _until(lambda: len(_ends(runtime, "wood")) == attempt + 1)
                record = runtime.work_records.terminal(_ends(runtime, "wood")[-1]["work_record_id"])
                assert not calls and record.dispatch_at is None and record.execution_result == "completed"
                assert record.proof is not None and record.proof.sampled_at > record.choice_at
                if count == 4:
                    assert (record.result, record.verdict, record.failure) == ("completed", "proven", None)
                else:
                    assert (record.result, record.verdict) == ("not_completed", "false")
                    assert record.failure.reason == "goal_does_not_hold"
                    assert record.failure.deciding_facts["gap"] == 4
                    assert not record.unchanged_failure
                    assert _ends(runtime, "wood")[-1]["outcome"] == "not_completed"
        finally:
            await manager.close()

    asyncio.run(scenario())


def test_the_reflex_layer_runs_an_items_program_and_its_end_is_the_items_try(tmp_path):
    async def scenario():
        runtime, facts, calls, _ = _program_runtime(tmp_path)
        item = {**WOOD, "measure": {"count": "oak_log", "target": 4}}
        runtime.life_store.update_project("upsert", item, expected_revision=0, reason="t")
        run_tool = runtime.run_tool

        async def gather(*args, **kwargs):
            result = await run_tool(*args, **kwargs)
            runtime.last_known_body_state = {"inventory_counts": {"oak_log": 4}, "inventory_complete": True}
            return result

        runtime.run_tool = gather
        manager = _manager(runtime)
        assert manager.start_project(item) is not None
        assert await _until(lambda: len(_ends(runtime, "wood")) == 1)
        [row] = _ends(runtime, "wood")
        assert row["outcome"] == "completed"
        assert "got" in str(row["program"]["reports"]) and row["program"]["status"] == "completed"
        assert [(call["x"], call["holder"]) for call in calls] == [(1, "life")]
        # Not a fact of the Agent's program slot: the item's end is said as the item's.
        assert _programs(facts) == []
        assert runtime.body_control.snapshot().holder == "none"
        assert manager.unfinished_programs() == []
        # Standing: it stays on the ladder for the next time it fits.
        assert next(item for item in runtime.life_store.profile()["projects"] if item["id"] == "wood")
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("fresh", [False, True])
def test_measured_ladder_goal_cites_its_block_read(tmp_path, fresh):
    from time import time

    from minebot.app.body_loop import BodyLoop
    from minebot.contract import PerceptionResult

    async def scenario():
        runtime, _, _, _ = _program_runtime(tmp_path)
        runtime.last_known_body_state["dimension"] = "minecraft:overworld"
        runtime.body_loop = BodyLoop(runtime)
        old = (time() - 5) * 1000

        def perceive(scope, params):
            assert scope == "blockCells"
            return PerceptionResult("Bot", scope, "perception", True, True, {
                "snapshot_id": "box-snapshot", "sampled_at_ms": time() * 1000 if fresh else old,
                "cells": [{"x": x, "y": y, "z": z, "type": "minecraft:oak_log", "state": "SOLID"}
                          for x, y, z in params["cells"]],
            })

        runtime.body.perceive = perceive
        item = {**WOOD, "measure": {"count": "oak_log", "target": 1, "box": [[0, 63, 0], [0, 63, 0]]}}
        runtime.life_store.update_project("upsert", item, expected_revision=0, reason="measure the box")
        manager = _manager(runtime)
        activity_id = manager.start_project(item)
        assert activity_id is not None
        assert await _until(lambda: _ends(runtime, "wood"))
        [row] = _ends(runtime, "wood")
        assert row["goal_result"] == ("completed" if fresh else "not_completed"), (row, runtime.trace.events)
        terminal = runtime.work_records.terminal(row["work_record_id"])
        if fresh:
            assert terminal.proof.source == "block_state" and terminal.proof.snapshot_id == "box-snapshot"
        else:
            assert terminal.proof is None
        await manager.close()

    asyncio.run(scenario())


def test_a_failing_item_program_is_a_blocked_try_that_wakes_the_agent(tmp_path):
    async def scenario():
        runtime, facts, _calls, _ = _program_runtime(tmp_path)
        item = {**WOOD, "program": {"code": "report('looking')\nmin([])"}}
        runtime.life_store.update_project("upsert", item, expected_revision=0, reason="t")
        manager = _manager(runtime)
        assert manager.start_project(item) is not None
        assert await _until(lambda: len(_ends(runtime, "wood")) == 1)
        [row] = _ends(runtime, "wood")
        assert row["outcome"] == "blocked" and row["program"]["status"] == "failed"
        [fact] = [fact for fact in facts if fact.get("kind") == "life_project"]
        assert fact["wake"] is True and fact["facts"]["program"]["reports"][0]["said"] == "looking"
        await manager.close()

    asyncio.run(scenario())


def test_runtime_invalid_arguments_are_a_failed_attempt_not_a_permanent_lockout(tmp_path):
    async def scenario():
        runtime, _facts, _calls, _ = _program_runtime(tmp_path)
        item = {**WOOD, "program": {"code": "step(x=facts.surface)"}}
        runtime.life_store.update_project("upsert", item, expected_revision=0, reason="t")
        manager = _manager(runtime)
        assert manager.start_project(item) is not None
        assert await _until(lambda: len(_ends(runtime, "wood")) == 1)
        [row] = _ends(runtime, "wood")
        assert row["outcome"] == "blocked"
        assert row.get("invalid_program") is not True
        assert row["program"]["status"] == "failed"
        await manager.close()

    asyncio.run(scenario())


def test_the_agents_program_takes_the_body_from_an_item_program(tmp_path):
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates=gates)
        runtime.life_store.update_project("upsert", WOOD, expected_revision=0, reason="t")
        manager = _manager(runtime)

        async def take(_tool_call_id):
            taken = await manager.yield_to_agent_call("agent_call_arrived")
            await runtime.cancel_active_execution_with_facts(
                "agent_call_arrived", claim_id=runtime.body_control.snapshot().claim_id)
            return taken

        runtime._take_body_for_agent = take
        assert manager.start_project(WOOD) is not None
        assert await _until(lambda: [call["x"] for call in calls] == [1])
        manager.agent_program("step(2)", "step two made")
        assert await _until(lambda: len(_programs(facts)) == 1)
        assert _programs(facts)[0]["execution_result"] == "completed"
        assert await _until(lambda: [call['x'] for call in calls] == [1, 2, 1])
        assert not _ends(runtime, 'wood') and runtime.body_control.snapshot().holder == 'life'
        gates[1].set()
        await manager.close()

    asyncio.run(scenario())


def test_an_item_written_with_work_is_refused_and_a_program_is_its_how(tmp_path):
    # A program is the only how the Body runs: an item written with the old work tree is refused at the write.
    runtime, _facts, _calls, _ = _program_runtime(tmp_path)
    work = {"kind": "call", "intent": "step 1 done", "tool": "step", "arguments": {"x": 1}}
    with pytest.raises(LifeProfileError, match="not a how any more"):
        runtime.life_store.update_project("upsert", {**WOOD, "work": work}, expected_revision=0, reason="t")
    with pytest.raises(LifeProfileError, match="program"):
        normalize_project({**WOOD, "program": {"code": ""}}, {})
    assert normalize_project(WOOD, {})["program"] == WOOD["program"]


def test_an_item_program_is_checked_against_the_bodys_functions_when_written(tmp_path):
    runtime, _facts, _calls, _ = _program_runtime(tmp_path)
    register_life_tools(runtime.registry, runtime.life_store)
    tool = runtime.registry.get("update_life_project")
    bad = {**WOOD, "program": {"code": "no_such_function(1)"}}
    result = tool.callable({"operation": "upsert", "project": bad, "expected_revision": 0, "reason": "t"})
    payload = result.to_payload() if hasattr(result, "to_payload") else result
    assert payload["success"] is False and "program line 1" in str(payload)
    good = tool.callable({"operation": "upsert", "project": WOOD, "expected_revision": 0, "reason": "t"})
    good = good.to_payload() if hasattr(good, "to_payload") else good
    assert good["success"] is True



@pytest.mark.parametrize("route,item", [("sdk", False), ("responses", True)])
def test_live_context_projects_the_program_record_while_waiting(tmp_path, route, item):
    from types import SimpleNamespace

    async def scenario():
        runtime, facts, _, _ = _program_runtime(tmp_path, route=route, script={
            1: [{"success": False, "reason": "target_not_found"}],
            2: [{"success": False, "reason": "already_empty"}],
        })
        manager = runtime.reflex_manager = _manager(runtime)
        code = "step(1)\nreport('nothing nearby')\nstep(2)\nreport('nothing to clear')\nwait(70, meanwhile='hold')"
        if item:
            project = {**WOOD, "program": {"code": code}}
            runtime.life_store.update_project("upsert", project, expected_revision=0, reason="t")
            assert manager.start_project(project) is not None
        else:
            assert manager.agent_program(code, "food made")["success"]
        assert await _until(lambda: any("in wait" in line for line in manager.program_status()))
        if route == "sdk":
            context, _ = await runtime._live_context_item(SimpleNamespace(instruction_preamble=""))
        else:
            context = await runtime._responses_context()
        line = next(line for line in context.splitlines() if line.startswith("BODY NOW:"))
        assert len(line) <= 600
        assert "Body control:" in line
        assert "line 5" in line and "waiting on wait" in line and "observation" in line
        assert ("a ladder item" in line) == item
        assert ("food made" in line) != item
        assert facts == []
        await manager.close()
        assert manager.program_status() == []

    asyncio.run(scenario())


def test_live_body_context_replaces_one_trailing_slot_without_changing_prefix(tmp_path):
    from types import SimpleNamespace

    from minebot.app.work_record import Execution, GoalCondition

    async def scenario():
        runtime, _, _, _ = _program_runtime(tmp_path, route="sdk")
        manager = runtime.reflex_manager = _manager(runtime)
        commit_next.take(runtime.body_control, "p", holder="agent_plan", role="agent_now")
        runtime.work_records.start("p", GoalCondition("hunt"), "agent_program", "program admitted",
                                   execution=Execution("looking for food", "p1", 1))
        runtime._begin_proprioception_turn()
        history = [{"role": "user", "content": "Find food."}]
        data = SimpleNamespace(context=SimpleNamespace(instruction_preamble="state"),
                               model_data=SimpleNamespace(input=history, instructions="fixed"))
        before = await runtime._bounded_model_input(data)
        assert "looking for food, line 1, program_id p1" in before.input[-1]["content"]
        runtime._begin_proprioception_turn()
        runtime.body_control.settle(claim_id="p")
        commit_next.take(runtime.body_control, "rescue", holder="threat")
        runtime._observe_body_place({"dimension": "overworld", "pos": (1, 70, 1)})
        runtime._observe_body_place({"dimension": "the_nether", "pos": (2, 60, 3)})
        runtime.work_records.control("protection", "move away")
        after = await runtime._bounded_model_input(data)
        assert before.instructions == after.instructions == "fixed"
        assert before.input[:-1] == after.input[:-1] == history
        assert len(after.input) == len(history) + 1
        assert sum("BODY NOW:" in item["content"] for item in after.input) == 1
        line = after.input[-1]["content"].splitlines()[-1]
        assert len(line) <= 600 and line.startswith("BODY NOW: Body control: protection")
        assert "Control changed" in line and "changed dimension from overworld to the_nether" in line
        assert "looking for food" not in line and "move away" in line
        await manager.close()

    asyncio.run(scenario())



def test_an_old_save_takes_its_skill_template_program_and_leaves_other_trees_unoffered(tmp_path):
    """A life profile saved before programs holds items whose how is a work tree. On load a floor item
    whose id is a template of one of its Skills takes that template's program and keeps the Agent's other fields;
    any other tree-only item stays on the ladder but is not offered, saying it must be rewritten."""
    import json

    from minebot.app import ledger
    from minebot.app import reflex_question as rq
    from minebot.app.life_profile import LifeStore, project_from_template
    from minebot.app.runtime_state import RuntimeScope

    scope = RuntimeScope("s", "w", "OldBot")
    store = LifeStore(tmp_path, scope)
    store.update_project("upsert", dict(WOOD), expected_revision=0, reason="t")
    tree = {"kind": "call", "tool": "collect_resource", "intent": "logs", "arguments": {"item": "logs", "count": 8}}
    saved = json.loads(store.path.read_text(encoding="utf-8"))
    saved["profile"]["projects"] = [
        {"id": "stone-kit", "owner": "body", "status": "active", "intent": "a stone kit, in my words",
         "skills": ["first-days"], "when": "it is daytime", "work": tree},
        {"id": "fort", "status": "active", "intent": "a fort stands by the river", "work": tree},
    ]
    store.path.write_text(json.dumps(saved), encoding="utf-8")

    projects = {item["id"]: item for item in LifeStore(tmp_path, scope).profile()["projects"]}
    catalog = project_from_template({"id": "stone-kit", "template": "first-days/stone-kit"})
    kit = projects["stone-kit"]
    assert kit["program"] == catalog["program"] and "work" not in kit
    assert (kit["intent"], kit["when"], kit["owner"]) == ("a stone kit, in my words", "it is daytime", "body")
    fort = projects["fort"]
    assert "program" not in fort and fort["work"] == tree
    facts = {"position": [0.5, 64.0, 0.5], "dimension": "minecraft:overworld", "time": 1000, "health": 20.0,
             "food": 20, "inventory": {}}
    profile = {"projects": list(projects.values())}
    needs = {need["id"]: need for need in ledger.needs_view(facts, profile)}
    assert needs["fort"]["state"]["workable"] is False
    assert needs["fort"]["state"]["not_workable_because"] == ledger.OLD_FORM
    assert "need_fort" not in rq.ladder_options(facts, profile)


def test_a_free_wait_is_said_on_the_suspended_line():
    """wait() lends the Body out by default; the Agent still reads what its program waits on."""
    from types import SimpleNamespace

    async def scenario():
        runtime, _facts, _, _ = _program_runtime(tmp_path_free, route="sdk", script={})
        manager = runtime.reflex_manager = _manager(runtime)
        assert manager.agent_program("step(1)\nwait(70)", "food made")["success"]
        assert await _until(lambda: any("in wait" in line for line in manager.program_status()))
        context, _ = await runtime._live_context_item(SimpleNamespace(instruction_preamble=""))
        await manager.close()
        return context

    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as folder:
        tmp_path_free = Path(folder)
        context = asyncio.run(scenario())
    suspended = next(line for line in context.splitlines() if line.startswith("Suspended:"))
    assert "waiting on wait (deadline)" in suspended and "s left), line 2" in suspended
