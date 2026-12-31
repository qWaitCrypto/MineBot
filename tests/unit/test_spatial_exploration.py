"""explore_for: the client's frontier search, read by a Body program, its coverage kept with the world."""
import asyncio
import time

from minebot.app.body_program import Interpreter, ProgramRun, Result, parse_program, program_functions
from minebot.app.runner import _model_tool_payload
from minebot.app.spatial_exploration import SpatialExploration, covered_by_direction, spatial_exploration_tools
from minebot.app.world_record import WorldRecord, observe_tool_result
from minebot.brain.registry import ToolRegistry
from minebot.game.real_client_body import RealClientBody
from minebot.game.real_client_ipc import RealClientTerminal
from tests.unit.test_real_client_body import FakeClientIpc


def _explore(reason, *, match=None, east_new=3):
    """What FrontierSearch.facts() says at the end of a search."""
    sectors = {name: {"seen_now": 0, "new": 0, "seen_before": 0, "farthest": 0, "blocked": 0, "biomes": {}}
               for name in ("east", "southeast", "south", "southwest", "west", "northwest", "north", "northeast")}
    sectors["east"].update(seen_now=east_new, new=east_new, farthest=180, biomes={"plains": east_new})
    sectors["west"].update(seen_before=4)
    facts = {"origin": [0, 64, 0], "dimension": "minecraft:overworld", "sight": 48.0, "walked": 160,
             "cells_seen": east_new, "cells_new": east_new, "cell_size": 16, "by_direction": sectors,
             "creatures_seen": {"cow": 2, "zombie": 1},
             "seen_cells": [[x, 0] for x in range(1, east_new + 1)], "blocked_cells": [[0, 3]]}
    if match:
        facts["match"] = match
    return facts


class FrontierIpc(FakeClientIpc):
    """The client side: exploreFrontier answers with the facts the client reports."""

    def __init__(self, *ends):
        super().__init__()
        self.ends = list(ends)
        self.requests = []

    def action(self, name, params, *, action_id, timeout_ms, on_progress=None):
        self.requests.append((name, dict(params), timeout_ms))
        status, reason, explore = self.ends.pop(0)
        return RealClientTerminal(action_id, status, reason,
                                  {**self.state(), "explore": explore, "elapsed_ms": 61000, "reason": reason})


def _tools(ipc, world):
    body = RealClientBody("Explorer", ipc)
    registry = ToolRegistry()
    for tool in spatial_exploration_tools(SpatialExploration(body, coverage=world.coverage)):
        registry.register(tool)
    return registry


class ToolHost:
    """A ProgramHost whose Body steps call the registered tools, as the ladder step path does."""

    def __init__(self, registry, world):
        self.registry = registry
        self.world = world

    async def body_step(self, tool, args, line):
        registered = self.registry.get(tool)
        result = registered.callable(dict(args))
        observe_tool_result(self.world, tool, args, result, "minecraft:overworld")
        payload = _model_tool_payload(tool, result.to_payload(), trace_ref="t", projector=registered.projector)
        step = Result.from_payload(tool, payload)
        step.dimension = "minecraft:overworld"
        return step

    async def read(self, tool, args):
        return Result(True, "read", tool=tool)

    async def facts(self):
        return {"health": 20, "dimension": "minecraft:overworld"}

    async def judge_goal(self, reason):
        return None

    def now(self):
        return time.monotonic()


def _program(code, registry, world):
    functions = program_functions(registry)
    program = parse_program(code, functions)
    run = ProgramRun("p1", code, "pearls", 60.0)
    events = []
    asyncio.run(Interpreter(program, run, ToolHost(registry, world), functions,
                            emit=lambda event, **payload: events.append((event, payload))).run())
    return run, events


