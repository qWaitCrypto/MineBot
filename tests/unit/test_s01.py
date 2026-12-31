"""Approach a selected container before the transaction and report if it remains out of reach.

The client refuses a container read beyond reach (container_out_of_range). With an exact pos the Body walks to that
box once, by the ordinary navigation and its approach budget, and reads it again; it never switches box. A box it
cannot reach is reported as out of range, not as a perception failure to retry.
"""
from minebot.app.body_capability_tools import _transfer_container_tool
from minebot.body import ContainerTransactions
from minebot.contract import PerceptionResult, ToolResult
from minebot.app import body_constraints as bc
from tests.unit.test_c08 import OVERWORLD, _room, _store
from tests.unit.test_container_runtime import (FakeInteractionNavigator, FakeNearestContainerBody, perception, slot,
                                               state_at)

CHEST = (8, 64, 0)
AROUND = {
    CHEST: ("minecraft:chest", "SOLID"),
    **{cell: state for x, z in ((9, 0), (7, 0), (8, 1), (8, -1)) for cell, state in (
        ((x, 64, z), ("minecraft:air", "CLEAR")), ((x, 65, z), ("minecraft:air", "CLEAR")),
        ((x, 63, z), ("minecraft:stone", "SOLID")))},
}


def out_of_range():
    return PerceptionResult(bot="Bot1", scope="container", type="perception", ok=False, complete=True, data={},
                            uncertainty=[{"reason": "container_out_of_range"}], next=None,
                            error="capability_unavailable:container_out_of_range")


def box(*slots):
    return perception("container", list(slots) or [slot(i) for i in range(27)])


def bag(count):
    return perception("inventory", [slot(0, "minecraft:diorite", count)] + [slot(i) for i in range(1, 36)])


def body(container_pages, inventory_pages, states):
    return FakeNearestContainerBody(container_pages, inventory_pages, found_blocks=[], block_states=AROUND,
                                    states=states)


def deposit(runtime, **extra):
    tool = _transfer_container_tool(runtime)
    return tool.callable({"item": "diorite", "count": 22, "direction": "bot_to_container", "pos": list(CHEST),
                          "page_size": 27, **extra})


def test_exact_container_approaches_before_read():
    fake = body([out_of_range(), box(), box(slot(0, "minecraft:diorite", 22))], [bag(22), bag(0)],
                [state_at((0, 64, 0)), state_at((0, 64, 0)), state_at((7, 64, 0))])
    nav = FakeInteractionNavigator([ToolResult(True, "arrived", False)])
    result = deposit(ContainerTransactions(fake, navigator=nav), approach_timeout_s=9)

    assert result.success, result
    assert result.metrics["moved_count"] == 22
    assert len(nav.calls) == 1 and nav.calls[0][1]["timeout_s"] <= 9
    assert [scope for scope, _ in fake.perceptions].count("container") >= 2
    assert all(action.params["pos"] == list(CHEST) for action in fake.actions)


def test_unreachable_container_reports_range_not_perception():
    # Walled off: the walk fails, and the box is said out of reach with its place; nothing moves between bags.
    fake = body([out_of_range()], [], [state_at((0, 64, 0))])
    nav = FakeInteractionNavigator([ToolResult(False, "no_path", True)])
    result = deposit(ContainerTransactions(fake, navigator=nav))
    assert (result.success, result.reason, result.can_retry) == (False, "container_out_of_range", False)
    assert result.metrics["container_pos"] == list(CHEST)
    assert fake.actions == []
    # Walked to and still refused: the same condition, still not a read to retry, and no other box tried.
    fake = body([out_of_range(), out_of_range()], [], [state_at((0, 64, 0)), state_at((0, 64, 0)), state_at((7, 64, 0))])
    nav = FakeInteractionNavigator([ToolResult(True, "arrived", False)])
    result = deposit(ContainerTransactions(fake, navigator=nav))
    assert (result.reason, result.can_retry) == ("container_out_of_range", False)
    assert len(nav.calls) == 1 and fake.actions == []
    # A read that fails for another reason stays a perception failure, and the Body does not walk for it.
    broken = perception("container", [], ok=False)
    fake = body([broken], [], [state_at((7, 64, 0))])
    nav = FakeInteractionNavigator([ToolResult(True, "arrived", False)])
    result = deposit(ContainerTransactions(fake, navigator=nav))
    assert result.reason == "perception_failed" and nav.calls == []


