"""Building from a cell list: each cell brought to its wanted block, air included, and every cell read back."""
from minebot.body import BlockWork
from minebot.contract import Event, Result, ToolResult
from tests.unit.test_work_runtime import FakeBody

# A frame four wide and five high on the plane z = 1, bottom-west corner at (1, 64, 1);
# the opening inside is two wide and three high.
SITE = (1, 64, 1)
FRAME = [(dx, dy) for dy in range(5) for dx in range(4) if dx in (0, 3) or dy in (0, 4)]
OPENING = [(dx, dy) for dx in (1, 2) for dy in (1, 2, 3)]


def frame_cells():
    x, y, z = SITE
    cells = [((x + dx, y + dy, z), "cobblestone" if dx in (0, 3) and dy in (0, 4) else "obsidian")
             for dx, dy in FRAME]
    return [((x + dx, y + dy, z), "air") for dx, dy in OPENING] + cells


def world(extra=None):
    blocks = {(x, 63, z): ("stone", "SOLID") for x in range(-2, 8) for z in range(-2, 5)}
    blocks.update(extra or {})
    return blocks


class Body(FakeBody):
    """The fake world body; placing or mining a cell in unreachable fails as the client reports an out-of-reach cell."""

    def __init__(self, blocks, unreachable=()):
        super().__init__(blocks=blocks)
        self.state_pos = (2.5, 66.0, -0.5)
        self.unreachable = {tuple(cell) for cell in unreachable}

    def execute(self, action):
        if action.name in {"placeBlock", "mineBlock"} and tuple(action.params["target"]) in self.unreachable:
            self.actions.append(action)
            name = "placeDone" if action.name == "placeBlock" else "mineDone"
            self.terminal = Event(seq=1, tick=10, bot="Bot1", name=name,
                                  data={"action_id": action.id, "success": False, "stopped_reason": "target_out_of_reach"})
            return Result(id=action.id, bot="Bot1", type="result", ok=True, accepted=True, complete=True,
                          data={"action": action.name})
        return super().execute(action)


def outcome(result, pos):
    return next(cell for cell in result.metrics["cells"] if tuple(cell["pos"]) == tuple(pos))


class SuspendedWork(BlockWork):
    """Simulate a server refusing a placement until a particular face exists."""
    def __init__(self, body, supports):
        super().__init__(body)
        self.supports = supports
        self.attempts = []

    def place_block(self, pos, block, **kwargs):
        self.attempts.append(pos)
        if pos in self.supports and self.body.blocks.get(self.supports[pos], ("", "CLEAR"))[1] != "SOLID":
            return ToolResult(False, "placement_support_missing", True)
        return super().place_block(pos, block, **kwargs)


def test_a_new_face_in_the_same_order_can_finish_a_span_in_reverse():
    top, side, edge = (1, 65, 1), (1, 64, 1), (2, 64, 1)
    body = Body(world({top: ("dirt", "SOLID")}))
    work = SuspendedWork(body, {top: side, side: edge})
    result = work.build_cells([(p, "stone") for p in (top, side, edge)])
    assert result.success and result.metrics["outcomes"] == {"replaced": 1, "placed": 2}
    assert work.attempts == [top, side, edge, side, top]
    assert outcome(result, top)["new_neighbor"] == list(side)
    assert outcome(result, top)["cleared_first"] and outcome(result, top)["before"] == "dirt"
    assert [a.name for a in body.actions].count("mineBlock") == 1


def test_diagonals_existing_faces_and_unrelated_changes_do_not_trigger_a_retry():
    target, existing, diagonal = (1, 65, 1), (1, 64, 1), (2, 64, 1)
    body = Body(world({existing: ("stone", "SOLID")}))
    work = SuspendedWork(body, {target: (2, 65, 1)})
    result = work.build_cells([(p, "stone") for p in (target, existing, diagonal)])
    assert not result.success and work.attempts == [target, diagonal]
    assert outcome(result, target)["reason"] == "place_failed:placement_support_missing"


