"""Exercise the Agent's projects while the Body is idle."""
import asyncio
from time import time
from types import SimpleNamespace

from minebot.app import reflex_question as rq
from minebot.app.body_control import BodyControl
from minebot.app.life_profile import LifeStore
from minebot.app.reflex_tools import ReflexManager
from minebot.app.runtime_state import RuntimeScope
from minebot.app.work_record import InterruptionCause, WorkRecordStore
from tests.unit.test_body_program_manager import _registry

# Its program makes one Body step (the registry's "step" tool of test_body_program_manager).
PROJECT = {"id": "wheat-field", "intent": "wheat_seeds 0 in the inventory", "status": "active",
           "area": "wheat field", "program": {"code": "step(x=1)", "timeout_s": 60}}


def test_active_projects_are_idle_options_also_while_the_agent_thinks():
    profile = {"routine": "Tend my field by day.",
               "projects": [PROJECT, {**PROJECT, "id": "fence", "status": "paused"}]}
    options = rq.idle_options({"position": [0, 64, 0], "life_profile": profile})
    assert "need_wheat-field" in options and "need_fence" not in options
    assert "wheat_seeds 0 in the inventory" in options["need_wheat-field"]
    # A need is on offer, so the Body works on one rather than staying.
    assert "stay" not in options
    # The ladder runs while the Agent thinks.
    thinking = rq.idle_options({"position": [0, 64, 0], "life_profile": profile, "agent_thinking": True})
    assert "need_wheat-field" in thinking and "call_agent" not in thinking


def test_ladder_items_are_offered_by_the_four_conditions_in_the_agents_order():
    walk = {"code": "fake()", "timeout_s": 60}
    profile = {"projects": [{**item, "owner": "body"} for item in (
        {"id": "smelt", "intent": "Smelt 24 raw_iron.", "status": "active", "program": walk,
         "when": "it is daytime and coal is in the inventory."},
        {"id": "mine-iron", "intent": "Collect 24 raw_iron", "status": "active", "program": walk},
        {"id": "portal", "intent": "Build a nether portal.", "status": "active", "when": "it is day"},
        {"id": "hunt", "intent": "Hunt cows.", "status": "active", "program": walk},
        {"id": "farm", "intent": "Farm.", "status": "active", "program": walk},
    )]}
    states = {"hunt": "failed", "farm": "running", "smelt": "offerable"}
    options = rq.ladder_options({"ladder_states": states}, profile)
    assert options == {
        "need_smelt": "Leave what I am doing and work on my project “smelt”: Smelt 24 raw_iron. "
                         "It fits when it is daytime and coal is in the inventory.",
        "need_mine-iron": "Leave what I am doing and work on my project “mine-iron”: Collect 24 raw_iron",
        "need_hunt": "Leave what I am doing and work on my project “hunt”: Hunt cows.",
    }
    # The Body's own items are not withheld by the Agent's hold.
    assert rq.ladder_options({"ladder_states": states, "ladder_held": True}, profile) == options


def test_item_whose_measured_or_checked_goal_already_holds_is_not_offered():
    items = [{**PROJECT, "id": "iron", "measure": {"count": "iron_ingot", "target": 24}},
             {**PROJECT, "id": "coal", "measure": {"count": "coal", "target": 8}}]
    profile = {"projects": items}
    assert rq.ladder_options({"inventory": {"iron_ingot": 35, "coal": 8}}, profile) == {}
    assert list(rq.ladder_options({"inventory": {"iron_ingot": 23, "coal": 7}}, profile)) == [
        "need_iron", "need_coal"]


def test_dusk_choice_says_how_far_the_owned_bed_is_and_when_sleep_opens():
    facts = {"pos": [0.5, 64.5, 0.5], "dimension": "minecraft:overworld", "time": 12540,
             "own_beds": [{"pos": [3, 64, 4], "block": "red_bed"}, {"pos": [60, 64, 60], "block": "blue_bed"}]}
    assert rq.life_surroundings(facts)["bed"] == (
        "Your nearest recorded bed is 5.0 blocks away at [3, 64, 4]. The bed accepts sleep by the clock in 2 ticks.")
    assert "sleep window" in rq.owned_bed_sentence({**facts, "time": 12542})
    nether_bed = rq.owned_bed_sentence({**facts, "dimension": "minecraft:the_nether"})
    assert nether_bed.startswith("Your nearest recorded bed is 5.0 blocks away")
    assert "sleep by the clock" not in nether_bed


