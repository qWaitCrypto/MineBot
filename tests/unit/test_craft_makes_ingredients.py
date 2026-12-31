"""craft_item makes the ingredients and the crafting table the inventory can make.

A stateful fake Body: the inventory changes when a craft or a table placement
happens, so every read the transaction makes sees the real effect.
"""

from types import SimpleNamespace
from unittest.mock import patch

from minebot.body import InventoryTransactions
from minebot.body.interaction_support import NearbyBlockTarget
from minebot.contract import Event, PerceptionResult, Result, ToolResult

PLANKS = ["minecraft:oak_planks", "minecraft:spruce_planks"]


def _shaped(output, count, width, height, cells):
    return {"output_item": f"minecraft:{output}", "output_count": count, "recipe_kind": "shaped",
            "width": width, "height": height, "ingredient_groups": cells}


def _shapeless(output, count, groups):
    return {"output_item": f"minecraft:{output}", "output_count": count, "recipe_kind": "shapeless",
            "ingredient_groups": groups}


RECIPES = {
    "oak_planks": [_shapeless("oak_planks", 4, [["minecraft:oak_log", "minecraft:oak_wood"]])],
    "stick": [_shaped("stick", 4, 1, 2, [PLANKS, PLANKS])],
    "crafting_table": [_shaped("crafting_table", 1, 2, 2, [PLANKS] * 4)],
    "wooden_pickaxe": [_shaped("wooden_pickaxe", 1, 3, 3,
                               [PLANKS, PLANKS, PLANKS, [], ["minecraft:stick"], [], [], ["minecraft:stick"], []])],
    "iron_pickaxe": [_shaped("iron_pickaxe", 1, 3, 3,
                             [["minecraft:iron_ingot"]] * 3 + [[], ["minecraft:stick"], [], [], ["minecraft:stick"], []])],
    "iron_ingot": [_shapeless("iron_ingot", 1, [["minecraft:iron_nugget"]] * 9),
                   _shapeless("iron_ingot", 9, [["minecraft:iron_block"]])],
    "iron_nugget": [_shapeless("iron_nugget", 9, [["minecraft:iron_ingot"]])],
    "iron_block": [_shaped("iron_block", 1, 3, 3, [["minecraft:iron_ingot"]] * 9)],
}
# A synthetic chain item_a <- item_b <- ... each one-for-one in a 2x2 grid.
for upper, lower in zip("abcde", "bcdef"):
    RECIPES[f"item_{upper}"] = [_shapeless(f"item_{upper}", 1, [[f"minecraft:item_{lower}"]])]


