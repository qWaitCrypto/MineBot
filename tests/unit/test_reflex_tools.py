import asyncio
import copy
from types import SimpleNamespace

import pytest

from minebot.app import posture
from minebot.app.body_control import BodyControl
from minebot.app.reflex_tools import ReflexManager
from minebot.app.runner import AgentRuntime
from minebot.brain.registry import RegisteredTool, ToolRegistry, ToolSidecar, WeldContext, execute_tool
from minebot.brain.progress import ProgressAuthority
from minebot.contract import BodyState, ToolResult
from minebot.contract.execution import execution_receipt_scope


class Trace:
    def __init__(self):
        self.events = []
    def emit(self, event, **payload):
        self.events.append((event, payload))


def _bind_execution_observation(runtime):
    """What ``AgentRuntime.run_tool`` needs from a stand-in runtime."""
    from minebot.app.execution_snapshot import ExecutionSnapshots

    runtime.execution_snapshots = ExecutionSnapshots()
    runtime._observed = lambda callback, operation_id: AgentRuntime._observed(runtime, callback, operation_id)
    runtime._dispatching = {}
    runtime._give_back = lambda *args: AgentRuntime._give_back(runtime, *args)


def test_plan_state_samples_current_body_even_when_the_agent_cache_is_populated():
    async def scenario():
        class Lane:
            async def run(self, callback):
                return callback()

        current = {"pos": [149.5, 57, 163.3], "health": 18,
                   "oxygen": 139, "inventory_counts": {"coal": 12}}
        runtime = SimpleNamespace(
            _read_lane=Lane(), body=SimpleNamespace(get_state=lambda: copy.deepcopy(current)),
            last_known_body_state={"pos": [153.6, 65, 175.5], "health": 20,
                                   "oxygen": 300, "inventory_counts": {"coal": 3}},
        )
        manager = ReflexManager(runtime)
        view = await manager._state()
        # The view carries the posture in force beside the sample (the one view, fact_view).
        assert view.pop("posture") == posture.current({})
        assert view == current
        current["pos"][1] = 58
        current["oxygen"] = 134
        assert (await manager._state())["oxygen"] == 134

        def unavailable():
            raise OSError("body sampling unavailable")

        runtime.body.get_state = unavailable
        fallback = await manager._state()
        assert fallback.pop("posture") == posture.current({})
        assert fallback.pop("stale") is True
        assert await manager._state(fresh_only=True) == {}
        assert fallback == runtime.last_known_body_state
        fallback["inventory_counts"]["coal"] = 0
        assert runtime.last_known_body_state["inventory_counts"] == {"coal": 3}

    asyncio.run(scenario())


def test_management_tool_mapping_uses_the_common_execute_path():
    registry = ToolRegistry()
    registry.register(RegisteredTool(
        "read_reflex", "read", {"type": "object"},
        lambda _params: {"success": True, "reason": "ok", "metrics": {"tree": {}}},
        ToolSidecar("reflex_read", mutating=False),
    ))
    ctx = WeldContext(
        body=SimpleNamespace(), authority=ProgressAuthority(), goal_text="goal",
    )
    payload = execute_tool(registry.get("read_reflex"), {}, ctx)
    assert payload["success"] is True


def test_execution_channel_records_delivery_without_public_metrics_field():
    state = BodyState(
        bot="MineBot", pos=(0.0, 64.0, 0.0), yaw=0.0, pitch=0.0,
        health=20.0, food=20, oxygen=None, inventory_raw="{}",
        inventory_hash="inventory", effects=[], time=0, weather="clear",
        dimension="minecraft:overworld", complete=True,
    )

    class Body:
        def get_state(self):
            return state

    registry = ToolRegistry()
    registry.register(RegisteredTool(
        "place_block", "place", {"type": "object"},
        lambda _params: ToolResult(True, "placed_server_confirmed", True),
        ToolSidecar("place", mutating=True, body_mutating=True),
    ))
    ctx = WeldContext(body=Body(), authority=ProgressAuthority(), goal_text="place")
    receipt = {}
    with execution_receipt_scope(receipt):
        payload = execute_tool(registry.get("place_block"), {}, ctx)
    assert payload["success"] is True
    assert "delivered" not in (payload.get("metrics") or {})
    assert receipt == {"delivered": True, "tool": "place_block"}


