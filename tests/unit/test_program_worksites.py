"""Follow an actual workstation across placement, loading, waiting and collection."""
import asyncio

import pytest

from minebot.app import body_program as bp
from minebot.app.body_capability_tools import _place_here_tool
from minebot.app.runner import _model_tool_payload
from minebot.body import BlockWork, FurnaceTransactions
from tests.unit.test_body_program import _run, FakeHost, FUNCTIONS
from tests.unit.test_body_program_manager import _program_runtime, _programs, _until
from tests.unit.test_furnace_load_and_leave import _loaded_body, FURNACE, slot
from tests.unit.test_handover_one_form import _manager
from tests.unit.test_mine_groups_and_own_cell import World, cell_1x1


def shown(tool, raw, projector=None):
    return bp.Result.from_payload(tool, _model_tool_payload(
        tool, raw.to_payload(), trace_ref="station", projector=projector))


def test_place_here_returns_the_confirmed_cell_even_with_large_site_diagnostics():
    world = World(cell_1x1(), bag={"crafting_table": 1})
    tool = _place_here_tool(BlockWork(world))
    raw = tool.callable({"block_type": "crafting_table"})
    r = shown(tool.name, raw, tool.projector)
    assert r.ok and r.position == raw.metrics["place_here"]["chosen_target"] == [1, 64, 0]
    assert r.report()["position"] == r.position
    assert "candidates" not in str(r.report())
    assert bp.Result(False, tool="place_here", got={"target": [1, 2, 3]}).position is None


def test_load_receipt_distinguishes_estimate_from_actual_pickup():
    furnace = FurnaceTransactions(_loaded_body([slot(0), slot(1), slot(2)]))
    load = shown("smelt_item", furnace.smelt_once(
        FURNACE, input_item="minecraft:raw_iron", input_count=16, fuel_item="minecraft:coal", fuel_count=2,
        output_item="minecraft:iron_ingot", output_count=16, leave=True))
    assert load.position == list(FURNACE)
    row = load.report()
    assert row["furnace_pos"] == load.position and row["seconds_to_finish"] == 160
    assert row["furnace_after"]["input"]["count"] == 16
    assert "moved_count" not in row and "executed" not in row
    furnace = FurnaceTransactions(_loaded_body([slot(0, "minecraft:raw_iron", 3),
        slot(1, "minecraft:coal", 1), slot(2, "minecraft:iron_ingot", 1)]))
    take = shown("clear_furnace", furnace.clear_furnace(tuple(load.position), take="output"))
    assert take.position == load.position and take.report()["moved_count"] == 1
    assert take.report()["furnace_after"]["input"]["count"] == 3
    not_yet = shown("clear_furnace", furnace.clear_furnace(FURNACE, take="output"))
    assert not not_yet.ok and not_yet.report()["furnace_after"]["output"] is None


def test_failed_pickup_reports_observed_changes_without_booking_an_unverified_count():
    from minebot.app.body_capability_tools import _clear_furnace_tool
    from tests.unit.test_furnace_runtime import FakeFurnaceBody, perception

    body = FakeFurnaceBody(
        perception("container", [slot(0), slot(1), slot(2, "minecraft:iron_ingot", 2)]),
        perception("inventory", [slot(0, "minecraft:iron_ingot", 10)]),
        terminal_count=2, applied_count=1, mutable=True,
    )
    furnace = FurnaceTransactions(body)
    tool = _clear_furnace_tool(furnace)
    raw = furnace.clear_furnace((1, 59, 0), take="output")
    result = shown(tool.name, raw, tool.projector)
    assert not result.ok
    row = result.report()
    assert row["moved_count"] == 0
    check = row["transfer_check"]
    assert check["count"] == 2
    assert check["bot_before"]["count"] == 10 and check["bot_after"]["count"] == 11


def test_readiness_is_for_the_requested_furnace_only():
    code = "report(facts.furnace_ready([1,59,0]))"
    assert not bp.preflight_program(code, FUNCTIONS)
    ready = {"pos": [1, 59, 0], "ready_in_s": 0, "done_by_now": 3}
    for rows, expected in [([ready], True), ([dict(ready, done_by_now=0)], False),
                           ([dict(ready, ready_in_s=9), dict(ready, pos=[2, 59, 0])], False)]:
        run, _, _ = _run(code, FakeHost(facts={"known_furnaces": rows}))
        assert run.reports[0]["said"] is expected
    with pytest.raises(bp.FactUnknown):
        bp.Facts({"known_furnaces": []}).furnace_ready([1, 59, 0])


