"""Breaking a named cell: what stands there is read first."""
from types import SimpleNamespace

from minebot.app.phase1_runtime import _mine_collect_tool
from minebot.contract import ToolResult


def tool_with(here="stone", calls=None):
    seen = []
    body = SimpleNamespace(perceive=lambda scope, params: SimpleNamespace(ok=True, data={"type": "minecraft:" + here}))

    def mine(pos, **kwargs):
        if calls is not None:
            calls.append(kwargs)
        seen.append(pos)
        return ToolResult(True, "ok", False)

    work = SimpleNamespace(body=body, mine_block_collect=mine)
    return _mine_collect_tool(work), seen


def test_a_named_cell_is_broken_whatever_block_stands_there():
    """The Agent named cobblestone, the cell held stone; refused again and again."""
    calls = []
    tool, seen = tool_with(here="stone", calls=calls)
    result = tool.callable({"pos": [11, 63, 32], "expected_drops": ["cobblestone"], "target_block_types": ["cobblestone"]})
    assert result.success and seen == [(11, 63, 32)]
    assert calls[0]["target_block_types"] == ("stone",) and calls[0]["expected_drops"] == ("cobblestone",)


def test_a_named_drop_is_still_the_pickup_goal_when_the_block_is_different():
    calls = []
    tool, seen = tool_with(here="dirt", calls=calls)
    params = {"pos": [35, 63, -38], "target_block_types": ["stone"]}
    tool.callable({**params, "expected_drops": ["cobblestone"]})
    tool.callable(params)
    assert len(seen) == 2 and calls[0]["target_block_types"] == ("dirt",)
    assert calls[0]["expected_drops"] == ("cobblestone",)
    assert calls[1]["expected_drops"] == ()


def test_a_cell_with_no_block_is_said_so():
    for here in ("air", "water"):
        tool, seen = tool_with(here=here)
        result = tool.callable({"pos": [11, 64, 32], "target_block_types": ["cobblestone"]})
        assert (result.success, result.reason, result.metrics["block_type"]) == (False, "nothing_to_break", here)
        assert here in result.next_suggestion and "[11, 64, 32]" in result.next_suggestion
        assert seen == []


def test_a_strict_target_keeps_its_block_type():
    calls = []
    tool, seen = tool_with(here="stone", calls=calls)
    tool.callable({"pos": [7, 58, 9], "target_block_types": ["iron_ore"], "expected_drops": ["raw_iron"], "strict_type": True})
    assert calls[0]["target_block_types"] == ("iron_ore",)  # the Body's own check then refuses the stone
