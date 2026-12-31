"""Regression cases, without models or live worlds."""
import asyncio
from types import SimpleNamespace as NS

from minebot.app import body_program as bp, guards, ledger
from minebot.app.phase1_runtime import _move_to_tool
from tests.unit.test_body_program import FakeHost, Registry, _run
from tests.unit.test_continuity import make_loop
from tests.unit.test_handover_one_form import _manager, _item, _program_runtime, OAK

DIM = "minecraft:overworld"


def test_explicit_search_and_observation_reports_keep_the_result():
    hit = {"pos": [11, 64, 24], "type": "basalt", "distance": 28}
    result = bp.Result.from_payload("search_for_block", dict(
        success=True, reason="block_candidates_found", observationHandle="handle",
        summary={"candidates": [hit] * 96, "truncated": True, "budget_exhausted": False}))
    row = result.report()
    assert row["candidates"][0] == hit and row["returned"] == 96
    assert row["handle"] == "handle" and row["truncated"] and len(row["candidates"]) < 96
    assert len(result.matches) == 96 and "candidates" not in result.compact()
    miss = bp.Result(False, "no_match", tool="search_for_block",
                     got={"candidates": [], "budget_exhausted": True, "coverage": [{"cells_read": 5}]})
    assert miss.report()["coverage"][0]["cells_read"] == 5 and miss.report()["budget_exhausted"]
    data = {"tool": "search_for_block", "value": {"metrics": {"candidates": [hit]}}, "source_complete": False}
    read = bp.Result(True, "tool_observation_read", tool="read_tool_observation", got=data)
    assert read.report()["value"] == data["value"] and not read.report()["source_complete"]
    assert read.report()["tool"] == "read_tool_observation"
    assert read.report()["source_tool"] == "search_for_block"


def test_drop_evidence_reaches_the_next_work_choice_without_extra_lookups():
    from minebot.app.runner import _model_tool_payload
    raw = {"success": False, "reason": "drop_not_recovered", "metrics": {
        "observed_drop": {"item": "obsidian", "pos": [-275.57, -54.40, -438.85]},
        "block_contact": {"below": {"block": "lava", "pos": [-276, -56, -439]}},
        "mined_count": 1, "collected_total": 0}}
    result = bp.Result.from_payload("mine_block_collect", _model_tool_payload(
        "mine_block_collect", raw, trace_ref="lost"))
    result.dimension = DIM
    assert result.report()["observed_drop"] == raw["metrics"]["observed_drop"]
    run, _, _ = _run("dig('stone')", FakeHost(script={"dig": [result]}))
    for view in ("text", "brief"):
        work = run.recent_work()[view]
        assert "obsidian seen at break, lava below" in work and "drop_not_recovered" in work
        assert "burn" not in work


def test_step_feedback_reaches_decision_and_wake_without_cancelling():
    def step(tool, reason, delta=None):
        return bp.Result(delta is not None, reason, tool=tool, dimension=DIM,
                         changed={"inventory": delta} if delta else {})
    run, _, _ = _run("for i in range(2):\n    dig('stone')\n    discard_item('stone', 1)",
                      FakeHost({"dig": [step("dig", "collect_drop_on_hazard"), step("dig", "collected", {"stone": 1})],
                                "discard_item": [step("discard_item", "pickup_drop_on_hazard"),
                                                 step("discard_item", "pickup_drop_on_hazard")]}))
    loop = make_loop()
    ctx = dict(goal="collect stone", intent="collect stone", is_agent_call=True, recent_work=run.recent_work())
    def question(**extra):
        facts = dict(dimension=DIM, position=[0, 64, 0], health=20, food=20, agent_waiting=True)
        facts.update(extra)
        return loop._question("x", NS(name="mine_block_collect"), {"pos": [1, 2, 3]}, {"facts": facts},
                              idle_s=0, purpose="running_frame", supervision_context=ctx)
    request = question()
    work = request["state"]["work"]
    assert "collect_drop_on_hazard" in work and "pickup_drop_on_hazard" in work and "stone +1" in work
    assert "_work" not in request
    assert "collect_drop_on_hazard" not in str(question(stale=True)["state"])
    assert "collect_drop_on_hazard" not in str(question(dimension="minecraft:the_nether")["state"])
    # Even with no nearby danger, the new failure must reach the model once.
    record = dict(call_id="x", supervision_context=ctx)
    def running():
        facts = dict(dimension=DIM, position=[0, 64, 0], health=20, food=20, agent_waiting=True)
        return loop._running_question(record, NS(name="mine_block_collect"), {"pos": [1, 2, 3]},
                                      {"facts": facts}, 0, {"keep_going": "continue", "call_agent": "ask"}, None)
    assert running() == ""
    assert running() == "no_danger"
    wakes = []
    loop.runtime.post_wake = wakes.append
    record = dict(tool="mine_block_collect", supervision_context=ctx)
    loop._agent_call_called(record)
    loop._agent_call_called(record)
    assert len(wakes) == 1 and "pickup_drop_on_hazard" in str(wakes[0]["fact"])
    assert not record.get("cancel_requested")


