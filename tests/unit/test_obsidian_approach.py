"""Real composition and objective adapter with controlled terrain and movement."""

from minebot.app.phase1_runtime import _approach_any_tool
from minebot.body.objective_navigation import ObjectiveNavigationTransactions
from minebot.brain.composition import collect_resource_observation_projector
from minebot.contract import ToolResult
from minebot.contract.execution import tool_observation_scope
from minebot.contract.messages import SERVER_GOAL_SET_LIMIT
from minebot.game.real_client_body import _goal_objective
from tests.unit.test_collect_obsidian import GROUND, World, collect, used
from tests.unit.test_objective_navigation import MovingObjectiveBody


class Floor(World):
    def __init__(self, n=1):
        super().__init__({"diamond_pickaxe": 1}, pool=False, pond=False)
        for x in range(n):
            self.blocks[x, GROUND, 0] = "obsidian"
            self.blocks[x, GROUND + 1, 0] = "water"
        self.routes = []

    def tools(self):
        return [*super().tools(), _approach_any_tool(self)]

    def navigate_to(self, goal, *, config, timeout_s):
        assert goal.mode == "any"
        batch = [g.pos for g in goal.goals]
        assert 1 <= len(batch) <= SERVER_GOAL_SET_LIMIT
        self.routes.append((batch, config.allow_swim))
        return self.walk(batch, config.allow_swim)

    def walk(self, batch, swim):
        return self.move_to({"pos": batch[-1]})


def stalled(entered=False):
    return ToolResult(
        False,
        "swim_route_not_found",
        True,
        metrics={
            "navigation": {
                "swim": {"stalled_at": [10, 64, 11], "stalled_mode": "dive", "entered_water": entered}
            }
        },
    )


def test_exact_alternatives_survive_to_client_in_one_action():
    body = MovingObjectiveBody()
    tool = _approach_any_tool(ObjectiveNavigationTransactions(body))
    assert not tool.sidecar.model_visible
    params = {"positions": [[3, 64, 4], [0, 64, 12]], "timeout_s": 30, "allow_swim": False}
    assert tool.callable(params).success
    (action,) = body.actions
    assert _goal_objective(action.params["goal"], None) == "any:near:3:64:4:0|near:0:64:12:0"
    assert action.params["allow_swim"] is False
    assert not tool.callable({**params, "positions": [[0, 0, 0]] * (SERVER_GOAL_SET_LIMIT + 1)}).success
    assert len(body.actions) == 1


def test_last_alternative_is_used_without_walking_to_all_other_stands():
    world = Floor()
    result = collect(world, 1)
    assert result.success, result.reason
    ((batch, swim),) = world.routes
    assert swim and len(batch) > 1
    assert result.metrics["cast"]["mines"][0]["stand"] == list(batch[-1])
    assert world.inventory_counts["obsidian"] == 1


def test_bank_stall_changes_route_and_success_replaces_the_failure():
    world = Floor()
    world.walk = lambda batch, swim: stalled() if swim else world.move_to({"pos": batch[0]})
    receipts = []
    with tool_observation_scope("collect", receipts.append):
        result = collect(world, 1)
    assert result.success, result.reason
    assert [swim for _, swim in world.routes] == [True, False]
    steps = [p["composition_step"] for p in receipts if "composition_step" in p]
    assert [s["tool"] for s in steps] == ["__approach_any", "__approach_any", "mine_block_collect"]
    assert steps[0]["stalled_at"] == [10, 64, 11] and not steps[0]["ok"]
    assert steps[-1]["ok"]
    assert (
        "last_approach" not in collect_resource_observation_projector(result.reason, result.metrics)["cast"]
    )


def test_submerged_miss_leaves_other_water_routes_available():
    world = Floor(10)
    world.walk = lambda batch, swim: (
        stalled(True) if len(world.routes) == 1 else world.move_to({"pos": batch[0]})
    )
    result = collect(world, 10)
    assert result.success, result.reason
    assert world.inventory_counts["obsidian"] == 10
    assert world.routes[1][1]
    assert set(world.routes[0][0]).isdisjoint(world.routes[1][0])


