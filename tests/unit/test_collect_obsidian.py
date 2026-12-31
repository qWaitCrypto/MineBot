"""collect_resource with item obsidian, driven against a small fake world.

The world holds blocks and the inventory; the fake Body tools change both the
way the game would, and can lie in the ways the live Body once did.
"""

import time
import unittest
from unittest import mock

from minebot.contract import ExecutionCancelled

from minebot.brain import obsidian
from minebot.brain.composition import (
    CompositionBudget,
    CompositionContext,
    collect_resource,
    register_inventory_tools,
)
from minebot.brain.lifecycle import LifecycleState
from minebot.brain.modes import ModeRuntime
from minebot.brain.progress import ProgressAuthority
from minebot.brain.registry import RegisteredTool, ToolRegistry, ToolSidecar, WeldContext
from minebot.contract import BodyState, PerceptionResult, ToolResult

GROUND = 63  # the top solid layer; the Body's feet stand at 64


def test_cast_uses_observed_source_status_and_accepts_legacy_level():
    area = obsidian.parse_blocks([
        {"type": "lava", "x": 1, "y": 63, "z": 0, "fluid_source": True},
        {"type": "lava", "x": 2, "y": 63, "z": 0, "fluid_source": False, "properties": {"level": 0}},
        {"type": "lava", "x": 3, "y": 63, "z": 0, "properties": {"level": 0}},
    ])
    assert obsidian.lava_sources(area) == [(1, 63, 0), (3, 63, 0)]


def _area(cells):
    """An area from {cell: kind or (kind, level)}; anything unnamed in the 5x5x5 round the origin is air."""
    area = {}
    for x in range(-2, 3):
        for y in range(-2, 3):
            for z in range(-2, 3):
                area[(x, y, z)] = obsidian.Block("air", False)
    for cell, kind in cells.items():
        kind, level = kind if isinstance(kind, tuple) else (kind, None)
        solid = kind not in {"air", "water", "lava"}
        area[cell] = obsidian.Block(kind, solid, kind in {"water", "lava"} and level in (None, 0), level)
    return area


def test_a_cell_over_lava_is_mined_only_while_water_will_run_into_it():
    lake = {(0, 0, 0): "obsidian", (0, -1, 0): "lava", (1, 0, 0): "obsidian", (-1, 0, 0): "obsidian",
            (0, 0, 1): "obsidian", (0, 0, -1): "obsidian"}
    assert obsidian.unsafe_to_mine(_area(lake), (0, 0, 0)) == "lava_below"
    # Water over it runs in when it opens.
    assert obsidian.unsafe_to_mine(_area({**lake, (0, 1, 0): ("water", 3)}), (0, 0, 0)) is None
    # Water beside it with flow left runs in too; at level 7 it spreads no further.
    assert obsidian.unsafe_to_mine(_area({**lake, (1, 0, 0): ("water", 2)}), (0, 0, 0)) is None
    assert obsidian.unsafe_to_mine(_area({**lake, (1, 0, 0): ("water", 7)}), (0, 0, 0)) == "lava_below"
    # Lava beside is turned by the same water; lava over the cell never is.
    covered = {**lake, (0, 1, 0): ("water", 1), (1, 0, 0): "lava"}
    assert obsidian.unsafe_to_mine(_area(covered), (0, 0, 0)) is None
    assert obsidian.unsafe_to_mine(_area({**lake, (0, 1, 0): "lava", (1, 0, 0): ("water", 1)}), (0, 0, 0)) == "lava_beside"


def test_a_mining_stand_keeps_the_head_out_of_water_on_solid_footing():
    floor = {(0, -1, 0): "obsidian"}
    assert obsidian.dry_stand(_area(floor), (0, 0, 0))
    # Water at the feet is no matter while the head stays dry.
    assert obsidian.dry_stand(_area({**floor, (0, 0, 0): ("water", 2)}), (0, 0, 0))
    assert obsidian.dry_stand(_area({**floor, (0, 0, 0): ("water", 8)}), (0, 0, 0))
    # Water at the head or beside it, or no footing rules it out.
    assert not obsidian.dry_stand(_area({**floor, (0, 1, 0): ("water", 1)}), (0, 0, 0))
    assert not obsidian.dry_stand(_area({**floor, (1, 1, 0): ("water", 1)}), (0, 0, 0))
    assert not obsidian.dry_stand(_area({(0, -1, 0): ("water", 0)}), (0, 0, 0))
    assert not obsidian.dry_stand(_area({**floor, (1, -1, 0): "lava"}), (0, 0, 0))