def test_project_frame_adds_life_facts_and_putting_it_down():
    facts = {"time": 12500, "position": [0, 64, 0], "life_intent": "Home before dark.",
             "nearby_entities": [{"type": "minecraft:player", "name": "qwait", "pos": [3, 64, 4]}]}
    state, options = rq.project_frame({"task": "my project"}, {"keep_going": "k", "call_agent": "c"}, facts)
    assert list(options) == ["keep_going", "put_down", "call_agent"]
    assert state["daylight"] == "It is dusk; night falls soon."
    assert state["players"] == "Player qwait is 5 blocks away."
    assert state["life_intent"] == "This is the idle-life intention: “Home before dark.”."


class Trace:
    def __init__(self):
        self.events = []

    def emit(self, event, **payload):
        self.events.append((event, payload))


class Decision:
    async def ask(self, payload, *, priority=None):
        return SimpleNamespace(choice="step_done", raw={"choice": "step_done"})


def manager_with(tmp_path, run_tool):
    trace, woken, holders = Trace(), [], []
    runtime = SimpleNamespace(
        body_control=BodyControl(), decision_client=Decision(), trace=trace, responses_kernel=None,
        last_known_body_state={}, registry=_registry(), weld_context=None, notify_reflex_fact=woken.append,
        life_store=LifeStore(tmp_path, RuntimeScope("s", "w", "LifeBot")),
    )

    runtime.work_records = WorkRecordStore(trace.emit)
    runtime.body = SimpleNamespace(get_reflex_facts=lambda: {
        **runtime.last_known_body_state, "sampled_at_ms": time() * 1000})

    async def read(getter):
        return getter()

    runtime._read_lane = SimpleNamespace(run=read)

    async def wrapped(tool, callback, *args, **kwargs):
        holders.append((kwargs.get("claim_holder"), kwargs.get("supervision_context", {}).get("is_life_project")))
        return await run_tool(tool, callback, *args, **kwargs)

    runtime.run_tool = wrapped
    return ReflexManager(runtime), runtime, woken, holders


def test_a_finished_project_without_a_measure_is_recorded_as_ran_unproven(tmp_path):
    async def scenario():
        async def run_tool(tool, callback, *args, **kwargs):
            return {"success": True, "reason": "done", "metrics": {}}

        manager, runtime, woken, holders = manager_with(tmp_path, run_tool)
        manager.bind_loop(asyncio.get_running_loop())
        assert manager.start_project(PROJECT) is not None
        for _ in range(50):
            await asyncio.sleep(0.01)
            if woken:
                break
        await manager.close()
        return runtime, woken, holders

    runtime, woken, holders = asyncio.run(scenario())
    assert holders == [("life", True)]
    # Decision's run of an item with no measure or until: a notice, not a failure that wakes the Agent.
    assert woken[0]["kind"] == "life_project" and woken[0]["status"] == "ran_unproven" and not woken[0]["wake"]
    row = runtime.life_store.project_results("wheat-field")[-1]
    assert row["execution_result"] == "completed" and row["goal_result"] == "ran_unproven"
    assert row["outcome"] == "ran_unproven" and "failure" not in row
    assert runtime.body_control.snapshot().holder == "none"


def test_program_argument_validation_is_reported_once_per_written_item(tmp_path):
    from tests.unit.test_body_program import REGISTRY

    async def scenario():
        async def run_tool(*args, **kwargs):
            raise AssertionError("invalid arguments must fail before dispatch")

        manager, runtime, woken, holders = manager_with(tmp_path, run_tool)
        runtime.registry = REGISTRY
        store = runtime.life_store
        manager.bind_loop(asyncio.get_running_loop())
        project = {"id": "dig", "intent": "dig stone", "program": {"code": "dig('stone', unknown=0)"}}
        store.update_project("upsert", project, expected_revision=0, reason="add")
        project = store.profile()["projects"][0]
        first = manager.start_project(project)
        assert first is None
        assert store.project_state(project)["state"] == "invalid_program"
        assert manager.start_project(project) is None
        assert not holders and len(store.project_results("dig")) == 1
        assert len(woken) == 1 and "unknown" in woken[0]["ended"]["reason"]
        store.update_project("upsert", {"id": "dig", "program": {"code": "report('revised')"}},
                             expected_revision=1, reason="rewrite")
        assert store.project_state(project)["state"] == "offerable"
        await manager.close()

    asyncio.run(scenario())


