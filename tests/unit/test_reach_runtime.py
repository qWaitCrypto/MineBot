import unittest

from minebot.body.interaction_support import NearbyBlockTarget, entity_stand_points, interaction_stand_points
from minebot.body.reach import (
    ReachIntent,
    block_reach_domain,
    block_reach_domains,
    round_robin_reach_goals,
)
from minebot.contract import ToolResult
from tests.unit.test_work_runtime import FakeBody


class NativeStandingBody(FakeBody):
    def __init__(self, blocks, heights):
        super().__init__(blocks=blocks)
        self.heights = heights

    def perceive(self, scope, params=None):
        result = super().perceive(scope, params)
        if scope == "blockCells" and params.get("include_standing") is True:
            for fact in result.data.get("cells", []):
                fact["standing_y"] = self.heights.get((fact["x"], fact["y"], fact["z"]))
        return result


class FluidBody(FakeBody):
    """The client's fluid fact: a liquid's cell reads CLEAR and names its fluid."""

    def __init__(self, blocks, fluids):
        super().__init__(blocks=blocks)
        self.fluids = fluids

    def perceive(self, scope, params=None):
        result = super().perceive(scope, params)
        if scope == "blockCells":
            for fact in result.data.get("cells", []):
                fluid = self.fluids.get((fact["x"], fact["y"], fact["z"]))
                if fluid is not None:
                    fact.update(fluid=fluid[0], fluid_source=fluid[1], fluid_height=0.5)
        return result


