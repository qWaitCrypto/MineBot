"""dig_up climbs a far target in legs."""

from types import SimpleNamespace

from minebot.app import body_capability_tools as bct
from minebot.contract import ToolResult
from minebot.game.own_blocks import OwnBlocks


class _Body:
    def __init__(self, y):
        self.y = y

    def get_state(self):
        return SimpleNamespace(pos=(0.5, float(self.y), 0.5), dimension="minecraft:overworld")


def _dispatcher(body, fail_at=None, reason="vertical_no_path"):
    calls = []

    def dispatch(_body, name, params, *, timeout_s):
        calls.append((name, dict(params), timeout_s))
        if fail_at is not None and params["target_y"] >= fail_at:
            return ToolResult(False, reason, True, metrics={})
        body.y = params["target_y"]
        return ToolResult(True, "target_height_reached", False, metrics={})

    return dispatch, calls


def test_a_near_target_is_one_call_as_before():
    body = _Body(60)
    dispatch, calls = _dispatcher(body)
    result = bct._dig_up_in_legs(body, dispatch, target_y=70, max_steps=None, scaffold_blocks=("cobblestone",))
    assert result.success and [c[1]["target_y"] for c in calls] == [70]
    assert calls[0][1]["max_steps"] is None


def test_a_far_target_goes_in_legs_of_sixteen():
    body = _Body(-22)
    dispatch, calls = _dispatcher(body)
    result = bct._dig_up_in_legs(body, dispatch, target_y=21, max_steps=48, scaffold_blocks=("cobblestone",))
    assert result.success and result.reason == "target_height_reached"
    assert [c[1]["target_y"] for c in calls] == [-6, 10, 21]
    assert [c[1]["max_steps"] for c in calls] == [16, 16, 11]
    assert result.metrics["start_y"] == -22 and result.metrics["reached_y"] == 21
    assert len(result.metrics["legs"]) == 3


def test_a_failed_leg_says_how_high_the_body_got():
    body = _Body(-22)
    dispatch, calls = _dispatcher(body, fail_at=10)
    result = bct._dig_up_in_legs(body, dispatch, target_y=21, max_steps=None, scaffold_blocks=("cobblestone",))
    assert not result.success and result.reason == "vertical_no_path"
    assert result.metrics["reached_y"] == -6 and result.metrics["target_y"] == 21
    assert [leg["to_y"] for leg in result.metrics["legs"]] == [-6, 10]


def test_a_target_beyond_max_steps_is_left_to_the_body_to_refuse():
    body = _Body(-22)
    dispatch, calls = _dispatcher(body)
    bct._dig_up_in_legs(body, dispatch, target_y=40, max_steps=32, scaffold_blocks=("cobblestone",))
    assert [c[1]["target_y"] for c in calls] == [40] and calls[0][1]["max_steps"] == 32


def test_dig_up_carries_owned_breaks_from_earlier_legs():
    body = _Body(60)
    owned = OwnBlocks()
    owned.record_bot_placement((0, 62, 0), "glass", "roof", "bot")
    receipt = {"pos": [0, 62, 0], "block": "glass", "said": "Broke your glass at 0,62,0."}

    def dispatch(_body, name, params, *, timeout_s):
        assert params["owned_blocks"] == [{"pos": [0, 62, 0], "block_type": "glass"}]
        body.y = params["target_y"]
        return ToolResult(True, "target_height_reached", False,
                          metrics={"broke_owned": [receipt]} if body.y == 76 else {})

    result = bct._dig_up_in_legs(body, dispatch, target_y=80, max_steps=64,
                                scaffold_blocks=("dirt",), own_blocks=owned)
    assert result.metrics["broke_owned"] == [receipt]


def test_large_dig_up_request_is_clamped_and_says_so():
    def dig(y, *, scaffold_blocks, max_steps):
        assert y == 75 and max_steps == 64
        return ToolResult(True, "target_height_reached", False)

    tool = bct._dig_up_tool(SimpleNamespace(dig_up_to_y=dig))
    result = tool.callable({"target_y": 75, "max_steps": 80})
    assert result.success and result.metrics["requested_max_steps"] == 80
    assert result.metrics["max_steps"] == 64 and "clamped" in result.next_suggestion


def test_reverse_shaft_is_not_an_ascent_or_a_successful_descent():
    from minebot.body.block_work import BlockWork

    work = BlockWork(SimpleNamespace())
    for method, target in ((work.dig_up_to_y, 113), (work.dig_down_to_y, 190)):
        result = method(target, current_pos=(138, 189, 114))
        assert not result.success and result.reason == "vertical_target_wrong_direction"
        assert result.metrics == {"start_y": 189, "target_y": target, "steps_completed": 0}
        assert method(189, current_pos=(138, 189, 114)).success
