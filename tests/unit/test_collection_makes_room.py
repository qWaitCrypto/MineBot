"""Collection keeps going on a filling bag as a player does: room is made before the bag is full.

Once the drops still to come no longer all fit, the collection asks make_room (stacks put together, spare stacks into
a planned chest in reach, nothing thrown) and goes on; it ends inventory_full only when that freed nothing, with the
receipt that says what the bag holds, and does not ask again in the same call.
"""
from minebot.body.cluster_collection import collect_native_cluster
from minebot.body.resource_collection import ResourceCollectionConfig
import pytest

from minebot.contract import ToolResult
from tests.unit.test_resource_collection_runtime import NativeResourceBody


class DropBody(NativeResourceBody):
    """The native collector's fake, its ore dropping the given item."""

    def __init__(self, targets, drop):
        super().__init__(targets)
        self.drop = drop

    def await_action_terminal(self, action_id, timeout_s):
        event = super().await_action_terminal(action_id, timeout_s)
        gained = self.counts.pop("raw_iron", 0)
        self.counts[self.drop] = self.counts.get(self.drop, 0) + gained
        return event


def full_body(targets, drop="raw_iron"):
    body = DropBody(targets, drop)
    body.counts.update({f"junk_{index}": 64 for index in range(35)})
    return body


def collect(body, make_room, block="iron_ore", drop="raw_iron"):
    return collect_native_cluster(body, block_types=(block,), expected_drops=(drop,),
                                  remaining_count=2, dry=False, config=ResourceCollectionConfig(max_wall_s=300),
                                  make_room=make_room)


@pytest.mark.parametrize("block,drop", [("iron_ore", "raw_iron"), ("coal_ore", "coal")])
def test_a_full_bag_is_made_room_and_the_vein_is_collected(block, drop):
    body = full_body([((x, 65, 0), block) for x in range(100)], drop)
    asked = []

    def make_room(**request):
        asked.append(request)
        del body.counts["junk_0"]
        return ToolResult(True, "room_made", False, metrics={"free_slots": 1})

    result = collect(body, make_room, block, drop)
    assert result.success and result.metrics["collected"] == 2
    assert asked == [{"slots": 1, "keep": (drop,)}]
    assert result.metrics["made_room"][0]["reason"] == "room_made"


def test_room_that_cannot_be_made_ends_inventory_full_with_why_and_is_asked_once():
    body = full_body([((x, 65, 0), "iron_ore") for x in range(100)])
    asked = []

    def make_room(**request):
        asked.append(request)
        return ToolResult(False, "inventory_full", False, metrics={"bag": {"junk_0": 64}})

    result = collect(body, make_room)
    assert (result.success, result.reason) == (False, "inventory_full")
    assert len(asked) == 1 and body.actions == []
    assert result.metrics["made_room"][0]["metrics"]["bag"] == {"junk_0": 64}