def test_dry_route_option_is_exposed_to_program_and_reaches_navigation():
    actions = []
    def execute(action):
        actions.append(action)
        return NS(ok=True, accepted=True, complete=True, data={})
    tool = _move_to_tool(None, NS(execute=execute))
    assert "allow_swim" in bp.function_table(Registry(tool))
    for args in [dict(xz=[20, 30], allow_swim=False), dict(pos=[1, 64, 2])]:
        assert tool.callable(dict(args, timeout_s=20)).success
    assert actions[0].params["allow_swim"] is False
    assert actions[1].params.get("allow_swim", True) is True


def test_successful_setup_does_not_consume_review_of_the_failed_attempt(tmp_path):
    from tests.unit.test_body_program_manager import _programs, _until

    async def scenario():
        runtime, facts, _, _ = _program_runtime(tmp_path, script={
            1: [{"success": False, "reason": "drop_not_recovered"}, {"success": True, "reason": "collected"}],
            2: [{"success": True, "reason": "already_equipped"} for _ in range(3)]})
        runtime.last_known_body_state.update(dimension=DIM, inventory={})
        contexts = []
        original = runtime.run_tool

        async def observe(*args, **kwargs):
            contexts.append(kwargs["supervision_context"])
            return await original(*args, **kwargs)

        manager = _manager(runtime)
        runtime.run_tool = observe
        try:
            code = "for i in range(3):\n    step(2)\n    step(1)"
            assert manager.agent_program(code, "collect stone")["success"]
            assert await _until(lambda: _programs(facts))
            assert len(contexts) == 6
            loop = make_loop()

            def ask(index, **overrides):
                record = {"call_id": "x", "supervision_context": contexts[index]}
                body = dict(dimension=DIM, position=[0, 64, 0], health=20, food=20, agent_waiting=True)
                body.update(overrides)
                params = (record, NS(name="step"), {}, {"facts": body}, 0,
                          {"keep_going": "continue", "call_agent": "ask"}, None)
                first = loop._running_question(*params)
                assert loop._running_question(*params) == "no_danger"
                return first

            work = contexts[3]["recent_work"]
            assert not work["last_failed"] and "already_equipped" in work["previous_step"]
            assert "drop_not_recovered" in work["text"]
            assert ask(3) == ""  # the real attempt can be reviewed despite its short preparation
            assert ask(3, dimension="minecraft:the_nether") == "no_danger"
            assert ask(3, stale=True) == "no_danger"
            assert ask(4) == ask(5) == "no_danger"  # a later success on that line supersedes the failure
        finally:
            await manager.close()
    asyncio.run(scenario())


def test_authorized_followup_keeps_its_count_goal_and_respects_existing_measure(tmp_path):
    async def scenario():
        runtime, _, calls, _ = _program_runtime(tmp_path)
        manager = _manager(runtime)
        try:
            reply = manager.agent_program("step(2)", "make planks", need="planks", when=OAK,
                                          goal="facts.count('oak_planks') >= 4")
            assert reply["success"]
            assert _item(runtime, "planks")["measure"] == {"count": "oak_planks", "target": 4}
            project = _item(runtime, "planks")
            assert reply["metrics"]["measure"] == project["measure"]
            for count, expected in [(3, guards.DOES_NOT_HOLD), (4, guards.HOLDS)]:
                assert ledger.goal_reading(project, {"inventory": {"oak_planks": count}}) == expected
            updated = manager.agent_program("step(3)", "more", need="planks", when=OAK,
                                            goal="facts.count('oak_planks') >= 1")
            assert updated["success"] and _item(runtime, "planks")["measure"]["target"] == 4
            assert not calls
        finally:
            await manager.close()
    asyncio.run(scenario())