def test_ending_a_program_does_not_complete_an_unmet_measured_goal(tmp_path):
    async def scenario():
        async def run_tool(*args, **kwargs):
            return {"success": True, "reason": "done", "metrics": {}}

        manager, runtime, _, _ = manager_with(tmp_path, run_tool)
        store = runtime.life_store
        project = {**PROJECT, "measure": {"count": "wheat", "target": 4}}
        store.update_project("upsert", {k: v for k, v in project.items() if k != "area"},
                             expected_revision=0, reason="add")
        runtime.last_known_body_state = {"inventory": {"wheat": 3}}
        manager.bind_loop(asyncio.get_running_loop())
        project = store.profile()["projects"][0]
        first = manager.start_project(project)
        await manager._activities[first].task
        end = store.project_results(project["id"])[-1]
        assert end["outcome"] == "not_completed" and end["goal_verdict"] == "false"
        assert store.project_state(project)["state"] == "offerable"
        assert end["goal_facts"]["gap"] == 1
        runtime.last_known_body_state = {"inventory": {"wheat": 4}}
        second = manager.start_project(project)
        await manager._activities[second].task
        assert store.project_results(project["id"])[-1]["outcome"] == "completed"
        await manager.close()

    asyncio.run(scenario())


def test_a_walking_ladder_item_keeps_the_body_busy(tmp_path):
    # A resting Agent's heartbeat waits while the Body walks a ladder item:
    # the reflex layer has it, and its end is a notice.
    async def scenario():
        release = asyncio.Event()

        async def run_tool(tool, callback, *args, **kwargs):
            await release.wait()
            return {"success": True, "reason": "done", "metrics": {}}

        manager, runtime, woken, _ = manager_with(tmp_path, run_tool)
        manager.bind_loop(asyncio.get_running_loop())
        idle_before = manager.body_busy()
        manager.start_project(PROJECT)
        for _ in range(50):
            await asyncio.sleep(0.01)
            if manager.body_busy():
                break
        walking = manager.body_busy()
        timeline = manager.body_timeline()
        assert timeline["idle_since"] is None and timeline["busy_since"] is not None
        assert timeline["runs"] == 1
        release.set()
        for _ in range(50):
            await asyncio.sleep(0.01)
            if woken:
                break
        idle_after = manager.body_busy()
        await manager.close()
        return idle_before, walking, idle_after

    idle_before, walking, idle_after = asyncio.run(scenario())
    assert idle_before is False and idle_after is False
    assert walking is True  # not the Agent's own plan, but the Body is busy


def test_a_project_put_down_is_recorded_without_waking_the_agent(tmp_path):
    async def scenario():
        manager = None

        async def run_tool(tool, callback, *args, **kwargs):
            # Decision picked "put the project down" in the running frame.
            manager.put_down_project()
            return {"success": False, "reason": "stopped_by_decision", "metrics": {
                "direct_call_handoff": {"facts": {"reason": "decision_put_down",
                                                  "decision": {"choice": "call_agent"}}}}}

        manager, runtime, woken, _ = manager_with(tmp_path, run_tool)
        manager.bind_loop(asyncio.get_running_loop())
        manager.start_project(PROJECT)
        for _ in range(50):
            await asyncio.sleep(0.01)
            if runtime.life_store.project_results("wheat-field"):
                break
        await manager.close()
        return runtime, woken

    runtime, woken = asyncio.run(scenario())
    assert runtime.life_store.project_results("wheat-field")[-1]["outcome"] == "put_down"
    # A notice the Agent reads on its next turn, not a wake.
    assert [(fact["status"], fact["wake"]) for fact in woken] == [("put_down", False)]