def test_a_program_searches_on_after_the_budget_and_reads_coverage_and_the_match(tmp_path):
    world = WorldRecord(tmp_path / "w.world.jsonl")
    match = {"kind": "entity", "name": "enderman", "pos": [210, 64, 4], "distance": 31.0}
    ipc = FrontierIpc(("failed", "budget_spent", _explore("budget_spent")),
                      ("completed", "found", _explore("found", match=match, east_new=2)))
    registry = _tools(ipc, world)
    run, events = _program(
        "r = explore_for(entity_targets=['enderman'], direction='east', dark=True)\n"
        "east = r.got['explore']['by_direction']['east']\n"
        "report(first=r.reason, east_new=east['new'], creatures=r.got['explore']['creatures_seen'])\n"
        "if not r and r.reason == 'budget_spent':\n"
        "    r = explore_for(entity_targets=['enderman'], direction='east', dark=True)\n"
        "report(second=r.reason, match=r.got['match'])\n",
        registry, world)
    reports = [payload for event, payload in events if event == "report"] or run.reports
    text = str(reports)
    assert "budget_spent" in text and "east_new" in text and "'cow': 2" in text
    assert "found" in text and "enderman" in text and "[210, 64, 4]" in text
    first, second = ipc.requests[0][1], ipc.requests[1][1]
    assert first["entity_targets"] == ["enderman"] and first["direction"] == "east" and first["dark"] is True
    # The second search starts from the ground the first one saw.
    assert first["seen"] == [] and sorted(second["seen"]) == [[1, 0], [2, 0], [3, 0]]


def test_three_new_search_areas_can_precede_a_match_in_one_program(tmp_path):
    world = WorldRecord(tmp_path / "w.world.jsonl")
    results = []
    # Three surveys report 30, 23 and 12 new cells.
    for z, n in enumerate((30, 23, 12)):
        area = _explore("budget_spent", east_new=n)
        area["seen_cells"] = [[x, z] for x in range(n)]
        results.append(("failed", "budget_spent", area))
    match = {"kind": "entity", "name": "sheep", "pos": [210, 64, 4], "distance": 31.0}
    ipc = FrontierIpc(*results, ("completed", "found", _explore("found", match=match)))
    run, _ = _program("for i in range(4):\n    r = explore_for(entity_targets=['sheep'], max_distance=60)\n"
                      "    if r.ok:\n        report(r.target)\n        break", _tools(ipc, world), world)
    assert len(ipc.requests) == 4 and run.steps[-1].ok and "sheep" in str(run.reports)
    assert [s.detail["search"]["cells_new"] for s in run.steps[:3]] == [30, 23, 12]


def test_the_agent_reads_coverage_facts_without_the_cell_lists(tmp_path):
    world = WorldRecord(tmp_path / "w.world.jsonl")
    registry = _tools(FrontierIpc(("failed", "no_route", _explore("no_route"))), world)
    tool = registry.get("explore_for")
    result = tool.callable({"block_targets": ["#logs"], "space": "surface"})
    assert not result.success and result.reason == "no_route"
    shown = tool.projector(result.reason, result.metrics)
    assert shown["explore"]["by_direction"]["west"]["seen_before"] == 4
    assert "seen_cells" not in shown["explore"] and "blocked_cells" not in shown["explore"]
    assert "seen_cells" in result.metrics["explore"]


def test_coverage_survives_a_reopen_and_old_ground_is_walked_again(tmp_path):
    path = tmp_path / "w.world.jsonl"
    first = WorldRecord(path)
    first.coverage_seen("overworld", [[1, 0], [2, 0]], at=1000.0)
    first.coverage_seen("minecraft:overworld", [[2, 0], [3, 0]], at=2000.0)
    first.coverage_seen("the_nether", [[9, 9]], at=2000.0)
    first.flush()
    reopened = WorldRecord(path)
    assert reopened.coverage("overworld") == {(1, 0): 1000.0, (2, 0): 2000.0, (3, 0): 2000.0}
    assert reopened.coverage("minecraft:the_nether") == {(9, 9): 2000.0}
    reopened._compact()
    assert WorldRecord(path).coverage("overworld") == reopened.coverage("overworld")
    # Ground seen longer ago than revisit_after_s goes back to the frontier.
    ipc = FrontierIpc(("failed", "budget_spent", _explore("budget_spent")))
    registry = _tools(ipc, reopened)
    now = time.time()
    reopened.coverage_seen("overworld", [[5, 5]], at=now - 10)
    reopened.coverage_seen("overworld", [[6, 6]], at=now - 5000)
    registry.get("explore_for").callable({"revisit_after_s": 600})
    assert ipc.requests[0][1]["seen"] == [[5, 5]]