def test_delivery_receipt_survives_post_state_read_failure():
    state = BodyState(
        bot="MineBot", pos=(0.0, 64.0, 0.0), yaw=0.0, pitch=0.0,
        health=20.0, food=20, oxygen=None, inventory_raw="{}",
        inventory_hash="inventory", effects=[], time=0, weather="clear",
        dimension="minecraft:overworld", complete=True,
    )

    class FlakyBody:
        def get_state(self):
            raise OSError("post-state unavailable")

    registry = ToolRegistry()
    registry.register(RegisteredTool(
        "place_block", "place", {"type": "object"},
        lambda _params: ToolResult(True, "placed_server_confirmed", True),
        ToolSidecar("place", mutating=True, body_mutating=True),
    ))
    ctx = WeldContext(body=FlakyBody(), authority=ProgressAuthority(), goal_text="place")
    receipt = {}
    with execution_receipt_scope(receipt):
        payload = execute_tool(registry.get("place_block"), {}, ctx)
    assert payload["success"] is True
    assert payload["post_state_unknown"] == "OSError"
    assert receipt == {"delivered": True, "tool": "place_block"}


def test_build_structure_run_tool_keeps_receipt_on_direct_supervisor_path():
    async def scenario():
        state = BodyState(
            bot="MineBot", pos=(0.0, 64.0, 0.0), yaw=0.0, pitch=0.0,
            health=20.0, food=20, oxygen=None, inventory_raw="{}",
            inventory_hash="inventory", effects=[], time=0, weather="clear",
            dimension="minecraft:overworld", complete=True,
        )

        class Body:
            def get_state(self):
                return state
            def confirm_control_idle(self):
                return {"native_stopped": True}

        class Lane:
            async def run(self, callback, *args, **kwargs):
                return callback(*args)

        seen_contexts = []

        class Supervisor:
            async def run(self, _tool, callback, args, **kwargs):
                seen_contexts.append(dict(kwargs.get("supervision_context") or {}))
                assert args[1] == {}
                return callback(*args)

        tool = RegisteredTool(
            "build_structure", "build", {"type": "object"},
            lambda _params: ToolResult(True, "structure_verified", True),
            ToolSidecar("build", mutating=True, body_mutating=True),
        )
        authority = ProgressAuthority()
        runtime = SimpleNamespace(
            body_control=BodyControl(authority), body=Body(), _read_lane=Lane(), execution_lane=Lane(),
            native_responses=False, direct_build_supervisor=Supervisor(),
        )
        weld = WeldContext(body=runtime.body, authority=authority, goal_text="build")
        _bind_execution_observation(runtime)
        result = await AgentRuntime.run_tool(
            runtime, tool, execute_tool, tool,
            {"intent": "lay the first wall and stop when it is complete"}, weld,
            return_execution_receipt=True,
        )
        assert result["success"] is True
        assert result["_execution"] == {"delivered": True, "tool": "build_structure"}
        direct_result = await AgentRuntime.run_tool(
            runtime, tool, execute_tool, tool,
            {"intent": "repeat the declared wall operation"}, weld,
        )
        assert "_execution" not in direct_result
        assert seen_contexts[0]["intent"] == "lay the first wall and stop when it is complete"
        assert seen_contexts[1]["intent"] == "repeat the declared wall operation"

    asyncio.run(scenario())


@pytest.mark.parametrize("route", ["sdk", "responses"])
def test_a_runtime_delivers_a_reflex_fact_to_the_session_listener_on_either_route(route):
    """The session turns the fact into its REFLEX_RESULT turn on both routes: the Responses kernel is not told."""
    seen = []
    runtime = object.__new__(AgentRuntime)
    runtime.native_responses = route == "responses"
    runtime.responses_kernel = SimpleNamespace() if route == "responses" else None
    runtime._sdk_reflex_fact_listener = seen.append
    runtime.notify_reflex_fact({"activity_id": "a", "status": "blocked"})
    assert seen == [{"activity_id": "a", "status": "blocked"}]
    assert runtime._undelivered_results["a"]["status"] == "blocked"


def _progress_state(**inventory):
    return BodyState(
        bot="Bot", pos=(0.0, 64.0, 0.0), yaw=0.0, pitch=0.0, health=20.0, food=20, oxygen=300,
        inventory_raw="[]", inventory_hash="inventory", effects=[], time=0, weather="clear",
        dimension="minecraft:overworld", complete=True, inventory_counts=dict(inventory),
    )


