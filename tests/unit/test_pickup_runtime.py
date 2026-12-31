import unittest

import pytest

from minebot.body.pickup import PickupConfig, PickupTransactions
from minebot.contract import PerceptionResult, ToolResult
from minebot.game.navigation import GoalComposite
from minebot.body.navigation import NavigationRunConfig


class PickupBody:
    bot_name = "Bot1"

    def __init__(self, entities, blocks=None):
        self.entities = list(entities)
        self.item_count = 0
        self.perceptions = []
        # The world round the drops: (x, y, z) -> (type, state); every other cell is open air.
        self.blocks = dict(blocks or {})

    def perceive(self, scope, params):
        self.perceptions.append((scope, dict(params)))
        if scope == "inventory":
            slots = []
            if self.item_count:
                slots.append({"slot": 0, "item": "minecraft:dirt", "count": self.item_count, "empty": False})
            return PerceptionResult(
                bot=self.bot_name,
                scope=scope,
                type="perception",
                ok=True,
                complete=True,
                data={"slots": slots},
            )
        if scope == "nearbyEntities":
            return PerceptionResult(
                bot=self.bot_name,
                scope=scope,
                type="perception",
                ok=True,
                complete=True,
                data={"entities": list(self.entities)},
            )
        if scope == "blockCells":
            cells = []
            for x, y, z in params["cells"]:
                block, state = self.blocks.get((x, y, z), ("minecraft:air", "CLEAR"))
                cells.append({"x": x, "y": y, "z": z, "type": block, "state": state,
                              **({"fluid": block.removeprefix("minecraft:")} if state == "LIQUID" else {})})
            return PerceptionResult(
                bot=self.bot_name,
                scope=scope,
                type="perception",
                ok=True,
                complete=True,
                data={"cells": cells},
            )
        raise AssertionError(f"unexpected perception scope {scope}")


class PickupNavigator:
    def __init__(self, body, selections, *, collect_on_calls=(), outcomes=()):
        self.body = body
        self.selections = list(selections)
        self.collect_on_calls = set(collect_on_calls)
        self.outcomes = list(outcomes)
        self.calls = []

    def navigate_to(self, goal, **kwargs):
        self.calls.append((goal, kwargs))
        selected = self.selections.pop(0)
        if len(self.calls) in self.collect_on_calls:
            self.body.item_count += 1
        success, reason = self.outcomes.pop(0) if self.outcomes else (True, "arrived")
        return ToolResult(
            success,
            reason,
            not success,
            metrics={"selected_goal": list(selected), "goal_set_preserved": True},
        )


class MovingPickupBody(PickupBody):
    def __init__(self, entities):
        super().__init__(entities)
        self.nearby_calls = 0

    def perceive(self, scope, params):
        if scope == "nearbyEntities":
            self.nearby_calls += 1
            if self.nearby_calls >= 2:
                self.entities[0]["pos"] = [4, 64, 0]
        return super().perceive(scope, params)


class TrackingPickupNavigator:
    def __init__(self, body, *, outcome=(False, "target_lost"), collect=True):
        self.body = body
        self.outcome = outcome
        self.collect = collect
        self.follow_calls = []
        self.navigation_calls = []

    def follow_entity(self, target_spec, **kwargs):
        self.follow_calls.append((target_spec, kwargs))
        if self.collect:
            self.body.item_count += 1
        success, reason = self.outcome
        return ToolResult(success, reason, not success)

    def navigate_to(self, goal, **kwargs):
        self.navigation_calls.append((goal, kwargs))
        return ToolResult(False, "unexpected_static_navigation", False)


class FullInventoryBody(PickupBody):
    def __init__(self, entities, *, free_slot=False):
        super().__init__(entities)
        self.free_slot = free_slot

    def perceive(self, scope, params):
        if scope != "inventory":
            return super().perceive(scope, params)
        slots = [
            {"slot": index, "item": "minecraft:cobblestone", "count": 64, "empty": False}
            for index in range(36)
        ]
        if self.free_slot:
            slots[35] = {"slot": 35, "item": None, "count": 0, "empty": True}
        return PerceptionResult(
            bot=self.bot_name, scope=scope, type="perception", ok=True, complete=True, data={"slots": slots}
        )


def item(entity_id, pos, *, name="Dirt"):
    return {"id": entity_id, "type": "minecraft:item", "name": name, "pos": list(pos), "dist2": 1.0}