def test_observe_environment_counts_covered_ground_by_direction():
    now = 10_000.0
    cells = {(3, 0): now - 60, (5, 0): now - 600, (-4, 0): now - 30, (40, 40): now}
    covered = covered_by_direction(cells, [8, 64, 8], now)
    assert covered["east"]["cells"] == 2 and covered["east"]["newest_age_s"] == 60
    assert covered["west"]["cells"] == 1 and "southeast" not in covered


def test_ceiling_columns_keep_blockage_and_drop_out_of_floor_heights(tmp_path):
    class Room(FakeClientIpc):
        def world_read(self, scope, params):
            if scope != "environment":
                return super().world_read(scope, params)
            probes = [
                {"xz": [16, 0], "loaded": True, "biome": "nether_wastes", "blocked_by": "stone",
                 "blocked_y": 120, "standable": False},
                {"xz": [32, 0], "loaded": True, "biome": "nether_wastes", "surface_pos": [32, 115, 0],
                 "surface_block": "basalt", "standable": True},
                {"xz": [48, 0], "loaded": True, "biome": "nether_wastes", "no_floor": True, "standable": False},
                {"xz": [64, 0], "loaded": False},
            ]
            return {"ok": True, "complete": True, "data": {
                "pos": [0, 120, 0], "dimension": "minecraft:the_nether", "surface": {"has_ceiling": True},
                "samples": probes}}

    result = _tools(Room(), WorldRecord(tmp_path / "w.world.jsonl")).get("observe_environment").callable({"radius": 64})
    assert result.success
    east = result.metrics["directions"]["east"]
    assert east["height_range"] == [115, 115] and east["surface_blocks"] == {"basalt": 1}
    assert east["biomes"] == {"nether_wastes": 3}
    assert east["blocked_samples"] == east["no_floor_samples"] == east["unloaded_samples"] == 1
    assert east["examples"][0]["blocked_by"] == "stone" and east["examples"][0]["xz"] == [16, 0]
    assert "feet" in result.metrics["coordinates"]


def test_an_invalid_request_is_refused_before_the_body_moves(tmp_path):
    ipc = FrontierIpc()
    registry = _tools(ipc, WorldRecord(tmp_path / "w.world.jsonl"))
    result = registry.get("explore_for").callable({"timeout_s": 900})
    assert result.reason == "exploration_request_invalid" and ipc.requests == []


def test_a_search_that_starts_where_the_last_ended_is_given_the_way_it_went(tmp_path):
    world = WorldRecord(tmp_path / "w.world.jsonl")
    went_south = {**_explore("budget_spent"), "net": 90, "heading_deg": 90}
    ipc = FrontierIpc(("failed", "budget_spent", went_south), ("failed", "budget_spent", _explore("budget_spent")))
    registry = _tools(ipc, world)
    first = registry.get("explore_for").callable({"entity_targets": ["sheep"], "max_distance": 90})
    assert first.metrics["explore"]["net"] == 90
    registry.get("explore_for").callable({"entity_targets": ["sheep"], "max_distance": 90})
    # The client ends each search where the Body stands now, so the second starts there.
    assert "heading_deg" not in ipc.requests[0][1] and ipc.requests[1][1]["heading_deg"] == 90