def test_failure_reports_real_obstacle_without_repeating_targets_after_partial_move():
    world = Floor(10)

    def miss(batch, swim):
        world.pos = (world.pos[0] + 1, 64, world.pos[2])
        return stalled(True)

    world.walk = miss
    result = collect(world, 10)
    assert result.reason == "mine_stand_unreachable"
    targets = [p for batch, _ in world.routes for p in batch]
    assert len(set(targets)) == len(targets) > SERVER_GOAL_SET_LIMIT
    assert not used(world, "mine_block_collect")
    cast = collect_resource_observation_projector(result.reason, result.metrics)["cast"]
    assert cast["last_approach"]["stalled_at"] == [10, 64, 11]


def test_nominal_arrival_cannot_substitute_for_actual_feet():
    world = Floor()
    world.walk = lambda *_: ToolResult(True, "arrived", False)
    result = collect(world, 1)
    assert result.reason == "mine_stand_unreachable"
    assert "stand_not_reached" in result.next_suggestion
    assert not used(world, "mine_block_collect")


def test_drying_floor_during_walk_invalidates_break():
    world = Floor()

    def dry(batch, swim):
        world.blocks[0, GROUND + 1, 0] = "air"
        world.blocks[0, GROUND - 1, 0] = "lava"
        return world.move_to({"pos": batch[0]})

    world.walk = dry
    assert not collect(world, 1).success
    assert not used(world, "mine_block_collect") and not world.lost


def test_supervised_collection_reaches_the_running_question_without_overwriting_native_progress(
    monkeypatch,
):
    import asyncio
    from types import SimpleNamespace as NS

    from minebot.app import direct_call_supervision
    from minebot.contract.execution import current_tool_observation

    async def run():
        world = Floor()
        world.walk = lambda batch, swim: stalled()
        observed = []

        async def lane(invoke, **kwargs):
            result = await asyncio.to_thread(invoke)
            await asyncio.sleep(0)
            record = supervisor.current
            assert record["action_id"] == "native"
            context = record["supervision_context"]
            request = supervisor._question(
                "collect",
                tool,
                params,
                {"facts": {}, "state": "running"},
                idle_s=0.1,
                purpose="running_frame",
                supervision_context=context,
            )
            observed.append(request["state"]["work"])
            return result

        def collect_now(tool, params):
            current_tool_observation()[1]({"action_id": "native"})
            return collect(world, params["count"])

        tool = NS(name="collect_resource")
        params = {"item": "obsidian", "count": 1}
        supervisor = direct_call_supervision.CallSupervisor(
            NS(
                direct_call_handoffs={},
                execution_lane=NS(run=lane),
                decision_client=NS(),
                trace=NS(emit=lambda *a, **k: None),
            )
        )
        monkeypatch.setattr(direct_call_supervision, "FAST_COMPLETION_GRACE_S", 5)
        result = await supervisor.run(
            tool,
            collect_now,
            (tool, params),
            call_id="collect",
            timeout_s=10,
            supervision_context={"is_agent_call": True, "intent": "Collect obsidian."},
        )
        assert result.reason == "mine_stand_unreachable"
        assert "swim_route_not_found" in observed[0] and "[10, 64, 11]" in observed[0]
        assert "Did not enter water" in observed[0] and "__approach_any" not in observed[0]

    asyncio.run(run())


def test_changed_footing_replans_without_abandoning_the_ore():
    world = Floor()

    def undermine(batch, swim):
        x, y, z = batch[0]
        if len(world.routes) == 1:
            world.blocks[x, y - 1, z] = "air"
        return world.move_to({"pos": batch[0]})

    world.walk = undermine
    result = collect(world, 1)
    assert result.success
    first, second = world.routes
    assert first[0][0] not in second[0]
    assert len(used(world, "mine_block_collect")) == 1
    assert result.metrics["cast"]["mines"][0]["stand"] == list(second[0][0])


def test_stand_in_reach_needs_no_navigation_and_box_limits_every_alternative():
    world = Floor()
    world.pos = (1.5, GROUND + 1, 0.5)
    assert collect(world, 1).success and not world.routes
    world = Floor()
    box = {"lo": [-2, GROUND, -2], "hi": [2, GROUND + 4, 2]}
    assert collect(world, 1, within=box).success
    assert world.routes
    assert all(-2 <= x <= 2 and -2 <= z <= 2 for batch, _ in world.routes for x, _, z in batch)