class StatefulBody:
    bot_name = "Bot1"

    def __init__(self, items):
        self.slots = {index: (None, 0) for index in range(36)}
        for index, (item, count) in enumerate(items):
            self.slots[index] = (f"minecraft:{item}", count)
        self.actions = []
        self.recipe_reads = []

    def counts(self):
        totals = {}
        for item, count in self.slots.values():
            if item and count:
                totals[item.removeprefix("minecraft:")] = totals.get(item.removeprefix("minecraft:"), 0) + count
        return totals

    def add(self, item, count):
        for index in range(36):
            if self.slots[index][0] == item:
                self.slots[index] = (item, self.slots[index][1] + count)
                return
        for index in range(36):
            if not self.slots[index][0]:
                self.slots[index] = (item, count)
                return
        raise AssertionError("inventory full")

    def remove(self, item, count):
        for index in range(36):
            have_item, have = self.slots[index]
            if have_item == item and have:
                taken = min(have, count)
                self.slots[index] = (item, have - taken) if have > taken else (None, 0)
                count -= taken
                if not count:
                    return
        raise AssertionError(f"not enough {item}")

    def _payload(self):
        out = []
        for index in list(range(36)) + [41, 42, 43, 44]:
            item, count = self.slots.get(index, (None, 0))
            out.append({"slot": index, "empty": not item, "item": item, "count": count})
        return out

    def get_state(self):
        return SimpleNamespace(pos=(0.5, 64.0, 0.5))

    def perceive(self, scope, params):
        if scope == "inventory":
            slots = self._payload()
            return PerceptionResult(bot="Bot1", scope=scope, type="perception", ok=True, complete=True,
                                    data={"start": 0, "limit": len(slots), "nextStart": None,
                                          "totalSlots": len(slots), "slots": slots}, uncertainty=[])
        if scope == "recipeData":
            name = str(params["item"]).removeprefix("minecraft:")
            self.recipe_reads.append(name)
            return PerceptionResult(bot="Bot1", scope=scope, type="perception", ok=True, complete=True,
                                    data={"variants": RECIPES.get(name, [])}, uncertainty=[])
        if scope == "findBlocks":
            return PerceptionResult(bot="Bot1", scope=scope, type="perception", ok=True, complete=True,
                                    data={"blocks": []}, uncertainty=[])
        raise AssertionError(f"unexpected scope {scope}")

    def execute(self, action):
        self.actions.append(action)
        if action.name == "craftItem":
            for entry in action.params["inputs"]:
                index = entry["slot"]
                item, have = self.slots[index]
                assert item == entry["item"] and have >= entry["count"], (self.slots[index], entry)
                self.slots[index] = (item, have - entry["count"]) if have > entry["count"] else (None, 0)
            output = action.params["output"]
            item, have = self.slots[output["slot"]]
            assert item in (None, output["item"])
            self.slots[output["slot"]] = (output["item"], have + output["count"])
        if action.name == "moveItem":
            source, target = action.params["from_slot"], action.params["to_slot"]
            item, have = self.slots[source]
            count = action.params.get("count", have)
            assert self.slots[target][0] in (None, item) and self.slots[target][1] + count <= 64
            self.slots[target] = (item, self.slots[target][1] + count)
            self.slots[source] = (item, have - count) if have > count else (None, 0)
        return Result(id=action.id, bot="Bot1", type="result", ok=True, accepted=True, complete=True,
                      data={"action": action.name})

    def await_action_terminal(self, action_id, timeout_s=15.0):
        action = next(action for action in self.actions if action.id == action_id)
        if action.name == "craftItem":
            return Event(seq=len(self.actions), tick=20, bot="Bot1", name="craftDone", data={
                "action_id": action_id, "success": True, "stopped_reason": "completed",
                "item": action.params["output"]["item"], "count": action.params["output"]["count"],
                "output_slot": action.params["output"]["slot"]})
        if action.name == "moveItem":
            return Event(seq=len(self.actions), tick=20, bot="Bot1", name="moveItemDone", data={
                "action_id": action_id, "success": True, "stopped_reason": "completed",
                "count": action.params.get("count", 1)})
        if action.name == "selectItem":
            return Event(seq=len(self.actions), tick=20, bot="Bot1", name="selectItemDone", data={
                "action_id": action_id, "success": True, "item": action.params["item"], "slot": 0,
                "count": 1, "stopped_reason": "completed"})
        raise AssertionError(f"unexpected action {action.name}")


class TableWork:
    def __init__(self, body):
        self.body = body
        self.placed = []
        self.collected = []

    def place_here(self, block_type, *, radius, purpose, timeout_s):
        self.body.remove(block_type, 1)
        self.placed.append(block_type)
        return ToolResult(True, "completed", False, metrics={"place_here": {"chosen_target": [5, 64, 5]}})

    def mine_block_collect(self, pos, **kwargs):
        self.body.add(kwargs["expected_drops"][0], 1)
        self.collected.append(tuple(pos))
        return ToolResult(True, "completed", False)


def _crafted(body):
    return [(action.params["output"]["item"].removeprefix("minecraft:"), action.params["output"]["count"])
            for action in body.actions if action.name == "craftItem"]