def test_floor_span_reaches_the_report_and_live_radar():
    from types import SimpleNamespace
    from minebot.brain.plain_facts import fact_message
    from minebot.spatial_sense import render_surroundings
    from tests.unit.test_radar_combined import combined_scan, flat_world, ORIGIN

    east = {"first_step": 1, "floor_dy": -1, "drop": "20", "width": 5, "support_step": 6,
            "fluid": "lava", "fluid_below_floor": 4, "feet": "A", "head": "T"}
    summary = {"pos": [0, 64, 0], "floor_spans": {"E": east, "W": {"observed_width": 3}}}
    body = SimpleNamespace(perceive=lambda name, _: SimpleNamespace(ok=True, data=summary))
    observe = spatial_exploration_tools(SpatialExploration(body))[0]
    payload = _model_tool_payload(observe.name, observe.callable({}).to_payload(),
                                  trace_ref="r", projector=observe.projector)
    text = fact_message("I saw", Result.from_payload(observe.name, payload).compact())
    assert all(word in text for word in ("width", "5", "support_step", "6", "drop", "20", "lava",
                                           "fluid_below_floor", "observed_width")), text
    view = combined_scan(flat_world(), ORIGIN)
    view["rays"][2].update(drop="1:20", floor_span=east, walkable=0)
    view["rays"][6].update(drop="1:>32", floor_span={"observed_width": 3}, walkable=0)
    radar = render_surroundings(view, "E")
    assert "Missing floor steps at that height: E=5 W>=3" in radar


def test_found_exploration_reports_target_separately_from_where_the_search_stopped(tmp_path):
    world = WorldRecord(tmp_path / "w.world.jsonl")
    match = {"kind": "entity", "name": "rabbit", "pos": [158, 74, -56], "distance": 47.6}
    ipc = FrontierIpc(("completed", "found", _explore("found", match=match)))
    run, _ = _program("r = explore_for(entity_targets=['rabbit'])\n"
                      "report(r)\nreport(target=r.target, pos=r.position, matches=r.matches, end=r.final_position)",
                      _tools(ipc, world), world)
    assert run.reports[0]["said"]["match"] == match
    assert run.reports[1]["target"] == match and run.reports[1]["matches"] == [match]
    assert run.reports[1]["pos"] == match["pos"]
    assert run.reports[1]["end"] == [4.5, 70.0, 9.5]
    assert run.summary()["steps"][0]["match"] == match


def test_exploration_ends_without_a_target_but_carries_the_terrain_it_saw(tmp_path):
    world = WorldRecord(tmp_path / "w.world.jsonl")
    ipc = FrontierIpc(("failed", "budget_spent", _explore("budget_spent", east_new=13)))
    run, _ = _program("r = explore_for(block_targets=['#logs'])\n"
                      "report(r)\nreport(r.position, r.matches, r.coverage['cells_new'])",
                      _tools(ipc, world), world)
    report = run.reports[0]["said"]
    assert report["ok"] is False and report.get("match") is None
    assert report["explore"]["creatures_seen"] == {"cow": 2, "zombie": 1}
    assert report["explore"]["by_direction"]["east"]["biomes"] == {"plains": 13}
    assert run.reports[1]["said"] == [None, [], 13]
    assert "seen_cells" not in str(report) and "blocked_cells" not in str(report)
    assert run.summary()["steps"][0]["search"]["cells_new"] == 13
    assert "13 new of 13 cells" in run.recent_work()["text"]


def test_plain_exploration_step_preserves_witnessed_findings_without_a_report(tmp_path):
    world = WorldRecord(tmp_path / "w.world.jsonl")
    facts = _explore("budget_spent")
    facts["creature_samples"] = {"cow": {"pos": [22, 64, 3], "age_s": 8}}
    facts["biome_samples"] = {"plains": [24, 65, 8]}
    ipc = FrontierIpc(("failed", "budget_spent", facts))
    run, _ = _program("explore_for(block_targets=['#logs'])", _tools(ipc, world), world)
    step = run.summary()["steps"][0]
    assert step["reason"] == "budget_spent" and "match" not in step
    assert step["search"]["creature_samples"] == facts["creature_samples"]
    assert step["search"]["biome_samples"] == facts["biome_samples"]
    assert "seen_cells" not in str(step)