def test_manager_passes_previous_effects_into_the_next_dispatch(tmp_path):
    from tests.unit.test_body_program_manager import _programs, _until
    from tests.unit.test_handover_one_form import _ladder

    async def scenario():
        runtime, facts, _, _ = _program_runtime(tmp_path, script={
            1: [{"success": False, "reason": "collect_drop_on_hazard"}]})
        runtime.last_known_body_state.update(dimension=DIM, inventory={})
        contexts = []
        original = runtime.run_tool

        async def observe(*args, **kwargs):
            contexts.append(kwargs["supervision_context"])
            result = await original(*args, **kwargs)
            if len(contexts) == 2:
                runtime.last_known_body_state.update(inventory={"stone": 1})
            return result

        runtime.run_tool = observe
        manager = _manager(runtime)
        try:
            goal = "facts.count('stone') >= 2"
            assert manager.agent_program("step(1)\nstep(2)\nstep(3)", "collect stone", goal=goal)["success"]
            assert await _until(lambda: _programs(facts))
            assert len(contexts) == 3 and not _ladder(runtime)
            assert "recent_work" not in contexts[0]
            second = contexts[1]["recent_work"]
            assert second["dimension"] == DIM and goal in second["text"]
            assert "collect_drop_on_hazard" in second["text"] and "none" in second["text"]
            assert "stone +1" in contexts[2]["recent_work"]["text"]
            assert "collect_drop_on_hazard" in contexts[2]["recent_work"]["brief"]
        finally:
            await manager.close()
    asyncio.run(scenario())


def test_only_unambiguous_stock_goals_can_be_carried_over():
    assert bp.stock_goal("facts.count('minecraft:stone') >= 2") == {"count": "stone", "target": 2}
    for expr in ("facts.count('stone') == 2", "facts.count('stone') >= 2 and facts.health > 5",
                 "facts.count('stone') >= 0", "facts.count('not_an_item') >= 3"):
        assert bp.stock_goal(expr) is None


def test_search_coordinates_survive_the_program_receipt_budget(tmp_path):
    from minebot.app.phase1_runtime import _search_projection
    from tests.unit.test_body_program_manager import _programs, _register_search, _until

    async def scenario():
        hits = [{"pos": [11, 64, 24 + i], "type": "basalt", "distance": 28 + i} for i in range(96)]
        summary = _search_projection("found", {"candidates": hits, "total_matches": 96})
        runtime, facts, _, _ = _program_runtime(tmp_path, script={
            None: [{"success": True, "reason": "found", "summary": summary}]})
        _register_search(runtime)
        manager = _manager(runtime)
        try:
            assert manager.agent_program("report(search_for_block(['basalt']))", "survey")["success"]
            assert await _until(lambda: _programs(facts))
            row = _programs(facts)[0]["program"]["reports"][0]["said"]
            assert row["candidates"][0] == hits[0] and row["total_matches"] == 96 and row["truncated"]
        finally:
            await manager.close()
    asyncio.run(scenario())


def test_a_program_can_index_the_whole_area_even_if_the_receipt_only_samples_positions(tmp_path, monkeypatch):
    from minebot.app.body_capability_tools import _read_area_tool
    from minebot.app.runner import _model_tool_payload
    from tests.unit.test_body_program_manager import _programs, _until
    from tests.unit.test_read_area import AreaBody

    monkeypatch.setattr("minebot.app.body_capability_tools.READ_ANSWER_CHARS", 1200)

    async def scenario():
        tool = _read_area_tool(AreaBody({}))
        query = dict(start=[-870, -21, -1324], end=[-839, -21, -1309])
        raw = tool.callable(query).to_payload()
        missing = raw["metrics"]["blocks"].pop(1)
        raw["metrics"].update(complete=False, unread=[[missing[k] for k in "xyz"]])
        runtime, facts, calls, _ = _program_runtime(tmp_path, script={None: [raw]})
        runtime.registry.register(tool)
        runtime.shown_plan_result = lambda name, value, key: _model_tool_payload(
            name, value, trace_ref=key, projector=tool.projector)
        manager = _manager(runtime)
        try:
            code = """r = read_area([-870,-21,-1324], [-839,-21,-1309])
report([r.got['positions_complete'], len(r.block_types), r.block_types.get((-839,-21,-1309)),
        r.block_types.get((-869,-21,-1324))])"""
            assert manager.agent_program(code, "inspect a section")["success"]
            assert await _until(lambda: _programs(facts))
            record = _programs(facts)[0]["program"]
            assert record["reports"][0]["said"] == [False, 511, "air", None]
            assert [c["tool"] for c in calls] == ["read_area"]
        finally:
            await manager.close()
    asyncio.run(scenario())


def test_area_and_point_reads_share_a_coordinate_index_even_on_partial_reads():
    from minebot.app.body_capability_tools import area_observation_projector
    cells = [dict(x=2, y=63, z=5, type="minecraft:stone"), dict(x=2, y=64, z=5, type="minecraft:air")]
    area = area_observation_projector("area_read", dict(blocks=cells, complete=False, unread=[[2, 65, 5]]))
    result = bp.Result(True, tool="read_area", got=area)
    assert result.block_types == {(2, 63, 5): "stone", (2, 64, 5): "air"}
    assert result.report()["unread"] == {"count": 1, "sample": [[2, 65, 5]]}
    sample = dict(blocks=[dict(type="stone", positions_sample=[[2, 63, 5]], count=20)], positions_complete=False)
    result = bp.Result(True, tool="read_area", got=sample)
    assert result.block_types == {(2, 63, 5): "stone"}
    assert not result.report()["positions_complete"]
    point = bp.Result(True, tool="read_block", got={"data": cells[0]})
    assert point.block_types == {(2, 63, 5): "stone"}