def test_direct_craft_needs_no_ingredient_crafts():
    body = StatefulBody([("oak_planks", 2)])
    result = InventoryTransactions(body).craft_recipe(item="stick", count=4)
    assert result.success, result.to_payload()
    assert _crafted(body) == [("stick", 4)]
    assert body.counts() == {"stick": 4}


def test_one_layer_planks_are_made_from_logs_then_the_item():
    body = StatefulBody([("oak_log", 5)])
    result = InventoryTransactions(body).craft_recipe(item="stick", count=4)
    assert result.success, result.to_payload()
    assert _crafted(body) == [("oak_planks", 4), ("stick", 4)]
    assert result.metrics["made_along_the_way"] == [{"item": "oak_planks", "crafted_count": 4}]
    # Only what the recipe needs is converted: one log, not all five.
    assert result.metrics["inventory_change"] == {"used": {"oak_log": 1},
                                                  "gained": {"oak_planks": 2, "stick": 4}}
    assert body.counts() == {"oak_log": 4, "oak_planks": 2, "stick": 4}


def test_two_layers_and_a_crafting_table_made_placed_and_picked_back_up():
    body = StatefulBody([("oak_log", 3)])
    work = TableWork(body)
    result = InventoryTransactions(body, work=work).craft_recipe(item="wooden_pickaxe", count=1,
                                                                    keep_temporary_table=False)
    assert result.success, result.to_payload()
    crafted = _crafted(body)
    assert crafted[-1] == ("wooden_pickaxe", 1)
    assert crafted.index(("crafting_table", 1)) < len(crafted) - 1
    assert ("stick", 4) in crafted
    assert work.placed == ["minecraft:crafting_table"]
    assert work.collected == [(5, 64, 5)]
    table = result.metrics["crafting_table"]
    assert table["made_this_call"] is True and table["placed_at"] == [5, 64, 5]
    assert table["now"] == "picked back up into the inventory"
    made = {entry["item"] for entry in result.metrics["made_along_the_way"]}
    assert made == {"oak_planks", "crafting_table", "stick"}
    assert result.metrics["inventory_change"]["used"] == {"oak_log": 3}
    assert body.counts() == {"wooden_pickaxe": 1, "crafting_table": 1, "oak_planks": 3, "stick": 2}


def test_carried_table_is_placed_used_and_picked_back_up_without_crafting_another():
    body = StatefulBody([("crafting_table", 1), ("oak_log", 2)])
    work = TableWork(body)
    result = InventoryTransactions(body, work=work).craft_recipe(item="wooden_pickaxe", count=1,
                                                                    keep_temporary_table=False)
    assert result.success, result.to_payload()
    assert ("crafting_table", 1) not in _crafted(body)
    assert work.placed == ["minecraft:crafting_table"] and work.collected == [(5, 64, 5)]
    assert "made_this_call" not in result.metrics["crafting_table"]
    assert body.counts()["crafting_table"] == 1


def test_table_in_reach_is_used_and_left_where_it_is():
    body = StatefulBody([("oak_log", 2)])
    work = TableWork(body)
    runtime = InventoryTransactions(body, work=work)
    with patch("minebot.body.inventory.find_nearby_block_targets",
               return_value=[NearbyBlockTarget((2, 64, 0), "crafting_table", 2.0)]), patch(
            "minebot.body.inventory.ensure_interaction_range", return_value={"already_in_range": True}):
        result = runtime.craft_recipe(item="wooden_pickaxe", count=1)
    assert result.success, result.to_payload()
    assert ("crafting_table", 1) not in _crafted(body)
    assert work.placed == [] and work.collected == []
    assert result.metrics["crafting_table"]["used_table_at"] == [2, 64, 0]
    table_crafts = [action.params.get("crafting_table") for action in body.actions
                    if action.name == "craftItem" and action.params["output"]["item"] == "minecraft:wooden_pickaxe"]
    assert table_crafts == [[2, 64, 0]]


