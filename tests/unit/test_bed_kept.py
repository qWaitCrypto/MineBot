"""Going to bed: positions are sent as the block they lie in, and the click
is aimed at the bed."""

from minebot.contract import ToolResult
from minebot.body.interaction import InteractionTransactions
from minebot.game.real_client_body import _position
from tests.unit.test_interaction_runtime import FakeInteractionBody, FakeInteractionNavigator, state_at

OVERWORLD = "minecraft:overworld"


def test_a_point_is_sent_as_the_block_it_lies_in_at_negative_coordinates_too():
    assert _position([155.6, 99, -19.7]) == (155, 99, -20)
    assert _position([-0.4, 63.9, 0.4]) == (-1, 63, 0)
    assert _position((12, 64, -7)) == (12, 64, -7)
    assert _position(["x", 1, 2]) is None and _position([1, 2]) is None


def test_the_click_after_the_walk_is_aimed_at_the_bed():
    cells = {(8, 64, 0): ("minecraft:red_bed", "SOLID")}
    for x, z in ((9, 0), (7, 0), (8, 1), (8, -1)):
        cells[(x, 64, z)] = ("minecraft:air", "CLEAR")
        cells[(x, 65, z)] = ("minecraft:air", "CLEAR")
        cells[(x, 63, z)] = ("minecraft:stone", "SOLID")
    body = FakeInteractionBody(entities=[], block_states=cells, states=[
        *[state_at((0, 64, 0), sleeping=False, time=18000)] * 2,
        state_at((5, 64, 0), sleeping=False, time=18000)], after_use=state_at((5, 64, 0), sleeping=True, time=18000))
    navigator = FakeInteractionNavigator([ToolResult(success=True, reason="arrived", can_retry=False)])
    result = InteractionTransactions(body, navigator=navigator).go_to_bed(search_radius=12, night_skip_s=0)
    assert result.success and result.reason == "sleeping"
    use = [action for action in body.actions if action.name == "useItem"][-1]
    assert use.params["look_at"] == [8.5, 64.5, 0.5]
    assert use.params["use_target"] == [8, 64, 0]
    assert use.params["activate_block"] == "red_bed"


def test_waking_a_villager_still_leaves_the_actual_bed_interaction_to_do():
    night = state_at((7.3, 64, .5), sleeping=False, time=18000)
    asleep = state_at((8, 64, 0), sleeping=True, time=18000)
    head, foot = (8, 64, 0), (8, 64, -1)
    for change in ("released", "replaced", "daylight", "occupied", "obstructed"):
        cells = {p: ("minecraft:red_bed", "SOLID", dict(facing="south", part=part, occupied=True))
                 for p, part in [(head, "head"), (foot, "foot")]}
        body = FakeInteractionBody(entities=[], block_states=cells, states=[night])
        execute = body.execute
        clicks = []

        def use(action):
            if action.name == "useItem":
                clicks.append(action.params)
                if len(clicks) > 1:
                    body.states = [asleep]
                elif change == "daylight":
                    body.states = [state_at(night.pos, sleeping=False, time=1)]
                if change != "occupied":
                    for p in (head, foot):
                        cells[p][2]["occupied"] = False
                if change == "replaced":
                    body.block_states[head] = ("minecraft:white_bed", "SOLID", cells[head][2])
                if change == "obstructed":
                    body.block_states[head] = ("minecraft:stone", "SOLID")
            return execute(action)

        body.execute = use
        result = InteractionTransactions(body).go_to_bed(night_skip_s=0)
        assert clicks[0]["look_at"] == [8.5, 64.5, -.5]
        assert all(c["use_target"] == list(head) and c["activate_block"] == "red_bed" for c in clicks)
        if change == "released":
            assert len(clicks) == 2 and result.success and result.metrics["bed_released"]
            assert clicks[1]["look_at"] == [8.5, 64.5, .5]
        else:
            assert len(clicks) == 1 and not result.success
            if change == "daylight":
                assert result.reason == "sleep_window_expired"


def test_beside_the_bed_the_body_sleeps_without_walking_or_after_a_walk_ends_early():
    """On a chest next to its bed (feet 14/16 up), the walk to a stand cell
    stopped without a result again and again and go_to_bed failed."""
    cells = {(8, 64, 0): ("minecraft:red_bed", "SOLID")}
    for x, z in ((9, 0), (7, 0), (8, 1), (8, -1)):
        cells[(x, 64, z)] = ("minecraft:air", "CLEAR")
        cells[(x, 65, z)] = ("minecraft:air", "CLEAR")
        cells[(x, 63, z)] = ("minecraft:stone", "SOLID")
    beside = (8.9, 63.875, 1.5)
    body = FakeInteractionBody(entities=[], block_states=cells, states=[state_at(beside, sleeping=False, time=18000)],
                               after_use=state_at(beside, sleeping=True, time=18000))
    navigator = FakeInteractionNavigator([ToolResult(success=False, reason="baritone_stopped_without_result",
                                                     can_retry=True)])
    result = InteractionTransactions(body, navigator=navigator).go_to_bed(search_radius=8, night_skip_s=0)
    assert result.success and result.reason == "sleeping"
    assert not navigator.calls and not result.metrics["approach"]["navigated"]
    # A walk from outside reach may leave the Body beside the same bed,
    # even if the route has not reached the exact stand.
    body = FakeInteractionBody(entities=[], block_states=cells,
                               states=[state_at((3, 64, 0), sleeping=False, time=18000)],
                               after_use=state_at(beside, sleeping=True, time=18000))
    walk = navigator.navigate_to
    def stop_beside(*args, **kwargs):
        body.states = [state_at(beside, sleeping=False, time=18000)]
        return walk(*args, **kwargs)
    navigator.navigate_to = stop_beside
    result = InteractionTransactions(body, navigator=navigator).go_to_bed(search_radius=8, night_skip_s=0)
    assert result.success and result.reason == "sleeping"
    assert result.metrics["approach"]["navigation_failed"] == "baritone_stopped_without_result"


def test_far_from_the_bed_a_failed_walk_is_still_a_failure():
    cells = {(8, 64, 0): ("minecraft:red_bed", "SOLID")}
    for x, z in ((9, 0), (7, 0), (8, 1), (8, -1)):
        cells[(x, 64, z)] = ("minecraft:air", "CLEAR")
        cells[(x, 65, z)] = ("minecraft:air", "CLEAR")
        cells[(x, 63, z)] = ("minecraft:stone", "SOLID")
    body = FakeInteractionBody(entities=[], block_states=cells, states=[state_at((0, 64, 0), sleeping=False)])
    navigator = FakeInteractionNavigator([ToolResult(success=False, reason="baritone_stopped_without_result",
                                                     can_retry=True)])
    result = InteractionTransactions(body, navigator=navigator).go_to_bed(search_radius=12, bed_intent='approach')
    assert not result.success and result.reason == "bed_navigation_failed:baritone_stopped_without_result"
