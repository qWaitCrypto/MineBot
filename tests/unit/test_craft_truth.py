import unittest
from collections import Counter
from types import SimpleNamespace

from minebot.body import InventoryTransactions
from minebot.contract import Event, PerceptionResult, Result, ToolResult


STONE_PICKAXE = {
    "output_item": "minecraft:stone_pickaxe", "output_count": 1, "recipe_kind": "shaped", "width": 3, "height": 3,
    "ingredient_groups": [["minecraft:cobblestone"], ["minecraft:cobblestone"], ["minecraft:cobblestone"],
                          None, ["minecraft:stick"], None, None, ["minecraft:stick"], None],
    "output_max_stack": 1, "max_craft_count": 1,
}
TORCH = {
    "output_item": "minecraft:torch", "output_count": 4, "recipe_kind": "shaped", "width": 1, "height": 2,
    "ingredient_groups": [["minecraft:coal", "minecraft:charcoal"], ["minecraft:stick"]],
    "output_max_stack": 64, "max_craft_count": 64,
}
STICK = {
    "output_item": "minecraft:stick", "output_count": 4, "recipe_kind": "shaped", "width": 1, "height": 2,
    "ingredient_groups": [["minecraft:oak_planks", "minecraft:birch_planks"],
                          ["minecraft:oak_planks", "minecraft:birch_planks"]],
    "output_max_stack": 64, "max_craft_count": 64,
}


def empty(index):
    return {"slot": index, "empty": True, "item": None, "count": 0}


class CraftingBody:
    """A Body whose inventory changes as the game's would.

    A grid cell holds one kind: a second kind put on a filled cell swaps the
    first back out, so a craft fed two kinds for one cell makes fewer rounds.
    """

    bot_name = "Bot1"

    def __init__(self, held, recipe, *, during_craft=None, java_reason=None):
        self.slots = {index: empty(index) for index in range(45)}
        for index, item, count in held:
            self.slots[index] = {"slot": index, "empty": False, "item": item, "count": count}
        self.recipe = recipe
        self.during_craft = during_craft
        self.java_reason = java_reason
        self.actions = []

    def get_state(self):
        return SimpleNamespace(pos=(0.5, 64.0, 0.5), yaw=0.0)

    def total(self, item, slots=range(36)):
        return sum(self.slots[i]["count"] for i in slots if self.slots[i]["item"] == item)

    def perceive(self, scope, params):
        if scope == "inventory":
            data = {"slots": [dict(self.slots[i]) for i in sorted(self.slots)]}
        elif scope == "recipeData":
            data = {"item": params.get("item"), "variants": [self.recipe]}
        elif scope == "findBlocks":
            data = {"blocks": []}
        elif scope == "nearbyEntities":
            data = {"entities": []}
        elif scope == "blockCells":
            data = {"cells": [{"x": c[0], "y": c[1], "z": c[2], "state": "SOLID" if c[1] == 63 else "CLEAR"}
                              for c in params["cells"]]}
        else:
            raise AssertionError(scope)
        return PerceptionResult(bot="Bot1", scope=scope, type="perception", ok=True, complete=True,
                                data=data, uncertainty=[])

    def execute(self, action):
        self.actions.append(action)
        return Result(id=action.id, bot="Bot1", type="result", ok=True, accepted=True, complete=True,
                      data={"action": action.name}, error=None)

    def _take(self, index, count):
        entry = self.slots[index]
        left = entry["count"] - count
        self.slots[index] = {"slot": index, "empty": left <= 0, "item": entry["item"] if left > 0 else None,
                             "count": max(0, left)}

    def _add(self, index, item, count):
        entry = self.slots[index]
        assert entry["empty"] or entry["item"] == item, (index, entry, item)
        self.slots[index] = {"slot": index, "empty": False, "item": item, "count": entry["count"] + count}

    def _cell_kinds(self, cells, held, crafts):
        # One kind per cell when the inputs allow it, as the client places them.
        if not cells:
            return []
        for kind in cells[0]:
            if held[kind] >= crafts:
                rest = self._cell_kinds(cells[1:], held - Counter({kind: crafts}), crafts)
                if rest is not None:
                    return [kind] + rest
        return None

    def _craft(self, params):
        out = params["output"]
        before = self.total(out["item"])
        per_craft = self.recipe["output_count"]
        cells = [group for group in self.recipe["ingredient_groups"] if group]
        units = [(entry["slot"], entry["item"]) for entry in params["inputs"] for _ in range(entry["count"])]
        grid = [None] * len(cells)
        crafts = out["count"] // per_craft
        kinds = self._cell_kinds(cells, Counter(item for _, item in units), crafts) or [None] * len(cells)
        for _ in range(crafts):
            for cell, group in enumerate(cells):
                same = [unit for unit in units if unit[1] == kinds[cell]]
                source, item = (same or [unit for unit in units if unit[1] in group])[0]
                units.remove((source, item))
                self._take(source, 1)
                if grid[cell] is None or grid[cell][0] == item:
                    grid[cell] = (item, (grid[cell][1] if grid[cell] else 0) + 1)
                else:
                    swapped = grid[cell]
                    grid[cell] = (item, 1)
                    spare = next(i for i in range(36) if self.slots[i]["empty"])
                    self._add(spare, swapped[0], swapped[1])
        made = min(count for _, count in grid)
        for cell, (item, count) in enumerate(grid):
            left = count - made
            if left:
                self._add(41 + cell, item, left)
        self._add(out["slot"], out["item"], made * per_craft)
        if self.during_craft:
            self.during_craft(self)
        taken = made * per_craft
        reason = self.java_reason or ("crafted_verified" if taken == out["count"] else "craft_residue_remaining")
        return reason == "crafted_verified", reason, self.total(out["item"]) - before

    def await_action_terminal(self, action_id, timeout_s=15.0):
        action = next(a for a in self.actions if a.id == action_id)
        data = {"action_id": action_id, "success": True, "stopped_reason": "completed"}
        if action.name == "craftItem":
            success, reason, delta = self._craft(action.params)
            data.update(success=success, stopped_reason=reason, inventory_delta=delta)
        elif action.name == "moveItem":
            source = self.slots[action.params["from_slot"]]
            count = action.params.get("count", source["count"])
            item = source["item"]
            self._take(action.params["from_slot"], count)
            self._add(action.params["to_slot"], item, count)
            data["count"] = count
        return Event(seq=len(self.actions), tick=20, bot="Bot1", name=action.name + "Done", data=data)