def test_explicit_read_reports_and_shape_errors_give_the_actual_data():
    run, _, _ = _run("report(read_inventory())", FakeHost(facts={"inventory": {"stone": 6}}))
    assert run.reports[0]["said"]["inventory"] == {"stone": 6}
    for method in ("items", "get"):
        run, _, _ = _run(f"rows = [dict(pos=[1,2,3], type='stone')]\nrows.{method}()")
        assert "list" in run.end_reason and "pos" in run.end_reason and "type" in run.end_reason


def test_next_stops_at_first_match_and_preserves_loop_budgets():
    run, host, _ = _run("""
foods = ['bread', 'apple', 'carrot']
report(next((f for f in foods if facts.count(f)), None))
report(next((f for f in ['coal','charcoal','oak_log','oak_planks']
             if facts.count(f) >= (3 if f.endswith(('_log','_planks')) else 1)),None))
report(next((f for f in []), 'none'))
report(next((i for i in range(10) if i > 0 if dig('stone')), None))
""", FakeHost(facts={"inventory": {"apple": 1, "oak_log": 2, "oak_planks": 3}}))
    assert [entry["said"] for entry in run.reports] == ["apple", "oak_planks", "none", 1]
    assert len(host.steps) == 1
    run, _, _ = _run("report(next((x for x in range(100) if x > 50), None))", max_loops=4)
    assert run.status == bp.ProgramStatus.BUDGET


def test_new_named_work_retains_stock_goal_when_first_batch_falls_short(tmp_path):
    from tests.unit.test_body_program_manager import _programs, _until

    async def scenario():
        runtime, facts, _, _ = _program_runtime(tmp_path)
        runtime.last_known_body_state.update(dimension=DIM, inventory={"stone": 1})
        manager = _manager(runtime)
        try:
            result = manager.agent_program("step(1)", "collect stone", need="stock",
                                           goal="facts.count('stone') >= 4")
            assert result["success"] and await _until(lambda: _programs(facts))
            item = _item(runtime, "stock")
            assert item["measure"] == {"count": "stone", "target": 4}
            assert ledger.goal_reading(item, {"inventory": {"stone": 4}}) == guards.HOLDS
        finally:
            await manager.close()
    asyncio.run(scenario())


def test_mined_group_coordinates_and_actual_yield_reach_the_program():
    from minebot.app.phase1_runtime import _mine_collect_tool
    from minebot.app.runner import _model_tool_payload
    from minebot.body.block_work import BlockWork
    from tests.unit.test_mine_groups_and_own_cell import VEIN, World, tunnel_with_vein

    world = World(tunnel_with_vein(VEIN), bag={"stone_pickaxe": 1})
    tool = _mine_collect_tool(BlockWork(world), groups=True)
    raw = tool.callable({"pos": [1, 64, 0], "timeout_s": 5}).to_payload()
    result = bp.Result.from_payload(tool.name, _model_tool_payload(
        tool.name, raw, trace_ref="group", projector=tool.projector))
    assert result.ok
    assert sorted(map(tuple, result.got["mined_positions"])) == sorted(VEIN)
    row = result.report()
    assert row["mined_count"] == row["collected_total"] == 6
    assert row["mined_positions"] == result.got["mined_positions"]
    assert "mine_result" not in row
    partial = bp.Result(True, "partial", tool="collect_resource", got={
        "item": "raw_iron", "target_count": 8, "before_count": 1, "after_count": 6, "remaining_count": 2})
    assert partial.report()["remaining_count"] == 2 and partial.report()["after_count"] == 6


def test_exact_work_can_use_one_cell_or_cap_a_vein_and_the_table_explains_the_default():
    from minebot.app.phase1_runtime import _mine_collect_tool
    from minebot.body.block_work import BlockWork
    from tests.unit.test_mine_groups_and_own_cell import VEIN, World, tunnel_with_vein

    for limit in (1, 3):
        world = World(tunnel_with_vein(VEIN), bag={"stone_pickaxe": 1})
        tool = _mine_collect_tool(BlockWork(world), groups=True)
        result = tool.callable({"pos": [1, 64, 0], "group_limit": limit, "timeout_s": 5})
        assert result.success and result.metrics["mined_count"] == limit
        assert result.metrics["collected_total"] == limit
    table = bp.function_table(Registry(tool))
    assert "group_limit" in table and "mined_positions" in table and "trunk" in table
    single = _mine_collect_tool(BlockWork(world), groups=False)
    assert "group_limit" not in bp.function_table(Registry(single))