class ScriptedDecision:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.payloads = []

    async def ask(self, payload, *, priority=None):
        self.payloads.append(payload)
        choice = self.answers.pop(0) if self.answers else "step_done"
        return SimpleNamespace(choice=choice, raw={"choice": choice})


def _plan(x, goal):
    return {"goal": goal, "timeout_s": 4, "call": {"tool": "body_program", "arguments": {}, "intent": f"step {x} done"}}


def _delegate(store, x, goal, **kwargs):
    """The Agent's program that takes the Body, written as one ladder item."""
    return store.put_delegated(_plan(x, goal), {"code": f"step({x})", "timeout_s": 4}, **kwargs)


async def _until(predicate, steps=100):
    for _ in range(steps):
        if predicate():
            return True
        await asyncio.sleep(0.01)
    return predicate()


# Plan ladder


def _ladder(runtime):
    return [item["id"] for item in runtime.life_store.profile().get("projects") or []]


def test_a_full_ladder_makes_room_as_finished_items_leave(tmp_path):
    from minebot.app.life_profile import MAX_PROJECTS, LifeStore
    from minebot.app.runtime_state import RuntimeScope

    store = LifeStore(tmp_path, RuntimeScope("s", "w", "LadderBot"))
    for index in range(MAX_PROJECTS):
        # Items made from the Agent's calls: steps, so the cap on open needs does not hold them back.
        _delegate(store, index, f"plan {index}", one_call=True)
    assert len(store.profile()["projects"]) == MAX_PROJECTS
    import pytest
    from minebot.app.life_profile import LifeProfileError
    with pytest.raises(LifeProfileError, match="full"):
        _delegate(store, 99, "one more")
    store.record_project_result("work-3", {"outcome": "completed"})
    store.record_project_result("work-5", {"outcome": "completed"})
    written = _delegate(store, 99, "one more")
    ids = [item["id"] for item in store.profile()["projects"]]
    assert written["item_id"] == "work-33" and ids[0] == "work-33"
    # Every finished item left with that write.
    assert "work-3" not in ids and "work-5" not in ids and len(ids) == MAX_PROJECTS - 1
    assert {row["id"] for row in store.finished_items()} == {"work-3", "work-5"}
    assert {row["id"] for row in written["left_ladder"]} == {"work-3", "work-5"}


def test_plans_the_agent_delegates_count_toward_its_open_needs_and_its_calls_do_not(tmp_path):
    import pytest
    from minebot.app.life_profile import MAX_OPEN_NEEDS, LifeProfileError, LifeStore
    from minebot.app.runtime_state import RuntimeScope

    store = LifeStore(tmp_path, RuntimeScope("s", "w", "LadderBot"))
    for index in range(MAX_OPEN_NEEDS):
        _delegate(store, index, f"plan {index}")
    with pytest.raises(LifeProfileError, match=f"at most {MAX_OPEN_NEEDS} of your needs"):
        _delegate(store, 99, "one plan too many")
    written = _delegate(store, 98, "a call of the Agent's", one_call=True)
    assert written["item_id"] in [item["id"] for item in store.profile()["projects"]]


def _ticking(monkeypatch):
    """Each profile and log row one second after the one before."""
    from datetime import datetime, timedelta, timezone
    from minebot.app import life_profile
    start, ticks = datetime(2026, 11, 9, 3, 0, 0, tzinfo=timezone.utc), iter(range(10**6))
    monkeypatch.setattr(life_profile, "_now", lambda: (start + timedelta(seconds=next(ticks))
                                                        ).strftime("%Y-%m-%dT%H:%M:%SZ"))