class ReachRuntimeTests(unittest.TestCase):
    def test_expanded_vertical_band_does_not_discard_a_reachable_fractional_pose(self):
        stand = (0, 62, 0)
        body = NativeStandingBody({stand: ("minecraft:snow", "SOLID")}, {stand: 62.875})
        stands = interaction_stand_points(body, (1, 64, 0),
            expand_vertical=True, interaction_radius=1.95)
        self.assertIn(stand, stands)

    def test_expanded_vertical_band_still_requires_actual_range_truth(self):
        stand = (0, 62, 0)
        body = NativeStandingBody({stand: ("minecraft:snow", "SOLID")}, {stand: 62.0})
        stands = interaction_stand_points(body, (1, 64, 0),
            expand_vertical=True, interaction_radius=1.95)
        self.assertNotIn(stand, stands)
        requested = [tuple(cell) for scope, params in body.perceptions if scope == "blockCells"
            for cell in params["cells"]]
        self.assertIn(stand, requested)

    def test_vertical_expansion_preserves_explicit_same_column_candidates(self):
        stand = (1, 65, 0)
        body = NativeStandingBody({(1, 64, 0): ("minecraft:stone", "SOLID")}, {stand: 65.0})
        stands = interaction_stand_points(body, (1, 64, 0), include_target=True,
            expand_vertical=True, interaction_radius=0.9)
        self.assertIn(stand, stands)

    def test_entity_band_includes_a_native_low_surface_at_its_actual_distance(self):
        stand = (0, 63, 0)
        body = NativeStandingBody({stand: ("minecraft:stone_slab", "SOLID")}, {stand: 63.5})
        stands = entity_stand_points(body, (1.5, 63.5, 0.5), max_distance=1.6)
        self.assertIn(stand, stands)

    def test_entity_band_rejects_missing_native_standing_proof(self):
        body = NativeStandingBody({(0, 63, 0): ("minecraft:stone", "SOLID")}, {})
        stands = entity_stand_points(body, (1.5, 64, 0.5), max_distance=1.5)
        self.assertNotIn((0, 64, 0), stands)

    def test_native_low_surface_is_retained_using_its_physical_reach(self):
        stand = (0, 63, 0)
        body = NativeStandingBody({stand: ("minecraft:stone_slab", "SOLID")}, {stand: 63.5})
        domain = block_reach_domain(body, ReachIntent(target=(1, 64, 0),
            vertical_offsets=(-1,), interaction_radius=1.5))
        self.assertNotIsInstance(domain, ToolResult)
        self.assertIn(stand, domain.candidates)
        self.assertTrue(all(params["include_standing"] for scope, params in body.perceptions
            if scope == "blockCells"))

    def test_native_absence_of_support_cannot_fall_back_to_coarse_solid_floor(self):
        stand = (0, 64, 0)
        body = NativeStandingBody({(0, 63, 0): ("minecraft:stone", "SOLID")}, {})
        domain = block_reach_domain(body, ReachIntent(target=(1, 64, 0), vertical_offsets=(0,)))
        self.assertNotIn(stand, domain.candidates)

    def test_native_height_outside_interaction_range_is_not_a_valid_stand(self):
        stand = (0, 65, 0)
        body = NativeStandingBody({(0, 64, 0): ("minecraft:oak_fence", "SOLID")}, {stand: 65.5})
        domain = block_reach_domain(body, ReachIntent(target=(1, 64, 0),
            vertical_offsets=(1,), interaction_radius=1.3))
        self.assertNotIn(stand, domain.candidates)

    def test_a_cell_that_takes_health_is_no_stand_even_when_it_reads_clear(self):
        # The client reads a liquid's own cell as clear; a pool sunk in a stone floor, its lava on stone.
        blocks = {(x, 62, z): ("minecraft:stone", "SOLID") for x in range(-4, 6) for z in range(-4, 5)}
        blocks.update({(x, 63, z): ("minecraft:lava" if x in (1, 2) and abs(z) <= 1 else "minecraft:stone",
                                    "CLEAR" if x in (1, 2) and abs(z) <= 1 else "SOLID")
                       for x in range(-4, 6) for z in range(-4, 5)})
        stands = interaction_stand_points(FakeBody(blocks=blocks), (1, 63, 0), interaction_radius=3.5)
        self.assertTrue(stands)
        self.assertFalse([stand for stand in stands if blocks.get(stand, ("air",))[0] == "minecraft:lava"])
        self.assertEqual({stand[1] for stand in stands}, {64})

    def test_a_source_inside_a_pool_is_reached_from_the_rim_one_block_further_out(self):
        # Lava all round the source: no cell beside it to stand on; the rim two blocks off is stone.
        blocks = {(x, 62, z): ("minecraft:stone", "SOLID") for x in range(-5, 7) for z in range(-5, 6)}
        blocks.update({(x, 63, z): ("minecraft:lava", "CLEAR") if abs(x) <= 1 and abs(z) <= 1
                       else ("minecraft:stone", "SOLID") for x in range(-5, 7) for z in range(-5, 6)})
        stands = interaction_stand_points(FakeBody(blocks=blocks), (0, 63, 0), expand_vertical=True,
                                          interaction_radius=3.5)
        self.assertTrue(stands)
        self.assertTrue(all(max(abs(stand[0]), abs(stand[2])) == 2 and stand[1] == 64 for stand in stands), stands)

    def test_a_cell_running_water_fills_is_no_stand(self):
        # A source sunk in a stone floor; water runs over the floor on one side of it.
        blocks = {(x, y, z): ("minecraft:stone", "SOLID") for x in range(-5, 6) for z in range(-5, 6) for y in (62, 63)}
        blocks[(0, 63, 0)] = ("minecraft:water", "CLEAR")
        running = {(x, 64, z) for x in range(1, 6) for z in range(-1, 2)}
        blocks.update({cell: ("minecraft:water", "CLEAR") for cell in running})
        fluids = {cell: ("flowing_water", False) for cell in running}
        fluids[(0, 63, 0)] = ("water", True)
        stands = interaction_stand_points(FluidBody(blocks, fluids), (0, 63, 0), interaction_radius=3.5)
        self.assertTrue(stands)
        self.assertFalse([stand for stand in stands if stand in running], stands)
        # Without the fluid fact the running cells passed for open ground.
        blind = interaction_stand_points(FakeBody(blocks=blocks), (0, 63, 0), interaction_radius=3.5)
        self.assertTrue([stand for stand in blind if stand in running], blind)

    def test_round_robin_goal_domain_preserves_target_links_and_bound(self):
        targets = (
            NearbyBlockTarget((5, 64, 0), "dirt", 5.0),
            NearbyBlockTarget((8, 64, 0), "stone", 8.0),
        )
        goals, linked = round_robin_reach_goals(
            targets,
            {
                targets[0].pos: ((5, 64, -1), (5, 64, 1)),
                targets[1].pos: ((8, 64, -1), (8, 64, 1)),
            },
            max_goals=3,
            target_position=lambda target: target.pos,
        )

        self.assertEqual(goals, ((5, 64, -1), (8, 64, -1), (5, 64, 1)))
        self.assertEqual(linked[goals[0]], (targets[0],))
        self.assertEqual(linked[goals[1]], (targets[1],))
        self.assertEqual(linked[goals[2]], (targets[0],))

    def test_vertical_reach_uses_one_generic_domain(self):
        target = (5, 67, 0)
        stand = (5, 65, -1)
        body = FakeBody(
            blocks={
                target: ("minecraft:oak_log", "SOLID"),
                stand: ("minecraft:air", "CLEAR"),
                (stand[0], stand[1] + 1, stand[2]): ("minecraft:air", "CLEAR"),
                (stand[0], stand[1] - 1, stand[2]): ("minecraft:stone", "SOLID"),
            }
        )

        domain = block_reach_domain(
            body,
            ReachIntent(
                target=target,
                vertical_offsets=None,
            ),
        )

        self.assertNotIsInstance(domain, ToolResult)
        self.assertIn(stand, domain.candidates)
        self.assertEqual(domain.diagnostics["terminal_predicate"], "within_interaction_range")
        self.assertGreater(domain.diagnostics["geometric_candidate_count"], 4)

    def test_multiple_targets_share_one_authoritative_cell_batch(self):
        targets = ((5, 64, 0), (8, 64, 0))
        blocks = {}
        for target in targets:
            stand = (target[0], target[1], target[2] - 1)
            blocks.update(
                {
                    target: ("minecraft:dirt", "SOLID"),
                    stand: ("minecraft:air", "CLEAR"),
                    (stand[0], stand[1] + 1, stand[2]): ("minecraft:air", "CLEAR"),
                    (stand[0], stand[1] - 1, stand[2]): ("minecraft:stone", "SOLID"),
                }
            )
        body = FakeBody(blocks=blocks)

        domains = block_reach_domains(
            body,
            tuple(ReachIntent(target=target, vertical_offsets=(0,)) for target in targets),
        )

        self.assertEqual(len(domains), 2)
        self.assertTrue(all(domain.candidates for domain in domains))
        self.assertEqual(
            [scope for scope, _params in body.perceptions].count("blockCells"),
            1,
        )

    def test_line_of_sight_rejects_occluded_vertical_stand(self):
        target = (5, 67, 0)
        stand = (5, 65, -1)
        body = FakeBody(
            blocks={
                target: ("minecraft:oak_log", "SOLID"),
                stand: ("minecraft:air", "CLEAR"),
                (stand[0], stand[1] + 1, stand[2]): ("minecraft:air", "CLEAR"),
                (stand[0], stand[1] - 1, stand[2]): ("minecraft:stone", "SOLID"),
                (5, 66, 0): ("minecraft:stone", "SOLID"),
            }
        )

        domain = block_reach_domain(
            body,
            ReachIntent(
                target=target,
                vertical_offsets=(-2,),
                interaction_radius=4.5,
                require_line_of_sight=True,
            ),
        )

        self.assertNotIsInstance(domain, ToolResult)
        self.assertNotIn(stand, domain.candidates)
        self.assertTrue(
            any(
                rejection["candidate"] == list(stand)
                and rejection["reason"] == "target_occluded"
                and rejection["cell"] == [5, 66, 0]
                for rejection in domain.rejected
            )
        )

    def test_dig_through_clearance_returns_solid_obstruction_with_evidence(self):
        target = (5, 64, 0)
        stand = (5, 64, -1)
        body = FakeBody(
            blocks={
                target: ("minecraft:iron_ore", "SOLID"),
                stand: ("minecraft:dirt", "SOLID"),
                (stand[0], stand[1] + 1, stand[2]): ("minecraft:dirt", "SOLID"),
                (stand[0], stand[1] - 1, stand[2]): ("minecraft:stone", "SOLID"),
            }
        )

        domain = block_reach_domain(
            body,
            ReachIntent(
                target=target,
                vertical_offsets=(0,),
                clearance_profile="dig_through",
                require_line_of_sight=True,
            ),
        )

        self.assertNotIsInstance(domain, ToolResult)
        self.assertIn(stand, domain.candidates)
        self.assertTrue(any(entry["candidate"] == list(stand) for entry in domain.clearance))
        self.assertTrue(
            any(
                requirement["reason"] == "feet_blocked"
                for entry in domain.clearance
                if entry["candidate"] == list(stand)
                for requirement in entry["requirements"]
            )
        )

    def test_dig_through_clearance_does_not_promote_unknown_obstruction(self):
        target = (5, 64, 0)
        stand = (5, 64, -1)
        body = FakeBody(
            blocks={
                target: ("minecraft:iron_ore", "SOLID"),
                stand: ("minecraft:unknown", "UNKNOWN"),
                (stand[0], stand[1] + 1, stand[2]): ("minecraft:air", "CLEAR"),
                (stand[0], stand[1] - 1, stand[2]): ("minecraft:stone", "SOLID"),
            }
        )

        domain = block_reach_domain(
            body,
            ReachIntent(
                target=target,
                vertical_offsets=(0,),
                clearance_profile="dig_through",
                require_line_of_sight=True,
            ),
        )

        self.assertNotIsInstance(domain, ToolResult)
        self.assertNotIn(stand, domain.candidates)
        self.assertTrue(any(rejection["reason"] == "feet_blocked" for rejection in domain.rejected))

    def test_dig_through_clearance_keeps_target_occlusion_as_hard_rejection(self):
        target = (5, 67, 0)
        stand = (5, 65, -1)
        body = FakeBody(
            blocks={
                target: ("minecraft:iron_ore", "SOLID"),
                stand: ("minecraft:air", "CLEAR"),
                (stand[0], stand[1] + 1, stand[2]): ("minecraft:air", "CLEAR"),
                (stand[0], stand[1] - 1, stand[2]): ("minecraft:stone", "SOLID"),
                (5, 66, 0): ("minecraft:stone", "SOLID"),
            }
        )

        domain = block_reach_domain(
            body,
            ReachIntent(
                target=target,
                vertical_offsets=(-2,),
                clearance_profile="dig_through",
                require_line_of_sight=True,
            ),
        )

        self.assertNotIsInstance(domain, ToolResult)
        self.assertNotIn(stand, domain.candidates)
        self.assertTrue(any(rejection["reason"] == "target_occluded" for rejection in domain.rejected))


if __name__ == "__main__":
    unittest.main()


def test_mining_reaches_across_a_flooded_rim_without_standing_in_it():
    from minebot.body.block_work import _ranked_mining_stand_candidates
    target = (0, 64, 0)
    rim = [(1, 64, 0), (-1, 64, 0), (0, 64, 1), (0, 64, -1)]
    blocks = {target: ("iron_ore", "SOLID"), (2, 63, 0): ("stone", "SOLID")}
    for p in [*rim, (2, 64, 0)]:
        blocks[p] = ("air", "CLEAR")
        blocks[(p[0], 65, p[2])] = ("air", "CLEAR")
    body = FluidBody(blocks, {p: ("water", False) for p in rim})
    body.max_block_cells_per_snapshot = 512
    options = _ranked_mining_stand_candidates(body, target, (5.5, 64, .5))
    assert (2, 64, 0) in options and not set(rim).intersection(options)
    assert (2, 64, 0) not in _ranked_mining_stand_candidates(body, target, (2.5, 64, .5), retry=True)