def test_short_materials_name_the_basic_material_and_how_many():
    body = StatefulBody([("iron_ingot", 2), ("oak_log", 2)])
    result = InventoryTransactions(body, work=TableWork(body)).craft_recipe(item="iron_pickaxe", count=1)
    assert not result.success
    assert result.reason == "craft_plan_not_available"
    assert result.metrics["missing"] == [{"any_of": ["minecraft:iron_ingot"], "need": 3, "have": 2}]
    assert "1 more iron_ingot (needs 3, has 2)" in result.next_suggestion
    # Nothing is crafted when the whole recipe cannot be finished.
    assert body.actions == []
    assert body.counts() == {"iron_ingot": 2, "oak_log": 2}


def test_no_table_anywhere_and_none_makeable_says_what_the_table_lacks():
    body = StatefulBody([("oak_planks", 3), ("stick", 2)])
    result = InventoryTransactions(body, work=TableWork(body)).craft_recipe(item="wooden_pickaxe", count=1)
    assert not result.success
    assert result.reason == "crafting_table_not_available"
    assert result.metrics["missing"] == [{"any_of": PLANKS, "need": 7, "have": 3}]
    assert "No crafting table was found within 8 blocks" in result.metrics["deciding_fact"]
    assert "inventory holds no crafting table" in result.metrics["deciding_fact"]
    assert body.actions == []


def test_table_recipe_not_known_is_named_and_nothing_is_crafted():
    # A table with no recipe must not let the call craft ingredients and then
    # fail for want of a table.
    body = StatefulBody([("oak_log", 3)])
    with patch.dict(RECIPES, {"crafting_table": []}):
        result = InventoryTransactions(body, work=TableWork(body)).craft_recipe(item="wooden_pickaxe", count=1)
    assert not result.success
    assert result.reason == "crafting_table_not_available"
    assert result.metrics["missing"] == [{"any_of": ["minecraft:crafting_table"], "need": 1, "have": 0}]
    assert body.actions == []


class FloodedWork(TableWork):
    """Every cell around the Body is water: the placement scan finds no spot."""

    def place_here(self, block_type, *, radius, purpose, timeout_s):
        samples = [{"target": [1, 64, 0], "target_block": "water", "target_state": "LIQUID",
                    "support_block": "sand", "support_state": "SOLID", "reason": "target_not_clear"}] * 6
        return ToolResult(False, "place_here_no_supported_spot", True,
                          next_suggestion="move to a clearer nearby area or extend the local search radius before retrying placement",
                          metrics={"scan": {"rejection_counts": {"target_not_clear": 6}, "rejection_samples": samples}})


def test_a_table_that_cannot_be_placed_says_what_is_in_the_way():
    body = StatefulBody([("crafting_table", 1), ("oak_planks", 3), ("stick", 2)])
    result = InventoryTransactions(body, work=FloodedWork(body)).craft_recipe(item="wooden_pickaxe", count=1)
    assert not result.success
    assert result.reason == "crafting_table_place_failed:place_here_no_supported_spot"
    assert result.next_suggestion.startswith("No crafting table can be placed here: the cells around the Body hold water")


def test_table_made_from_spare_materials_when_the_recipe_itself_is_complete():
    body = StatefulBody([("oak_planks", 7), ("stick", 2)])
    work = TableWork(body)
    result = InventoryTransactions(body, work=work).craft_recipe(item="wooden_pickaxe", count=1,
                                                                    keep_temporary_table=False)
    assert result.success, result.to_payload()
    assert _crafted(body) == [("crafting_table", 1), ("wooden_pickaxe", 1)]
    assert result.metrics["crafting_table"]["made_this_call"] is True
    assert body.counts() == {"wooden_pickaxe": 1, "crafting_table": 1}