def test_report_distinguishes_a_resumed_floor_from_a_new_pour():
    from minebot.brain.composition import collect_resource_observation_projector
    from minebot.app.runner import _model_tool_payload

    receipt = {"success": True, "reason": "collected", "metrics": {
        "after_count": 10, "collected_delta": 2, "cast": {"turned": 0, "pours": 0, "mined": 2,
        "mined_existing": 2, "steps": [{"phase": "a long trace"}]}}}
    seen = _model_tool_payload("collect_resource", receipt, trace_ref="test", projector=collect_resource_observation_projector)
    result = bp.Result.from_payload("collect_resource", seen).report()
    assert result["cast"] == {"turned": 0, "pours": 0, "mined": 2, "mined_existing": 2}


def test_a_known_break_explains_an_empty_target_without_skipping_or_relabeling_a_new_call():
    from tests.unit.test_body_program import _run_with_functions, _tool

    name = "mine_block_collect"
    functions = bp.program_functions(Registry(_tool(name, {"pos": {"type": "array"}}, ["pos"])))
    for dimension in (DIM, None, "minecraft:the_nether"):
        first = bp.Result(True, "collected", tool=name, dimension=DIM, got={
            "mined_positions": [[1, 64, 0], [2, 64, 0]], "collected_total": 2})
        empty = bp.Result(False, "nothing_to_break", tool=name, dimension=dimension, _target_cell=(2, 64, 0),
                          got={"target": [2, 64, 0]})
        run, host = _run_with_functions("mine_block_collect([1, 64, 0])\nreport(mine_block_collect([2, 64, 0]))",
                                        functions, FakeHost(script={name: [first, empty]}))
        assert len(host.steps) == 2
        assert not run.steps[-1].ok and run.steps[-1].reason == "nothing_to_break"
        if dimension == DIM:
            assert "mined_positions" in empty.report()["next"]
            assert "line 1" in run.steps[-1].detail["mining_observation"]
        else:
            assert "mining_observation" not in run.steps[-1].detail


def test_supervisor_compares_distinct_targets_and_live_stock_after_failure(tmp_path):
    from tests.unit.test_body_program_manager import _programs, _register_move, _until

    async def scenario():
        runtime, facts, _, _ = _program_runtime(tmp_path, script={
            None: [{"success": False, "reason": "no_route"}]})
        _register_move(runtime)
        runtime.last_known_body_state.update(dimension=DIM, inventory={"stone": 1})
        contexts = []
        original = runtime.run_tool

        async def observe(*args, **kwargs):
            contexts.append(kwargs["supervision_context"])
            return await original(*args, **kwargs)

        runtime.run_tool = observe
        manager = _manager(runtime)
        try:
            manager.agent_program("move_to([1,64,2])\nmove_to([4,64,5])", "collect stone",
                                  goal="facts.count('stone') >= 8")
            assert await _until(lambda: _programs(facts))
            ctx = contexts[1]
            loop = make_loop()

            def question(**extra):
                live = dict(dimension=DIM, position=[0, 64, 0], health=20, food=20, agent_waiting=True)
                live.update(extra)
                return loop._question("x", NS(name="move_to"), {"pos": [4, 64, 5]}, {"facts": live},
                                      idle_s=0, purpose="running_frame", supervision_context=ctx)["state"]["work"]
            text = question(inventory={"stone": 3})
            assert "[1, 64, 2]" in text and "3 stone of 8" in text
            assert "3 stone of 8" not in question(inventory={"stone": 3}, inventory_complete=False)
            assert "0 stone of 8" not in question()
        finally:
            await manager.close()
    asyncio.run(scenario())


def test_failed_pickup_read_does_not_erase_mining_or_invent_a_yield(monkeypatch):
    from minebot.body.block_work import BlockWork
    from minebot.contract import ToolResult
    from tests.unit.test_mine_groups_and_own_cell import VEIN, World, tunnel_with_vein

    work = BlockWork(World(tunnel_with_vein(VEIN), bag={"stone_pickaxe": 1}))
    failure = ToolResult(False, "perception_failed", True, metrics={"scope": "inventory"})
    monkeypatch.setattr(work, "_collect_inventory_delta", lambda **kwargs: {"failed": failure})
    result = work.mine_block_collect((1, 64, 0), group_limit=24, timeout_s=5.0)
    assert not result.success and result.metrics["scope"] == "inventory"
    assert sorted(map(tuple, result.metrics["mined_positions"])) == sorted(VEIN)
    assert "collected_total" not in result.metrics


