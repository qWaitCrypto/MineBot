import unittest

from minebot.contract import Action, BodyState, Result, body_rejection_to_tool_result, is_partial_progress


class BodyStateMessageTests(unittest.TestCase):

    def test_partial_progress_requires_authoritative_gain(self):
        self.assertTrue(is_partial_progress("partial", {"collected_delta": 2}))
        self.assertTrue(is_partial_progress("dig_down_partial", {"blocks_descended": 1}))
        self.assertFalse(is_partial_progress("partial", {"collected_delta": 0}))
        self.assertFalse(is_partial_progress("blocked", {"collected_delta": 2}))

    def test_from_envelope_data_parses_quality_trace_fields(self):
        state = BodyState.from_envelope_data(
            "Bot",
            True,
            {
                "pos": [1, 64, 2],
                "yaw": None,
                "pitch": None,
                "health": 20,
                "food": 20,
                "oxygen": 300,
                "inventory_raw": "",
                "inventory_hash": "hash",
                "inventory_counts": {"minecraft:oak_log": "3", "minecraft:air": 0},
                "effects": None,
                "time": 1000,
                "weather": None,
                "dimension": "overworld",
                "selected_slot": 0,
                "selected_item": "minecraft:stone_pickaxe",
                "offhand_item": "minecraft:shield",
                "body_owner": "moveTo",
                "pending_action_count": 1,
                "hazard_unresolved": {"kind": "water", "pos": [1, 64, 2], "tick": 42},
                "on_fire": True,
                "fire_ticks": 80,
                "fire_resistant": False,
            },
        )

        self.assertEqual(state.inventory_counts, {"oak_log": 3})
        self.assertEqual(state.selected_item, "stone_pickaxe")
        self.assertEqual(state.offhand_item, "shield")
        self.assertEqual(state.body_owner, "moveTo")
        self.assertEqual(state.pending_action_count, 1)
        self.assertEqual(state.hazard_unresolved["kind"], "water")
        self.assertTrue(state.on_fire)
        self.assertEqual(state.fire_ticks, 80)
        self.assertFalse(state.fire_resistant)

    def test_hazard_rejection_stays_typed_and_non_retryable(self):
        result = body_rejection_to_tool_result(
            Result(
                id=Action.create("moveTo").id,
                bot="Bot",
                type="result",
                ok=True,
                accepted=False,
                complete=True,
                data={"reason": "hazard_unresolved"},
                error="hazard_unresolved",
            ),
            {"action": "moveTo"},
        )

        self.assertIsNotNone(result)
        self.assertEqual(result.reason, "survival_hazard_unresolved")
        self.assertFalse(result.can_retry)


if __name__ == "__main__":
    unittest.main()