def test_a_lake_in_a_shaft_is_poured_against_a_side_face_the_stand_sees():
    # A one-wide shaft over a lava source, a ledge beside its mouth: the water
    # goes into the shaft, clicked on the wall face the ledge sees.
    cells = {}
    for x in range(-2, 3):
        for z in range(-2, 3):
            for y in range(-2, 3):
                cells[(x, y, z)] = "stone"
    cells[(0, -2, 0)] = "lava"
    for y in (-1, 0, 1, 2):
        cells[(0, y, 0)] = "air"
    for y in (1, 2):
        cells[(-1, y, 0)] = "air"
    area = _area(cells)
    for x in range(-2, 3):
        for z in range(-2, 3):
            area[(x, 3, z)] = obsidian.Block("air", False)
            area[(x, -3, z)] = obsidian.Block("stone", True)
    pour = obsidian.plan_pour(area)
    assert pour is not None
    assert pour.sources == ((0, -2, 0),)
    assert pour.stand == (-1, 1, 0)
    assert pour.pour[0] == 0 and pour.pour[2] == 0 and pour.pour[1] >= -1
    # The clicked block is a shaft wall facing the ledge.
    assert pour.rim[1] == pour.pour[1] and pour.rim != (-1, pour.pour[1], 0)


class World:
    def __init__(self, inventory, *, lava_depth=1, pool=True, pond=True, scoop_lies=False, fill_lies=False,
                 second_pool=False, stop_at_mine=None, spring=None, pour_no_effect=False,
                 pour_reports_failure=False, unrelated_obsidian_gain=False, unread_after_pour=False,
                 spread=True, pit=False):
        self.inventory_counts = dict(inventory)
        self.blocks = {}
        # Fluid levels other than a source's 0; the cells of flowing water the poured source feeds.
        self.levels = {}
        self.flowing = set()
        # The poured water runs over what it turned, as the game's water does.
        self.spread = spread
        self.lost = 0
        self.pos = (10.5, 64.0, 10.5)
        self.scoop_lies = scoop_lies
        self.fill_lies = fill_lies
        self.pour_no_effect = pour_no_effect
        self.pour_reports_failure = pour_reports_failure
        self.unrelated_obsidian_gain = unrelated_obsidian_gain
        self.unread_after_pour = unread_after_pour
        self.calls = []
        self.stands = []
        # Mines before the call is stopped from outside, as Decision stops it.
        self.stop_at_mine = stop_at_mine
        if pool:
            for x in range(3):
                for z in range(3):
                    for depth in range(lava_depth):
                        self.blocks[(x, GROUND - depth, z)] = "lava"
        if second_pool:
            for x in range(3):
                for z in range(30, 33):
                    self.blocks[(x, GROUND, z)] = "lava"
        if spring is not None:
            # One source in a cave wall, stone above it and on every side but
            # the ones named open.
            source = (5, GROUND + 1, 5)
            self.blocks[source] = "lava"
            for dx, dy, dz in ((1, 0, 0), (-1, 0, 0), (0, 0, 1), (0, 0, -1), (0, 1, 0)):
                if (dx, dz) not in spring:
                    self.blocks[(source[0] + dx, source[1] + dy, source[2] + dz)] = "stone"
        if pit:
            # The pool lies at the bottom of a pit: stone walls rise three
            # blocks round it, so no rim stand is level with it.
            for x in range(-1, 4):
                for z in range(-1, 4):
                    if x in (-1, 3) or z in (-1, 3):
                        for y in range(GROUND + 1, GROUND + 4):
                            self.blocks[(x, y, z)] = "stone"
            self.pos = (-0.5, GROUND + 4.0, 1.5)
        if pond:
            for x in range(20, 23):
                for z in range(3):
                    self.blocks[(x, GROUND, z)] = "water"

    # -- world facts --
    def block(self, cell):
        if cell in self.blocks:
            return self.blocks[cell]
        return "stone" if cell[1] <= GROUND else "air"

    def fact(self, cell):
        kind = self.block(cell)
        fact = {"x": cell[0], "y": cell[1], "z": cell[2], "type": "minecraft:" + kind,
                "state": "SOLID" if kind in {"stone", "obsidian"} else "CLEAR", "properties": {}}
        if kind in {"water", "lava"}:
            fact["properties"] = {"level": self.levels.get(cell, "0")}
        return fact

    def flow(self, cell, level):
        self.blocks[cell] = "water"
        self.levels[cell] = level
        self.flowing.add(cell)

    def covered(self, cell):
        x, y, z = cell
        if self.block((x, y + 1, z)) == "water":
            return True
        return any(self.block(c) == "water" and self.levels.get(c, "0") != "7"
                   for c in [(x + 1, y, z), (x - 1, y, z), (x, y, z + 1), (x, y, z - 1)])

    def quench(self, cell):
        """Water now in the cell turns the lava under and beside it."""
        x, y, z = cell
        for c in ((x, y - 1, z), (x + 1, y, z), (x - 1, y, z), (x, y, z + 1), (x, y, z - 1)):
            if self.block(c) == "lava":
                self.blocks[c] = "obsidian"

    def lava_touches(self, cell):
        x, y, z = cell
        return any(self.block(c) == "lava" for c in
                   [(x + 1, y, z), (x - 1, y, z), (x, y, z + 1), (x, y, z - 1), (x, y - 1, z)])

    def take(self, item, n=1):
        self.inventory_counts[item] = self.inventory_counts.get(item, 0) + n

    # -- fake Body (inventory only) --
    def get_state(self):
        return BodyState(bot="Bot", pos=self.pos, yaw=None, pitch=None, health=20.0, food=20, oxygen=300,
                         inventory_raw="[]", inventory_hash=str(sorted(self.inventory_counts.items())),
                         effects=None, time=1000, weather=None, dimension="overworld", complete=True)

    def perceive(self, scope, params):
        assert scope == "inventory", scope
        slots = [{"slot": i, "empty": False, "item": "minecraft:" + item, "count": n}
                 for i, (item, n) in enumerate(sorted(self.inventory_counts.items())) if n > 0]
        return PerceptionResult("Bot", "inventory", "perception", True, True, {"slots": slots})

    # -- tools --
    def tools(self):
        def tool(name, fn, mutating):
            def call(params):
                self.calls.append((name, dict(params)))
                return fn(params)
            return RegisteredTool(name, name, {"type": "object"}, call,
                                  ToolSidecar(name, mutating=mutating, permission=name))
        return [
            tool("search_for_block", self.search, False),
            tool("read_area", self.read_area, False),
            tool("read_state", self.read_state, False),
            tool("move_to", self.move_to, True),
            tool("use_on_block", self.use_on_block, True),
            tool("mine_block_collect", self.mine, True),
        ]

    def search(self, params):
        kind = params["block_types"][0]
        hits = sorted((c for c, k in self.blocks.items() if k == kind),
                      key=lambda c: (c[0] - self.pos[0]) ** 2 + (c[2] - self.pos[2]) ** 2)
        if not hits:
            return ToolResult(False, "search_block_not_found", True, metrics={"block_types": [kind]})
        return ToolResult(True, "block_candidates_found", False,
                          metrics={"candidates": [{"pos": list(c), "type": kind} for c in hits]})

    def read_area(self, params):
        low, high = params["start"], params["end"]
        cells = [(x, y, z) for y in range(low[1], high[1] + 1) for z in range(low[2], high[2] + 1)
                 for x in range(low[0], high[0] + 1)]
        if len(cells) > 512:  # the Body's read limit
            return ToolResult(False, "area_too_large", False, metrics={"max_cells": 512})
        if self.unread_after_pour and used(self, "use_on_block", "water_bucket"):
            return ToolResult(False, "chunk_unavailable", True)
        at = time.time() * 1000
        return ToolResult(True, "area_read", False, metrics={
            "blocks": [{**self.fact(c), "sampled_at_ms": at} for c in cells]})

    def read_state(self, _params):
        return ToolResult(True, "state_read", False, metrics={"pos": list(self.pos)})

    def move_to(self, params):
        x, y, z = params["pos"]
        self.pos = (x + 0.5, float(y), z + 0.5)
        self.stands.append((x, y, z))
        return ToolResult(True, "arrived", False)

    def use_on_block(self, params):
        cell = tuple(params["pos"])
        item = params["item"]
        if item == "water_bucket":
            if self.inventory_counts.get("water_bucket", 0) <= 0:
                return ToolResult(False, "item_not_available", False)
            if not self.pour_reports_failure:
                self.take("water_bucket", -1)
                self.take("bucket")
            if self.unrelated_obsidian_gain:
                self.take("obsidian")
                self.blocks[(-3, GROUND, -3)] = "obsidian"
            self.blocks[cell] = "water"
            if not self.pour_no_effect:
                x, y, z = cell
                # Over air the water falls to the first cell that is not air.
                while self.block((x, y - 1, z)) == "air":
                    y -= 1
                    self.flow((x, y, z), "8")
                # Water beside a source turns it, as the game does.
                for beside in ((x + 1, y, z), (x - 1, y, z), (x, y, z + 1), (x, y, z - 1)):
                    if self.block(beside) == "lava":
                        self.blocks[beside] = "obsidian"
                # The poured water runs over the sources one level down.
                for (lx, ly, lz), kind in list(self.blocks.items()):
                    if kind == "lava" and ly == y - 1 and abs(lx - x) + abs(lz - z) <= 7 \
                            and self.block((lx, ly + 1, lz)) in {"air", "water"}:
                        self.blocks[(lx, ly, lz)] = "obsidian"
                        if self.spread and self.block((lx, ly + 1, lz)) == "air":
                            self.flow((lx, ly + 1, lz), "1")
            if self.pour_reports_failure:
                # The same action affected the world while the receipt and inventory missed it.
                # The source was already removed before the scoop's next read.
                self.blocks.pop(cell)
                return ToolResult(False, "unverified", True)
            return ToolResult(True, "completed", False)
        if item == "bucket":
            pond = cell[0] >= 20
            lies = self.fill_lies if pond else self.scoop_lies
            if self.block(cell) == "water" and self.inventory_counts.get("bucket", 0) > 0 and not lies:
                self.take("bucket", -1)
                self.take("water_bucket")
                if not pond:
                    self.blocks.pop(cell)
                    # The water it fed drains away.
                    for flowing in self.flowing:
                        if self.blocks.get(flowing) == "water":
                            self.blocks[flowing] = "air"
                            self.levels.pop(flowing, None)
                    self.flowing.clear()
            # The once-lying Body: success whatever the counts did.
            return ToolResult(True, "already_in_expected_state", False)
        raise AssertionError(item)

    def mine(self, params):
        if self.stop_at_mine is not None and len(used(self, "mine_block_collect")) > self.stop_at_mine:
            raise ExecutionCancelled("direct_call:decision_default_tool")
        cell = tuple(params["pos"])
        if self.block(cell) != "obsidian":
            return ToolResult(False, "target_block_mismatch", False)
        if self.covered(cell):
            # The water runs in and turns the lava before the drop falls; the
            # running water over it goes down with it.
            above = (cell[0], cell[1] + 1, cell[2])
            if above in self.flowing and self.levels.get(above) != "8":
                self.blocks[above] = "air"
                self.flowing.discard(above)
            self.flow(cell, "1")
            self.quench(cell)
            self.take("obsidian")
            return ToolResult(True, "collected", False)
        if self.block((cell[0], cell[1] - 1, cell[2])) == "lava":
            self.lost += 1
            # The drop falls into the lava and burns.
            self.blocks[cell] = "air"
            return ToolResult(True, "mined", False)
        self.blocks[cell] = "air"
        self.take("obsidian")
        return ToolResult(True, "collected", False)