def test_call_agent_relays_a_current_obstacle_without_stopping_collection():
    loop = make_loop()
    wakes = []
    loop.runtime.post_wake = wakes.append
    step = dict(tool="__approach_any", phase="approach", reason="swim_route_not_found", ok=False,
                dimension=DIM, stalled_at=[1, 2, 3], stalled_mode="dive", entered_water=False, stands=16)
    for facts in ({"dimension": DIM}, {"dimension": DIM, "stale": True}, {"dimension": "minecraft:the_end"}):
        record = dict(tool="collect_resource", supervision_context={"composition_step": step})
        loop._agent_call_called(record, facts)
        assert not record.get("cancel_requested")
    assert "[1, 2, 3]" in wakes[0]["fact"] and "Did not enter water" in wakes[0]["fact"]
    assert all("swim_route_not_found" not in event["fact"] for event in wakes[1:])


def test_one_block_authorization_exposes_the_neighbour_without_taking_it(monkeypatch):
    from minebot.app.phase1_runtime import _mine_collect_tool
    from minebot.app.runner import _model_tool_payload
    from minebot.body.block_work import BlockWork
    from tests.unit.test_mine_groups_and_own_cell import DROPS, World, mined

    kind = "deepslate_diamond_ore"
    monkeypatch.setitem(DROPS, kind, "diamond")
    cells = [(71, -37, -129), (71, -38, -129), (70, -37, -130), (70, -38, -130)]
    ore = {"block": kind, "pos": list(cells[3]), "dist": 2.3}

    class Cave(World):
        def await_action_terminal(self, action_id, timeout_s=15.0):
            event = super().await_action_terminal(action_id, timeout_s)
            if event.name == "mineDone":
                event.data["exposed_ores"] = [ore] if self.block(cells[3])[0] == kind else []
            return event

    def take(vein, params):
        world = Cave({p: (kind, "SOLID") for p in vein}, pos=(71.5, -37, -127.5),
                     bag={"iron_pickaxe": 1, "diamond": 4 - len(vein)})
        tool = _mine_collect_tool(BlockWork(world), groups=True)
        raw = tool.callable(dict(pos=list(vein[0]), timeout_s=5, **params)).to_payload()
        result = bp.Result.from_payload(tool.name, _model_tool_payload(
            tool.name, raw, trace_ref="vein", projector=tool.projector))
        assert result.ok, raw
        return world, tool, result

    world, _, full = take(cells, {})
    assert mined(world) == ["collectBlocks"] and world.bag["diamond"] == 4
    assert "adjacent_ore_at_break" not in full.report()

    world, tool, one = take(cells[2:], {"group_limit": 1})
    assert world.bag["diamond"] == 3 and world.block(cells[3])[0] == kind
    assert one.report()["adjacent_ore_at_break"] == ore
    functions = bp.program_functions(Registry(tool))
    for end in ("", "report(r)", "mine_block_collect(pos=[70,-38,-130])"):
        code = "r = mine_block_collect(pos=[70,-37,-130], group_limit=1)\n" + end
        run = bp.ProgramRun("p", code, "mine", 30)
        host = FakeHost({"mine_block_collect": [one, full]})
        asyncio.run(bp.Interpreter(bp.parse_program(code, functions), run, host, functions).run())
        assert run.status == bp.ProgramStatus.COMPLETED, run.summary()
        row = run.summary()
        assert ("adjacent_ore_at_break" in row["steps"][-1]) == (not end)
        if end == "report(r)":
            assert row["reports"][0]["said"]["adjacent_ore_at_break"] == ore


def test_ore_hint_uses_only_exposed_same_kind_neighbours_of_actual_breaks():
    from minebot.body.block_work import _adjacent_ore
    pos = [1, 64, 0]
    ore = {"block": "deepslate_iron_ore", "pos": [2, 63, 1]}
    frame = {"exposed_ores": [dict(ore, pos=pos), dict(ore, pos=[3, 64, 0]),
                              dict(ore, block="coal_ore"), ore]}
    assert _adjacent_ore("iron_ore", [pos], frame) == ore
    assert not _adjacent_ore("iron_ore", [pos], dict(frame, stale=True))
    assert not _adjacent_ore("iron_ore", [], frame)
    # A second actual break exposes a diagonal neighbour beyond the first.
    assert _adjacent_ore("iron_ore", [pos, ore["pos"]], frame)["pos"] == [3, 64, 0]
    assert not _adjacent_ore("iron_ore", [pos, ore["pos"], [3, 64, 0]], frame)