def test_idle_life_starts_a_project_before_the_agent_has_ever_spoken(tmp_path):
    # Decision chose the project 237 times, but the manager had
    # no loop yet because no Agent turn had run, and nothing ever started.
    from minebot.app.body_loop import BodyLoop

    async def scenario():
        async def run_tool(tool, callback, *args, **kwargs):
            return {"success": True, "reason": "done", "metrics": {}}

        manager, runtime, woken, holders = manager_with(tmp_path, run_tool)
        runtime.reflex_manager = manager
        loop = BodyLoop.__new__(BodyLoop)
        loop.runtime = runtime
        loop._start_project("wheat-field", {"life_profile": {"projects": [PROJECT]}})
        for _ in range(50):
            await asyncio.sleep(0.01)
            if woken:
                break
        await manager.close()
        return holders, woken

    holders, woken = asyncio.run(scenario())
    assert holders == [("life", True)]
    assert woken and woken[0]["facts"]["execution_result"] == "completed"


def test_a_running_project_stops_when_the_agent_starts_thinking(tmp_path):
    async def scenario():
        release = asyncio.Event()
        stops = []

        async def run_tool(tool, callback, *args, **kwargs):
            await release.wait()
            return {"success": True, "reason": "done", "metrics": {}}

        manager, runtime, woken, _ = manager_with(tmp_path, run_tool)

        async def cancel(reason, **kwargs):
            stops.append(reason)
            runtime.body_control.settle()
            return {"settled": True}

        runtime.cancel_active_execution_with_facts = cancel
        manager.bind_loop(asyncio.get_running_loop())
        manager.start_project(PROJECT)
        await asyncio.sleep(0.05)
        assert manager.yield_life("agent_thinking", cause=InterruptionCause.AGENT_PROGRAM_ARRIVAL) is True
        await asyncio.sleep(0.05)
        await manager.close()
        return runtime, stops, woken

    runtime, stops, woken = asyncio.run(scenario())
    assert stops == ["agent_thinking"]
    assert runtime.life_store.project_results("wheat-field")[-1] == {
        **runtime.life_store.project_results("wheat-field")[-1], "outcome": "yielded", "reason": "agent_thinking"}
    assert woken == []


def test_the_agents_program_running_is_a_run_going_on(tmp_path):
    # The idle loop asks no frame while a run goes on, the Agent's program as a life project's.
    async def scenario():
        release = asyncio.Event()

        async def run_tool(tool, callback, *args, **kwargs):
            await release.wait()
            return {"success": True, "reason": "done", "metrics": {}}

        manager, runtime, woken, holders = manager_with(tmp_path, run_tool)
        manager.bind_loop(asyncio.get_running_loop())
        receipt = manager.agent_program("step(x=1)", "stone 1 in the inventory", timeout_s=4)
        await asyncio.sleep(0.05)
        during = manager.project_running()
        release.set()
        for _ in range(100):
            await asyncio.sleep(0.01)
            if manager.project_running() is None:
                break
        after = manager.project_running()
        await manager.close()
        return receipt, during, after

    receipt, during, after = asyncio.run(scenario())
    assert during == receipt["metrics"]["activity_id"]
    assert after is None


def test_a_project_whose_only_step_failed_ends_not_completed_with_that_steps_reason(tmp_path):
    """Ladder items with no measure whose one use_on_block failed still ended completed / ran_unproven."""
    async def scenario():
        async def run_tool(tool, callback, *args, **kwargs):
            return {"success": False, "reason": "bucket_obstructed", "metrics": {}}

        manager, runtime, woken, _holders = manager_with(tmp_path, run_tool)
        manager.bind_loop(asyncio.get_running_loop())
        assert manager.start_project(PROJECT) is not None
        for _ in range(50):
            await asyncio.sleep(0.01)
            if woken:
                break
        await manager.close()
        return runtime, woken

    runtime, woken = asyncio.run(scenario())
    assert woken[0]["status"] != "ran_unproven"
    row = runtime.life_store.project_results("wheat-field")[-1]
    assert row["goal_result"] == "not_completed" and row["outcome"] != "ran_unproven"
    assert "bucket_obstructed" in row["reason"]