def test_persona_batch_example_waits_through_unknown_and_unfinished_then_takes_once():
    from minebot.brain.persona import MINEBOT_SYSTEM_PROMPT
    from tests.unit.test_body_program import ClockHost, Registry, _tool

    class Batch(ClockHost):
        async def register_wait(self, line, wait, check, every):
            assert wait["meanwhile"] == "free"
            assert wait["deadline"] - self.now() == 170
            for elapsed, records in (
                (0, []),
                (20, [{"pos": [1, 59, 0], "done_by_now": 2, "ready_in_s": 140}]),
                (160, [{"pos": [1, 59, 0], "done_by_now": 16, "ready_in_s": 0}]),
            ):
                self.clock = 1000 + elapsed
                self.state["known_furnaces"] = records
                if await check():
                    return True
            return False

    functions = bp.program_functions(Registry(_tool("smelt_item", {}),
                                             _tool("clear_furnace", {"pos": {"type": "array"}})))
    load = bp.Result(True, "loaded", got={"furnace_pos": [1, 59, 0], "seconds_to_finish": 160},
                     tool="smelt_item")
    host = Batch({"smelt_item": [load]})
    example = next(part for part in MINEBOT_SYSTEM_PROMPT.split("`") if part.startswith("if until(lambda: facts.furnace_ready"))
    code = "r = smelt_item()\np = r.position\n" + example
    program = bp.parse_program(code, functions)
    record = bp.ProgramRun("batch", code, "take batch", 300)
    asyncio.run(bp.Interpreter(program, record, host, functions, emit=lambda *a, **kw: None).run())
    assert host.now() == 1160
    assert [(tool, args.get("pos"), line) for tool, args, line in host.steps] == [
        ("smelt_item", None, 1), ("clear_furnace", [1, 59, 0], 3)]


def test_open_sky_has_the_same_meaning_as_the_ladder_test():
    for sky, expected in [("open", True), ("blocked", False), ("none", False), ("unknown", None)]:
        view = {"surface": {"sky": sky}}
        assert bp.program_facts(view)["open_sky"] is expected
        assert asyncio.run(bp.check_goal("facts.open_sky", view))[0] is expected


@pytest.mark.parametrize("code,goal,expected", [
    ("step(1)", None, [1]),
    ("step(0)\nreturn step(1)", None, [0, 1]),
    ("step(0)\nreturn step(1)", "facts.health == 20", [0, 1, 3]),
    ("step(1)\nstep(2)", None, [1, 2, 3]),
    ("step(0)\nreport(step(1))", None, [0, 1, 3]),
])
def test_dependent_queue_respects_failed_attempt_and_explicit_return(tmp_path, code, goal, expected):
    async def scenario():
        gate = asyncio.Event()
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates={1: gate}, script={
            1: [{"success": False, "reason": "vertical_liquid_hazard"}]})
        manager = _manager(runtime)
        try:
            assert manager.agent_program(code, "reach the surface", goal=goal)["success"]
            assert await _until(lambda: any(call["x"] == 1 for call in calls))
            assert manager.agent_program("step(3)", "build on the surface")["reason"] == "queued"
            gate.set()
            assert await _until(lambda: _programs(facts))
            first = _programs(facts)[0]
            if goal:
                assert first["goal_verdict"] == "proven"
            if 3 in expected:
                assert await _until(lambda: len(_programs(facts)) == 2)
            else:
                assert first["goal_result"] == "not_completed"
                assert first["goal_reason"] == "vertical_liquid_hazard"
                assert first["continuation"]["kind"] == "release"
                assert first["dropped_programs"]
            assert [c["x"] for c in calls] == expected
        finally:
            await manager.close()
    asyncio.run(scenario())


def test_list_sort_reuses_program_keys_in_place_and_respects_budget():
    run, _, _ = _run("""
animals = [{'distance': 5}, {'distance': 2}, {}]
alias = animals
report(animals.sort(key=lambda a: a.get('distance', 999)))
report(alias)
def distance(a):
    return a.get('distance', 999)
animals.sort(key=distance, reverse=True)
report(animals)
""")
    assert run.status == bp.ProgramStatus.COMPLETED, run.end_reason
    assert run.reports[0]["said"] is None
    assert run.reports[1]["said"] == [{"distance": 2}, {"distance": 5}, {}]
    assert run.reports[2]["said"] == [{}, {"distance": 5}, {"distance": 2}]
    limited, _, _ = _run("a = [3,2,1]\na.sort(key=lambda x:x)", max_loops=2)
    assert limited.status == bp.ProgramStatus.BUDGET


def test_wait_follows_ladder_work_without_claiming_the_agent_slot(tmp_path):
    from tests.unit.test_item_programs import WOOD

    async def scenario():
        gate = asyncio.Event()
        runtime, _, calls, _ = _program_runtime(tmp_path, gates={1: gate})
        runtime.life_store.update_project("upsert", WOOD, expected_revision=0, reason="test")
        manager = _manager(runtime)
        try:
            manager.start_project(WOOD)
            assert await _until(lambda: calls)
            assert not manager.unfinished_programs()
            assert (await manager.agent_wait(0))["reason"] == "no_news"
            runtime.calls_in_response = lambda: 2
            assert (await asyncio.wait_for(manager.agent_wait(60), 1))["reason"] == "no_news"
            runtime.calls_in_response = lambda: 1
            wait = asyncio.create_task(manager.agent_wait(60))
            assert await _until(manager.agent_waiting)
            runtime.user_inputs_heard = 1
            manager.poke_waits()
            assert (await asyncio.wait_for(wait, 1))["reason"] == "no_news"
            wait = asyncio.create_task(manager.agent_wait(60))
            assert await _until(manager.agent_waiting)
            gate.set()
            end = await asyncio.wait_for(wait, 2)
            assert end["reason"] == "result_arrived" and "wood" in str(end["metrics"])
            assert "got" in str(end["metrics"]) and "done" in str(end["metrics"])
            assert (await manager.agent_wait(0))["reason"] == "no_program_running"
        finally:
            gate.set()
            await manager.close()
    asyncio.run(scenario())