def test_depth_limit_stops_long_chains_and_cycles():
    # item_a <- b <- c <- d <- e: e is at depth 4 and may be taken, not crafted.
    body = StatefulBody([("item_e", 1)])
    result = InventoryTransactions(body).craft_recipe(item="item_a", count=1)
    assert result.success, result.to_payload()
    assert _crafted(body) == [("item_d", 1), ("item_c", 1), ("item_b", 1), ("item_a", 1)]

    body = StatefulBody([("item_f", 1)])
    result = InventoryTransactions(body).craft_recipe(item="item_a", count=1)
    assert not result.success
    assert body.actions == []
    # Nothing the inventory holds feeds the chain within the limit, so the
    # first ingredient is what is missing; nothing past depth 3 is looked up.
    assert result.metrics["missing"] == [{"any_of": ["minecraft:item_b"], "need": 1, "have": 0}]
    assert "item_e" not in body.recipe_reads and "item_f" not in body.recipe_reads


def test_plain_call_without_making_keeps_the_old_honest_failure():
    body = StatefulBody([("oak_log", 5)])
    result = InventoryTransactions(body).craft_recipe(item="stick", count=4, make_missing=False)
    assert not result.success and result.reason == "craft_plan_not_available"
    assert body.actions == []


def test_agent_sees_what_was_made_used_and_where_the_table_is():
    from minebot.app.phase1_runtime import craft_observation_projector

    shown = craft_observation_projector("completed", {
        "crafted_count": 1,
        "made_along_the_way": [{"item": "oak_planks", "crafted_count": 4}],
        "inventory_change": {"used": {"oak_log": 1}, "gained": {"wooden_pickaxe": 1}},
        "crafting_table": {"placed_at": [5, 64, 5], "now": "picked back up into the inventory"},
        "craft_attempts": [{"reason": "completed"}],
    })
    assert shown["made_along_the_way"] == [{"item": "oak_planks", "crafted_count": 4}]
    assert shown["inventory_change"]["used"] == {"oak_log": 1}
    assert shown["crafting_table"]["now"] == "picked back up into the inventory"
    assert "craft_attempts" not in shown


def test_a_full_bag_puts_partial_stacks_together_to_make_room():
    # Every slot taken, cobblestone in two partial stacks: one slot is freed by
    # topping the other up, and the craft goes on; a lone tool is not moved.
    items = [("item_b", 1), ("cobblestone", 30), ("cobblestone", 34)]
    items += [(f"tool_{index}", 1) for index in range(33)]
    body = StatefulBody(items)
    result = InventoryTransactions(body).craft_recipe(item="item_a", count=1)
    assert result.success, result.to_payload()
    assert _crafted(body) == [("item_a", 1)]
    assert body.counts()["cobblestone"] == 64
    moves = [action for action in body.actions if action.name == "moveItem"]
    assert [(m.params["from_slot"], m.params["to_slot"], m.params["count"]) for m in moves] == [(1, 2, 30)]


def test_a_full_bag_of_full_stacks_throws_nothing_and_ends_inventory_full():
    # No partial stack to put together and no chest in reach: what goes is the Agent's call, not the Body's.
    body = StatefulBody([("item_b", 2)] + [("cobblestone", 64)] * 35)
    result = InventoryTransactions(body).craft_recipe(item="item_a", count=1)
    assert (result.success, result.reason) == (False, "inventory_full")
    assert not [action for action in body.actions if action.name == "dropItem"]
    assert result.metrics["made_room"]["metrics"]["bag"]["cobblestone"] == 35 * 64


