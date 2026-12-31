"""Storage, short inventory checks, and intentional throws."""
from unittest.mock import patch

from minebot.body import InventoryTransactions
from tests.unit.test_inventory_runtime import FakeInventoryBody, perception, slot
from tests.unit.test_make_room import full_bag

HOME = (10, 64, 0)
# A one-wide tunnel running east from the Body (at 0, 64, 0): every lane but east meets stone at once.
TUNNEL = {(x, y, z) for x in range(-3, 4) for z in range(-3, 4) for y in (64, 65, 66) if not (z == 0 and x >= 1)}
# The trace's narrow cell: one open cell in each lane.
CRAMPED = {(x, y, z) for x in range(-3, 4) for z in range(-3, 4) for y in (64, 65, 66)
           if max(abs(x), abs(z)) > 1 or y == 66}


class Storage:
    def __init__(self, body=None):
        self.body, self.stored = body, []

    def store_spare(self, stack, timeout_s):
        self.stored.append((stack.item, stack.count))
        entry = self.body.slot_state[stack.slot]
        entry.update(count=0, empty=True, item=None)
        return [{"reason": "completed", "metrics": {"moved_count": stack.count}}]


def drops(body):
    return [action for action in body.actions if action.name == "dropItem"]


def test_storage_first_preserves_keep_set():
    rows = full_bag(("minecraft:bucket", 3))
    body = FakeInventoryBody([perception(rows)])
    storage = Storage(body)
    with patch("minebot.body.inventory._THROWN_PICKUP_DELAY_S", 0.0):
        result = InventoryTransactions(body, storage=storage).make_room(slots=1, keep=("cobblestone",))
    assert result.success, result
    # A spare kind went into the chest; what the work keeps stayed; nothing was thrown.
    assert storage.stored and all(item != "minecraft:cobblestone" for item, _ in storage.stored)
    assert drops(body) == []


@patch("minebot.body.inventory._THROWN_PICKUP_DELAY_S", 0.0)
def test_a_single_open_direction_still_allows_discard():
    body = FakeInventoryBody([perception([slot(0, "minecraft:diorite", 37), slot(1)])], drop_delta=37, walls=TUNNEL)
    result = InventoryTransactions(body, storage=Storage()).discard_item(
        item="diorite", count=37, away_from=(HOME,))
    assert result.success and drops(body)[0].params["away_from"] == [list(HOME)]
    assert drops(body)[0].params["leave_behind"] and not body.looks


@patch("minebot.body.inventory._THROWN_PICKUP_DELAY_S", 0.0)
def test_picked_back_up_is_not_net_space():
    body = FakeInventoryBody([perception([slot(9, "minecraft:cobbled_deepslate", 64)])], drop_delta=64,
                             picked_back=64, walls=CRAMPED)
    result = InventoryTransactions(body).discard_item(item="cobbled_deepslate", count=64)
    assert len(drops(body)) == 1
    assert (result.success, result.reason) == (False, "picked_back_up")
    assert result.metrics["picked_back_up"] == 64 and result.metrics["kept_away_count"] == 0
    assert result.metrics["room_made"] is False


def test_targeted_drop_keeps_recipient():
    # A drop for a creature down an open lane goes to it: the route does not hold it back or turn it.
    body = FakeInventoryBody([perception([slot(0, "minecraft:gold_ingot", 3)])], drop_delta=1,
                             entities=[{"id": "piglin-1", "dist2": 25, "pos": [5.5, 64.0, 0.5]}], walls=TUNNEL)
    result = InventoryTransactions(body, storage=Storage()).discard_item(
        item="gold_ingot", count=1, target_entity_id="piglin-1", away_from=((12, 64, 0),))
    assert result.success, result
    assert drops(body)[0].params["target_uuid"] == "piglin-1"
    assert "leave_behind" not in drops(body)[0].params and body.looks == []
