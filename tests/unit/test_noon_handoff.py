"""Paired checks for live task handoffs."""

from types import SimpleNamespace as NS

import pytest

from minebot.app import body_program as bp
from minebot.app import ledger, projection
from minebot.app import reflex_question as rq
from minebot.app.body_loop import BodyLoop
from tests.unit.test_method_review import setup_search


def test_local_retry_retires_the_miss_but_walking_and_reading_do_not():
    survey = ledger.Survey()
    survey.observe("mine_block_collect", {"pos": [1, 2, 3]}, bp.Result(False, "dig_needed"))
    survey.observe("move_to", {}, bp.Result(True, "arrived"))
    survey.observe("read_blocks", {}, bp.Result(True, "ok"), read=True)
    assert survey.failure == "dig_needed"
    survey.observe("mine_block_collect", {"pos": [7, 8, 9]}, bp.Result(True, "collected"))
    assert not survey.failure and "7" in survey.scope["arguments"]
    survey.observe("mine_block_collect", {}, bp.Result(False, "full"))
    assert survey.failure == "full"


def account(store):
    return BodyLoop._run_account(None, store, "rods")


def test_recent_balance_and_partial_execution(tmp_path):
    _, store, _ = setup_search(tmp_path)
    row = {
        "outcome": "not_completed",
        "start_position": [1, 2, 3],
        "position": [1, 2, 3],
        "dimension": "overworld",
    }

    def end(**fields):
        store.record_project_result("rods", {**row, **fields})
        return rq.run_account_sentence(account(store))

    said = end(
        inventory_change={"log": -1, "crafting_table": 1},
        program={"counts": {"steps": 0}, "status": "cancelled"},
    )
    assert "no Body step" not in said and "outer" in said and "1 crafting_table" in said and "1 log" in said
    for _ in range(8):
        said = end(inventory_change={})
    assert "last 8" in said and "1 crafting_table in all" in said
    assert "last 8" not in end(inventory_change={"coal": -1})
    assert "1 coal" in rq.run_account_sentence(account(store))
    end(inventory_change={})
    end(inventory_change={}, position=[1, 2, 4])
    assert "last 2" not in end(inventory_change={})
    end()
    assert "last 2" not in end(inventory_change={})


@pytest.mark.parametrize("x,y,z", [(13, 32, 15), (13, 29, 13)])
def test_horizontal_program_map_even_for_tall_rooms(x, y, z):
    blocks = [
        {"x": i - 30, "y": j + 16, "z": k + 278, "type": "stone"}
        for i in range(x)
        for j in range(y)
        for k in range(z)
    ]
    layout = projection.sampled_map(blocks, for_program=True)
    assert layout["layer_axis"] == "y"
    assert len(layout["layers"][str(y + 15)]) == z
    assert len(layout["layers"]["16"][0]) == x


@pytest.mark.parametrize("mode", ["hold", "free"])
def test_wait_notification_shares_the_actual_idle_dispatcher(mode):
    calls = []
    record = NS(
        id="w",
        parent_goal_id="iron",
        execution=NS(wait={"meanwhile": mode, "condition": "time"}),
    )
    store = NS(
        current=record if mode == "hold" else None,
        suspended=[record] if mode == "free" else [],
    )
    loop = BodyLoop.__new__(BodyLoop)
    loop.runtime = NS(work_records=store, post_wake=calls.append, trace=NS(emit=lambda *a, **kw: None))
    for _ in range(10):
        loop._idle_call_agent({}, {"call_agent": "call"})
    assert len(calls) == 1
    loop._idle_call_agent({}, {"need_food": "eat"})
    assert len(calls) == 2
    record.execution.wait["condition"] = "health"
    loop._idle_call_agent({}, {"need_food": "eat"})
    assert len(calls) == 3
    loop._idle_call_agent({"health": 4, "in_lava": True}, {"need_food": "eat"})
    assert len(calls) == 4
    store.suspended = []
    store.current = None
    loop._idle_call_agent({}, {})
    assert len(calls) == 5


def test_notice_delivery_waits_for_request_and_preserves_later_arrivals():
    from minebot.app.ladder_view import LadderNotices, WorkBoard
    from minebot.app.reflex_tools import ReflexManager
    from minebot.app.runner import AgentRuntime

    runtime = AgentRuntime.__new__(AgentRuntime)
    runtime._turn_trace = NS(turn_id="t", pending={}, request=lambda items: [])
    runtime.trace = NS(emit=lambda *a, **kw: None)
    notices = runtime.ladder_notices = LadderNotices()
    board = runtime.work_board = WorkBoard()
    board.started("bed")
    board.started("iron")
    ReflexManager(runtime)._board_ended("bed")
    assert [r["item"] for r in board.rows()] == ["iron"]
    notices.add({"activity_id": "a1", "item": "bed", "status": "completed"})
    assert "bed" in runtime._notice_preview()
    runtime._trace_request([], answered=False)
    assert "bed" in runtime._notice_preview()
    notices.add({"activity_id": "a2", "item": "iron", "status": "failed"})
    runtime.commit_finished_context_shown()
    assert "bed" not in runtime._notice_preview()
    assert [r["item"] for r in notices.take()] == ["iron"]
    assert not runtime._notice_preview()