def test_an_intervening_change_is_never_mined_again():
    target, below, left = (1, 65, 1), (1, 64, 1), (0, 65, 1)

    class Changed(Body):
        def execute(self, action):
            result = super().execute(action)
            if action.name == "placeBlock" and tuple(action.params["target"]) == below:
                self.blocks[target] = ("gold_block", "SOLID")
            return result

    work = SuspendedWork(Changed(world()), {target: below})
    result = work.build_cells([(p, "stone") for p in (target, below, left)])
    assert not result.success and work.attempts == [target, below, left, target]
    assert outcome(result, target)["now"] == "gold_block"
    assert "target_occupied" in outcome(result, target)["reason"]
    assert all(a.name != "mineBlock" for a in work.body.actions)


def test_a_partly_built_frame_counts_the_standing_blocks_as_done_and_places_the_rest():
    standing = {pos: (block, "SOLID") for pos, block in frame_cells()[6:11]}
    body = Body(world(standing))
    result = BlockWork(body).build_cells(frame_cells())
    assert result.success and result.reason == "cells_hold"
    assert result.metrics["outcomes"] == {"already": 6 + 5, "placed": 9}
    for pos in standing:
        assert outcome(result, pos)["outcome"] == "already"
    placed = [tuple(a.params["target"]) for a in body.actions if a.name == "placeBlock"]
    assert len(placed) == 9 and not set(placed) & set(standing)


def test_placement_reuses_the_immediate_read_only_if_no_action_intervened():
    free, replace = (1, 64, 1), (2, 64, 1)
    body = Body(world({replace: ("dirt", "SOLID")}))
    result = BlockWork(body).build_cells([(free, "stone"), (replace, "stone")])
    assert result.success
    reads = [tuple(p[k] for k in "xyz") for name, p in body.perceptions if name == "blockAt"]
    # This body verifies cell by cell after the last edit.
    assert reads[-2:] == [free, replace]
    assert reads[:-2].count(free) == 1
    assert reads[:-2].count(replace) >= 2


def test_a_wrong_block_in_a_frame_cell_is_mined_then_replaced():
    wrong = (1, 65, 1)
    body = Body(world({wrong: ("dirt", "SOLID")}))
    result = BlockWork(body).build_cells(frame_cells())
    assert result.success
    cell = outcome(result, wrong)
    assert cell["outcome"] == "replaced" and cell["before"] == "dirt" and cell["now"] == "obsidian"
    names = [(a.name, tuple(a.params.get("target", ()))) for a in body.actions if a.name in {"mineBlock", "placeBlock"}]
    assert names.index(("mineBlock", wrong)) < names.index(("placeBlock", wrong))


def test_a_block_inside_the_opening_is_cleared_before_the_frame_goes_up():
    stray = (2, 65, 1)
    body = Body(world({stray: ("cobblestone", "SOLID")}))
    result = BlockWork(body).build_cells(frame_cells())
    assert result.success
    assert outcome(result, stray) == {**outcome(result, stray), "outcome": "cleared", "before": "cobblestone",
                                      "now": "air", "holds": True}
    first = next(a for a in body.actions if a.name in {"mineBlock", "placeBlock"})
    assert first.name == "mineBlock" and tuple(first.params["target"]) == stray
    assert result.metrics["outcomes"] == {"cleared": 1, "already": 5, "placed": 14}


def test_an_unreachable_cell_is_reported_while_the_rest_completes():
    out_of_reach = (4, 68, 1)
    body = Body(world({(2, 66, 1): ("dirt", "SOLID")}), unreachable=[out_of_reach])
    result = BlockWork(body).build_cells(frame_cells())
    assert not result.success and result.reason == "cells_not_held"
    cell = outcome(result, out_of_reach)
    assert cell["outcome"] == "failed" and "target_out_of_reach" in cell["reason"] and cell["holds"] is False
    assert result.metrics["not_held"] == [{"pos": list(out_of_reach), "wanted": "cobblestone", "now": "air",
                                           "reason": cell["reason"]}]
    assert result.metrics["outcomes"] == {"cleared": 1, "already": 5, "placed": 13, "failed": 1}
    placed = {tuple(a.params["target"]) for a in body.actions if a.name == "placeBlock"}
    assert (1, 68, 1) in placed and (2, 68, 1) in placed


def test_a_cell_that_could_not_be_mined_is_named_and_the_rest_still_built():
    stuck = (1, 66, 1)
    body = Body(world({stuck: ("bedrock", "SOLID")}))
    result = BlockWork(body).build_cells(frame_cells())
    assert not result.success
    cell = outcome(result, stuck)
    assert cell["outcome"] == "failed" and cell["reason"].startswith("could_not_clear_bedrock")
    assert cell["now"] == "bedrock"
    assert result.metrics["outcomes"]["placed"] == 13