def test_unmined_skips_only_confirmed_breaks_for_this_scan():
    from tests.unit.test_body_program import _run_with_functions, _tool

    name = "mine_block_collect"
    functions = bp.program_functions(Registry(_tool(name, {"pos": {"type": "array"}}, ["pos"])))
    cells = [[24, -1, -4], [25, -1, -4], [24, -1, -3], [25, -1, -3], [24, -2, -4], [25, -2, -3]]
    for dimension, expected in [(DIM, 1), ("minecraft:the_nether", 6), (None, 6)]:
        first = bp.Result(True, "collected", tool=name, dimension=dimension,
                          got={"mined_positions": cells, "collected_total": 6})
        code = f"for p in unmined({cells}):\n    mine_block_collect(p)\n"
        # A later scan may cover a block replaced at the same coordinates.
        run, host = _run_with_functions(code + code, functions,
                                        FakeHost(script={name: [first]}, facts={"dimension": DIM}))
        assert len(host.steps) == expected + 6


def test_delegated_failure_review_can_end_the_method_even_during_an_open_agent_turn():
    loop = make_loop()
    tool = NS(name="engage_entity")
    params = {"target": "blaze"}
    options = {"keep_going": "go", "call_agent": "ask"}
    def case(*, direct=False, stale=False, failed=True):
        recent = dict(dimension=DIM, last_failed=failed, text="L9 pickup_items failed. Bag unchanged.",
                      measure={"count": "blaze_rod", "target": 6})
        ctx = dict(goal="obtain supplies near 89,63,280", is_plan=True, recent_work=recent,
                   is_agent_call=direct, is_life_project=not direct)
        scene = dict(dimension=DIM, position=[115, 59, 248], inventory={"blaze_rod": 5},
                     health=20, food=20, agent_thinking=True, stale=stale)
        frame = {"facts": scene, "state": "running"}
        record = dict(call_id="x", supervision_context=ctx)
        result = loop._running_question(record, tool, params, frame, 0, options, None)
        req = loop._question("x", tool, params, frame, idle_s=0, purpose="running_frame",
                             supervision_context=ctx, options=options)
        return result, req

    result, req = case()
    assert result == ""
    assert "call_agent" in req["questions"]["act"]["criteria"]
    assert "Bag unchanged" in req["state"]["work"] and "115" in req["state"]["work"]
    for skip in [dict(direct=True), dict(stale=True), dict(failed=False)]:
        result, req = case(**skip)
        assert result == "no_danger"
        assert "call_agent" not in req["questions"]["act"]["criteria"]


def test_delegated_pause_controls_do_not_trigger_repeated_permission_questions():
    from tests.unit.test_act_frame import _facts

    loop = make_loop()
    tool = NS(name="move_to")
    params = {"pos": [18, 64, 10]}
    options = {"keep_going": "go", "call_agent": "ask"}
    scene = dict(dimension=DIM, position=[0, 64, 0], inventory={}, health=20, food=20, agent_thinking=True)
    for kind, control in [("is_life_project", "put_down"), ("is_ladder_item", "set_aside")]:
        ctx = {kind: True, "life_project_id": "wood", "is_plan": True, "recent_work": {
            "dimension": DIM, "last_failed": True, "text": "Previous pickup failed. Bag unchanged."}}
        record = dict(call_id="x", supervision_context=ctx)

        def running(**changes):
            return loop._running_question(record, tool, params, {"facts": {**scene, **changes}, "state": "running"},
                                          0, options, None)

        request = loop._question("x", tool, params, {"facts": scene, "state": "running"}, idle_s=0,
                                 purpose="running_frame", supervision_context=ctx, options=options)
        assert {control, "call_agent", "continue"} <= request["questions"]["act"]["criteria"].keys()
        assert running(stale=True) == "no_danger"
        assert running() == ""
        assert running() == "no_danger"
        assert running(**_facts()) == ""
        assert running() == "no_danger"
        assert running(food=5, inventory={"bread": 1}, food_item="bread") == ""


def test_one_coordinate_preserves_a_log_wall_but_explicit_tree_harvest_still_groups():
    from minebot.app.phase1_runtime import _mine_collect_tool
    from minebot.body.block_work import BlockWork
    from tests.unit.test_mine_groups_and_own_cell import World, tunnel_with_vein

    for kind in ("oak_log", "crimson_stem", "spruce_wood", "warped_hyphae"):
        for args, count in (({}, 1), ({"group_limit": 3}, 3)):
            blocks = tunnel_with_vein([])
            wall = [(1, y, z) for y in range(63, 66) for z in range(-1, 2)]
            blocks.update({p: (kind, "SOLID") for p in wall})
            world = World(blocks, bag={"iron_axe": 1})
            tool = _mine_collect_tool(BlockWork(world), groups=True)
            result = tool.callable(dict(pos=[1, 64, 0], timeout_s=5, **args))
            assert result.success, result
            assert sum(world.block(p)[0] == "air" for p in wall) == count
            assert world.bag[kind] == count