def test_a_full_ladder_makes_room_with_the_items_that_ended_longest_ago(tmp_path, monkeypatch):
    """Items that ended without completing hours ago and were left untouched filled the ladder."""
    from minebot.app.life_profile import MAX_PROJECTS, LifeStore
    from minebot.app.runtime_state import RuntimeScope

    _ticking(monkeypatch)
    store = LifeStore(tmp_path, RuntimeScope("s", "w", "LadderBot"))
    for index in range(MAX_PROJECTS):
        # Named plans: an unnamed one (work-<n>) ends for good after its run.
        _delegate(store, index, f"plan {index}", item_id=f"plan-{index + 1}", one_call=True)
    for item in ("plan-7", "plan-2", "plan-9"):          # ended in this order
        store.record_project_result(item, {"outcome": "needs_agent"})
    written = _delegate(store, 99, "one more")
    ids = [item["id"] for item in store.profile()["projects"]]
    assert len(ids) == MAX_PROJECTS and written["item_id"] in ids
    assert "plan-7" not in ids and "plan-2" in ids and "plan-9" in ids
    assert written["left_ladder"] == [{"id": "plan-7", "intent": "plan 6", "why": "ended_room"}]
    # Writing its id again brings it back with its history; the next one that ended makes room.
    # (Paused: the Agent's open needs are past their cap, so an open one is not written.)
    record = store.update_project("upsert", {"id": "plan-7", "when": "it is daytime", "status": "paused"},
                                  expected_revision=store.read()["revision"], reason="r")
    ids = [item["id"] for item in record["profile"]["projects"]]
    assert "plan-7" in ids and "plan-2" not in ids
    assert record["left_ladder"] == [{"id": "plan-2", "intent": "plan 1", "why": "ended_room"}]


def test_an_item_done_past_a_reported_step_leaves_once_the_agent_has_written_after(tmp_path, monkeypatch):
    from minebot.app.life_profile import LifeStore
    from minebot.app.runtime_state import RuntimeScope

    _ticking(monkeypatch)
    store = LifeStore(tmp_path, RuntimeScope("s", "w", "LadderBot"))
    _delegate(store, 1, "plan 1")
    store.record_project_result("work-1", {"outcome": "completed", "reported_steps": [{"node": "a"}]})
    # The first write after that end: the Agent may not have seen it yet.
    written = _delegate(store, 2, "plan 2")
    assert "work-1" in [item["id"] for item in store.profile()["projects"]] and "left_ladder" not in written
    # A later write: it has.
    written = _delegate(store, 3, "plan 3")
    assert "work-1" not in [item["id"] for item in store.profile()["projects"]]
    assert written["left_ladder"] == [{"id": "work-1", "intent": "plan 1", "why": "completed"}]


def test_the_body_timeline_never_has_the_body_busy_when_no_run_works_it():
    # A run's status ends before its close reads the Body once more. Read in
    # that moment, the timeline still had the Body busy, and a resting Agent's
    # heartbeat rang as the item ended.
    import time

    from minebot.app.reflex_tools import ReflexActivity

    manager = ReflexManager(SimpleNamespace(trace=Trace()))
    run = ReflexActivity("work-1", {}, status="running")
    manager._activities["work-1"] = run
    manager._busy_since, manager._busy_runs = time.time() - 50, 2
    assert manager.body_timeline()["idle_since"] is None  # the run works the Body
    run.status = "completed"  # its close has not run yet
    timeline = manager.body_timeline()
    assert timeline["busy_since"] is None and time.time() - timeline["idle_since"] < 1
    # A run cancelled before it began leaves no busy Body behind either.
    del manager._activities["work-1"]
    manager._busy_since = time.time() - 50
    assert manager.body_timeline()["busy_since"] is None


def test_protection_chains_yield_to_an_agent_call():
    """Two chains alive refused each other's steps as body_busy."""
    from minebot.app.body_loop import BodyLoop

    async def scenario():
        events = []
        never = asyncio.Event()
        idle_chain = asyncio.create_task(never.wait())
        result_chain = asyncio.create_task(never.wait())
        loop = SimpleNamespace(
            _protection_task=idle_chain, _result_protections={result_chain},
            _protection_doing={"choice": "ranged", "tool": "ranged_attack"},
            runtime=SimpleNamespace(trace=SimpleNamespace(emit=lambda event, **data: events.append(event))),
        )
        taken = await BodyLoop.yield_protection_to_agent(loop)
        assert taken == [{"kind": "protection", "choice": "ranged", "tool": "ranged_attack",
                          "now": "stopped; your call runs instead"}]
        assert idle_chain.cancelled() and result_chain.cancelled() and loop._protection_task is None
        assert events == ["reflex_protection_yielded"]
        assert await BodyLoop.yield_protection_to_agent(loop) == []

    asyncio.run(scenario())