def test_liquid_where_air_is_wanted_is_said_as_the_fact():
    wet = (1, 65, 1 + 0)
    body = Body(world({(2, 66, 1): ("water", "LIQUID")}))
    result = BlockWork(body).build_cells([((2, 66, 1), "air"), (wet, "obsidian")])
    assert not result.success
    assert outcome(result, (2, 66, 1))["reason"] == "liquid_in_cell:water"
    assert outcome(result, wet)["outcome"] == "placed"


def test_ok_is_read_back_from_the_world_not_taken_from_the_steps():
    class Lying(Body):
        def execute(self, action):
            result = super().execute(action)
            if action.name == "placeBlock" and tuple(action.params["target"]) == (2, 64, 1):
                self.blocks[(2, 64, 1)] = ("air", "CLEAR")
            return result

    body = Lying(world())
    result = BlockWork(body).build_cells(frame_cells())
    assert not result.success
    cell = outcome(result, (2, 64, 1))
    assert cell["outcome"] == "failed" and cell["reason"] == "placed_but_cell_now_holds:air"


def test_the_portal_template_builds_frame_and_opening_in_one_call_and_closes_on_the_nether():
    from minebot.app.life_profile import normalize_project, project_from_template
    from tests.unit.test_floor_programs import frame, functions, run_item

    item = normalize_project(project_from_template({"id": "portal", "template": "nether-portal/portal"}), {})
    assert item["measure"] == {"holds": {"dimension": "nether"}}
    assert "build_cells" in functions()
    host = run_item(item, frame(dict(obsidian=10, cobblestone=4, flint_and_steel=1)))
    assert [tool for tool, _ in host.calls] == ["build_cells", "use_on_block", "move_to"]
    cells = host.calls[0][1]["cells"]
    listed = {tuple(cell["pos"]): cell["block"] for cell in cells}
    assert len(cells) == len(listed) == 20
    assert sorted(block for block in listed.values()) == ["air"] * 6 + ["cobblestone"] * 4 + ["obsidian"] * 10
    # The opening is what lies inside the frame's rows and columns.
    xs = sorted({pos[0] for pos in listed})
    ys = sorted({pos[1] for pos in listed})
    assert all(block == "air" for pos, block in listed.items()
               if xs[0] < pos[0] < xs[-1] and ys[0] < pos[1] < ys[-1])
    assert host.calls[1][1]["pos"] == [xs[1], ys[0], cells[0]["pos"][2]]


def test_the_portal_template_stops_when_the_frame_is_not_whole():
    from minebot.app.life_profile import project_from_template
    from tests.unit.test_floor_programs import frame, run_item

    item = project_from_template({"id": "portal", "template": "nether-portal/portal"})
    assert [tool for tool, _ in run_item(item, frame(dict(obsidian=10, cobblestone=4)), stop=1).calls] == ["build_cells"]


def test_the_cells_tool_is_registered_with_the_body_tools():
    from tests.unit.test_floor_programs import registry_for_programs

    tool = registry_for_programs().get("build_cells")
    assert tool is not None and "air" in tool.description and "already" in tool.description
    assert tool.input_schema["required"] == ["cells"]


def test_the_tool_takes_cells_as_pos_and_block_and_answers_per_cell():
    from minebot.app.body_capability_tools import _build_cells_tool

    body = Body(world({(2, 65, 1): ("dirt", "SOLID")}))
    tool = _build_cells_tool(BlockWork(body))
    result = tool.callable({"cells": [{"pos": [2, 65, 1], "block": "minecraft:air"},
                                      {"pos": [1, 64, 1], "block": "cobblestone"}]})
    assert result.success and result.metrics["outcomes"] == {"cleared": 1, "placed": 1}


