"""A full bag makes room without loss: stacks put together, spares stored; the Body throws nothing itself."""
import unittest
from types import SimpleNamespace

from minebot.body import InventoryTransactions
from minebot.contract import PerceptionResult
from tests.unit.test_inventory_runtime import FakeInventoryBody, perception, slot


def full_bag(*first):
    """36 taken slots: the given stacks first, then ground blocks, cobblestone the most."""
    rows = [slot(index, item, count) for index, (item, count) in enumerate(first)]
    fill = ["minecraft:cobblestone"] * 20 + ["minecraft:diorite"] * 5 + ["minecraft:andesite"] * 4 + [
        "minecraft:granite"] * 3 + ["minecraft:dirt", "minecraft:gravel", "minecraft:iron_ingot", "minecraft:torch"]
    for item in fill:
        if len(rows) == 36:
            break
        rows.append(slot(len(rows), item, 19 if item in ("minecraft:gravel", "minecraft:torch") else 64))
    return rows


class MakeRoomRuntimeTests(unittest.TestCase):
    def test_a_full_bag_of_ground_blocks_throws_nothing_and_hands_the_choice_back(self):
        body = FakeInventoryBody([perception(full_bag(("minecraft:bucket", 3)))])
        result = InventoryTransactions(body).make_room(slots=1, turns_item="bucket")
        self.assertFalse([action for action in body.actions if action.name == "dropItem"])
        self.assertEqual((result.success, result.reason), (False, "inventory_full"))
        self.assertEqual(result.metrics["bag"]["cobblestone"], 20 * 64)
        self.assertEqual(result.metrics["missing_slots"], 1)
        self.assertIn("merged", result.metrics)
        self.assertIn("deposits", result.metrics)
        self.assertIn("discard_item", result.next_suggestion)

    def test_a_lone_held_item_turns_in_place_and_nothing_is_thrown(self):
        body = FakeInventoryBody([perception(full_bag(("minecraft:bucket", 1)))])
        result = InventoryTransactions(body).make_room(slots=1, turns_item="bucket")
        self.assertEqual(result.reason, "turns_in_hand")
        self.assertFalse([action for action in body.actions if action.name == "dropItem"])


class ReflexScoopBody(FakeInventoryBody):
    """A full bag beside a water source the reflex scoop is aimed at."""

    def get_state(self):
        return SimpleNamespace(pos=(0.5, 64.0, 0.5), yaw=0.0, inventory_counts={})

    def perceive(self, scope, params):
        if scope == "blockAt":
            self.perceptions.append((scope, params))
            return PerceptionResult(bot="Bot1", scope=scope, type="perception", ok=True, complete=True,
                                    data={"type": "minecraft:water", "state": "CLEAR", "fluid": "water",
                                          "fluid_source": params == {"x": 4, "y": 63, "z": -2}},
                                    uncertainty=[])
        return super().perceive(scope, params)


class ReflexScoopTests(unittest.TestCase):
    def run_scoop(self, look_at):
        from minebot.app.body_capability_tools import _reflex_use_item_tool

        body = ReflexScoopBody([perception(full_bag(("minecraft:bucket", 3)))])
        result = _reflex_use_item_tool(body).callable({"item": "bucket", "look_at": look_at})
        return body, result

    def test_a_scoop_with_a_full_bag_throws_nothing_before_the_use(self):
        body, result = self.run_scoop([4.5, 63.4, -1.5])
        self.assertEqual([action.name for action in body.actions], ["useItem"])
        self.assertEqual(result.metrics["made_room"]["reason"], "inventory_full")

    def test_a_use_aimed_at_no_source_throws_nothing(self):
        body, result = self.run_scoop([5.5, 63.4, -1.5])
        self.assertEqual([action.name for action in body.actions], ["useItem"])
        self.assertNotIn("made_room", result.metrics)


if __name__ == "__main__":
    unittest.main()