class TableWork:
    def place_here(self, block_type, *, radius, purpose, timeout_s):
        return ToolResult(True, "completed", False, metrics={"place_here": {"chosen_target": [2, 64, 0]}})

    def mine_block_collect(self, pos, **kwargs):
        return ToolResult(True, "completed", False)


class CraftReportsWhatHappenedTests(unittest.TestCase):
    def test_a_crafted_pickaxe_is_success_though_another_slot_changed_meanwhile(self):
        # A drop picked up while the table stood changes a slot the craft never touched.
        def pick_up_dirt(body):
            body._add(20, "minecraft:dirt", 1)

        body = CraftingBody(
            [(0, "minecraft:crafting_table", 1), (1, "minecraft:cobblestone", 3), (2, "minecraft:stick", 2)],
            STONE_PICKAXE, during_craft=pick_up_dirt)

        result = InventoryTransactions(body, work=TableWork()).craft_recipe(item="stone_pickaxe", count=1)

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.metrics["crafted_count"], 1)
        self.assertEqual(body.total("minecraft:stone_pickaxe"), 1)

    def test_a_craft_exact_judges_by_the_requested_item_delta(self):
        body = CraftingBody([(0, "minecraft:oak_planks", 2), (5, "minecraft:torch", 3)], STICK,
                            during_craft=lambda b: b._take(5, 1))

        result = InventoryTransactions(body).craft_exact(
            inputs=[{"slot": 0, "item": "minecraft:oak_planks", "count": 2}],
            output={"slot": 1, "item": "minecraft:stick", "count": 4},
        )

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.metrics["crafted_count"], 4)

    def test_b_torches_from_two_fuel_kinds_are_all_made_and_the_grid_left_empty(self):
        body = CraftingBody(
            [(5, "minecraft:stick", 2), (7, "minecraft:charcoal", 1), (13, "minecraft:coal", 1)], TORCH)

        result = InventoryTransactions(body).craft_recipe(item="torch", count=8)

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.metrics["crafted_count"], 8)
        self.assertEqual(body.total("minecraft:torch"), 8)
        self.assertEqual(body.total("minecraft:stick", range(41, 45)), 0)
        for craft in (a for a in body.actions if a.name == "craftItem"):
            fuels = {entry["item"] for entry in craft.params["inputs"]} & {"minecraft:coal", "minecraft:charcoal"}
            self.assertEqual(len(fuels), 1, craft.params)

    def test_b_two_kinds_for_two_cells_still_craft_in_one_fill(self):
        body = CraftingBody([(0, "minecraft:oak_planks", 2), (1, "minecraft:birch_planks", 2)], STICK)

        result = InventoryTransactions(body).craft_recipe(item="stick", count=8)

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(body.total("minecraft:stick"), 8)
        self.assertEqual(len([a for a in body.actions if a.name == "craftItem"]), 1)

    def test_made_items_count_and_grid_residue_comes_back_as_a_note(self):
        # The Body's craft stopped on what was left in the grid after every torch was made.
        def leave_a_stick(body):
            body._add(41, "minecraft:stick", 1)
            body._take(5, 1)

        body = CraftingBody([(5, "minecraft:stick", 2), (7, "minecraft:coal", 1)], TORCH,
                            during_craft=leave_a_stick, java_reason="craft_residue_remaining")

        result = InventoryTransactions(body).craft_recipe(item="torch", count=4)

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.metrics["crafted_count"], 4)
        self.assertEqual(body.total("minecraft:stick", range(41, 45)), 0)
        self.assertEqual(body.total("minecraft:stick"), 1)
        self.assertTrue(result.metrics["residue_reclaimed"])

    def test_fewer_made_than_asked_is_partial_with_the_count(self):
        def lose_half(body):
            body._take(1, 4)

        body = CraftingBody([(0, "minecraft:oak_planks", 4)], STICK, during_craft=lose_half,
                            java_reason="craft_inventory_mismatch")

        result = InventoryTransactions(body).craft_exact(
            inputs=[{"slot": 0, "item": "minecraft:oak_planks", "count": 4}],
            output={"slot": 1, "item": "minecraft:stick", "count": 8},
        )

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "craft_partial")
        self.assertEqual(result.metrics["crafted_count"], 4)