def test_craft_item_tool_leaves_its_table_standing_unless_told_not_to(tmp_path):
    from minebot.app.phase1_runtime import _craft_tool
    from minebot.app.world_record import PLACED_BY_BODY, WorldRecord, observe_tool_result

    body = StatefulBody([("crafting_table", 1), ("oak_log", 2)])
    work = TableWork(body)
    tool = _craft_tool(InventoryTransactions(body, work=work))
    assert tool.input_schema["properties"]["keep_table"]["default"] is True
    result = tool.callable({"item": "wooden_pickaxe"})
    assert result.success, result.to_payload()
    assert work.placed == ["minecraft:crafting_table"] and work.collected == []
    assert result.metrics["crafting_table"]["now"] == "left standing at [5, 64, 5]"
    # The world record keeps the table where it stands, as one the Body placed.
    world = WorldRecord(tmp_path / "bot.world.jsonl")
    observe_tool_result(world, "craft_item", {"item": "wooden_pickaxe"}, result, "minecraft:overworld")
    table = world.place("minecraft:overworld", [5, 64, 5])
    assert table["block"] == "crafting_table" and table["origin"] == PLACED_BY_BODY and "gone" not in table

    body = StatefulBody([("crafting_table", 1), ("oak_log", 2)])
    work = TableWork(body)
    result = _craft_tool(InventoryTransactions(body, work=work)).callable({"item": "wooden_pickaxe", "keep_table": False})
    assert result.success, result.to_payload()
    assert work.collected == [(5, 64, 5)]


def test_reserved_material_survives_direct_and_intermediate_crafts():
    body = StatefulBody([("spruce_planks", 52), ("oak_planks", 4), ("oak_log", 5)])
    tx = InventoryTransactions(body, work=TableWork(body))
    from minebot.app.phase1_runtime import _craft_tool, craft_observation_projector

    craft = _craft_tool(tx)
    assert craft.input_schema["properties"]["keep"]["type"] == "array"
    first = craft.callable({"item": "stick", "count": 8, "keep": ["spruce_planks"]})
    assert first.success, first.to_payload()
    shown = craft_observation_projector(first.reason, first.metrics)
    assert shown["inventory_change"] == {"used": {"oak_planks": 4}, "gained": {"stick": 8}}
    body.remove("minecraft:stick", 8)
    tool = tx.craft_recipe(item="wooden_pickaxe", keep=("minecraft:spruce_planks",))
    assert tool.success, tool.to_payload()
    assert body.counts()["spruce_planks"] == 52
    assert {"stick", "crafting_table", "oak_planks"} <= {k for k, _ in _crafted(body)[1:]}


def test_reservation_does_not_make_an_ingredient_cell_optional_or_spend_a_shortage():
    body = StatefulBody([("spruce_planks", 52)])
    tx = InventoryTransactions(body)
    assert not tx.craft_recipe(item="stick", keep=("spruce_planks",)).success
    result = tx.craft_recipe(item="stick", keep=("oak_planks", "spruce_planks"))
    assert not result.success and result.reason == "craft_ingredient_reserved"
    assert not body.actions and body.counts() == {"spruce_planks": 52}
    assert tx.craft_recipe(item="stick").success


def test_multibatch_inventory_change_counts_what_was_used():
    body = StatefulBody([("oak_log", 32)])
    result = InventoryTransactions(body).craft_recipe(item="oak_planks", count=100)
    assert result.success, result.to_payload()
    assert result.metrics["inventory_change"] == {"used": {"oak_log": 25}, "gained": {"oak_planks": 100}}


def test_keep_conflict_identifies_the_ingredient_and_preserves_other_stock():
    body = StatefulBody([("spruce_planks", 52), ("oak_log", 5), ("stick", 12)])
    tx = InventoryTransactions(body, work=TableWork(body))
    r = tx.craft_recipe(item="wooden_pickaxe", keep=("spruce_planks", "stick"))
    assert r.reason == "craft_ingredient_reserved"
    assert "spending stick" in r.next_suggestion and "keep=['spruce_planks']" in r.next_suggestion
    assert not body.actions
    assert tx.craft_recipe(item="wooden_pickaxe", keep=("spruce_planks",)).success
    assert body.counts()["spruce_planks"] == 52
    blocked = tx.craft_recipe(item="wooden_pickaxe", keep=("stick", "oak_planks", "spruce_planks"))
    assert blocked.reason == "craft_ingredient_reserved"
    assert "allows a recipe" not in blocked.next_suggestion