@pytest.mark.parametrize("dimension,expected", [("minecraft:overworld", [[-48, 9, 76]]), ("nether", None)])
def test_missing_furnace_shows_remembered_sites_in_this_world_without_moving(tmp_path, dimension, expected):
    from minebot.app.fact_view import FactRecords
    from minebot.app.phase1_runtime import _smelt_tool

    async def scenario():
        runtime, facts, calls, _ = _program_runtime(tmp_path, script={None: [
            dict(success=False, reason="furnace_not_found", summary={"search_radius": 8})]})
        runtime.registry.register(_smelt_tool(None, None))
        runtime.last_known_body_state.update(dimension="minecraft:overworld")
        FactRecords.of(runtime).latest_view = {
            "dimension": dimension, "known_furnaces": [{"pos": [-48, 9, 76]}]}
        manager = _manager(runtime)
        try:
            assert manager.agent_program("report(smelt_item('raw_iron', 4))", "load")["success"]
            assert await _until(lambda: _programs(facts))
            row = _programs(facts)[0]["program"]["reports"][0]["said"]
            assert not row["ok"] and row["search_radius"] == 8
            assert row.get("remembered_positions") == expected and "furnace_pos" not in row
            assert len(calls) == 1
        finally:
            await manager.close()
    asyncio.run(scenario())


def test_multi_furnace_output_keeps_total_and_distinguishes_preview_from_actual_collection():
    from minebot.app.body_capability_tools import _clear_furnace_tool, ToolResult

    tool = _clear_furnace_tool(None)
    rows = [{"furnace_pos": [x, 65, 1], "moved_count": 2, "reason": "completed",
             "took": [{"item": "iron_ingot", "count": 2}]} for x in range(6)]
    r = shown(tool.name, ToolResult(True, "completed", False, metrics={"furnaces": rows, "moved_count": 12}),
              tool.projector)
    row = r.report()
    assert row["furnaces"] == rows[:4] and row["truncated"] and row["furnace_count"] == 6
    assert row["moved_count"] == 12 and r.position is None


def test_worksite_results_are_discoverable_without_extra_help_calls():
    from minebot.brain.registry import ToolRegistry
    from minebot.app.body_capability_tools import _clear_furnace_tool
    from minebot.app.phase1_runtime import _smelt_tool, _mine_collect_tool

    registry = ToolRegistry()
    for tool in (_smelt_tool(None, None), _place_here_tool(None), _clear_furnace_tool(None),
                 _mine_collect_tool(None, groups=True)):
        registry.register(tool)
    table = bp.function_table(registry)
    assert table.count("r.position") == 2 and "moved_count" in table and "mined_positions" in table
    assert "..." not in table


def test_explicit_action_report_keeps_partial_effects_even_on_failure():
    r = bp.Result(False, "path_blocked", tool="move_to", got={"final_pos": [4, 62, 3], "internal": "skip"},
                  next="approach from another side", changed={"moved": 4, "inventory": {"stone": -1}})
    row = r.report()
    assert not row["ok"] and not row["can_retry"] and row["next"] == r.next
    assert row["changed"] == r.changed and row["final_position"] == [4, 62, 3]
    assert "internal" not in row and "changed" not in bp.Result(True).report()


def test_implicit_end_keeps_auto_selected_site_and_last_failure_advice(tmp_path):
    from minebot.app.phase1_runtime import _smelt_tool

    async def scenario():
        runtime, facts, _, _ = _program_runtime(tmp_path, script={None: [
            dict(success=True, reason="loaded", summary={"furnace_pos": [10, 63, 4]}),
            dict(success=False, reason="fuel_not_found", nextSuggestion="choose a carried fuel")]})
        runtime.registry.register(_smelt_tool(None, None))
        manager = _manager(runtime)
        try:
            assert manager.agent_program("smelt_item('raw_iron', 4)\nsmelt_item('raw_gold', 2)", "load")["success"]
            assert await _until(lambda: _programs(facts))
            program = _programs(facts)[0]["program"]
            first, second = program["steps"]
            assert first["worksite"] == [10, 63, 4] and "worksite" not in second
            assert second["next"] == "choose a carried fuel"
            assert "reports" not in program
        finally:
            await manager.close()
    asyncio.run(scenario())