CAKE = {
    "output_item": "minecraft:cake", "output_count": 1, "recipe_kind": "shaped", "width": 3, "height": 3,
    "ingredient_groups": [["minecraft:milk_bucket"], ["minecraft:wheat"]],
    "output_max_stack": 1, "max_craft_count": 1,
}
OAK_PLANKS = {
    "output_item": "minecraft:oak_planks", "output_count": 4, "recipe_kind": "shapeless", "width": 0, "height": 0,
    "ingredient_groups": [["minecraft:oak_log"]],
    "output_max_stack": 64, "max_craft_count": 64,
}


class CursorAwareCraftingBody(CraftingBody):
    """Simulates cursor state, stackRaw compatibility, and menu metadata."""

    def __init__(
        self,
        held,
        recipe,
        *,
        cursor=None,
        during_craft=None,
        java_reason=None,
        menu_id=0,
        state_id=1,
        stow_error=None,
        ignore_stow=False,
        slot_meta=None,
    ):
        super().__init__(held, recipe, during_craft=during_craft, java_reason=java_reason)
        self.cursor = dict(cursor) if cursor is not None else {"empty": True, "count": 0}
        self.menu_id = menu_id
        self.state_id = state_id
        self.stow_error = stow_error
        self.ignore_stow = ignore_stow
        for index, meta in (slot_meta or {}).items():
            self.slots[index].update(meta)

    def cursor_count(self, item):
        return int(self.cursor.get("count") or 0) if not self.cursor.get("empty") and self.cursor.get("item") == item else 0

    def total_owned(self, item):
        return self.total(item, range(45)) + self.cursor_count(item)

    def perceive(self, scope, params):
        res = super().perceive(scope, params)
        if scope == "inventory":
            data = dict(res.data)
            data["inventory_cursor"] = dict(self.cursor)
            data["menu_cursor"] = dict(self.cursor)
            data["menu_id"] = self.menu_id
            data["menu_state_id"] = self.state_id
            data["menu"] = "InventoryMenu" if self.menu_id == 0 else "CraftingMenu"
            return PerceptionResult(bot=res.bot, scope=res.scope, type=res.type, ok=res.ok,
                                    complete=res.complete, data=data, uncertainty=res.uncertainty)
        return res

    def _stow_cursor(self, params):
        if self.stow_error is not None:
            return False, self.stow_error
        if "expected_menu_id" in params and params["expected_menu_id"] != self.menu_id:
            return False, "menu_changed"
        if "expected_state_id" in params and params["expected_state_id"] != self.state_id:
            return False, "menu_state_stale"
        if self.cursor.get("empty"):
            return True, "already_clean"
        if self.ignore_stow:
            return True, "completed"
        dest_order = list(params.get("destination_slots") or range(36))
        max_override = int(params.get("max_stack") or 64)
        item = self.cursor["item"]
        stack_raw = self.cursor.get("stackRaw", "{}")
        remaining = int(self.cursor["count"])
        plan = []
        for idx in dest_order:
            if remaining <= 0:
                break
            entry = self.slots[idx]
            if entry["empty"]:
                continue
            limit = min(max_override, int(self.cursor.get("maxStack") or 64), int(entry.get("maxStack") or 64))
            if entry["item"] == item and entry.get("stackRaw", "{}") == stack_raw and entry["count"] < limit:
                take = min(remaining, limit - entry["count"])
                plan.append((idx, take))
                remaining -= take
        for idx in dest_order:
            if remaining <= 0:
                break
            entry = self.slots[idx]
            if not entry["empty"]:
                continue
            limit = min(max_override, int(self.cursor.get("maxStack") or 64))
            take = min(remaining, limit)
            plan.append((idx, take))
            remaining -= take
        if remaining > 0:
            return False, "inventory_cursor_no_space"
        for idx, take in plan:
            entry = self.slots[idx]
            if entry["empty"]:
                self.slots[idx] = {
                    "slot": idx, "empty": False, "item": item, "count": take,
                    "stackRaw": stack_raw, "maxStack": int(self.cursor.get("maxStack") or 64),
                }
            else:
                entry["count"] += take
        self.cursor = {"empty": True, "count": 0}
        self.state_id += 1
        return True, "cursor_stowed"

    def await_action_terminal(self, action_id, timeout_s=15.0):
        action = next(a for a in self.actions if a.id == action_id)
        if action.name == "stowCursor":
            ok, reason = self._stow_cursor(action.params)
            return Event(
                seq=len(self.actions), tick=20, bot="Bot1", name="stowCursorDone",
                data={"action_id": action_id, "success": ok, "stopped_reason": reason},
            )
        return super().await_action_terminal(action_id, timeout_s=timeout_s)