class PickupRuntimeTests(unittest.TestCase):
    def test_pickup_follows_loot_instead_of_a_discarded_stack_of_the_same_item(self):
        body = PickupBody([
            {**item("discard", (2, 64, 0)), "item": "dirt", "left_behind": True},
            {**item("loot", (4, 64, 0)), "item": "dirt"},
        ])
        navigator = TrackingPickupNavigator(body, outcome=(True, "arrived"))

        result = PickupTransactions(body, navigator).pickup_items(
            expected_items=("dirt",), config=PickupConfig(poll_timeout_s=0),
        )

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual([target for target, _ in navigator.follow_calls], ["loot"])
        self.assertFalse(navigator.navigation_calls)

    def test_a_drop_left_on_the_ground_by_a_full_inventory_is_reported_as_full(self):
        for free_slot, reason in ((False, "inventory_full"), (True, "pickup_candidate_domain_exhausted")):
            with self.subTest(free_slot=free_slot):
                body = FullInventoryBody([item("flint", (2.4, 64.1, 0.2), name="Flint")], free_slot=free_slot)
                navigator = PickupNavigator(body, [(2, 64, 0)] * 8)
                runtime = PickupTransactions(body, navigator, settle=lambda _seconds: None)

                result = runtime.pickup_items(
                    expected_items=("flint",),
                    config=PickupConfig(poll_timeout_s=0, max_scan_rounds=1),
                )

                self.assertFalse(result.success)
                self.assertEqual(result.reason, reason)
                if not free_slot:
                    self.assertIn("discard_item", result.next_suggestion)

    def test_a_full_bag_is_named_only_for_drops_it_cannot_take(self):
        class TopUpBody(FullInventoryBody):
            def perceive(self, scope, params):
                result = super().perceive(scope, params)
                if scope == "inventory":
                    result.data["slots"][0] = {"slot": 0, "item": "minecraft:flint", "count": 3, "maxStack": 64,
                                               "empty": False}
                return result

        cases = (
            # A flint stack below its most takes the flint: not a full bag, whatever else stopped it.
            (TopUpBody([{**item("flint", (2.4, 64.1, 0.2), name="Flint"), "item": "flint"}], free_slot=False), False),
            # Nothing seen lying there: nothing was stopped by the bag.
            (FullInventoryBody([], free_slot=False), False),
            (FullInventoryBody([{**item("flint", (2.4, 64.1, 0.2), name="Flint"), "item": "flint"}], free_slot=False),
             True),
        )
        for body, full in cases:
            with self.subTest(full=full):
                runtime = PickupTransactions(body, PickupNavigator(body, [(2, 64, 0)] * 8), settle=lambda _s: None)
                result = runtime.pickup_items(config=PickupConfig(poll_timeout_s=0, max_scan_rounds=1))
                self.assertEqual(result.reason == "inventory_full", full, result.reason)

    def test_boundary_drop_maps_to_the_cell_containing_it(self):
        body = PickupBody([item("drift", (14.153, 72.0, -0.029))])
        runtime = PickupTransactions(body, None, settle=lambda _seconds: None)

        candidates, metrics = runtime._scan_candidates(PickupConfig())

        self.assertTrue(metrics["ok"])
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].pos, (14, 72, -1))

    def test_planner_receives_complete_drop_domain(self):
        body = PickupBody([item("near", (2.4, 64.1, 0.2)), item("far", (6.2, 64.1, 0.2))])
        navigator = PickupNavigator(body, [(6, 64, 0)], collect_on_calls={1})
        runtime = PickupTransactions(body, navigator, settle=lambda _seconds: None)

        result = runtime.pickup_items(
            expected_items=("dirt",),
            config=PickupConfig(poll_timeout_s=0, max_scan_rounds=1),
        )

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.reason, "pickup_collected")
        self.assertEqual(result.metrics["deltas"], {"dirt": 1})
        self.assertEqual(len(navigator.calls), 1)
        goal, kwargs = navigator.calls[0]
        self.assertIsInstance(goal, GoalComposite)
        self.assertEqual({child.pos for child in goal.goals}, {(2, 64, 0), (6, 64, 0)})
        config = kwargs["config"]

    def test_single_moving_drop_is_followed_by_entity_id_until_inventory_changes(self):
        body = PickupBody([item("moving-drop", (3.5, 67.2, 0.5))])
        navigator = TrackingPickupNavigator(body)
        runtime = PickupTransactions(body, navigator, settle=lambda _seconds: None)

        result = runtime.pickup_items(
            expected_items=("dirt",),
            config=PickupConfig(poll_timeout_s=0, max_scan_rounds=1),
        )

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(navigator.follow_calls[0][0], "moving-drop")
        self.assertEqual(navigator.follow_calls[0][1]["keep_distance"], 1.25)
        self.assertEqual(navigator.navigation_calls, [])
        plan = result.metrics["pickup_process"]["plans"][0]
        self.assertEqual(plan["mode"], "follow_entity")
        self.assertEqual(plan["selected_keys"], ["entity:moving-drop"])

    def test_expected_item_filter_skips_unrelated_nearby_drops(self):
        body = PickupBody(
            [
                item("junk", (2, 64, 0), name="Stone"),
                item("wanted", (6, 64, 0), name="Dirt"),
            ]
        )
        navigator = PickupNavigator(body, [(6, 64, 0)], collect_on_calls={1})
        runtime = PickupTransactions(body, navigator, settle=lambda _seconds: None)

        result = runtime.pickup_items(
            expected_items=("dirt",),
            config=PickupConfig(poll_timeout_s=0, max_scan_rounds=1),
        )

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(
            {child.pos for child in navigator.calls[0][0].goals},
            {(6, 64, 0)},
        )
        self.assertEqual(result.metrics["pickup_process"]["scans"][0]["filtered_count"], 1)

    def test_unreachable_goal_set_does_not_return_as_neighbour_stands(self):
        body = PickupBody([item("a", (2, 64, 0)), item("b", (3, 64, 0))])
        nav = PickupNavigator(body, [(2, 64, 0), (1, 64, 0)], collect_on_calls={2},
                              outcomes=[(False, "no_route_found")])
        result = PickupTransactions(body, nav, settle=lambda _: None).pickup_items(
            config=PickupConfig(poll_timeout_s=0, max_scan_rounds=2))
        self.assertTrue(result.success)
        first, second = [{child.pos for child in goal.goals} for goal, _ in nav.calls]
        self.assertEqual(first, {(2, 64, 0), (3, 64, 0)})
        self.assertTrue(first.isdisjoint(second))
        self.assertIn((1, 64, 0), second)

    def test_no_delta_blacklists_selected_entity_and_replans_remaining_domain(self):
        body = PickupBody([item("first", (2, 64, 0)), item("second", (5, 64, 0))])
        navigator = PickupNavigator(body, [(2, 64, 0), (5, 64, 0)], collect_on_calls={2})
        runtime = PickupTransactions(body, navigator, settle=lambda _seconds: None)

        result = runtime.pickup_items(
            expected_items=("dirt",),
            config=PickupConfig(poll_timeout_s=0, max_scan_rounds=2, candidate_budget=2),
        )

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(len(navigator.calls), 2)
        self.assertEqual({child.pos for child in navigator.calls[0][0].goals}, {(2, 64, 0), (5, 64, 0)})
        second_goals = {child.pos for child in navigator.calls[1][0].goals}
        self.assertIn((5, 64, 0), second_goals)
        self.assertIn((4, 64, -1), second_goals)
        process = result.metrics["pickup_process"]
        self.assertIn("entity:first", process["candidate_blacklist"])

    def test_moved_same_entity_is_retried_at_its_new_position(self):
        body = MovingPickupBody([item("drifting", (2, 64, 0))])
        navigator = PickupNavigator(body, [(2, 64, 0), (4, 64, 0)], collect_on_calls={2})
        runtime = PickupTransactions(body, navigator, settle=lambda _seconds: None)

        result = runtime.pickup_items(
            expected_items=("dirt",),
            config=PickupConfig(poll_timeout_s=0, max_scan_rounds=2, candidate_budget=2),
        )

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(len(navigator.calls), 2)
        self.assertEqual({child.pos for child in navigator.calls[0][0].goals}, {(2, 64, 0)})
        second_goals = {child.pos for child in navigator.calls[1][0].goals}
        self.assertIn((4, 64, 0), second_goals)
        self.assertIn((3, 64, -1), second_goals)

    def test_rejected_entity_cell_retries_a_local_stand_neighbor(self):
        body = PickupBody([item("blocked", (2, 64, 0))])
        navigator = PickupNavigator(
            body,
            [(2, 64, 0), (1, 64, 0)],
            outcomes=[(False, "budget_exceeded"), (True, "arrived")],
            collect_on_calls={2},
        )
        runtime = PickupTransactions(body, navigator, settle=lambda _seconds: None)

        result = runtime.pickup_items(
            expected_items=("dirt",),
            config=PickupConfig(poll_timeout_s=0, max_scan_rounds=2, candidate_budget=2),
        )

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(len(navigator.calls), 2)
        self.assertEqual({child.pos for child in navigator.calls[0][0].goals}, {(2, 64, 0)})
        self.assertIn((1, 64, 0), {child.pos for child in navigator.calls[1][0].goals})

    def test_rejected_entity_prioritizes_its_stand_domain_over_origin_fallbacks(self):
        # A floating drop .6 below the upper stand is in reach.
        body = PickupBody([item("blocked", (6, 70.4, 0))])
        navigator = PickupNavigator(
            body,
            [(6, 70, 0), (6, 71, 0)],
            outcomes=[(False, "budget_exceeded"), (True, "arrived")],
            collect_on_calls={2},
        )
        runtime = PickupTransactions(body, navigator, settle=lambda _seconds: None)

        result = runtime._collect_inventory_delta(
            before={},
            expected=("dirt",),
            minimum_count=1,
            fallback_positions=((1, 71, 0),),
            config=PickupConfig(poll_timeout_s=0, max_scan_rounds=2, candidate_budget=2),
        )

        self.assertEqual(result["collected_total"], 1)
        self.assertEqual(len(navigator.calls), 2)
        second_goals = {child.pos for child in navigator.calls[1][0].goals}
        self.assertIn((6, 71, 0), second_goals)
        self.assertNotIn((1, 71, 0), second_goals)

    def test_empty_domain_returns_typed_exhaustion_without_navigation(self):
        body = PickupBody([])
        navigator = PickupNavigator(body, [])
        runtime = PickupTransactions(body, navigator, settle=lambda _seconds: None)

        result = runtime.pickup_items(
            config=PickupConfig(poll_timeout_s=0, max_scan_rounds=1),
        )

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "pickup_candidate_domain_exhausted")
        self.assertTrue(result.can_retry)
        self.assertEqual(navigator.calls, [])

    def test_resource_navigation_profile_is_preserved_for_pickup(self):
        body = PickupBody([item("drop", (2, 64, 0))])
        navigator = PickupNavigator(body, [(2, 64, 0)], collect_on_calls={1})
        runtime = PickupTransactions(body, navigator, settle=lambda _seconds: None)

        result = runtime.pickup_items(
            expected_items=("dirt",),
            config=PickupConfig(
                poll_timeout_s=0,
                max_scan_rounds=1,
                navigation_config=NavigationRunConfig(
                    server_grid_radius=48,
                    server_max_expand=1200,
                    max_segments=16,
                    max_partial_segments=8,
                ),
            ),
        )

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(len(navigator.calls), 1)
        navigation = navigator.calls[0][1]["config"]
        self.assertEqual(navigation.server_grid_radius, 48)
        self.assertEqual(navigation.server_max_expand, 1200)
        self.assertEqual(navigation.max_segments, 3)
        self.assertEqual(navigation.max_partial_segments, 3)


    def test_a_mined_block_that_dropped_nothing_ends_without_walking_to_its_cell(self):
        # A large fern broken without shears drops nothing: the walk to the mined cell's fallbacks
        # took the rest of the collect's time and ended past its deadline.
        body = PickupBody([])
        navigator = PickupNavigator(body, [(1, 71, 0)])
        runtime = PickupTransactions(body, navigator, settle=lambda _seconds: None)

        result = runtime._collect_inventory_delta(
            before={}, expected=("large_fern",), minimum_count=1, fallback_positions=((1, 71, 0),),
            config=PickupConfig(poll_timeout_s=0, max_scan_rounds=3),
        )

        self.assertEqual(result["reason"], "no_drop_seen")
        self.assertEqual(result["collected_total"], 0)
        self.assertEqual(navigator.calls, [])

    def test_an_item_of_another_kind_near_the_mined_cell_still_gets_the_walk(self):
        body = PickupBody([{**item("seeds", (3, 64, 0)), "item": "wheat_seeds"}])
        navigator = PickupNavigator(body, [(1, 71, 0)], outcomes=[(False, "no_path")])
        runtime = PickupTransactions(body, navigator, settle=lambda _seconds: None)

        result = runtime._collect_inventory_delta(
            before={}, expected=("large_fern",), minimum_count=1, fallback_positions=((1, 71, 0),),
            config=PickupConfig(poll_timeout_s=0, max_scan_rounds=1, candidate_budget=1),
        )

        self.assertNotEqual(result["reason"], "no_drop_seen")
        self.assertEqual(len(navigator.calls), 1)