def test_moving_targets_with_stationary_feet_report_the_crossing_only():
    from dataclasses import replace
    run = bp.ProgramRun("ore", "", "excavate stairs")
    feet = (138.5, 176, 128.5)
    motion = bp.StepMotion(DIM, feet, feet)
    def attempt(pos, reason="nothing_to_break"):
        run.steps.append(bp.StepRecord("mine_block_collect", False, reason, 9, .1,
                                       {"target_cell": pos}, motion, DIM, {}))
        return run.recent_work()
    assert not attempt([140, 175, 128], "line_of_sight_obstructed").get("target_drift")
    work = attempt([142, 172, 128])
    assert work["target_drift"] and "[140, 175, 128] → [142, 172, 128]" in work["brief"]
    assert "[138, 176, 128]" in work["brief"]
    assert not attempt([143, 171, 128]).get("target_drift")
    first, second = run.steps[:2]
    for change in (dict(ok=True), dict(tool="move_to"), dict(inventory_delta=None), dict(inventory_delta={"diamond": 1}),
                   dict(motion=None), dict(reason="nothing_to_break"), dict(dimension="minecraft:the_nether"),
                   dict(motion=bp.StepMotion(DIM, (137, 176, 128), feet))):
        run.steps = [replace(first, **change), second]
        assert not run.recent_work().get("target_drift")
    run.steps = [replace(second, motion=None)]
    assert "[142, 172, 128]" in run.recent_work()["brief"] and "feet" not in run.recent_work()["brief"]


def test_preflight_feedback_in_program_dispatch(tmp_path):
    from minebot.app.runner import _model_tool_payload
    from minebot.brain.registry import RegisteredTool, ToolSidecar
    from minebot.app import wake_channel
    from tests.unit.test_body_program_manager import _programs, _until

    async def scenario():
        runtime, facts, calls, _ = _program_runtime(tmp_path, script={None: [
            dict(success=False, reason="line_of_sight_obstructed"),
            dict(success=False, reason="nothing_to_break", metrics={"block_type": "air"}),
            dict(success=False, reason="nothing_to_break", metrics={"block_type": "air"}),
            dict(success=False, reason="nothing_to_break", metrics={"block_type": "air"})]})
        runtime.last_known_body_state.update(dimension=DIM, inventory={"iron_pickaxe": 1},
                                            position=[138.5, 176, 128.5])
        name = "mine_block_collect"
        runtime.registry.register(RegisteredTool(
            name, "Mine a cell.", {"type": "object", "properties": {"pos": {"type": "array"}},
                                   "required": ["pos"]}, lambda _: None, ToolSidecar(name, mutating=True)))
        manager = _manager(runtime)
        manager.agent_waiting = lambda: True
        runtime.shown_plan_result = lambda tool, raw, ref: _model_tool_payload(tool, raw, trace_ref=ref)
        wakes = []
        runtime.post_wake = wakes.append
        try:
            code = "\n".join(f"mine_block_collect(pos=[{x}, {314-x}, 128])" for x in range(140, 144))
            answer = manager.agent_program(code, "excavate stairs")
            assert answer["success"], answer
            assert await _until(lambda: _programs(facts))
            assert len(calls) == 4
            drift = [w for w in wakes if "feet sampled" in w["fact"]]
            assert len(drift) == 1 and drift[0]["kind"] in wake_channel.WAKING
            assert "saw air" in drift[0]["fact"]
        finally:
            await manager.close()
    asyncio.run(scenario())


def test_a_shared_obstruction_survives_a_positioning_step_but_not_a_real_result():
    from dataclasses import replace
    run = bp.ProgramRun("construction", "", "work through the drawing")
    def block(x):
        return bp.StepRecord("place_block", False, "placement_face_obstructed", 23, .6,
                             {"target_cell": [x, 64, 0]}, None, DIM, {})
    move = bp.StepRecord("move_to", True, "arrived", 20, 1, {}, None, DIM, {})
    run.steps = [block(1), move, block(2)]
    work = run.recent_work(tool="place_block", line=23)
    assert "2 distinct targets" in work["brief"] and "placement_face_obstructed" in work["text"]
    for other in (block(2), replace(block(1), ok=True), replace(block(1), reason="other"),
                  replace(block(1), dimension="other")):
        run.steps[0] = other
        assert "distinct targets" not in run.recent_work()["brief"]
    run.steps = [block(1), replace(move, inventory_delta={"dirt": 1}), block(2)]
    assert "distinct targets" not in run.recent_work()["brief"]
    run.steps = [block(1), replace(block(2), ok=True)]
    assert "distinct targets" not in run.recent_work()["brief"]