def test_live_construction_counts_latest_steps_without_claiming_world_verification():
    from minebot.app import act_frame, reflex_question
    from minebot.app.execution_snapshot import ExecutionSnapshots
    from minebot.contract.execution import tool_observation_scope

    above, below = (1, 65, 1), (1, 64, 1)
    steps = [(above, "stone"), (below, "stone")]
    args = {"cells": [{"pos": list(p), "block": b} for p, b in steps]}
    snapshots = ExecutionSnapshots()
    snapshots.begin("bridge", "build_cells", args)
    frames = []

    def observe(sample):
        if "construction_progress" in sample:
            snapshots.observe("bridge", sample)
            frames.append(snapshots.current())

    with tool_observation_scope("bridge", observe):
        result = SuspendedWork(Body(world()), {above: below}).build_cells(steps)
    assert result.success
    first, second, last = frames
    assert first.get("progress_signal") is None
    assert first["facts"]["construction"]["step_outcomes"] == {"failed": 1}
    assert second["facts"]["construction"]["step_outcomes"] == {"failed": 1, "placed": 1}
    end = last["facts"]["construction"]
    assert end["step_outcomes"] == {"placed": 2} and "failure" not in end and "matching_cells" not in end
    facts = dict(second["facts"], position=[2.6, 64, 1], health=3.5, risk_review="Work under fire.",
                 inventory_complete=True, inventory_delta={"stone": -1})
    words = reflex_question.frame_state(goal="", intent="erect the wall", tool="build_cells",
                                        params=args, facts=facts, running=True)
    read = act_frame.frame(facts, words, go_on="keep_going").request["state"]["work"]
    assert "1 failed" in read and "1 placed" in read and "stone -1" in read
    assert "placement_support_missing" in read and "Feet [2, 64, 1] outside" in read
    assert "Final check pending" in read
    snapshots.begin("other", "mine_block")
    snapshots.observe("bridge", {"construction_progress": end})
    assert "construction" not in snapshots.current()["facts"]


def test_high_face_preserves_partial_work_and_suggests_changing_elevation():
    class HighFace(Body):
        def execute(self, action):
            if action.name == "placeBlock" and action.params["target"][1] == 68:
                self.terminal = Event(seq=1, tick=10, bot="Bot1", name="placeDone",
                                      data={"action_id": action.id, "success": False,
                                            "stopped_reason": "placement_top_above_eyes"})
                return Result(id=action.id, bot="Bot1", type="result", ok=True, accepted=True,
                              complete=True, data={"action": action.name})
            return super().execute(action)

    work = BlockWork(HighFace(world({(1, 67, 1): ("stone", "SOLID")})))
    result = work.place_block((1, 68, 1), "cobblestone")
    assert not result.success and "Y=68" in result.next_suggestion
    assert "feet Y=67" in result.next_suggestion
    built = work.build_cells([((1, 68, 1), "cobblestone"), ((1, 64, 2), "cobblestone")])
    assert not built.success and "elevation" in built.next_suggestion
    assert built.metrics["outcomes"] == {"failed": 1, "placed": 1}


def test_suspended_batch_waits_for_neighbour_before_attempting_click():
    body = Body(world({(4, 67, 1): ("stone", "SOLID")}))
    body.max_block_cells_per_snapshot = 64
    cells = [((x, 68, 1), "cobblestone") for x in (3, 4, 9)]
    result = BlockWork(body).build_cells(cells)
    assert [a.params["target"] for a in body.actions if a.name == "placeBlock"] == [[4, 68, 1], [3, 68, 1]]
    assert result.metrics["outcomes"] == {"failed": 1, "placed": 2}
    assert result.metrics["not_held"][0]["pos"] == [9, 68, 1]


def test_missing_replacement_keeps_existing_wall_until_supplied():
    from dataclasses import replace

    class StockBody(Body):
        stock = {}

        def get_state(self):
            return replace(super().get_state(), inventory_usable=self.stock)

    pos = (2, 64, 1)
    body = StockBody(world({pos: ("stone", "SOLID")}))
    work = BlockWork(body)
    cells = [(pos, "oak_planks")]
    missing = work.build_cells(cells)
    assert missing.metrics["not_held"][0]["reason"] == "place_failed:not_in_inventory"
    assert not body.actions and body.blocks[pos][0] == "stone"
    body.stock = {"oak_planks": 1}
    assert work.build_cells(cells).success


def test_individual_placement_checks_same_empty_faces_and_rechecks_when_world_changes():
    body = Body(world())
    body.max_block_cells_per_snapshot = 64
    work = BlockWork(body)
    pos = (4, 68, 1)
    missing = work.place_block(pos, "cobblestone")
    assert not missing.success and missing.reason == "placement_support_missing"
    assert missing.metrics["dispatched"] is False and not body.actions
    body.blocks[(4, 67, 1)] = ("stone", "SOLID")
    assert work.place_block(pos, "cobblestone").success
    assert [a.name for a in body.actions] == ["placeBlock"]