class CursorRecoveryTruthTests(unittest.TestCase):
    def test_output_produced_with_cursor_item_and_space_recovers_without_duplicate_craft(self):
        def leave_apple_on_cursor(body):
            body.cursor = {"empty": False, "item": "minecraft:apple", "count": 1, "stackRaw": "{}", "maxStack": 64}

        body = CursorAwareCraftingBody(
            [(0, "minecraft:oak_log", 1)], OAK_PLANKS,
            during_craft=leave_apple_on_cursor, java_reason="craft_inventory_mismatch",
        )

        result = InventoryTransactions(body).craft_exact(
            inputs=[{"slot": 0, "item": "minecraft:oak_log", "count": 1}],
            output={"slot": 1, "item": "minecraft:oak_planks", "count": 4},
        )

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.metrics["crafted_count"], 4)
        self.assertTrue(result.metrics["output_produced"])
        self.assertTrue(result.metrics["menu_clean"])
        self.assertTrue(body.cursor["empty"])
        self.assertEqual(body.total("minecraft:oak_planks"), 4)
        self.assertEqual(body.total("minecraft:apple"), 1)
        self.assertEqual(body.total_owned("minecraft:apple"), 1)
        self.assertEqual(len([a for a in body.actions if a.name == "craftItem"]), 1)

    def test_output_produced_with_cursor_item_and_full_bag_reports_unclean_without_retry(self):
        held = [(0, "minecraft:oak_log", 1)] + [(i, f"minecraft:stone_{i}", 64) for i in range(1, 36)]

        def leave_apple_on_cursor(body):
            body.cursor = {"empty": False, "item": "minecraft:apple", "count": 1, "stackRaw": "{}", "maxStack": 64}

        body = CursorAwareCraftingBody(
            held, OAK_PLANKS,
            during_craft=leave_apple_on_cursor, java_reason="craft_inventory_mismatch",
        )

        result = InventoryTransactions(body).craft_exact(
            inputs=[{"slot": 0, "item": "minecraft:oak_log", "count": 1}],
            output={"slot": 0, "item": "minecraft:oak_planks", "count": 4},
        )

        self.assertFalse(result.success, result.to_payload())
        self.assertEqual(result.reason, "craft_completed_menu_unclean:inventory_cursor_no_space")
        self.assertFalse(result.can_retry)
        self.assertEqual(result.metrics["crafted_count"], 4)
        self.assertTrue(result.metrics["output_produced"])
        self.assertFalse(result.metrics["menu_clean"])
        self.assertEqual(result.metrics["cursor_after"]["item"], "minecraft:apple")
        self.assertEqual(body.total_owned("minecraft:oak_planks"), 4)
        self.assertEqual(body.total_owned("minecraft:apple"), 1)
        self.assertEqual(len([a for a in body.actions if a.name == "craftItem"]), 1)

    def test_cleanup_with_empty_grid_and_occupied_cursor_is_not_already_clean_and_repeats_idempotently(self):
        body = CursorAwareCraftingBody(
            [(0, "minecraft:oak_log", 2)], OAK_PLANKS,
            cursor={"empty": False, "item": "minecraft:apple", "count": 1, "stackRaw": "{}", "maxStack": 64},
        )
        tx = InventoryTransactions(body)

        first = tx.cleanup_crafting_residue()
        self.assertTrue(first.success, first.to_payload())
        self.assertEqual(first.reason, "completed")
        self.assertTrue(body.cursor["empty"])
        self.assertEqual(body.total("minecraft:apple"), 1)
        self.assertEqual([a.name for a in body.actions], ["stowCursor"])

        second = tx.cleanup_crafting_residue()
        self.assertTrue(second.success, second.to_payload())
        self.assertEqual(second.reason, "already_clean")
        self.assertEqual([a.name for a in body.actions], ["stowCursor"])

    def test_cleanup_merges_compatible_partial_stack_and_rejects_incompatible_components(self):
        # Compatible stackRaw merges into slot 0 even with 0 empty slots.
        held = [(0, "minecraft:apple", 60)] + [(i, f"minecraft:cobble_{i}", 64) for i in range(1, 36)]
        compatible = CursorAwareCraftingBody(
            held, OAK_PLANKS,
            cursor={"empty": False, "item": "minecraft:apple", "count": 4, "stackRaw": "{}", "maxStack": 64},
            slot_meta={0: {"stackRaw": "{}", "maxStack": 64}},
        )
        ok = InventoryTransactions(compatible).cleanup_crafting_residue()
        self.assertTrue(ok.success, ok.to_payload())
        self.assertEqual(compatible.slots[0]["count"], 64)
        self.assertTrue(compatible.cursor["empty"])

        # Incompatible stackRaw must NOT merge and must fail without moving items.
        incompatible = CursorAwareCraftingBody(
            held, OAK_PLANKS,
            cursor={"empty": False, "item": "minecraft:apple", "count": 1,
                    "stackRaw": "{minecraft:custom_name='special'}", "maxStack": 64},
            slot_meta={0: {"stackRaw": "{}", "maxStack": 64}},
        )
        fail = InventoryTransactions(incompatible).cleanup_crafting_residue()
        self.assertFalse(fail.success, fail.to_payload())
        self.assertEqual(fail.reason, "inventory_cursor_no_space")
        self.assertEqual(incompatible.actions, [])
        self.assertEqual(incompatible.slots[0]["count"], 60)
        self.assertEqual(incompatible.cursor["count"], 1)

    def test_cleanup_reports_menu_changed_and_stale_state_without_moving_items(self):
        for err in ("menu_changed", "menu_state_stale"):
            with self.subTest(error=err):
                body = CursorAwareCraftingBody(
                    [(0, "minecraft:oak_log", 1)], OAK_PLANKS,
                    cursor={"empty": False, "item": "minecraft:apple", "count": 1, "stackRaw": "{}", "maxStack": 64},
                    stow_error=err,
                )
                result = InventoryTransactions(body).cleanup_crafting_residue()
                self.assertFalse(result.success, result.to_payload())
                self.assertEqual(result.reason, f"cursor_cleanup_failed:{err}")
                self.assertEqual(body.cursor["count"], 1)
                self.assertEqual(body.total("minecraft:apple"), 0)

    def test_remainder_recipe_with_cursor_residue_preserves_bucket_and_conserves_items(self):
        def leave_bucket_remainder_and_cursor_apple(body):
            body._add(0, "minecraft:bucket", 1)
            body.cursor = {"empty": False, "item": "minecraft:apple", "count": 1, "stackRaw": "{}", "maxStack": 64}

        body = CursorAwareCraftingBody(
            [(0, "minecraft:milk_bucket", 1), (1, "minecraft:wheat", 1)], CAKE,
            during_craft=leave_bucket_remainder_and_cursor_apple,
            java_reason="craft_inventory_mismatch",
        )

        result = InventoryTransactions(body).craft_exact(
            inputs=[
                {"slot": 0, "item": "minecraft:milk_bucket", "count": 1},
                {"slot": 1, "item": "minecraft:wheat", "count": 1},
            ],
            output={"slot": 2, "item": "minecraft:cake", "count": 1},
            remainders=[{"slot": 0, "item": "minecraft:bucket", "count": 1}],
        )

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.metrics["crafted_count"], 1)
        self.assertTrue(result.metrics["menu_clean"])
        self.assertEqual(body.total("minecraft:cake"), 1)
        self.assertEqual(body.total("minecraft:bucket"), 1)
        self.assertEqual(body.total("minecraft:apple"), 1)
        self.assertEqual(body.total_owned("minecraft:apple"), 1)
        self.assertTrue(body.cursor["empty"])