def test_one_walk_can_prefer_several_biomes_without_treating_a_hint_as_a_match(tmp_path):
    world = WorldRecord(tmp_path / "w.world.jsonl")
    ipc = FrontierIpc(("failed", "budget_spent", _explore("budget_spent")),
                      ("failed", "budget_spent", _explore("budget_spent")))
    registry = _tools(ipc, world)
    hints = ["plains", "forest", "birch_forest", "taiga", "savanna", "meadow", "sunflower_plains",
             "dark_forest", "sparse_jungle", "old_growth_pine_taiga", "flower_forest"]
    run, _ = _program(f"r = explore_for(biome={hints!r}, block_targets=['#logs'])\n"
                      "report(r.reason, bool(r))\n"
                      "explore_for(biome='taiga')", registry, world)
    assert len(ipc.requests) == 2, run.end_reason
    assert ipc.requests[0][1]["biome"] == hints
    assert ipc.requests[0][1]["block_targets"] == ["#logs"]
    assert ipc.requests[1][1]["biome"] == "taiga"
    assert "budget_spent" in str(run.reports) and "False" in str(run.reports)


def test_floor_coordinates_across_gaps_use_the_sample_not_current_feet():
    from types import SimpleNamespace
    from minebot.contract.compass import DIRECTIONS
    from minebot.spatial_sense import span_positions
    from tests.unit.test_radar_combined import combined_scan, flat_world, ORIGIN, render_surroundings

    north = {"first_step": 3, "floor_dy": -1, "width": 9, "support_step": 12, "drop": "5"}
    spans = {"origin": [128, 181, 135], "N": north, "W": {"observed_width": 4, "first_step": 1, "floor_dy": 1}}
    body = SimpleNamespace(perceive=lambda *args: SimpleNamespace(
        ok=True, data={"pos": [120, 180, 132], "floor_spans": spans}))
    result = SpatialExploration(body).observe().metrics["floor_spans"]
    assert result["N"]["gap_start"] == [128, 180, 132]
    assert result["N"]["next_solid"] == [128, 180, 123]
    assert result["W"]["gap_start"] == [127, 182, 135] and "next_solid" not in result["W"]
    assert "gap_start" not in north
    for direction, (dx, dz) in DIRECTIONS.items():
        assert span_positions([-2, 5, -6], direction, dict(north, floor_dy=1))["next_solid"] == [
            -2 + 12 * dx, 6, -6 + 12 * dz]
    assert "next_solid" not in span_positions([0, 0, 0], "NE", dict(north, width=10))
    assert span_positions(None, "S", north) == {}

    view = combined_scan(flat_world(), ORIGIN)
    view["rays"][0].update(drop="3:5", floor_span=north, walkable=2)
    radar = render_surroundings(view, "S", origin=spans["origin"])
    assert "N=9" in radar
    from minebot.token_count import encoding
    if encoding(download=False):
        assert "N=128,180,123" in radar


def _instant(entity_id, *, new=0, walked=0, origin=(4, 70, 9)):
    match = {"kind": "entity", "name": "cow", "id": entity_id, "pos": [4, 81, 9]}
    facts = _explore("found", match=match, east_new=new)
    return "completed", "found", dict(facts, walked=walked, origin=list(origin))