def collect(world, count, *, record_effect=None, placements=(), authority=None, **params):
    registry = ToolRegistry()
    register_inventory_tools(registry, world)
    for tool in world.tools():
        registry.register(tool)
    context = CompositionContext(
        registry=registry,
        weld_context=WeldContext(body=world, authority=authority or ProgressAuthority(), goal_text="collect obsidian"),
        runtime_profile=ModeRuntime().profile_for(LifecycleState.ACTIVE),
        budget=CompositionBudget(max_candidates=8, max_mutating_calls=8, max_wall_s=60),
        recipe_lookup=lambda _item: None,
        record_effect=record_effect,
    )
    context.placed_cells = lambda: frozenset(placements)
    with mock.patch.object(obsidian, "FLOW_SETTLE_S", 0):
        return collect_resource({"item": "obsidian", "count": count, **params}, context)


def used(world, tool, item=None):
    return [p for name, p in world.calls if name == tool and (item is None or p.get("item") == item)]


class CollectObsidianTests(unittest.TestCase):
    def test_resume_at_a_wet_floor_with_the_pickaxe_and_without_a_bucket(self):
        world = World({"diamond_pickaxe": 1, "obsidian": 2}, pool=False, pond=False)
        for x in range(3):
            world.blocks[x, GROUND, 0] = "obsidian"
            world.blocks[x, GROUND + 1, 0] = "water"
        result = collect(world, 5)
        self.assertTrue(result.success, result)
        self.assertEqual(world.inventory_counts["obsidian"], 5)
        self.assertEqual(used(world, "use_on_block"), [])
        self.assertEqual(len(used(world, "mine_block_collect")), 3)
        self.assertEqual(result.metrics["cast"]["turned"], 0)
        self.assertEqual(result.metrics["cast"]["mined_existing"], 3)

    def test_newly_exposed_blocks_count_without_a_pour(self):
        # The player mined five blocks, but only four cells belonged to the initial floor.
        world = World({"diamond_pickaxe": 1, "obsidian": 5}, pool=False, pond=False)
        outcome = obsidian.CastOutcome("collected", 10, None, mined=5, mined_existing=4)
        with mock.patch("minebot.brain.composition.cast_obsidian", return_value=outcome):
            self.assertTrue(collect(world, 10).success)
            outcome.mined = 4
            outcome.turned = 1
            self.assertFalse(collect(world, 10).success)

    def test_failed_slab_is_not_an_empty_lava_pool(self):
        world = World({"water_bucket": 1, "diamond_pickaxe": 1})
        world.read_area = lambda p: ToolResult(False, "perception_failed", True)
        result = collect(world, 1)
        self.assertEqual(result.reason, "perception_failed")
        self.assertEqual(len(used(world, "read_area")), 1)
        self.assertFalse(used(world, "move_to"))

    def test_revoked_cast_ends_on_the_inflight_read(self):
        from minebot.contract.execution import body_claim_scope
        world = World({"water_bucket": 1, "diamond_pickaxe": 1})
        authority = ProgressAuthority()
        original = world.read_area

        def revoke(params):
            authority.next_generation()
            return original(params)

        world.read_area = revoke
        with body_claim_scope(authority.next_generation()), self.assertRaises(ExecutionCancelled) as stopped:
            collect(world, 1, authority=authority)
        self.assertEqual(stopped.exception.reason, "claim_revoked")
        self.assertIn("cast", stopped.exception.facts)
        self.assertEqual(world.calls[-1][0], "read_area")
        self.assertEqual(len(used(world, "read_area")), 1)
        world.read_area = original
        self.assertTrue(collect(world, 1, authority=authority).success)

    def test_mining_pickup_is_not_restarted_with_the_same_stands(self):
        world = World({"diamond_pickaxe": 1}, pool=False, pond=False)
        world.blocks[0, GROUND, 0] = "obsidian"
        world.blocks[0, GROUND + 1, 0] = "water"

        report = {"pickup_assist": {"reason": "pickup_navigation_no_route_found"}}

        def missed(params):
            world.blocks[tuple(params["pos"])] = "air"
            return ToolResult(False, "collect_no_inventory_delta", True, metrics=metrics)

        world.mine = missed
        with mock.patch.object(obsidian._Cast, "_pick_up", side_effect=AssertionError("repeated pickup")):
            for metrics in (report, {"collect": report}):
                world.blocks[0, GROUND, 0] = "obsidian"
                result = collect(world, 1)
                self.assertFalse(result.success)
                self.assertEqual(result.metrics["cast"]["mines"][0]["picked_up"], "pickup_navigation_no_route_found")

    def test_existing_floor_needs_a_real_break_as_well_as_a_new_item(self):
        world = World({"diamond_pickaxe": 1, "bucket": 1}, pool=False, pond=False)
        world.blocks[0, GROUND, 0] = "obsidian"
        world.blocks[0, GROUND + 1, 0] = "water"

        def unrelated(_):
            world.take("obsidian")
            return ToolResult(False, "not_in_reach", True)

        world.mine = unrelated
        result = collect(world, 1)
        self.assertFalse(result.success)
        self.assertEqual(result.reason, "target_effect_unobserved")
        self.assertEqual(result.metrics["cast"]["mined"], 0)

    def test_collect_does_not_take_a_build_a_dry_block_or_work_outside_the_box(self):
        world = World({"diamond_pickaxe": 1}, pool=False, pond=False)
        for x in range(6):
            world.blocks[x, GROUND, 0] = "obsidian"
            if x != 0:
                world.blocks[x, GROUND + 1, 0] = "water"
        world.blocks[3, GROUND, 1] = "nether_portal"
        box = {"lo": [-4, GROUND, -4], "hi": [4, GROUND + 4, 4]}
        result = collect(world, 6, avoid=[[1, GROUND, 0]], placements=[(2, GROUND, 0)], within=box)
        self.assertFalse(result.success)
        self.assertEqual([p["pos"] for p in used(world, "mine_block_collect")], [[4, GROUND, 0]])
        self.assertTrue(all(p["pos"][0] <= 4 for p in used(world, "move_to")))
        self.assertFalse(used(world, "use_on_block"))

    def test_an_out_of_scope_pool_does_not_send_the_body_out_for_water(self):
        world = World({"diamond_pickaxe": 1, "bucket": 1})
        result = collect(world, 2, within={"lo": [7, GROUND, 6], "hi": [12, GROUND + 3, 12]})
        self.assertFalse(result.success)
        for action in ("move_to", "mine_block_collect", "use_on_block"):
            self.assertFalse(used(world, action))

    def test_a_nearby_pour_with_water_in_hand_can_save_a_trip_to_a_distant_floor(self):
        world = World({"diamond_pickaxe": 1, "water_bucket": 1}, pond=False)
        world.pos = (4.5, GROUND+1, 1.5)
        world.blocks[34, GROUND, 1] = "obsidian"
        world.blocks[34, GROUND+1, 1] = "water"
        result = collect(world, 2)
        self.assertTrue(result.success)
        self.assertEqual(result.metrics["cast"]["pours"], 1)
        self.assertTrue(all(p[0] < 10 for p in world.stands))

    def test_a_known_wet_floor_reports_the_actual_failed_approach(self):
        world = World({"diamond_pickaxe": 1}, pool=False, pond=False)
        world.blocks[0, GROUND, 0] = "obsidian"
        world.blocks[0, GROUND+1, 0] = "water"
        world.move_to = lambda p: ToolResult(False, "no_route_found", True)
        result = collect(world, 2)
        self.assertFalse(result.success)
        self.assertEqual(result.reason, "mine_stand_unreachable")
        self.assertIn("no_route_found", result.next_suggestion)
        self.assertEqual(len(used(world, "move_to")), len({tuple(p["pos"]) for p in used(world, "move_to")}))

    def test_failed_stands_keep_the_approach_reason(self):
        world = World({"water_bucket": 1, "diamond_pickaxe": 1})
        world.move_to = lambda params: ToolResult(False, "way_into_hurting_place", True)
        result = collect(world, 1)
        self.assertEqual(result.reason, "pour_stand_unreachable")
        self.assertIn("way_into_hurting_place", result.next_suggestion)
        stands = [tuple(p["pos"]) for p in used(world, "move_to")]
        self.assertEqual(len(set(stands)), len(stands))
        self.assertFalse(used(world, "use_on_block"))

    def test_cast_replans_the_stand_and_click_without_repeating_a_refusal(self):
        world = World({"water_bucket": 1, "diamond_pickaxe": 1})
        move, use, read = world.move_to, world.use_on_block, world.read_area
        refused, obstructed = [], []

        def approach(params):
            stand = params["pos"]
            if not refused:
                refused.append(stand)
                return ToolResult(False, "way_into_hurting_place", True)
            self.assertNotIn(stand, refused)
            return move(params)

        def click(params):
            if params["item"] == "water_bucket":
                pair = (params["stand_points"], params["pos"])
                if not obstructed:
                    obstructed.append(pair)
                    return ToolResult(False, "obstructed", True)
                self.assertNotIn(pair, obstructed)
            return use(params)

        def slab(params):
            result = read(params)
            self.assertNotEqual(result.reason, "area_too_large")
            return result

        world.move_to, world.use_on_block, world.read_area = approach, click, slab
        result = collect(world, 1)
        self.assertTrue(result.success, result.metrics)
        self.assertTrue(refused and obstructed)
        self.assertEqual(result.metrics["cast"]["pours"], 1)

    def test_fills_from_the_pond_pours_scoops_back_and_mines_the_pool(self):
        world = World({"bucket": 1, "diamond_pickaxe": 1})

        result = collect(world, 9)

        self.assertTrue(result.success, result.metrics)
        self.assertEqual(world.inventory_counts["obsidian"], 9)
        self.assertEqual(result.metrics["after_count"], 9)
        # The water went back into the bucket.
        self.assertEqual(world.inventory_counts.get("water_bucket"), 1)
        self.assertNotIn("water", {k for c, k in world.blocks.items() if c[0] < 20})
        self.assertEqual(len(used(world, "use_on_block", "water_bucket")), 1)
        # Every stand had solid footing that touched no lava.
        for stand in world.stands:
            floor = (stand[0], stand[1] - 1, stand[2])
            self.assertIn(world.block(floor), {"stone", "obsidian"})
            self.assertFalse(world.lava_touches(floor) or world.lava_touches(stand), stand)
        # Stone under the pool: nothing left for the water to turn, so it came
        # back at once, from the same stand: the scoop is the next Body write
        # after the pour, on the poured cell.
        writes = [(name, p) for name, p in world.calls if name in {"move_to", "use_on_block", "mine_block_collect"}]
        pour = next(i for i, (_, p) in enumerate(writes) if p.get("item") == "water_bucket")
        self.assertEqual(writes[pour + 1][1].get("item"), "bucket")
        self.assertEqual(writes[pour + 1][1]["pos"], writes[pour][1]["pos"])
        self.assertEqual(world.lost, 0)
        self.assertEqual([m["gained"] for m in result.metrics["cast"]["mines"]], [1] * 9)
        # The stand is the one the water reaches last: away from the pool, and
        # still in use range of the poured cell without a step.
        stand = world.stands[0]
        pool = [(x, z) for x in range(3) for z in range(3)]
        self.assertGreaterEqual(min(abs(stand[0] - x) + abs(stand[2] - z) for x, z in pool), 3)
        poured = writes[pour][1]["pos"]
        self.assertLessEqual(((stand[0] - poured[0]) ** 2 + (stand[2] - poured[2]) ** 2) ** 0.5, 3.0)

    def test_without_water_it_says_so_and_never_pours(self):
        world = World({"bucket": 1, "diamond_pickaxe": 1}, pond=False)

        result = collect(world, 10)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "water_not_filled")
        self.assertEqual(used(world, "use_on_block", "water_bucket"), [])
        self.assertEqual(result.metrics["after_count"], 0)

    def test_without_lava_it_says_so(self):
        world = World({"water_bucket": 1, "diamond_pickaxe": 1}, pool=False)

        result = collect(world, 10)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "no_safe_lava_source")
        self.assertIn("No lava", result.next_suggestion)
        self.assertEqual(used(world, "use_on_block"), [])

    def test_water_that_stays_over_a_shallow_pool_ends_the_cast_and_is_said(self):
        world = World({"water_bucket": 1, "diamond_pickaxe": 1}, scoop_lies=True)

        result = collect(world, 9)

        # The Body said the scoop worked but the bucket stayed empty and the
        # source stayed: it was tried again, then the cast stopped before any
        # walk over the flooded rim.
        self.assertFalse(result.success)
        self.assertEqual(result.reason, "water_left")
        self.assertIn("could not be scooped back", result.next_suggestion)
        scoops = [s for s in result.metrics["cast"]["steps"] if s["phase"] == "scoop"]
        self.assertEqual([s["done"] for s in scoops], [False] * obsidian.SCOOP_TRIES)
        self.assertEqual(used(world, "mine_block_collect"), [])
        self.assertEqual(result.metrics["cast"]["turned"], 9)

    def test_water_that_stays_before_another_pour_ends_the_cast_and_is_said(self):
        world = World({"water_bucket": 1, "diamond_pickaxe": 1}, scoop_lies=True, lava_depth=2)

        result = collect(world, 19)

        # The lake gave its eighteen under the pour; the scoop failed, so the
        # cast stopped before looking for another pour.
        self.assertFalse(result.success)
        self.assertEqual(result.reason, "water_left")
        self.assertIn("could not be scooped back", result.next_suggestion)
        self.assertEqual(result.metrics["cast"]["mined"], 18)

    def test_water_left_once_the_count_is_reached_is_said_and_the_count_stands(self):
        world = World({"water_bucket": 1, "diamond_pickaxe": 1}, scoop_lies=True, lava_depth=2)

        result = collect(world, 9)

        self.assertTrue(result.success, result.metrics)
        self.assertIn("water_left", [s["phase"] for s in result.metrics["cast"]["steps"]])

    def test_a_fill_that_leaves_the_bucket_empty_is_not_taken_as_water(self):
        world = World({"bucket": 1, "diamond_pickaxe": 1}, fill_lies=True)

        result = collect(world, 9)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "water_not_filled")
        self.assertEqual(used(world, "use_on_block", "water_bucket"), [])

    def test_a_stop_from_outside_carries_the_cast_record(self):
        world = World({"water_bucket": 1, "diamond_pickaxe": 1}, stop_at_mine=2)

        with self.assertRaises(ExecutionCancelled) as stopped:
            collect(world, 9)

        cast = stopped.exception.facts["cast"]
        self.assertEqual(cast["stopped_because"], "stopped:direct_call:decision_default_tool")
        self.assertEqual((cast["pours"], cast["mined"]), (1, 2))
        self.assertEqual(cast["turned"], 9)

    def test_a_deep_lake_gives_layer_after_layer_under_one_pour(self):
        world = World({"water_bucket": 1, "diamond_pickaxe": 1}, lava_depth=3)

        result = collect(world, 20)

        self.assertTrue(result.success, result.metrics)
        self.assertEqual(world.inventory_counts["obsidian"], 20)
        self.assertEqual(len(used(world, "use_on_block", "water_bucket")), 1)
        self.assertEqual(world.lost, 0)
        mined = [tuple(p["pos"]) for p in used(world, "mine_block_collect")]
        self.assertEqual({cell[1] for cell in mined}, {GROUND, GROUND - 1, GROUND - 2})
        # Top layer first: no cell was broken before the one above it.
        for i, cell in enumerate(mined):
            if cell[1] < GROUND:
                self.assertIn((cell[0], cell[1] + 1, cell[2]), mined[:i])
        # Every break was made with the head out of water, from the lake's own
        # floor: the feet no higher than one over the block.
        for m in result.metrics["cast"]["mines"]:
            self.assertFalse(m["eye_in_water"], m)
            stand = tuple(m["stand"])
            self.assertLessEqual(stand[1], m["pos"][1] + obsidian.MINE_ABOVE)
            self.assertNotEqual((stand[0], stand[2]), (m["pos"][0], m["pos"][2]))
        self.assertEqual(world.inventory_counts.get("water_bucket"), 1)

    def test_a_pool_at_the_bottom_of_a_pit_is_cast_from_above(self):
        # No stand is level with the pool: the water is poured from the wall's
        # top into the open column over it, against a side face in view.
        world = World({"water_bucket": 1, "diamond_pickaxe": 1}, pit=True, lava_depth=2)

        result = collect(world, 12)

        self.assertTrue(result.success, result.metrics)
        pour = used(world, "use_on_block", "water_bucket")[0]["pos"]
        self.assertGreaterEqual(pour[1], GROUND + 1)
        self.assertTrue(0 <= pour[0] <= 2 and 0 <= pour[2] <= 2, pour)
        self.assertEqual(world.stands[0][1], GROUND + 4)
        self.assertEqual(world.lost, 0)

    def test_cells_the_water_did_not_reach_get_it_set_on_their_floor(self):
        # The poured water stays at the rim and runs over nothing: no cell
        # over lava is broken bare; the water is set again on top of one.
        world = World({"water_bucket": 1, "diamond_pickaxe": 1}, lava_depth=2, spread=False)

        result = collect(world, 10)

        self.assertTrue(result.success, result.metrics)
        self.assertEqual(world.lost, 0)
        self.assertGreater(result.metrics["cast"]["pours"], 1)
        self.assertIn("floor_pour", [s["phase"] for s in result.metrics["cast"]["steps"]])

    def test_does_not_scoop_water_back_when_the_expected_cast_effect_was_not_observed(self):
        world = World({"water_bucket": 1, "diamond_pickaxe": 1}, pour_no_effect=True)

        result = collect(world, 1)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "pour_effect_missing")
        self.assertIn("No water was scooped back", result.next_suggestion)
        self.assertEqual(used(world, "use_on_block", "bucket"), [])
        self.assertEqual(world.inventory_counts.get("water_bucket"), 0)

    def test_receipt_bucket_change_and_unrelated_obsidian_cannot_complete_the_cast(self):
        world = World({"water_bucket": 1, "diamond_pickaxe": 1}, pour_no_effect=True,
                      unrelated_obsidian_gain=True)
        checks = []
        result = collect(world, 1, record_effect=checks.append)
        self.assertFalse(result.success)
        self.assertEqual(result.reason, "pour_effect_missing")
        self.assertEqual(checks[0]["verdict"], "false")
        self.assertTrue(checks[0]["evidence"]["use_success"])
        self.assertTrue(all(cell["before"] == cell["after"] == "lava" for cell in checks[0]["cells"]))
        self.assertEqual(used(world, "mine_block_collect"), [])

    def test_replayed_target_page_does_not_prove_a_cast(self):
        world = World({"water_bucket": 1, "diamond_pickaxe": 1})
        read_area = world.read_area
        old = time.time() * 1000 - 1000

        def replayed(params):
            result = read_area(params)
            if used(world, "use_on_block", "water_bucket"):
                for block in result.metrics.get("blocks", ()):
                    block["sampled_at_ms"] = old
            return result

        checks = []
        world.read_area = replayed
        collect(world, 1, record_effect=checks.append)
        self.assertEqual(checks[0]["verdict"], "unprovable")
        self.assertTrue(any(cell["after"] == "obsidian" for cell in checks[0]["cells"]))
        self.assertIsNone(checks[0]["sampled_at"])

    def test_unread_target_leaves_cast_unprovable(self):
        world = World({"water_bucket": 1, "diamond_pickaxe": 1}, unread_after_pour=True)
        checks = []
        result = collect(world, 1, record_effect=checks.append)
        self.assertFalse(result.success)
        self.assertEqual(checks[0]["verdict"], "unprovable")
        self.assertTrue(all(cell["after"] is None for cell in checks[0]["cells"]))
        self.assertEqual(used(world, "mine_block_collect"), [])

    def test_fresh_target_read_proves_cast_when_use_receipt_and_bucket_delta_disagree(self):
        from minebot.app.runtime_trace import RuntimeTrace
        from minebot.app.work_record import Execution, GoalCondition, WorkRecordStore

        world = World({"water_bucket": 1, "diamond_pickaxe": 1}, pool=False, spring=[(-1, 0)],
                      pour_reports_failure=True)
        trace = RuntimeTrace()
        records = WorkRecordStore(trace.emit)
        records.observe({"health": 20, "sampled_at_ms": time.time() * 1000}, source="body_state")
        attempt = records.start("program", GoalCondition("get obsidian"), "agent_program", "admitted",
                                execution=Execution("collect_resource"))
        result = collect(world, 1, record_effect=lambda check: records.record_effect("program", "agent_program", check))
        self.assertTrue(result.success, result.metrics)
        self.assertEqual(records.current.id, attempt.id)
        check = records.current.effect_check
        self.assertEqual(check["controller"], "agent_program")
        self.assertEqual(check["verdict"], "proven")
        self.assertFalse(check["evidence"]["use_success"])
        self.assertEqual(check["observation"]["source"], "block_state")
        self.assertEqual(check["cells"], [{"pos": [5, GROUND + 1, 5], "before": "lava", "source": True,
                                          "after": "obsidian"}])

    def test_a_source_open_only_on_one_side_is_cast_from_that_side(self):
        # A source in a cave wall, stone above it: water poured into the open
        # cell beside it turns it, as a player pours it.
        world = World({"water_bucket": 1, "diamond_pickaxe": 1}, pool=False, spring=[(-1, 0)])

        result = collect(world, 1)

        self.assertTrue(result.success, result.metrics)
        self.assertEqual(world.inventory_counts["obsidian"], 1)
        self.assertEqual([p["pos"] for p in used(world, "use_on_block", "water_bucket")], [[4, GROUND + 1, 5]])
        self.assertEqual(world.inventory_counts.get("water_bucket"), 1)

    def test_a_sealed_source_is_said_as_seen_but_out_of_the_waters_reach(self):
        world = World({"water_bucket": 1, "diamond_pickaxe": 1}, pool=False, spring=[])

        result = collect(world, 1)

        self.assertEqual(result.reason, "no_safe_lava_source")
        self.assertIn("1 lava source(s) seen, 0 of them with air above or beside", result.next_suggestion)
        self.assertEqual(used(world, "use_on_block"), [])

    def test_without_a_diamond_pickaxe_nothing_is_poured(self):
        world = World({"water_bucket": 1, "iron_pickaxe": 1})

        result = collect(world, 10)

        self.assertFalse(result.success)
        self.assertEqual(used(world, "use_on_block"), [])


if __name__ == "__main__":
    unittest.main()