if __name__ == "__main__":
    unittest.main()


def test_a_drop_is_matched_by_its_item_id_not_its_display_name():
    from minebot.body.pickup import _entity_matches_expected

    eye = {"type": "item", "name": "Eye of Ender", "item": "ender_eye"}
    assert _entity_matches_expected(eye, ("ender_eye",))
    assert _entity_matches_expected(eye, ("minecraft:ender_eye",))
    assert not _entity_matches_expected(eye, ("ender_pearl",))
    assert _entity_matches_expected({"type": "item", "name": "Oak Log", "item": "oak_log"}, ("log",))


LAKE = {**{(x, 63, z): ("minecraft:obsidian", "SOLID") for x in range(3, 8) for z in range(-2, 3)},
        **{(x, 62, z): ("minecraft:lava", "LIQUID") for x in range(3, 8) for z in range(-2, 3)}}


def test_a_drop_on_a_cast_layer_over_lava_is_left_and_said_without_a_step():
    # The drop lies on obsidian cast over a lava lake: the feet there would stand one block over the lava.
    body = PickupBody([item("on-lake", (5.4, 64.0, 0.4))], LAKE)
    navigator = PickupNavigator(body, [])

    result = PickupTransactions(body, navigator, settle=lambda _s: None).pickup_items(
        expected_items=("dirt",), config=PickupConfig(poll_timeout_s=0),
    )

    assert not result.success
    assert result.reason == "pickup_drop_on_hazard"
    assert navigator.calls == []
    assert result.metrics["pickup_process"]["hazard_refused"] == {"5,64,0": "lava_under_floor"}
    assert "hazard_refused" in result.next_suggestion