class TableAwarenessAndProbeRegressionTests(unittest.TestCase):
    def test_cleanup_with_open_crafting_table_residue_is_not_already_clean(self):
        class TableBody(CursorAwareCraftingBody):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.table = [
                    {"slot": 1, "menu": "CraftingMenu", "item": "minecraft:oak_log",
                     "empty": False, "count": 1, "slotType": "crafting_grid"}
                ]

            def perceive(self, scope, params):
                res = super().perceive(scope, params)
                if scope == "inventory":
                    data = dict(res.data)
                    data["crafting_grid_residue"] = list(self.table)
                    return PerceptionResult(bot=res.bot, scope=res.scope, type=res.type, ok=res.ok,
                                            complete=res.complete, data=data, uncertainty=res.uncertainty)
                return res

        body = TableBody([], OAK_PLANKS, menu_id=9)
        result = InventoryTransactions(body).cleanup_crafting_residue()

        self.assertFalse(result.success, result.to_payload())
        self.assertNotEqual(result.reason, "already_clean")
        self.assertEqual(result.reason, "crafting_table_residue_unverified")
        self.assertIn("recoverMenu", [a.name for a in body.actions])

    def test_craft_exact_with_table_residue_after_reports_unclean_and_no_retry(self):
        class TableAfterBody(CursorAwareCraftingBody):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.table = []

            def perceive(self, scope, params):
                res = super().perceive(scope, params)
                if scope == "inventory":
                    data = dict(res.data)
                    data["crafting_grid_residue"] = list(self.table)
                    return PerceptionResult(bot=res.bot, scope=res.scope, type=res.type, ok=res.ok,
                                            complete=res.complete, data=data, uncertainty=res.uncertainty)
                return res

        def leave_table_stick(body):
            body.table = [
                {"slot": 1, "menu": "CraftingMenu", "item": "minecraft:stick",
                 "empty": False, "count": 1, "slotType": "crafting_grid"}
            ]
            body.menu_id = 9

        body = TableAfterBody(
            [(0, "minecraft:oak_log", 1)], OAK_PLANKS,
            during_craft=leave_table_stick, java_reason="craft_residue_remaining",
        )
        result = InventoryTransactions(body).craft_exact(
            inputs=[{"slot": 0, "item": "minecraft:oak_log", "count": 1}],
            output={"slot": 1, "item": "minecraft:oak_planks", "count": 4},
            crafting_table=(1, 64, 0),
        )

        self.assertFalse(result.success, result.to_payload())
        self.assertFalse(result.can_retry)
        self.assertFalse(result.metrics["menu_clean"])
        self.assertEqual(result.reason, "craft_completed_menu_unclean:crafting_table_residue_unverified")

    def test_craft_recipe_updates_menu_clean_after_cleanup_succeeds(self):
        def leftover(body):
            body._add(41, "minecraft:stick", 1)

        body = CursorAwareCraftingBody(
            [(0, "minecraft:oak_log", 1)], OAK_PLANKS,
            during_craft=leftover, java_reason="craft_residue_remaining",
        )
        result = InventoryTransactions(body).craft_recipe(item="oak_planks", count=4)

        self.assertTrue(result.success, result.to_payload())
        self.assertTrue(result.metrics["menu_clean"])
        self.assertEqual(result.metrics["grid_residue_after"], [])

    def test_craft_recipe_sets_can_retry_false_when_cleanup_fails_after_output_produced(self):
        def leftover(body):
            body._add(41, "minecraft:stick", 1)

        held = [(0, "minecraft:oak_log", 1)] + [(i, "minecraft:stone", 64) for i in range(1, 36)]
        body = CursorAwareCraftingBody(
            held, OAK_PLANKS, during_craft=leftover, java_reason="craft_residue_remaining",
        )
        result = InventoryTransactions(body).craft_recipe(item="oak_planks", count=4, output_slot=0)

        self.assertFalse(result.success, result.to_payload())
        self.assertFalse(result.can_retry)
        self.assertTrue(result.metrics["output_produced"])
        self.assertFalse(result.metrics["menu_clean"])
        self.assertTrue(result.metrics["cleanup_can_retry"])

    def test_craft_recipe_sets_can_retry_false_when_auto_equip_fails_after_output_produced(self):
        body = CursorAwareCraftingBody([(0, "minecraft:oak_log", 1)], OAK_PLANKS)
        tx = InventoryTransactions(body)
        tx.equip_item = lambda **kwargs: ToolResult(False, "equip_failed", True, "retry equip")
        result = tx.craft_recipe(item="oak_planks", count=4, auto_equip=True)

        self.assertFalse(result.success, result.to_payload())
        self.assertFalse(result.can_retry)
        self.assertTrue(result.metrics["output_produced"])
        self.assertTrue(result.metrics["equip_can_retry"])

    def test_craft_exact_does_not_count_preexisting_cursor_output_as_newly_crafted(self):
        class ExistingCursorBody(CursorAwareCraftingBody):
            def _craft(self, params):
                self._add(3, self.cursor["item"], self.cursor["count"])
                self.cursor = {"empty": True, "count": 0}
                return super()._craft(params)

        body = ExistingCursorBody(
            [(0, "minecraft:oak_log", 1)], OAK_PLANKS,
            cursor={"empty": False, "count": 4, "item": "minecraft:oak_planks"},
        )
        result = InventoryTransactions(body).craft_exact(
            inputs=[{"slot": 0, "item": "minecraft:oak_log", "count": 1}],
            output={"slot": 1, "item": "minecraft:oak_planks", "count": 4},
        )

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.metrics["crafted_count"], 4)
        self.assertEqual(body.total("minecraft:oak_planks"), 8)

    def test_discard_item_passes_expected_bounds_and_accounts_for_stowed_cursor_item(self):
        class DropWithCursorBody(CursorAwareCraftingBody):
            def await_action_terminal(self, action_id, timeout_s=15.0):
                action = next(a for a in self.actions if a.id == action_id)
                if action.name == "dropItem":
                    slot = action.params["slot"]
                    # Cursor apple is stowed into slot 5 (NOT slot 3) before dropping 4 from slot 3.
                    self._add(5, self.cursor["item"], self.cursor["count"])
                    self.cursor = {"empty": True, "count": 0}
                    before = self.slots[slot]["count"]
                    self._take(slot, before)
                    return Event(
                        seq=len(self.actions), tick=20, bot="Bot1", name="dropItemDone",
                        data={"action_id": action_id, "success": True, "stopped_reason": "completed",
                              "count_before": before, "count_after": 0},
                    )
                return super().await_action_terminal(action_id, timeout_s=timeout_s)

        body = DropWithCursorBody(
            [(3, "minecraft:apple", 4)], OAK_PLANKS,
            cursor={"empty": False, "item": "minecraft:apple", "count": 1, "stackRaw": "{}", "maxStack": 64},
        )
        result = InventoryTransactions(body).discard_item(item="apple", count=4)

        drop_action = next(a for a in body.actions if a.name == "dropItem")
        self.assertEqual(drop_action.params["expected_item"], "minecraft:apple")
        self.assertEqual(drop_action.params["expected_count"], 4)
        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.metrics["dropped_count"], 4)
        self.assertEqual(result.metrics["picked_back_up"], 0)
        self.assertEqual(body.slots[3]["count"], 0)
        self.assertEqual(body.slots[5]["count"], 1)


if __name__ == "__main__":
    unittest.main()
