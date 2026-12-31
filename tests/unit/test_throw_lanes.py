"""Aimed gifts use open lanes. Discards can hint at the next walk."""
from unittest.mock import patch

from minebot.body import InventoryTransactions
from tests.unit.test_inventory_runtime import FakeInventoryBody, perception, slot
from tests.unit.test_s02 import TUNNEL, Storage, drops


def test_a_drop_toward_a_creature_behind_a_wall_is_not_thrown():
    # A zombie to the north, the tunnel walls in between.
    zombie = {"id": "zombie-1", "dist2": 100.0, "pos": [0.5, 64.0, -9.5]}
    body = FakeInventoryBody([perception([slot(0, "minecraft:andesite", 64)])], entities=[zombie], walls=TUNNEL)
    result = InventoryTransactions(body, storage=Storage()).discard_item(
        item="andesite", count=64, target_entity_id="zombie-1")
    assert drops(body) == []
    assert (result.success, result.reason) == (False, "no_open_lane_to_target")
    assert result.metrics["lanes"][0]["direction"] == [0, -1] and result.metrics["lanes"][0]["open_cells"] == 0


def test_a_drop_toward_a_creature_down_an_open_lane_goes_to_it():
    piglin = {"id": "piglin-1", "dist2": 25.0, "pos": [5.5, 64.0, 0.5]}
    body = FakeInventoryBody([perception([slot(0, "minecraft:gold_ingot", 3)])], drop_delta=1,
                             entities=[piglin], walls=TUNNEL)
    result = InventoryTransactions(body, storage=Storage()).discard_item(
        item="gold_ingot", count=1, target_entity_id="piglin-1")
    assert result.success, result
    assert drops(body)[0].params["target_uuid"] == "piglin-1"


def test_a_creature_whose_place_is_unknown_gives_no_lane():
    body = FakeInventoryBody([perception([slot(0, "minecraft:gold_ingot", 3)])], drop_delta=1,
                             entities=[{"id": "piglin-1", "dist2": 25}])
    result = InventoryTransactions(body, storage=Storage()).discard_item(
        item="gold_ingot", count=1, target_entity_id="piglin-1")
    assert drops(body) == [] and result.reason == "no_open_lane_to_target"


@patch("minebot.body.inventory._THROWN_PICKUP_DELAY_S", 0.0)
def test_program_can_throw_two_stacks_away_from_its_next_waypoint():
    from minebot.app.body_capability_tools import _discard_item_tool
    from jsonschema import validate
    slots = [slot(i, "minecraft:dirt", 64) if i < 2 else slot(i) for i in range(36)]
    body = FakeInventoryBody([perception(slots)], drop_delta=64)
    tool = _discard_item_tool(InventoryTransactions(body, storage=Storage()))
    args = {"item": "dirt", "count": 128, "away_from": [[0, 64, 17]]}
    validate(args, tool.input_schema)
    result = tool.callable(args)
    assert result.success, result
    summary = tool.projector(result.reason, result.metrics)
    assert summary["requested_count"] == summary["dropped_count"] == summary["kept_away_count"] == 128
    assert summary["net_free_slots"] == 2 and summary["window"] == "short"
    assert all(a.params["away_from"] == args["away_from"] for a in drops(body))
    assert len(drops(body)) == 2