def test_a_drop_on_a_lake_surface_is_not_walked_to():
    water = {(5, 64, 0): ("minecraft:water", "LIQUID"), (5, 63, 0): ("minecraft:water", "LIQUID"),
             (5, 62, 0): ("minecraft:water", "LIQUID")}
    body = PickupBody([item("afloat", (5.4, 64.2, 0.4))], water)
    navigator = PickupNavigator(body, [])

    result = PickupTransactions(body, navigator, settle=lambda _s: None).pickup_items(
        expected_items=("dirt",), config=PickupConfig(poll_timeout_s=0),
    )

    assert result.reason == "pickup_drop_on_hazard"
    assert navigator.calls == []
    assert result.metrics["pickup_process"]["hazard_refused"] == {"5,64,0": "fluid_surface"}


def test_only_the_drop_away_from_the_lava_is_routed_to():
    # One drop lies on the rim, its floor beside a lava source; the other on open ground.
    body = PickupBody([item("rim", (2.4, 64.0, 0.4)), item("open", (-3.4, 64.0, 0.4))],
                      {(3, 63, 0): ("minecraft:lava", "LIQUID")})
    navigator = PickupNavigator(body, [(-4, 64, 0)], collect_on_calls={1})

    result = PickupTransactions(body, navigator, settle=lambda _s: None).pickup_items(
        expected_items=("dirt",), config=PickupConfig(poll_timeout_s=0, max_scan_rounds=1),
    )

    assert result.success, result.to_payload()
    goal, _ = navigator.calls[0]
    assert {child.pos for child in goal.goals} == {(-4, 64, 0)}
    assert result.metrics["pickup_process"]["hazard_refused"] == {"2,64,0": "lava_beside_floor"}


def test_a_drop_in_a_flooded_hole_on_a_stone_floor_is_still_picked_up():
    body = PickupBody([item("flooded", (4.4, 64.0, 0.4))],
                      {(4, 64, 0): ("minecraft:water", "LIQUID"), (4, 63, 0): ("minecraft:stone", "SOLID")})
    navigator = PickupNavigator(body, [(4, 64, 0)], collect_on_calls={1})

    result = PickupTransactions(body, navigator, settle=lambda _s: None).pickup_items(
        expected_items=("dirt",), config=PickupConfig(poll_timeout_s=0, max_scan_rounds=1),
    )

    assert result.success, result.to_payload()
    assert "hazard_refused" not in result.metrics["pickup_process"]