@pytest.mark.parametrize("after,should_act", [(0, False), (2, True), (None, False)])
def test_use_current_furnace_at_return(after, should_act):
    from tests.unit.test_body_program import FakeHost, _run

    class Loan(FakeHost):
        async def register_wait(self, line, wait, check, every):
            assert await check()
            self.state["known_furnaces"] = [{"pos": [66, 70, -7], "done_by_now": after, "ready_in_s": 0}]
            return True

    host = Loan(facts={"known_furnaces": [{"pos": [66, 70, -7], "done_by_now": 12, "ready_in_s": 0}]})
    run, _, events = _run(
        "p=[66,70,-7]\nif until(lambda: facts.furnace_ready(p)):\n    dig('stone')",
        host,
    )
    assert run.status == bp.ProgramStatus.COMPLETED and not run.failed_attempt
    assert bool(host.steps) is should_act
    assert any(kind == "body_program_wait_changed" for kind, _ in events) is not should_act


def test_condition_with_callbacks_is_not_replayed():
    from tests.unit.test_body_program import FakeHost, _run

    class Loan(FakeHost):
        async def register_wait(self, line, wait, check, every):
            return await check()

    run, _, _ = _run(
        "def check(h):\n    report(h)\n    return True\nuntil(lambda: check(facts.health))",
        Loan(),
    )
    assert run.status == bp.ProgramStatus.COMPLETED and len(run.reports) == 1


def test_sealed_exposure_available_to_programs():
    from tests.unit.test_body_program import FakeHost, _run

    run, _, _ = _run(
        "report(facts.exposure_sealed_here)",
        FakeHost(facts={"exposure_sealed_here": []}),
    )
    assert run.status == bp.ProgramStatus.COMPLETED and run.reports[0]["said"] == []


@pytest.mark.parametrize("other", [False, True])
def test_programs_return_from_free_wait_in_different_order(tmp_path, other):
    import asyncio

    from minebot.app.reflex_tools import ReflexManager
    from tests.unit.test_body_program_manager import _events, _program_runtime
    from tests.unit.test_reflex_tools import _until

    async def scenario():
        runtime, _, calls, _ = _program_runtime(tmp_path)
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        p = [66, 70, -7]
        dim = "minecraft:overworld"
        world = runtime.life_store.world
        runtime.last_known_body_state.update(dimension=dim, position=p, inventory_counts={}, time=1)
        world.furnace_seen(
            dim,
            p,
            {"output": {"item": "iron_ingot", "count": 12}},
            loaded=False,
            source="look",
        )
        item = {
            "id": "iron",
            "intent": "collect output",
            "status": "active",
            "measure": {"count": "iron_ingot", "target": 24},
            "program": {"code": "p=[66,70,-7]\nif until(lambda: facts.furnace_ready(p)):\n    step(2)"},
        }
        runtime.life_store.update_project("upsert", item, expected_revision=0, reason="test")
        send = runtime.run_tool

        async def withdraw(*args, **kwargs):
            raw = await send(*args, **kwargs)
            if calls[-1]["x"] == 1:
                world.furnace_seen(
                    dim,
                    [67, 70, -7] if other else p,
                    {},
                    loaded=False,
                    source="clear_furnace",
                )
                runtime.last_known_body_state.update(inventory_counts={"iron_ingot": 12})
            return raw

        runtime.run_tool = withdraw
        try:
            manager.agent_program("until(lambda: facts.time > 1)\nstep(1)", "withdraw")
            assert await _until(lambda: runtime.work_records.suspended)
            assert manager.start_project(item)
            assert await _until(
                lambda: any(e.get("reason") == "satisfied" for e in _events(runtime, "body_program_wait"))
            )
            runtime.last_known_body_state["time"] = 2
            manager.poke_waits()
            assert await _until(lambda: len(_events(runtime, "body_program_finished")) == 2)
            assert [c["x"] for c in calls] == ([1, 2] if other else [1])
            assert bool(_events(runtime, "body_program_wait_changed")) is not other
            [end] = [e for e in _events(runtime, "life_project_finished") if e.get("who") == "decision"]
            assert end["outcome"] == "not_completed"
            assert not end.get("inventory_change") and not end.get("local_failure")
        finally:
            await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "mode,send",
    [
        ("empty", False),
        ("selector", False),
        ("partial", True),
        ("reload", True),
        ("explicit", True),
        ("all", True),
    ],
)
def test_last_receipt_during_claim(tmp_path, mode, send):
    import asyncio

    from minebot.app.body_capability_tools import _clear_furnace_tool
    from minebot.app.reflex_tools import ReflexManager
    from tests.unit.test_body_program_manager import _program_runtime, _programs
    from tests.unit.test_reflex_tools import _until

    async def scenario():
        runtime, facts, calls, _ = _program_runtime(
            tmp_path, script={None: [{"success": False, "reason": "furnace_empty"}]}
        )
        runtime.registry.register(_clear_furnace_tool(None))
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        p = [66, 70, -7]
        dim = "minecraft:overworld"
        world = runtime.life_store.world
        runtime.last_known_body_state.update(dimension=dim, position=p, inventory_counts={})
        world.furnace_seen(
            dim,
            p,
            {"output": {"item": "iron_ingot", "count": 12}},
            loaded=False,
            source="look",
        )
        claim = manager._claim_for_program

        async def changed(*args):
            slots = {"input": {"item": "raw_iron", "count": 2}} if mode == "partial" else {}
            world.furnace_seen(dim, p, slots, loaded=False, source="clear_furnace")
            if mode == "reload":
                world.furnace_seen(
                    dim,
                    p,
                    {"input": {"item": "gold_ore", "count": 2}},
                    loaded=True,
                    source="smelt_item",
                )
            await claim(*args)

        manager._claim_for_program = changed
        try:
            code = "" if mode in {"selector", "explicit"} else "report(facts.furnace_ready([66,70,-7]))\n"
            target = (
                "{'known_block':'furnace','within':32,'ready':True}" if mode == "selector" else "[66,70,-7]"
            )
            take = "all" if mode == "all" else "output"
            assert manager.agent_program(
                code + f"r=clear_furnace(pos={target},take='{take}')\nreport(r.reason)",
                "retrieve",
            )["success"]
            assert await _until(lambda: _programs(facts))
            [end] = _programs(facts)
            assert bool(calls) is send, end
            assert end["program"]["reports"][-1]["said"] == ("furnace_empty" if send else "premise_gone")
            assert end["program"]["counts"]["failed"] == int(send)
        finally:
            await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "measure,delta,recovered",
    [
        ({"count": "iron_ingot"}, {"iron_ingot": 3}, True),
        ({"count": "iron_ingot"}, {"dirt": 3}, False),
        ({"count": "iron_ingot", "include_stored": True}, {"iron_ingot": 3}, False),
        ({"count": "logs"}, {"oak_log": 1, "birch_log": -1}, False),
    ],
)
def test_only_subsequent_owned_progress_retires_an_obstacle(measure, delta, recovered):
    survey = ledger.Survey()
    survey.observe("collect_resource", {}, bp.Result(False, "unreachable"))
    survey.observe(
        "other_tool",
        {},
        bp.Result(True, "ok", changed={"inventory": delta}),
        measure=measure,
    )
    assert (survey.obstacle is None) is recovered
    survey.observe("collect_resource", {}, bp.Result(False, "full"))
    assert survey.obstacle == "full"


