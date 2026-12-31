"""A tree group the Body found no way to: the mining is stopped for that, and the result says so, not the stop."""
from types import SimpleNamespace

from minebot.body import block_work
from minebot.body.block_work import BlockWork
from minebot.contract.messages import ToolResult


def test_a_group_stopped_for_no_way_to_it_says_path_unreachable_with_where_it_is(monkeypatch):
    stalled = {"reason": "path_unreachable", "stalled_s": 12.8, "failed_path_calculations": 6,
               "path_calculations_without_moving": 1, "target": [-43, 68, -135], "target_above_feet": 5,
               "target_horizontal_distance": 1.8, "selected_item": None, "position": [-41.2, 63.0, -133.2]}
    terminal = ToolResult(False, "cancel_requested", True, metrics={"stopped_reason": "cancel_requested"})
    monkeypatch.setattr(block_work, "collect_group", lambda *a, **k: (None, terminal, stalled))
    group = [(-43, 68, -135), (-43, 69, -135)]
    facts = {cell: SimpleNamespace(data={"type": "minecraft:mangrove_log"}) for cell in group}
    monkeypatch.setattr(block_work, "read_block_facts", lambda body, cells, **k: facts)

    result = BlockWork._mine_group(SimpleNamespace(body=object()), group, ("mangrove_log",), ("mangrove_log",),
                                   timeout_s=30)

    assert not result.success and result.reason == "path_unreachable"
    assert result.next_suggestion == ("Baritone failed 6 path calculations in a row and found no way to this target. "
                                      "The target [-43, 68, -135] is 5 blocks above the Body's feet and 1.8 blocks "
                                      "away horizontally; the Body holds nothing.")
    assert result.metrics["stalled"] == stalled and result.metrics["mined_count"] == 0


def test_a_group_partly_mined_before_the_stop_keeps_its_success(monkeypatch):
    stalled = {"reason": "no_progress", "stalled_s": 20.0}
    terminal = ToolResult(False, "cancel_requested", True)
    monkeypatch.setattr(block_work, "collect_group", lambda *a, **k: (None, terminal, stalled))
    group = [(0, 64, 0), (0, 65, 0)]
    facts = {group[0]: SimpleNamespace(data={"type": "minecraft:air"}),
             group[1]: SimpleNamespace(data={"type": "minecraft:oak_log"})}
    monkeypatch.setattr(block_work, "read_block_facts", lambda body, cells, **k: facts)

    result = BlockWork._mine_group(SimpleNamespace(body=object()), group, ("oak_log",), ("oak_log",), timeout_s=30)

    assert result.success and result.metrics["mined_count"] == 1
    assert result.metrics["mined_positions"] == [[0, 64, 0]]