def test_a_stand_the_world_read_did_not_return_is_not_taken_as_safe():
    class UnreadBody(PickupBody):
        def perceive(self, scope, params):
            if scope == "blockCells":
                return PerceptionResult(bot=self.bot_name, scope=scope, type="perception", ok=False,
                                        complete=False, data={}, error="timeout")
            return super().perceive(scope, params)

    body = UnreadBody([item("drop", (4.4, 64.0, 0.4))])
    navigator = PickupNavigator(body, [])

    result = PickupTransactions(body, navigator, settle=lambda _s: None).pickup_items(
        expected_items=("dirt",), config=PickupConfig(poll_timeout_s=0),
    )

    assert result.reason == "pickup_drop_on_hazard"
    assert navigator.calls == []
    assert result.metrics["pickup_process"]["hazard_refused"] == {"4,64,0": "unread_feet"}


def test_pickup_navigation_walks_open_space_only():
    # Walking to pick up a drop never places scaffold or breaks surrounding blocks.
    body = PickupBody([item("drop", (-3.4, 64.0, 0.4))])
    navigator = PickupNavigator(body, [(-3, 64, 0)], collect_on_calls={1})

    result = PickupTransactions(body, navigator, settle=lambda _s: None).pickup_items(
        expected_items=("dirt",), config=PickupConfig(poll_timeout_s=0, max_scan_rounds=1),
    )

    assert result.success, result.to_payload()
    _, kwargs = navigator.calls[0]
    assert kwargs["config"].walk_only is True


def test_pickup_fails_fast_when_bag_cannot_take_scanned_drops():
    from minebot.contract import PerceptionResult, ToolResult

    class _FullBagBody:
        def perceive(self, scope, params=None):
            if scope == "inventory":
                slots = [{"slot": i, "empty": False, "item": "cobblestone", "count": 64, "maxStack": 64} for i in range(36)]
                start = int((params or {}).get("start") or 0)
                limit = int((params or {}).get("limit") or 36)
                page = slots[start:start + limit]
                return PerceptionResult(bot="Bot", type="perception", scope="inventory", ok=True, complete=True,
                                        data={"slots": page, "nextStart": (start + limit if start + limit < len(slots) else None), "items": {"cobblestone": 64 * 36}})
            if scope == "nearbyEntities":
                return PerceptionResult(bot="Bot", type="perception", scope="nearbyEntities", ok=True, complete=True, data={
                    "entities": [{"id": "drop-1", "type": "item", "item": "raw_iron", "pos": [2.5, 64.0, 0.5]}],
                })
            if scope == "blockCells":
                cells = []
                for pos in (params or {}).get("cells") or []:
                    x, y, z = int(pos[0]), int(pos[1]), int(pos[2])
                    cells.append({"x": x, "y": y, "z": z, "observed": True,
                                  "type": "stone" if y < 64 else "air",
                                  "state": "SOLID" if y < 64 else "CLEAR"})
                return PerceptionResult(bot="Bot", type="perception", scope="blockCells", ok=True, complete=True, data={"cells": cells})
            return PerceptionResult(bot="Bot", type="perception", scope=scope, ok=True, complete=True, data={})

    class _CountingNav:
        def __init__(self):
            self.calls = 0

        def navigate_to(self, goal, **kwargs):
            self.calls += 1
            return ToolResult(True, "arrived", False)

        def follow_entity(self, target_spec, **kwargs):
            self.calls += 1
            return ToolResult(True, "arrived", False)

    nav = _CountingNav()
    tx = PickupTransactions(_FullBagBody(), navigator=nav)
    res = tx.pickup_items(config=PickupConfig(poll_timeout_s=0.01))
    assert not res.success and res.reason == "inventory_full"
    assert nav.calls == 0


def test_mine_block_collect_fails_fast_before_mining_when_bag_full():
    from minebot.body.block_work import BlockWork
    from minebot.contract import PerceptionResult

    class _FullBagMineBody:
        def __init__(self):
            self.executed = []

        def perceive(self, scope, params=None):
            if scope == "blockAt":
                return PerceptionResult(bot="Bot", type="perception", scope="blockAt", ok=True, complete=True, data={"type": "oak_log", "pos": [1, 64, 0]})
            if scope == "inventory":
                slots = [{"slot": i, "empty": False, "item": "cobblestone", "count": 64, "maxStack": 64} for i in range(36)]
                start = int((params or {}).get("start") or 0)
                limit = int((params or {}).get("limit") or 36)
                page = slots[start:start + limit]
                return PerceptionResult(bot="Bot", type="perception", scope="inventory", ok=True, complete=True,
                                        data={"slots": page, "nextStart": (start + limit if start + limit < len(slots) else None), "items": {"cobblestone": 64 * 36}})
            return PerceptionResult(bot="Bot", type="perception", scope=scope, ok=True, complete=True, data={})

        def execute(self, action):
            self.executed.append(action)
            raise AssertionError("should not execute mine when bag is full")

    body = _FullBagMineBody()
    bw = BlockWork(body)
    res = bw.mine_block_collect((1, 64, 0))
    assert not res.success and res.reason == "inventory_full"
    assert res.metrics.get("bag_checked_before_mine") is True
    assert body.executed == []


def test_observed_drop_limits_even_third_try_to_stands_in_actual_contact():
    # The tuff lies two full levels below the Body.
    raw = (98.10, -57.0, 78.2)
    body = PickupBody([item("tuff", raw, name="Tuff")])
    nav = PickupNavigator(body, [(98, -57, 78), (97, -57, 78), (98, -55, 78)])
    result = PickupTransactions(body, nav, settle=lambda _: None).pickup_items(
        expected_items=("tuff",), config=PickupConfig(poll_timeout_s=0, max_scan_rounds=3))
    assert len(nav.calls) == 3 and not result.success
    for goal, _ in nav.calls:
        for child in goal.goals:
            x, y, z = child.pos
            assert abs(x + .5 - raw[0]) < 1.425 and abs(z + .5 - raw[2]) < 1.425
            assert -.75 < raw[1] - y < 2.3
            assert y < -56