def test_in_range_transfer_never_moves():
    fake = body([box(), box(slot(0, "minecraft:diorite", 22))], [bag(22), bag(0)], [state_at((7, 64, 0))])
    nav = FakeInteractionNavigator([ToolResult(True, "arrived", False)])
    result = deposit(ContainerTransactions(fake, navigator=nav))
    assert result.success and result.metrics["moved_count"] == 22
    assert nav.calls == []
    assert "approach" not in result.metrics


def test_the_walk_to_the_box_keeps_an_active_scope():
    """With C, the call that may walk to the box is an ordinary move: a box touchable from R is kept, one that needs
    a walk out of R is refused before anything is sent."""
    tool = _transfer_container_tool(ContainerTransactions(body([], [], [state_at((0, 64, 0))])))
    assert "navigation" in tool.sidecar.body_scope
    store = _store()
    store.apply(_room(), 0, via="t")
    here = dict(position=[-1.5, 64, -1.5], dimension=OVERWORLD)
    call = {"item": "diorite", "count": 22, "direction": "bot_to_container"}
    assert bc.judge(store.binding(), tool=tool.name, arguments={**call, "pos": [1, 64, -2]}, moves=True, **here).ok
    assert bc.judge(store.binding(), tool=tool.name, arguments={**call, "pos": [9, 64, -2]}, moves=True,
                    **here).reason == bc.OUTSIDE


def test_lost_control_does_not_turn_into_a_range_failure_or_another_chest():
    for reason in ("cancel_requested", "preempted", "dimension_changed", "death"):
        for exact in (True, False):
            fake = body([out_of_range()], [], [state_at((0, 64, 0))])
            nav = FakeInteractionNavigator([ToolResult(False, reason, True)])
            runtime = ContainerTransactions(fake, navigator=nav)
            if exact:
                result = deposit(runtime)
                assert result.metrics["moved_count"] == 0
                assert result.metrics["container_pos"] == list(CHEST)
            else:
                fake.found_blocks = [{"x": x, "y": 64, "z": 0, "type": "minecraft:chest"} for x in (8, 9)]
                result = runtime.transfer_nearest_container(item="diamond", count=1, direction="container_to_bot",
                                                            search_radius=12)
            assert result.reason == reason and not result.success
            assert len(nav.calls) == 1 and not fake.actions


def test_interrupted_workstation_approach_never_seeks_a_fallback_station(monkeypatch):
    from types import SimpleNamespace
    from minebot.body import furnace, inventory

    def stations(body, types, *args, **kwargs):
        return [SimpleNamespace(pos=(x, 64, 0), block_type=types[0]) for x in (8, 9)]

    for module in (furnace, inventory):
        monkeypatch.setattr(module, "find_nearby_block_targets", stations)
    fake = body([], [], [state_at((0, 64, 0))])
    nav = FakeInteractionNavigator([ToolResult(False, "preempted", True)])
    ovens = furnace.FurnaceTransactions(fake, navigator=nav)
    tables = inventory.InventoryTransactions(fake, navigator=nav)
    calls = [ovens.clear_nearest_furnace,
             lambda: ovens.smelt_nearest_furnace(input_item="raw_iron", input_count=1, fuel_item="coal",
                                                  output_item="iron_ingot", output_count=1),
             lambda: tables._resolve_crafting_workspace(item="chest", crafting_table_item="crafting_table",
                                                       search_radius=12, temporary_table_radius=3,
                                                       approach_timeout_s=8, place_timeout_s=3)]
    for call in calls:
        nav.calls.clear()
        assert call().reason == "preempted"
        assert len(nav.calls) == 1 and not fake.actions