def test_read_history_does_not_displace_a_physical_obstacle():
    survey = ledger.Survey()
    survey.observe("mine", {}, bp.Result(False, "full"))
    survey.observe("look", {}, bp.Result(False, "missing"), read=True)
    survey.observe("look", {}, bp.Result(True, "seen"), read=True)
    assert survey.obstacle == "full"
    survey.observe("mine", {}, bp.Result(True, "done"))
    assert survey.obstacle is None
    fact = survey.fact({}, {}, {})
    assert fact["earlier_read_miss"] and not fact["complete"]


def test_cancelled_tool_keeps_its_identity_without_inventing_a_receipt():
    import asyncio

    from tests.unit.test_body_program import FUNCTIONS, FakeHost

    class Cancel(FakeHost):
        async def body_step(self, *args):
            raise asyncio.CancelledError()

    code = "dig('stone')"
    run = bp.ProgramRun("id", code, "test", 30)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(bp.Interpreter(bp.parse_program(code, FUNCTIONS), run, Cancel(), FUNCTIONS).run())
    assert run.summary()["interrupted_tool"] == "dig" and not run.steps


def test_only_an_empty_safe_frame_rests_while_waiting_for_a_completion_review():
    from types import SimpleNamespace
    from minebot.app.body_loop import BodyLoop
    from minebot.brain.context import AgentContext
    context = AgentContext("", "haul")
    loop = SimpleNamespace(runtime=SimpleNamespace(agent_context=context))
    options = {"stay": "", "call_agent": ""}
    task = {"goal": "haul", "status": "waiting_event"}
    context.observe_task({"task": task, "checkpoint": {"disposition": "complete"}})
    assert BodyLoop._only_completion_review(loop, {}, options)
    assert not BodyLoop._only_completion_review(loop, {}, {**options, "need_food": ""})
    assert not BodyLoop._only_completion_review(loop, {"health": 7, "in_lava": True}, options)
    assert not BodyLoop._only_completion_review(loop, {"program_work": {"wait": True}}, options)
    context.observe_task({"task": {**task, "status": "running"}, "checkpoint": {"disposition": "complete"}})
    assert not BodyLoop._only_completion_review(loop, {}, options)