def test_item_ids_do_not_pick_substrings_of_other_items():
    from minebot.body.pickup import _entity_matches_expected
    for need, other in (("stone", "redstone"), ("stone", "cobblestone"), ("coal", "charcoal"),
                        ("bed", "bedrock"), ("iron_ingot", "raw_iron")):
        assert not _entity_matches_expected({"item": other}, (need,))
        assert not _entity_matches_expected({"name": other.replace("_", " ").title()}, (need,))


def test_previously_seen_stands_are_superseded_when_the_entity_moves():
    body = MovingPickupBody([item("drifting", (2, 64, 0))])
    nav = PickupNavigator(body, [(2, 64, 0), (4, 64, 0)], collect_on_calls={2})
    PickupTransactions(body, nav, settle=lambda _: None).pickup_items(
        config=PickupConfig(poll_timeout_s=0, max_scan_rounds=2))
    assert len(nav.calls) == 2
    assert all(abs(child.pos[0]+.5-4) < 1.425 for child in nav.calls[1][0].goals)


def test_uncounted_mined_block_reports_last_observed_drop_and_stand_separately():
    from minebot.app.body_program import Result
    from minebot.app.runner import _model_tool_payload
    payload = ToolResult(False, "collect_no_inventory_delta", True, metrics={
        "target": [98, -55, 84], "mined_count": 1, "collected_total": 0,
        "pickup_assist": {"scans": [{"candidates": [{"item": "tuff", "pos": [98, -57, 78]}]}],
                          "plans": [{"selected_goal": [98, -55, 78],
                                     "navigation": {"reason": "arrived", "metrics": {
                                         "position": [98.5, -55, 78.31]}}}]}
    })
    name = "mine_block_collect"
    shown = _model_tool_payload(name, payload.to_payload(), trace_ref="pickup")
    report = Result.from_payload(name, shown).report()
    got = report["failure"]["pickup"]
    assert got["last_seen"] == [{"item": "tuff", "pos": [98, -57, 78]}]
    assert got["body"] == [98.5, -55, 78.31] and got["route"] == "arrived"
    assert not report["ok"] and report["collected_total"] == 0


class StandingPickupBody(PickupBody):
    def __init__(self, drops, heights, blocks=None):
        super().__init__(drops, blocks)
        self.heights = heights

    def perceive(self, scope, params):
        view = super().perceive(scope, params)
        if scope == "blockCells" and params.get("include_standing"):
            for cell in view.data["cells"]:
                cell["standing_y"] = self.heights.get(tuple(cell[k] for k in "xyz"))
        return view


def test_a_drop_inside_a_sealed_cavity_is_not_walked_to():
    body = StandingPickupBody([item("trapped", (5.5, 218, .5))], {})
    nav = PickupNavigator(body, [])
    got = PickupTransactions(body, nav).pickup_items(config=PickupConfig(poll_timeout_s=0))
    assert not got.success and got.reason == "pickup_candidate_domain_exhausted"
    assert not nav.calls
    assert got.metrics["pickup_process"]["stand_refused"]


def test_picks_from_a_proven_safe_stand_beside_the_drop_without_stepping_onto_its_lip():
    body = StandingPickupBody([item("near_lip", (5.4, 64, .4))], {(4,64,0): 64.0, (5,64,0): 64.0},
                              {(6,63,0): ("minecraft:lava", "LIQUID")})
    nav = PickupNavigator(body, [(4,64,0)], collect_on_calls={1})
    got = PickupTransactions(body, nav).pickup_items(config=PickupConfig(poll_timeout_s=0))
    assert got.success and [s.pos for s in nav.calls[0][0].goals] == [(4,64,0)]


def test_the_stands_actual_height_can_change_contact():
    body = StandingPickupBody([item("low", (5.4, 64.4, .4))], {(5,65,0): 65.5})
    nav = PickupNavigator(body, [])
    got = PickupTransactions(body, nav).pickup_items(config=PickupConfig(poll_timeout_s=0))
    assert not got.success and not nav.calls


def test_center_of_an_observed_full_floor_is_reachable_even_when_the_drop_is_at_the_corner():
    # First landing. Same corner fraction on either side of the origin.
    for z in (75, -1):
        feet = (568, 199, z)
        blocks = {feet: ("minecraft:water", "LIQUID"),
                  (568, 198, z): ("minecraft:obsidian", "SOLID"),
                  (568, 197, z): ("minecraft:lava", "LIQUID"),
                  (567, 198, z): ("minecraft:lava", "LIQUID")}
        body = StandingPickupBody([item("corner", (568.875, 199, z + .875))], {feet: 199.}, blocks)
        nav = PickupNavigator(body, [feet], collect_on_calls={1})
        got = PickupTransactions(body, nav).pickup_items(config=PickupConfig(poll_timeout_s=0))
        assert got.success and [goal.pos for goal in nav.calls[0][0].goals] == [feet]


def test_stand_proof_neither_hides_an_exposed_foot_nor_turns_a_partial_floor_into_a_seal():
    feet = (568, 199, 75)
    for hazard, height in (((567,199,75),199.), ((568,199,74),199.), ((568,197,75),199.5)):
        blocks = {hazard: ("minecraft:lava", "LIQUID"), (568,198,75): ("minecraft:stone", "SOLID")}
        body = StandingPickupBody([item("corner", (568.875, 199, 75.875))], {feet: height}, blocks)
        nav = PickupNavigator(body, [])
        got = PickupTransactions(body, nav).pickup_items(config=PickupConfig(poll_timeout_s=0))
        assert not got.success and not nav.calls