def test_explicit_face_is_outward_from_support_and_never_silently_reversed():
    class Missing(Body):
        def execute(self, action):
            accepted = super().execute(action)
            self.terminal.data["stopped_reason"] = "placement_support_missing"
            return accepted

    body = Missing({(125, 183, 120): ("stone", "SOLID")}, unreachable=[(126, 183, 120)])
    body.max_block_cells_per_snapshot = 64
    result = BlockWork(body).place_block((126, 183, 120), "stone", face="west")
    assert not result.success and result.metrics["requested_support"] == [127, 183, 120]
    assert "Omit face" in result.next_suggestion
    assert "east" in result.next_suggestion and "[125, 183, 120]" in result.next_suggestion
    assert [a.params["face"] for a in body.actions] == ["west"]


def test_later_side_face_can_rescue_an_inaccessible_top_in_the_same_batch():
    target, side = (1, 68, 1), (2, 68, 1)
    for cause in ("placement_top_above_eyes", "placement_face_obstructed", "target_occupied"):
        class SideWork(BlockWork):
            def place_block(self, pos, block, **kwargs):
                if pos == target and side not in self.body.blocks:
                    return ToolResult(False, cause, True)
                return super().place_block(pos, block, **kwargs)

        body = Body(world({(1, 67, 1): ("stone", "SOLID"), (2, 67, 1): ("stone", "SOLID")}))
        result = SideWork(body).build_cells([(target, "stone"), (side, "stone")])
        assert result.success == (cause != "target_occupied")
        assert outcome(result, target).get("new_neighbor") == (list(side) if result.success else None)


def test_wall_placement_verified_and_not_torn_down_on_reentry():
    class WallWork(BlockWork):
        def place_block(self, pos, block, **kwargs):
            self.body.blocks[pos] = ("wall_torch", "SOLID")
            return ToolResult(True, "placed", False)

    target, sign = (1, 64, 1), (2, 64, 1)
    body = Body(world({sign: ("oak_wall_sign", "SOLID")}))
    work = WallWork(body)
    design = [(target, "minecraft:torch"), (sign, "oak_sign")]
    first = work.build_cells(design)
    assert first.success and outcome(first, target)["now"] == "wall_torch"
    assert outcome(first, sign)["outcome"] == "already"
    again = work.build_cells(design)
    assert again.success and again.metrics["outcomes"] == {"already": 2}
    assert not any(a.name == "mineBlock" for a in body.actions)


def test_wall_variants_do_not_alias_drops_or_explicit_wall_requirements():
    from minebot.contract.block_products import placed_block_matches
    assert placed_block_matches("soul_wall_torch", "soul_torch")
    assert not placed_block_matches("soul_wall_torch", "torch")
    assert not placed_block_matches("torch", "wall_torch")
    assert not placed_block_matches("stone", "cobblestone")
    assert not placed_block_matches("oak_wall_sign", "birch_sign")


def test_design_survives_a_later_approach_but_can_be_explicitly_replaced():
    from tests.unit.test_work_runtime import FakeNavigator

    wall, target = (1, 64, 1), (7, 64, 1)
    body = Body(world({target: ("dirt", "SOLID")}))
    body.state_pos = (0.5, 64, 0.5)

    class Shortcut(FakeNavigator):
        def navigate_to(self, goal, **kwargs):
            if wall not in kwargs["config"].protect_blocks:
                body.blocks.pop(wall, None)
            return super().navigate_to(goal, **kwargs)

    nav = Shortcut()
    nav.body = body
    work = BlockWork(body, navigator=nav, settle=lambda _: None)
    work.BUILD_BATCH = 1
    result = work.build_cells([(wall, "oak_planks"), (target, "stone")])
    assert nav.calls and result.success, result
    assert outcome(result, wall)["now"] == "oak_planks"
    assert outcome(result, target)["outcome"] == "replaced"
    assert work.build_cells([(wall, "air")]).success
    assert body.blocks.get(wall, ("air",))[0] == "air"