def test_the_next_walk_can_erase_three_short_term_slot_gains_without_revisiting_origin():
    from collections import deque
    from types import SimpleNamespace
    from minebot.app.runner import AgentRuntime
    visits = deque(dict(origin=[0, 64, 0], dimension="nether", item="dirt", tool_call_id=str(i),
                        bag_before=dict(complete=True, free_slots=i), away=False,
                        bag_after=dict(complete=True, free_slots=i+1, items={})) for i in range(3))
    events = []
    runtime = object.__new__(AgentRuntime)
    runtime._discard_visits = visits
    runtime.trace = SimpleNamespace(emit=lambda event, **kw: events.append((event, kw)))
    sample = dict(dimension="minecraft:nether", pos=[0, 64, 9], inventory_complete=True, inventory_slots_used=[36, 36])
    runtime._observe_body_place({**sample, "inventory_complete": False})
    runtime._observe_body_place({**sample, "pos": [0, 64, 2]})
    assert not events
    runtime._observe_body_place(sample)
    runtime._observe_body_place(sample)
    assert len(events) == 1 and events[0][0] == "discard_after_walk"
    assert events[0][1]["net_free_slots"] == 0 and events[0][1]["after_throw"] == 3
    assert "0, 3, 0" in runtime._body_changes["bag"][1]


def test_free_the_most_interchangeable_slots_without_discarding_extra():
    from itertools import combinations
    from minebot.body.inventory import _plan_discard
    from minebot.contract import InventorySlot

    def planned(counts, count):
        rows = [InventorySlot.from_payload(slot(i, "minecraft:dirt", n)) for i, n in enumerate(counts)]
        return _plan_discard("dirt", count, rows).moves

    assert [(m["drop_slot"], m["count"]) for m in planned([2, 64, 34], 36)] == [(0, 2), (2, 34)]
    for counts in ([2, 64, 34], [61, 61, 52, 12, 4], [10, 13, 15, 17], [64, 64, 4, 4]):
        for count in range(1, sum(counts)+2):
            moves = planned(counts, count)
            assert sum(m["count"] for m in moves) == min(sum(counts), count)
            used = [m["drop_slot"] for m in moves if m["mode"] == "all"]
            assert len(set(used)) == len(used)
            assert max((n, sum(combo)) for n in range(len(counts)+1)
                       for combo in combinations(counts, n) if sum(combo) <= count) == (
                len(used), sum(counts[i] for i in used))


@patch("minebot.body.inventory._THROWN_PICKUP_DELAY_S", 0.0)
def test_second_source_changed_settles_the_first_throw_and_stops():
    from minebot.contract import Event, Result

    class Changed(FakeInventoryBody):
        def execute(self, action):
            if action.name == "dropItem" and action.params["slot"] == 11:
                # The source moved to a new slot between drops. No fresh instruction yet.
                self.slot_state[22] = slot(22, "minecraft:cobblestone", 34)
                self.slot_state[11] = slot(11)
                self.actions.append(action)
                return Result(id=action.id, bot="Bot1", type="result", ok=not reject, accepted=not reject,
                              complete=True, data={}, error="source_empty" if reject else None)
            return super().execute(action)

        def await_action_terminal(self, action_id, timeout_s=15):
            if self.actions and self.actions[-1].params.get("slot") == 11:
                return Event(seq=2, tick=2, bot="Bot1", name="dropDone",
                             data=dict(action_id=action_id, success=False, stopped_reason="source_empty"))
            return super().await_action_terminal(action_id, timeout_s)

    for reject in (False, True):
        for picked_back in (0, 2):
            rows = [slot(i) for i in range(36)]
            rows[8], rows[11] = slot(8, "minecraft:cobblestone", 2), slot(11, "minecraft:cobblestone", 34)
            body = Changed([perception(rows)], drop_delta=2, picked_back=picked_back)
            result = InventoryTransactions(body).discard_item(item="cobblestone", count=36)
            assert not result.success
            if reject:
                assert result.reason == "body_rejected" and result.metrics["accepted"]["error"] == "source_empty"
            else:
                assert result.reason == "discard_drop_failed:source_empty"
            assert [a.params["slot"] for a in drops(body)] == [8, 11]
            m = result.metrics
            assert m["requested_count"] == 36 and m["dropped_count"] == 2
            assert m["kept_away_count"] == 2 - picked_back and m["picked_back_up"] == picked_back
            assert m["net_free_slots"] == (0 if picked_back else 1)
            assert m["bag_after"]["items"]["cobblestone"] == 34 + picked_back