def test_water_over_a_proven_floor_uses_the_swimming_route_with_the_original_drop_key():
    feet = (568, 199, 75)
    body = StandingPickupBody([item("wet", (568.875, 199, 75.875))], {feet: 199.},
                              {feet: ("minecraft:water", "LIQUID"), (568,198,75): ("minecraft:obsidian", "SOLID")})
    nav = PickupNavigator(body, [feet], collect_on_calls={1})
    nav.follow_entity = lambda *a, **kw: pytest.fail("entity following cannot dive to this stand")
    got = PickupTransactions(body, nav).pickup_items(config=PickupConfig(poll_timeout_s=0))
    assert got.success
    assert got.metrics["pickup_process"]["plans"][0]["selected_keys"] == ["entity:wet"]


def test_inventory_proves_contact_even_if_the_walk_did_not_finish():
    feet = (2,64,0)
    body = PickupBody([item("near", (2.125,64.,.25))])
    nav = PickupNavigator(body, [feet], collect_on_calls={1}, outcomes=[(False, "swim_route_not_found")])
    got = PickupTransactions(body, nav).pickup_items(
        config=PickupConfig(poll_timeout_s=0, candidate_budget=1, max_scan_rounds=1))
    assert got.success and got.metrics["deltas"]["dirt"] == 1
    assert got.metrics["pickup_process"]["plans"][0]["navigation"]["reason"] == "swim_route_not_found"


def test_a_failed_route_is_not_described_as_a_hazard_at_the_drop():
    feet = (2,64,0)
    body = StandingPickupBody([item("near", (2.5,64.,.5))], {feet:64.}, {
        (2,63,0): ("minecraft:stone", "SOLID"), (2,62,0): ("minecraft:lava", "LIQUID")})
    nav = PickupNavigator(body, [feet], outcomes=[(False, "swim_route_not_found")])
    got = PickupTransactions(body, nav).pickup_items(config=PickupConfig(poll_timeout_s=0))
    assert not got.success and got.reason == "pickup_navigation_swim_route_not_found"
    assert len(nav.calls) == 1


def test_an_unsuccessful_swim_names_the_stalled_waypoint_in_both_receipts():
    from minebot.app.runner import _model_tool_payload
    from minebot.app.body_program import Result
    stall = {"stalled_at": [160, -55, 792], "stalled_mode": "dive"}
    raw = ToolResult(False, "swim_route_not_found", True, metrics={
        "status": "failed", "position": [161.3,-54.9,792.66],
        "navigation": {"swim": {**stall, "float_ticks": 59, "unrelated": "private"}}}).to_payload()
    for tool in ("move_to", "swim"):
        shown = _model_tool_payload(tool, raw, trace_ref="waypoint")
        assert Result.from_payload(tool, shown).report()["failure"]["swim"] == stall
    nested = ToolResult(False, "pickup_navigation_swim_route_not_found", True, metrics={
        "pickup_process": {"plans": [{"navigation": raw}]}}).to_payload()
    shown = _model_tool_payload("pickup_items", nested, trace_ref="pickup")
    assert Result.from_payload("pickup_items", shown).report()["failure"]["pickup"]["swim"] == stall


@pytest.mark.parametrize("obstacle,allow,expected", [(None, True, True), ("lava", True, False),
                                                   ("roof", True, False), (None, False, False)])
@pytest.mark.parametrize("start", [{"in_water": True}, {"in_water": False, "on_ground": True}])
def test_pickup_uses_surface_contact_only_with_clear_air(monkeypatch, obstacle, allow, expected, start):
    water = {(5, y, 0): ("minecraft:water", "LIQUID") for y in range(62, 65)}
    if obstacle == "lava":
        water[6, 64, 0] = ("minecraft:lava", "LIQUID")
    if obstacle == "roof":
        water[5, 65, 0] = ("minecraft:stone", "SOLID")
    body = PickupBody([item("afloat", (5.4, 64.2, 0.4))], water)
    body.get_reflex_facts = lambda: start
    nav = PickupNavigator(body, [])
    sent = []

    def dispatch(body, name, params, timeout_s):
        sent.append((name, params))
        body.item_count += 1
        return ToolResult(False, "goal_not_held_after_move", False)

    monkeypatch.setattr("minebot.body.inventory._dispatch", dispatch)
    got = PickupTransactions(body, nav).pickup_items(
        expected_items=("dirt",), config=PickupConfig(poll_timeout_s=0,
            navigation_config=NavigationRunConfig(allow_swim=allow)))
    assert got.success == expected and bool(sent) == expected and not nav.calls
    if expected:
        assert sent == [("swim", {"goal": "swim_to", "depth": "surface", "pos": [5, 64, 0], "radius": 1})]
        assert got.metrics["deltas"]["dirt"] == 1


def test_submerged_drop_rescanned_as_it_rises(monkeypatch):
    water = {(5, y, 0): ("minecraft:water", "LIQUID") for y in range(61, 65)}
    body = PickupBody([item("drift", (5.4, 62.1, 0.4))], water)
    body.get_reflex_facts = lambda: {"in_water": True}
    nav = PickupNavigator(body, [])
    depths = []

    def dispatch(body, name, params, timeout_s):
        depths.append(params["depth"])
        if len(depths) == 1:
            body.entities = [item("drift", (5.4, 64.2, 0.4))]
            return ToolResult(False, "goal_not_held_after_move", True)
        body.item_count += 1
        return ToolResult(True, "arrived", False)

    monkeypatch.setattr("minebot.body.inventory._dispatch", dispatch)
    got = PickupTransactions(body, nav).pickup_items(
        expected_items=("dirt",), config=PickupConfig(poll_timeout_s=0))
    assert got.success and depths == ["submerged", "surface"] and not nav.calls