def test_stepping_out_of_a_cell_respects_the_design_only_during_that_build():
    from tests.unit.test_work_runtime import FakeNavigator

    wall, feet = (1, 64, 1), (0, 64, 0)
    body = Body(world())
    body.state_pos = (0.5, 64, 0.5)
    nav = FakeNavigator()
    nav.body = body
    work = BlockWork(body, navigator=nav)
    opening = (1, 65, 1)
    work.build_cells([(wall, "stone"), (feet, "stone"), (opening, "air")])
    assert opening in nav.calls[-1][1]["config"].protect_blocks
    assert nav.calls and wall in nav.calls[-1][1]["config"].protect_blocks
    body.state_pos = (0.5, 64, 0.5)
    body.blocks.pop(feet, None)
    nav.calls.clear()
    work.place_block(feet, "stone")
    assert nav.calls and not nav.calls[-1][1]["config"].protect_blocks


def test_hanging_work_reports_a_touching_support_without_placing_or_filling_a_gap():
    target = (4, 68, 1)
    body = Body(world({(4, 66, 1): ("stone", "SOLID"), (6, 68, 1): ("stone", "SOLID")}))
    body.max_block_cells_per_snapshot = 64
    work = BlockWork(body)
    direct = work.place_block(target, "dirt")
    assert "[4, 67, 1]" in direct.next_suggestion and "[4, 66, 1]" in direct.next_suggestion
    west = work.place_block(target, "dirt", face="west")
    assert "[5, 68, 1]" in west.next_suggestion
    batch = work.build_cells([((4, 67, 1), "air"), (target, "dirt")])
    assert not batch.success and not body.actions
    assert "[5, 68, 1]" in batch.next_suggestion and "[4, 67, 1]" not in batch.next_suggestion


def test_new_support_rechecks_flow_but_never_mines_an_intervening_solid():
    target, side = (1, 65, 1), (2, 65, 1)

    class ChangingSite(SuspendedWork):
        def place_block(self, pos, block, **kwargs):
            result = super().place_block(pos, block, **kwargs)
            if pos == side and result.success:
                self.body.blocks[target] = change
            return result

    for change in (("water", "LIQUID"), ("glass", "SOLID")):
        body = Body(world({(2, 64, 1): ("stone", "SOLID")}))
        result = ChangingSite(body, {target: side}).build_cells([(target, "stone"), (side, "stone")])
        assert not any(a.name == "mineBlock" for a in body.actions)
        if change[0] == "water":
            assert result.success
            assert body.actions[-1].params["replace_liquid"]
        else:
            assert not result.success
            assert body.blocks[target] == change


def test_changing_half_of_a_door_or_bed_keeps_its_wanted_partner_and_continues():
    partner, free = (1, 64, 1), (3, 64, 1)
    for kind, half in (("oak_door", (1, 65, 1)), ("red_bed", (2, 64, 1))):
        class PairBody(Body):
            def perceive(self, scope, params):
                result = super().perceive(scope, params)
                if scope == "blockAt" and tuple(params[k] for k in "xyz") == half:
                    result.data["break_companion"] = list(partner)
                return result

        for wanted in ("air", "glass"):
            body = PairBody(world({partner: (kind, "SOLID"), half: (kind, "SOLID")}))
            result = BlockWork(body).build_cells([(partner, kind), (half, wanted), (free, "stone")])
            assert not result.success and outcome(result, half)["break_companion"] == list(partner)
            assert str(list(partner)) in result.next_suggestion
            assert outcome(result, free)["holds"] and outcome(result, partner)["holds"]
            assert [a.name for a in body.actions] == ["placeBlock"]
            assert BlockWork(body).build_cells([(half, "air"), (partner, "air")]).success


def test_patching_one_tile_and_building_a_deck_have_the_same_navigation_semantics():
    from minebot.app.body_capability_tools import _build_cells_tool, _place_block_tool
    from minebot.body.objective_navigation import _route_blocks
    from minebot.game.own_blocks import OwnBlocks

    pos = (1, 64, 1)
    for factory, args in [
        (_place_block_tool, {"pos": list(pos), "block_type": "spruce_planks"}),
        (_build_cells_tool, {"cells": [{"pos": list(pos), "block": "spruce_planks"}]}),
    ]:
        for opts in ({}, {"purpose": "spruce roof"}, {"purpose": "second floor boards"},
                     {"purpose": "scaffold"}, {"purpose": " Scaffold "}):
            body = Body(world({}))
            result = factory(BlockWork(body)).callable({**args, **opts})
            assert result.success, result
            placed, = (a for a in body.actions if a.name == "placeBlock")
            ledger = OwnBlocks()
            ledger.record_bot_placement(pos, placed.params["block_type"], placed.params["purpose"], "bot")
            row, = _route_blocks(ledger, (0, 64, 0), None, dict(x=5, y=63, z=2))
            assert bool(row.get("structure")) == (opts.get("purpose", "").strip().lower() != "scaffold")