def test_stationary_matches_accumulate_until_the_search_moves(tmp_path):
    world = WorldRecord(tmp_path / "w.world.jsonl")
    ipc = FrontierIpc(_instant("a", new=9), _instant("b"), _instant("c", walked=12), _instant("a"))
    search = _tools(ipc, world).get("explore_for").callable
    args = {"entity_targets": ["cow"], "exclude_entity_ids": ["other"]}
    for _ in range(4):
        assert search(args).success
    assert [p["exclude_entity_ids"] for _, p, _ in ipc.requests] == [
        ["other"], ["other", "a"], ["other", "a", "b"], ["other"]]
    assert args["exclude_entity_ids"] == ["other"]


def test_repeated_stationary_success_stops_even_with_reads_between_searches(tmp_path):
    world = WorldRecord(tmp_path / "w.world.jsonl")
    # Simulate a client ignoring exclusions. Only the last three searches have no new cells.
    ipc = FrontierIpc(_instant("a", new=9), *[_instant("a") for _ in range(4)])
    run, _ = _program("for i in range(5):\n    observe_environment()\n    explore_for(entity_targets=['cow'])",
                      _tools(ipc, world), world)
    assert len(ipc.requests) == 4
    assert "exclude_entity_ids" in run.end_reason and "move_to" in run.end_reason and "id=a" in run.end_reason


def test_new_match_position_or_search_parameters_break_a_stationary_streak(tmp_path):
    world = WorldRecord(tmp_path / "w.world.jsonl")
    ipc = FrontierIpc(_instant("b"), _instant("a"), _instant("a"), _instant("a"), _instant("a"),
                      _instant("a", origin=(5, 70, 9)))
    run, _ = _program("for d in [40,40,40,50,50,50]:\n    explore_for(entity_targets=['cow'], max_distance=d)\n"
                      "report(done=True)", _tools(ipc, world), world)
    assert run.reports


def test_auto_exclusions_are_local_to_recent_searches(tmp_path, monkeypatch):
    world = WorldRecord(tmp_path / "w.world.jsonl")
    ipc = FrontierIpc(*[_instant("a") for _ in range(5)])
    search = _tools(ipc, world).get("explore_for").callable
    state = ipc.state()
    monkeypatch.setattr(ipc, "state", lambda: dict(state))
    start = time.monotonic()
    for dx, dimension, elapsed in [(0, "overworld", 0), (1, "overworld", 1), (5, "overworld", 2),
                                   (5, "the_nether", 3), (5, "the_nether", 35)]:
        state.update(position=[4.5 + dx, 70, 9.5], dimension="minecraft:" + dimension)
        with monkeypatch.context() as patch:
            patch.setattr(time, "monotonic", lambda t=start + elapsed: t)
            assert search({"entity_targets": ["cow"]}).success
    assert [p.get("exclude_entity_ids") for _, p, _ in ipc.requests] == [None, ["a"], None, None, None]


def test_failed_frontier_walk_reports_local_extent_to_program(tmp_path):
    world = WorldRecord(tmp_path / "w.world.jsonl")
    ipc = FrontierIpc(("failed", "no_route", dict(_explore("no_route"), walked=3, net=2)))
    run, _ = _program("explore_for(block_targets=['nether_bricks'], direction='south')", _tools(ipc, world), world)
    hint = run.steps[0].detail["next"]
    assert "3 blocks" in hint and "dig" in hint and "direction" in hint


def test_stationary_search_after_no_route_keeps_the_previous_match_excluded(tmp_path):
    world = WorldRecord(tmp_path / "w.world.jsonl")
    miss = ("failed", "no_route", dict(_explore("no_route"), walked=0, cells_new=0))
    ipc = FrontierIpc(_instant("a"), miss, _instant("b"))
    run, _ = _program("for i in range(3):\n    explore_for(entity_targets=['cow'])", _tools(ipc, world), world)
    assert ipc.requests[2][1]["exclude_entity_ids"] == ["a"]
    assert run.progress_at is None
    moved, _ = _program("explore_for(entity_targets=['cow'])", _tools(FrontierIpc(_instant("b", walked=4)), world), world)
    assert moved.progress_at is not None