def test_prior_gain_does_not_skip_settle_after_next_move():
    body = PickupBody([item("second", (5.4, 64.2, 0.4))], {})
    body.item_count = 1
    nav = PickupNavigator(body, [(5, 64, 0)])
    tx = PickupTransactions(body, nav, settle=lambda _: setattr(body, "item_count", 2))
    outcome = tx._collect_inventory_delta(before={}, expected=("dirt",), minimum_count=2,
        fallback_positions=(), config=PickupConfig(max_scan_rounds=1, poll_timeout_s=.2))
    assert outcome["collected_total"] == 2 and len(nav.calls) == 1


def test_partial_gain_with_clean_scan_does_not_walk_to_empty_dig_site():
    body = PickupBody([], {})
    body.item_count = 1
    nav = PickupNavigator(body, [])
    outcome = PickupTransactions(body, nav)._collect_inventory_delta(before={}, expected=("dirt",),
        minimum_count=2, fallback_positions=((5, 64, 0),), config=PickupConfig(poll_timeout_s=0))
    assert outcome["collected_total"] == 1 and not nav.calls


def test_visible_drop_uses_motion_budget_not_inventory_poll_window():
    body = PickupBody([item("loot", (23.69, 79.0, 25.1))])
    nav = TrackingPickupNavigator(body)
    runtime = PickupTransactions(body, nav, settle=lambda _: pytest.fail("unnecessary inventory wait"))
    result = runtime.pickup_items(expected_items=("dirt",), config=PickupConfig(radius=32, max_wall_s=10))
    assert result.success
    assert len(nav.follow_calls) == 1
    assert 8 < nav.follow_calls[0][1]["timeout_s"] <= 10
    assert result.metrics["pickup_process"]["plans"][0]["selected_goal"] == [23, 79, 25]


def test_unrelated_drops_are_not_mistaken_for_an_attempted_route():
    from minebot.app.projection import blocking_facts
    body = PickupBody([item(str(i), (i, 64, 1)) for i in range(3)])
    result = PickupTransactions(body, PickupNavigator(body, [])).pickup_items(
        expected_items=("blaze_rod",), config=PickupConfig(radius=24, poll_timeout_s=0))
    assert not result.success
    assert "No eligible drop within 24" in result.next_suggestion
    assert blocking_facts(result.metrics)["pickup"] == {
        "scan": {"radius": 24, "complete": True, "candidate_count": 0, "filtered_count": 3}}


def test_pickup_cancellation_keeps_the_drop_eligible():
    body = PickupBody([{**item("loot", (4, 64, 0)), "item": "dirt"}])
    navigator = TrackingPickupNavigator(body, outcome=(False, "cancel_requested"), collect=False)
    result = PickupTransactions(body, navigator).pickup_items(
        expected_items=("dirt",), config=PickupConfig(poll_timeout_s=0))
    assert result.reason == "pickup_navigation_cancel_requested"
    assert result.metrics["pickup_process"]["candidate_blacklist"] == []
    assert len(navigator.follow_calls) == 1


def test_empty_scan_settles_once_and_credits_a_drop_that_lands_in_the_bag():
    body = PickupBody([], {})
    nav = PickupNavigator(body, [])
    pauses = []

    def settle(seconds):
        pauses.append(seconds)
        body.item_count = 1

    got = PickupTransactions(body, nav, settle=settle).pickup_items(expected_items=("dirt",))
    assert got.success and got.metrics["deltas"] == {"dirt": 1}
    assert pauses == [0.4] and not nav.calls


@pytest.mark.parametrize("start", [{"on_ground": True}, {"on_ground": False},
                                   {"on_ground": True, "in_lava": True}, {"on_ground": True, "stale": True}])
def test_water_pickup_honours_native_bank_refusal_and_never_walks_over_edge(monkeypatch, start):
    water = {(5, y, 0): ("minecraft:water", "LIQUID") for y in range(62, 65)}
    body = StandingPickupBody([item("afloat", (5.4, 64.2, 0.4))], {}, water)
    body.get_reflex_facts = lambda: start
    nav = PickupNavigator(body, [])
    sent = []
    def dispatch(body, name, params, timeout_s):
        sent.append(name)
        return ToolResult(False, "swim_route_not_found", True)
    monkeypatch.setattr("minebot.body.inventory._dispatch", dispatch)
    got = PickupTransactions(body, nav, settle=lambda _: None).pickup_items(
        expected_items=("dirt",), config=PickupConfig(poll_timeout_s=0))
    assert not got.success and not nav.calls
    if start == {"on_ground": True}:
        assert sent == ["swim"]
        assert got.reason == "pickup_navigation_swim_route_not_found"
    else:
        assert not sent


def test_empty_scan_reports_existing_stock_without_claiming_a_gain():
    body = PickupBody([])
    body.item_count = 7
    result = PickupTransactions(body, PickupNavigator(body, [])).pickup_items(
        expected_items=("minecraft:dirt",), config=PickupConfig(poll_timeout_s=0))
    assert not result.success and result.metrics["collected_total"] == 0
    assert "dirt=7" in result.next_suggestion