def test_missing_stock_is_visible_even_when_the_rest_of_the_wall_lacks_support():
    low, high, done = (1, 64, 1), (1, 65, 1), (2, 64, 1)

    class WithoutStock(SuspendedWork):
        def place_block(self, pos, block, **kwargs):
            if pos == low:
                return ToolResult(False, "not_in_inventory", True)
            return super().place_block(pos, block, **kwargs)

    body = Body(world({done: ("stone", "SOLID")}))
    result = WithoutStock(body, {high: low}).build_cells([(pos, "stone") for pos in (low, high, done)])
    assert outcome(result, high)["reason"] == "place_failed:placement_support_missing"
    assert outcome(result, done)["holds"]
    assert "stone (2 unfinished cells)" in result.next_suggestion


def test_verified_existing_floor_guides_later_walks_without_claiming_it():
    from minebot.body.objective_navigation import _route_blocks
    from minebot.game.own_blocks import OwnBlocks

    floor = (126, 181, 130)
    ledger = OwnBlocks()
    body = FakeBody(blocks={floor: ("oak_planks", "SOLID")})
    work = BlockWork(body, own_blocks=ledger)
    result = work.build_cells([(floor, "oak_planks")])
    assert result.success and result.metrics["outcomes"] == {"already": 1}
    assert not ledger.bot_placements
    assert not ledger.nearby_placements(floor, None, horizontal=5, vertical=5)
    assert _route_blocks(ledger, floor, None, {}) == [
        {"pos": list(floor), "block_type": "oak_planks", "structure": True}]
    assert not _route_blocks(ledger, floor, "minecraft:the_nether", {})
    assert not _route_blocks(ledger, (0, 64, 0), None, {})
    ledger.forget_bot_placement(floor)
    assert not _route_blocks(ledger, floor, None, {})
    assert work.build_cells([(floor, "oak_planks")], purpose="scaffold").success
    assert not ledger.has_walk_facts()


def test_server_confirmed_change_reports_spent_placement_in_single_and_batch():
    class Transient(Body):
        def execute(self, action):
            accepted = super().execute(action)
            self.terminal.data["stopped_reason"] = self.reason
            return accepted

    target = (1, 65, 1)
    body = Transient(world({(2, 65, 1): ("stone", "SOLID")}), unreachable=[target])
    work = BlockWork(body)
    body.reason = "placement_unstable_gravity"
    direct = work.place_block(target, "gravel")
    assert not direct.success and "without support below" in direct.next_suggestion
    batch = work.build_cells([(target, "gravel")])
    assert not batch.success and batch.next_suggestion == direct.next_suggestion
    assert outcome(batch, target)["now"] == "air"
    assert len(body.actions) == 2
    body.reason = "placement_changed"
    changed = work.place_block(target, "torch")
    assert "then changed" in changed.next_suggestion and "Gravity" not in changed.next_suggestion
    body.reason = "placement_unconfirmed"
    assert work.place_block(target, "gravel").next_suggestion is None


def test_side_anchor_does_not_make_a_gravity_block_a_bridge():
    target = (4, 68, 1)
    body = Body(world({(6, 68, 1): ("stone", "SOLID")}))
    body.max_block_cells_per_snapshot = 64
    work = BlockWork(body)
    for result in (work.place_block(target, "minecraft:gravel"),
                   work.build_cells([(target, "sand")]),
                   work.build_cells([(target, "blue_concrete_powder")])):
        assert not result.success and "floor at [4, 67, 1]" in result.next_suggestion
        assert "[5, 68, 1]" not in result.next_suggestion
    assert "[5, 68, 1]" in work.place_block(target, "stone").next_suggestion
    assert not body.actions