def test_a_pour_into_a_fall_ends_before_an_agent_call_runs():
    """An equip sent a second into a fall took the bucket from the hand."""
    from minebot.app.body_loop import BodyLoop

    async def scenario():
        events = []
        done = asyncio.get_running_loop().create_future()

        async def pour():
            await asyncio.sleep(0.05)
            done.set_result(True)

        chain = asyncio.create_task(pour())
        loop = SimpleNamespace(
            _protection_task=chain, _result_protections=set(),
            _protection_doing={"choice": "cushion_fall", "tool": "__reflex_cushion_fall"},
            _protection_running={"tool": "__reflex_cushion_fall", "done": done},
            runtime=SimpleNamespace(trace=SimpleNamespace(emit=lambda event, **data: events.append(event))),
        )
        taken = await BodyLoop.yield_protection_to_agent(loop)
        assert done.done() and not chain.cancelled()
        assert taken == [{"kind": "protection", "choice": "cushion_fall", "tool": "__reflex_cushion_fall",
                          "now": "finished before your call ran"}]
        assert events == ["reflex_committed_finished_before_agent"]

    asyncio.run(scenario())


def test_report_broken_answers_a_receipt_and_leaves_one_trace_event():
    from minebot.app.reflex_tools import register_reflex_tools

    trace = Trace()
    manager = ReflexManager(SimpleNamespace(trace=trace))
    registry = ToolRegistry()
    register_reflex_tools(registry, manager)
    tool = registry.get("report_broken")
    assert tool.sidecar.agent and not tool.sidecar.can_mutate_body
    result = tool.callable({"kind": "world", "name": "stronghold", "observed": "no stronghold within 3000 blocks",
                           "can_go_on": False})
    assert result["success"] and result["reason"] == "broken_reported"
    assert trace.events == [("agent_reported_broken", {"kind": "world", "name": "stronghold",
                                                       "observed": "no stronghold within 3000 blocks",
                                                       "can_go_on": False})]
    assert not tool.callable({"kind": "client", "name": "client", "observed": " "})["success"]
    assert len(trace.events) == 1


@pytest.mark.parametrize("tool_name,physical,effect", [
    ("engage_entity", {"hits_blocked": 1, "attacks": 0}, "hit_blocked"),
    ("engage_entity", {"hits_blocked": 1, "attacks": 1, "damage_observed": True}, "hit_landed"),
    ("raise_shield", {"hits_blocked": 1, "hits_taken": 1}, "hit_blocked"),
    ("ranged_attack", {"shots_redirected": 1, "shots_sent_back": 1}, "projectile_redirected"),
    ("move_away", {"walked": 1, "position": [1, 64, 0]}, "left_cell"),
])
def test_physical_effect_survives_stop_during_post_state_read(tool_name, physical, effect):
    """A stop can be delivered before the writer returns."""
    import threading
    from minebot.app.body_loop import BodyLoop, first_effect

    async def scenario():
        reading, resume = threading.Event(), threading.Event()

        class Body:
            def get_state(self):
                reading.set()
                assert resume.wait(5)
                return _progress_state()

        class Supervisor:
            async def run(self, _tool, callback, args, **kwargs):
                self.worker = asyncio.create_task(asyncio.to_thread(callback, *args))
                assert await asyncio.to_thread(reading.wait, 3)
                return {"success": False, "reason": "stopped_by_decision",
                        "metrics": {"direct_call_handoff": "next"}}

        authority = ProgressAuthority()
        supervisor = Supervisor()
        runtime = SimpleNamespace(body_control=BodyControl(authority), body=Body(),
                                  native_responses=False, call_supervisor=supervisor)
        _bind_execution_observation(runtime)
        tool = RegisteredTool(tool_name, "act", {"type": "object"},
                              lambda _: ToolResult(False, "preempted", True,
                                                   metrics={**physical, "generation_current": False, "health": 1}),
                              ToolSidecar("act", mutating=True, body_mutating=True))
        weld = WeldContext(body=runtime.body, authority=authority, goal_text="act")
        try:
            result = await AgentRuntime.run_tool(
                runtime, tool, execute_tool, tool, {"intent": "defend"}, weld, claim_holder="threat",
                return_execution_receipt=True, supervision_context={"is_reflex_action": True})
            assert result == {"success": False, "reason": "stopped_by_decision",
                              "metrics": {**physical, "direct_call_handoff": "next"}}
            before = {"position": [0, 64, 0]}
            assert first_effect(before, before, result) == effect
            loop = SimpleNamespace(_protective_redirect=object(), _latest_facts=before)
            assert BodyLoop._switched_without_effect(loop, (tool_name, {}), before, result) is result
        finally:
            resume.set()
            if hasattr(supervisor, "worker"):
                await supervisor.worker

    asyncio.run(scenario())