def test_shortage_explains_excluded_stock_for_intermediate_without_using_it():
    body = StatefulBody([("spruce_planks", 52), ("oak_log", 112)])
    tx = InventoryTransactions(body)
    result = tx.craft_recipe(item="stick", count=32, keep=("spruce_planks", "oak_log"))
    assert not result.success and not body.actions
    assert "keep excludes held oak_log from making oak_planks" in result.next_suggestion
    assert body.counts() == {"spruce_planks": 52, "oak_log": 112}


def test_failed_batch_reports_total_and_does_not_retry_the_whole_order():
    tx = InventoryTransactions(StatefulBody([("oak_log", 32)]))
    first = ToolResult(True, "completed", False, metrics={"crafted_count": 64})
    partial = ToolResult(False, "craft_recipe_failed:craft_partial", True, "8 of 36 were made",
                         metrics={"crafted_count": 8})
    with patch.object(tx, "craft_recipe", side_effect=[first, partial]):
        r = InventoryTransactions.craft_recipe(tx, item="oak_planks", count=100)
    assert not r.success and not r.can_retry
    assert r.metrics["crafted_count"] == 72 and r.metrics["requested_count"] == 100
    assert "72 of 100" in r.next_suggestion and "28" in r.next_suggestion
    assert r.metrics["batches"][-1]["nextSuggestion"] == "8 of 36 were made"


def test_reserved_direct_recipe_explains_held_inputs_without_consuming_them():
    body = StatefulBody([("oak_log", 6), ("stick", 3)])
    tx = InventoryTransactions(body)
    result = tx.craft_recipe(item="oak_planks", count=12, keep=("stick", "oak_log"))
    assert not result.success and not body.actions
    assert "3 of 6 oak_log" in result.next_suggestion and "keep=['stick']" in result.next_suggestion
    assert result.metrics["deciding_fact"] == result.next_suggestion
    assert tx.craft_recipe(item="oak_planks", count=12, keep=("stick",)).success
    assert body.counts()["oak_log"] == 3 and body.counts()["stick"] == 3
    short = tx.craft_recipe(item="oak_planks", count=16, keep=("oak_log",))
    assert not short.success and "direct recipe" not in short.next_suggestion


def test_alternative_ingredients_are_used_before_questioning_keep():
    body = StatefulBody([("oak_log", 6), ("oak_wood", 3)])
    result = InventoryTransactions(body).craft_recipe(item="oak_planks", count=12, keep=("oak_log",))
    assert result.success and body.counts()["oak_log"] == 6


def test_pickaxe_shortage_keeps_the_log_reservation_behind_an_unmade_stick():
    body = StatefulBody([("iron_ingot", 3), ("oak_log", 8)])
    tx = InventoryTransactions(body, work=TableWork(body))
    result = tx.craft_recipe(item="iron_pickaxe", keep=("oak_log",))
    assert not result.success and not body.actions
    assert "keep excludes held oak_log from making oak_planks" in result.next_suggestion
    assert tx.craft_recipe(item="iron_pickaxe").success


def test_shortage_explanation_only_follows_cached_dependencies_and_stops_at_cycles():
    from minebot.body.craft_prerequisites import RecipeBook

    book = RecipeBook(lambda item: None)
    for item, inputs in (("a", ("b", "c")), ("b", ("a",)), ("unrelated", ("d",))):
        book.seed(item, SimpleNamespace(variants=[SimpleNamespace(ingredient_groups=[inputs])]))
    assert list(book.known_dependencies(["a"])) == ["minecraft:a", "minecraft:b", "minecraft:c"]
    assert book.lookups == 0