def test_falling_replacement_does_not_cut_the_bridge_out_before_it_can_hold():
    span = [(128, 180, z) for z in (123, 124)]
    body = Body(world({p: ("oak_planks", "SOLID") for p in span}))
    result = BlockWork(body).build_cells([(p, "gravel") for p in span])
    assert not result.success and not body.actions
    assert "oak_planks" in result.next_suggestion and "would fall" in result.next_suggestion
    for p in span:
        assert outcome(result, p)["reason"] == "replacement_would_fall"
        assert outcome(result, p)["now"] == "oak_planks"


def test_falling_replacement_rechecks_the_original_after_its_floor_is_built():
    target, side, base = (3, 65, 1), (4, 65, 1), (3, 64, 1)
    body = Body(world({target: ("oak_planks", "SOLID")}))
    result = BlockWork(body).build_cells([(target, "sand"), (side, "stone"), (base, "stone")])
    assert result.success
    assert outcome(result, target)["outcome"] == "replaced"
    assert outcome(result, target)["new_neighbor"] == list(base)
    assert [a.name for a in body.actions].count("mineBlock") == 1


def test_deliberate_clearing_can_use_the_authorized_time_without_claiming_drops():
    for target in ("air", "cobblestone"):
        for budget in (12, 85):
            body = Body(world({SITE: ("obsidian", "SOLID")}))
            result = BlockWork(body).build_cells([(SITE, target)], timeout_s=budget)
            mine, = (a for a in body.actions if a.name == "mineBlock")
            assert (budget - 1) * 20 < mine.params["timeout_ticks"] <= budget * 20
            assert result.success, result
            assert outcome(result, SITE)["outcome"] == ("cleared" if target == "air" else "replaced")


def test_unavailable_material_names_held_blocks_but_never_substitutes():
    from dataclasses import replace

    class StockBody(Body):
        def get_state(self):
            return replace(super().get_state(), inventory_usable={
                "birch_planks": 24, "iron_axe": 1, "oak_planks": 0, "cooked_beef": 20})

    body = StockBody(world())
    result = BlockWork(body).build_cells([((2, 64, 1), "oak_planks")])
    assert not result.success and not body.actions
    assert "oak_planks (1 unfinished cell)" in result.next_suggestion
    assert "Blocks on hand: 24 birch_planks." in result.next_suggestion


def test_direct_placement_matches_cell_build_in_fluid_but_explains_occupied_cells():
    from minebot.app.body_capability_tools import _place_block_tool
    from minebot.app.body_program import Result as ProgramResult
    from minebot.app.runner import _model_tool_payload

    target = (1, 65, 1)
    for block, state in (("water", "LIQUID"), ("lava", "LIQUID"), ("ice", "SOLID"),
                         ("oak_slab", "LIQUID")):
        body = Body(world({target: ("minecraft:" + block, state), (1, 64, 1): ("stone", "SOLID")}))
        tool = _place_block_tool(BlockWork(body))
        result = tool.callable({"pos": list(target), "block_type": "cobblestone"})
        if block in ("water", "lava"):
            assert result.success
            assert len(body.actions) == 1 and body.actions[0].params["replace_liquid"]
            continue
        assert not body.actions and result.reason == "place_denied:target_occupied"
        payload = _model_tool_payload(tool.name, result.to_payload(), trace_ref="test")
        shown = ProgramResult.from_payload(tool.name, payload)
        assert block in shown.next and str(list(target)) in shown.next
        assert shown.report()["block_at_target"].endswith(block)


def test_head_collision_in_enclosed_worksite_does_not_authorize_pillaring(monkeypatch):
    from tests.unit.test_work_runtime import FakeNavigator

    body = Body(world({(0,65,-1): ("cobblestone","SOLID")}))
    body.state_pos = (0.5,64,0.5)
    nav = FakeNavigator(False, "no_route_found")
    monkeypatch.setattr("minebot.body.block_work.interaction_stand_points", lambda *_: [(0,66,-1)])
    result = BlockWork(body, navigator=nav).build_cells([((0,65,0),"cobblestone")])
    assert not result.success
    assert nav.calls[0][1]["config"].walk_only
    assert "[0, 65, 0]" in result.next_suggestion and "[0, 66, 0]" in result.next_suggestion
    assert not any(a.name == "placeBlock" for a in body.actions)
