import pytest

from minebot.body import UseTransactions
from minebot.contract import ToolResult
from minebot.contract.execution import tool_observation_scope
from tests.unit.test_use_runtime import (
    FakeEquipInventory, FakeUseBody, FakeUseNavigator, block_perception, bucket_sample, look_done,
    perception, slot, state_at, stop_done, use_done,
)


CELL = (2, 64, 0)
OTHER = [2, 64, 1]


def sample(pos=CELL, *args, **kwargs):
    return bucket_sample(pos, *args, **kwargs)


def attempt(before, *, arrived=None, after=('water_bucket',), feet=(0.5, 64, 0.5), terminal=None,
            observed=None, **kwargs):
    arrived = arrived or before
    probe = dict(arrived.data['bucket_probe'], snapshot_seq=30, clicked=True)
    body = FakeUseBody(states=[state_at(food=20, pos=feet)],
        block_perceptions=([before, observed, arrived, arrived, observed] if observed else [before, arrived, arrived]),
        perceptions=[perception([slot(0, 'bucket', 1)]),
                     perception([slot(i, item, 1) for i, item in enumerate(after)])],
        events=[stop_done(), look_done(), terminal or use_done(item='bucket', bucket_probe=probe)])
    inventory = FakeEquipInventory(ToolResult(True, 'equipped', False))
    navigator = FakeUseNavigator([ToolResult(False, 'no_route', False)])
    events = []
    with tool_observation_scope('c', events.append):
        result = UseTransactions(body, inventory=inventory, navigator=navigator).use_on_block(
            pos=tuple(before.data['bucket_probe']['target']), item='minecraft:bucket',
            stand_points=[tuple(OTHER)],
            required_watched_item_deltas={'minecraft:water_bucket': 1}, **kwargs)
    return (result, [a for a in body.actions if a.name == 'useItem'], navigator.calls,
            [e['facts'] for e in events if e.get('inventory_event') == 'bucket_probe'])


def test_an_empty_bucket_aimed_at_water_is_a_fill_judged_by_the_bucket():
    """Asked only to see water there, a bucket aimed at water behind a wall clicked the wall and read as done."""
    plain = block_perception(CELL, 'minecraft:water', 'CLEAR')
    plain.data.update(fluid='water', fluid_kind='water', fluid_source=True)
    blocked = sample(hit=[1, 64, 0], seq=20)
    body = FakeUseBody(states=[state_at(food=20, pos=(0.5, 64, 0.5))],
        block_perceptions=[plain, sample(), blocked],
        perceptions=[perception([slot(0, 'bucket', 1)])], events=[])
    navigator = FakeUseNavigator([ToolResult(False, 'no_route', False)])
    result = UseTransactions(body, inventory=FakeEquipInventory(ToolResult(True, 'equipped', False)),
                             navigator=navigator).use_on_block(pos=CELL, item='bucket', expected_block_types=['water'],
                                                               stand_points=[tuple(OTHER)])
    assert not result.success and result.reason == 'bucket_obstructed'
    assert not [action for action in body.actions if action.name == 'useItem']


def test_centre_and_six_neighbours_only_one_pickup():
    probes = [sample(CELL, 'water', 'water', False, True), sample((1, 64, 0), 'air', None, False, False),
              sample((3, 64, 0), 'stone', None, False, False), sample((2, 63, 0), 'lava', 'lava'),
              sample((2, 65, 0), 'seagrass', 'water', True, False),
              sample((2, 64, -1), 'water', 'water', False, True), sample((2, 64, 1), 'oak_slab')]
    attempts = [attempt(fact) for fact in probes]
    assert sum(len(uses) for _, uses, _, _ in attempts) == 1
    assert "fluid_source" in attempts[0][0].next_suggestion
    assert [result.success for result, *_ in attempts] == [False] * 6 + [True]
    for result, _, walks, events in attempts[:-1]:
        assert not walks and not events[-1]['use_sent'] and not events[-1]['candidate']
        assert result.reason == events[-1]['reason']
    assert len({r.reason for r, *_ in attempts[:-1]}) >= 4


def test_far_negative_and_changed_source_never_dispatch_use():
    dry = sample(block='air', fluid=None, source=False, pickup=False)
    result, uses, walks, _ = attempt(dry, feet=(20, 64, 0))
    assert not result.success and not walks and not uses
    result, uses, _, events = attempt(sample(), arrived=dry)
    assert not result.success and not uses and not events[-1]['source']


def test_blocked_then_new_stand_and_regenerated_source():
    blocked = sample(hit=[1, 64, 0], seq=20)
    result, uses, _, events = attempt(sample(), arrived=blocked)
    assert not result.success and not uses
    assert result.reason == 'bucket_obstructed'
    assert OTHER in result.metrics['bucket_probe']['stand_points']
    assert events[-1]['first_hit'] == [1, 64, 0] and events[-1]['snapshot_seq'] == 20
    clear = sample(seq=21)
    clear.data['bucket_probe'].update(stand=OTHER, eye=[2.5, 65.62, 1.5])
    result, uses, _, events = attempt(clear, feet=(2.5, 64, 1.5))
    assert result.success and result.metrics['target_before'] == result.metrics['target_after']
    assert len(uses) == 1 and uses[0].params['bucket_target'] == list(CELL)
    assert uses[0].params['bucket_fluid'] == 'water' and uses[0].params['look_at']
    assert events[-1]['snapshot_seq'] == 30 and events[-1]['eye'] == [2.5, 65.62, 1.5]
    assert events[-1]['watched_item_deltas'] == {'bucket': -1, 'water_bucket': 1}


def test_adjacent_face_probes_liquid_not_dry_support():
    floor = sample((2, 63, 0), 'stone', None, False, False)
    result, uses, _, _ = attempt(sample(), observed=floor, observe_pos=(2, 63, 0))
    assert result.success and uses[0].params['bucket_target'] == list(CELL)
    assert uses[0].params['look_at'] == [2.5, 64.8, .5]
    assert result.metrics['observe_pos'] == [2, 63, 0]


def test_observing_an_adjacent_source_does_not_redirect_an_empty_bucket():
    floor = sample((2, 63, 0), 'stone', None, False, False)
    result, uses, _, _ = attempt(floor, observed=sample(), observe_pos=CELL)
    assert not result.success and result.reason == 'bucket_no_fluid'
    assert result.metrics['bucket_probe']['target'] == [2, 63, 0]
    assert not uses


def test_selected_clear_stand_is_used_even_inside_ordinary_interaction_radius():
    blocked = sample(hit=[1, 64, 0])
    clear = sample(seq=20)
    clear.data['bucket_probe'].update(stand=OTHER, eye=[2.5, 65.62, 1.5])
    body = FakeUseBody(states=[state_at(food=20)], block_perceptions=[blocked, clear, clear],
        perceptions=[perception([slot(0, 'bucket', 1)]), perception([slot(0, 'water_bucket', 1)])],
        events=[stop_done(), look_done(), use_done(bucket_probe=dict(clear.data['bucket_probe'], clicked=True))])

    class Walk(FakeUseNavigator):
        def navigate_to(self, goal, **kwargs):
            body.states = [state_at(food=20, pos=(2.5, 64, 1.5))]
            return super().navigate_to(goal, **kwargs)

    walk = Walk([ToolResult(True, 'arrived', False, metrics={'provider_centered': True})])
    result = UseTransactions(body, navigator=walk, inventory=FakeEquipInventory(ToolResult(True, 'ok', False))).use_on_block(
        item='bucket', pos=CELL, stand_points=[tuple(OTHER)], required_watched_item_deltas={'water_bucket': 1})
    assert result.success and len(walk.calls) == 1
    assert result.metrics['bucket_probe']['stand'] == OTHER


def test_native_refusal_preserves_both_pre_use_and_click_time_facts():
    changed = dict(sample(source=False, seq=40).data['bucket_probe'], clicked=False)
    terminal = use_done(success=False, reason='bucket_source_changed', bucket_probe=changed)
    result, uses, _, events = attempt(sample(), terminal=terminal, after=('bucket',))
    assert not result.success and result.reason == 'bucket_source_changed'
    assert len(uses) == 1 and events[-1]['candidate'] and events[-1]['use_sent']
    assert not events[-1]['source'] and not events[-1]['clicked']
    assert events[-1]['pre_use']['source'] and events[-1]['snapshot_seq'] == 40


@pytest.mark.parametrize('after', [('bucket',), ('bucket', 'water_bucket'), ('lava_bucket',), ('water_bucket',) * 2])
def test_requires_exact_exchange_even_with_only_the_output_requested(after):
    result, uses, _, events = attempt(sample(), after=after)
    assert not result.success and result.reason == 'item_change_missing' and len(uses) == 1
    assert events[-1]['watched_item_deltas']['bucket'] == (0 if 'bucket' in after else -1)


def test_replay_missing_requires_same_consecutive_evidence():
    from tools.levers.bucket_invariants import check
    def raw(stand=OTHER, dimension='overworld', level='0', reason='item_change_missing'):
        return dict(event='tool_raw_result', tool='use_on_block', arguments=dict(
            item='bucket', pos=list(CELL), required_watched_item_deltas={'water_bucket': 1}),
            raw_result=dict(reason=reason, metrics=dict(target_before=dict(type='water', properties={'level': level}),
                use=dict(metrics=dict(position=stand, dimension=dimension)))))
    issues = check([(130334, raw()), (131684, raw())])
    assert issues['warnings'][0]['first'] == 130334 and issues['warnings'][0]['line'] == 131684
    for other in [raw(stand=[1, 64, 1]), raw(dimension='the_end'), raw(level='1'), raw(reason='completed')]:
        assert not check(enumerate([raw(), other, raw()], 1))['warnings']


def test_negative_sent_and_false_completion_are_failures():
    from tools.levers.bucket_invariants import check
    probe = dict(event='bucket_probe', tool_call_id='a', candidate=False, use_sent=False,
                 **sample().data['bucket_probe'])
    result = dict(event='tool_raw_result', tool='use_on_block', tool_call_id='a', arguments=dict(
        item='bucket', pos=list(CELL), required_watched_item_deltas={'water_bucket': 1}),
        raw_result=dict(success=True, reason='completed', metrics=dict(use={'success': True},
            watched_item_deltas={'bucket': 0, 'water_bucket': 0})))
    assert {x['code'] for x in check(enumerate([probe, result], 1))['failures']} >= {
        'negative_use', 'false_completion'}
    assert not check([(1, probe)])['failures']
    bad = dict(probe, candidate=True, source=False, requested='water', use_sent=True)
    assert check([(2, bad)])['failures'][0]['code'] == 'negative_use'
    changed = dict(bad, clicked=False, pre_use=sample().data['bucket_probe'])
    assert not check([(3, changed)])['failures']



def test_a_blocked_aim_with_stands_the_ray_reaches_walks_to_one_even_inside_the_reach_radius():
    """The Body stood 2.3 blocks from the lava, its ray into the cell blocked, and used the bucket from where it
    stood three times: near enough by distance, never by sight. Blocked, it walks to a stand the probe says the
    ray reaches the cell from."""
    blocked = sample(hit=[1, 64, 0])
    clear = sample(seq=20)
    clear.data['bucket_probe'].update(stand=OTHER, eye=[2.5, 65.62, 1.5])
    body = FakeUseBody(states=[state_at(food=20)], block_perceptions=[blocked, clear, clear],
        perceptions=[perception([slot(0, 'bucket', 1)]), perception([slot(0, 'water_bucket', 1)])],
        events=[stop_done(), look_done(), use_done(bucket_probe=dict(clear.data['bucket_probe'], clicked=True))])

    class Walk(FakeUseNavigator):
        def navigate_to(self, goal, **kwargs):
            body.states = [state_at(food=20, pos=(2.5, 64, 1.5))]
            return super().navigate_to(goal, **kwargs)

    walk = Walk([ToolResult(True, 'arrived', False, metrics={'provider_centered': True})])
    result = UseTransactions(body, navigator=walk, inventory=FakeEquipInventory(ToolResult(True, 'ok', False))).use_on_block(
        item='bucket', pos=CELL, required_watched_item_deltas={'water_bucket': 1})
    assert result.success and len(walk.calls) == 1
    assert result.metrics['bucket_probe']['stand'] == OTHER


def test_a_point_of_the_cell_the_ray_reaches_is_where_the_bucket_looks_and_clicks():
    """The planned aim at the top of the cell grazes a block in front; the probe found the cell's centre in
    sight: the look and the click aim there, from where the Body stands."""
    seen = sample()
    seen.data['bucket_probe']['aim'] = [2.5, 64.5, 0.5]
    result, uses, walks, _ = attempt(seen)
    assert result.success and not walks
    assert uses[0].params['look_at'] == [2.5, 64.5, 0.5]


def _plain_scoop(seen, **options):
    from unittest.mock import Mock
    nav = FakeUseNavigator([])
    body = FakeUseBody(states=[state_at(food=20, pos=(1.5, 64, .5))],
                       block_perceptions=[seen], perceptions=[], events=[])
    tool = UseTransactions(body, inventory=FakeEquipInventory(ToolResult(True, 'equipped', False)), navigator=nav)
    tool._use_on_block = Mock(return_value=ToolResult(False, "would_have_used", False))
    result = tool.use_on_block(pos=CELL, item='bucket', **options)
    return result, tool._use_on_block


@pytest.mark.parametrize("block,state", [("stone", "SOLID"), ("minecraft:air", "CLEAR")])
def test_a_dried_or_replaced_source_is_reported_before_the_approach(block, state):
    from minebot.app.body_program import Result
    from minebot.app.runner import _model_tool_payload
    result, use = _plain_scoop(block_perception(CELL, block, state))
    assert not result.success and result.reason == 'bucket_no_fluid'
    assert not use.called
    step = Result.from_payload("use_on_block", _model_tool_payload("use_on_block", result.to_payload(), trace_ref="dry"))
    assert f"{block.removeprefix('minecraft:')} at {list(CELL)}" in step.next
    info = step.report()["failure"]["bucket_probe"]
    assert info["target"] == list(CELL) and info["target_block"] == block.removeprefix('minecraft:')
    assert info["use_sent"] is False


def test_other_bucket_interactions_and_unread_blocks_are_distinct_from_a_dried_source():
    for block in ("powder_snow", "water_cauldron", "lava_cauldron", "powder_snow_cauldron"):
        _, use = _plain_scoop(block_perception(CELL, block, "SOLID"))
        assert use.called
    _, use = _plain_scoop(block_perception(CELL, 'lever', 'SOLID'), expected_properties={'powered': 'true'})
    assert use.called
    result, use = _plain_scoop(block_perception(CELL, 'unknown', 'UNKNOWN', complete=False))
    assert result.reason == "perception_failed" and not use.called


def test_waterlogged_solid_uses_the_same_pickup_check_and_blocked_ray_reaches_program():
    from minebot.app.body_program import Result
    from minebot.app.runner import _model_tool_payload
    slab = block_perception(CELL, 'oak_slab', 'SOLID')
    slab.data.update(fluid='water', fluid_kind='water', fluid_source=True)
    _, use = _plain_scoop(slab)
    assert use.call_args.kwargs["scoop"].fluid == 'water'
    blocked = sample(hit=[1, 64, 0], seq=20)
    blocked.data["bucket_probe"]["hit_block"] = "tuff"
    result, *_ = attempt(sample(), arrived=blocked)
    shown = _model_tool_payload("use_on_block", result.to_payload(), trace_ref="obstructed")
    step = Result.from_payload("use_on_block", shown)
    probe = step.report()["failure"]["bucket_probe"]
    assert probe["target"] == list(CELL) and probe["source"] and probe["first_hit"] == [1, 64, 0]
    assert probe["hit_block"] == "tuff" and "stand_points" not in probe
    assert f"water source is at {list(CELL)}" in step.next
    assert "hits tuff at [1, 64, 0] first" in step.next and "No scoop sent" in step.next


def test_source_under_another_source_has_no_dry_ray_and_does_not_trigger_blind_walk():
    buried = sample(hit=[2, 65, 0])
    buried.data["bucket_probe"].update(hit_block="water", stand_points=[])
    body = FakeUseBody(perceptions=[], events=[], states=[state_at(food=20, pos=(.5, 64, .5))], block_perceptions=[buried])
    walk = FakeUseNavigator([])
    result = UseTransactions(body, navigator=walk, inventory=FakeEquipInventory(ToolResult(True, "ok", False))).use_on_block(
        item="bucket", pos=CELL, required_watched_item_deltas={"water_bucket": 1})
    assert result.reason == "bucket_obstructed" and not walk.calls and not body.actions
    assert result.metrics["bucket_probe"]["use_sent"] is False
    assert result.metrics["bucket_probe"]["first_hit"] == [2, 65, 0]


@pytest.mark.parametrize("expected", [["lava"], ["minecraft:water"], ["water", "lava"]])
def test_liquid_expectation_does_not_send_an_empty_bucket_to_stone(expected):
    result, use = _plain_scoop(block_perception(CELL, 'stone', 'SOLID'), expected_block_types=expected)
    assert not use.called and result.reason == 'bucket_no_fluid'
    assert result.metrics['bucket_probe']['use_sent'] is False


def test_intervening_source_reaches_program_without_redirecting_the_click():
    from minebot.app.body_program import Result
    from minebot.app.runner import _model_tool_payload

    blocked = sample(hit=[1, 64, 0], seq=20)
    blocked.data["bucket_probe"].update(hit_block="oak_slab", first_hit_pickup_fluid="water")
    result, uses, *_ = attempt(sample(), arrived=blocked)
    assert not uses and result.reason == "bucket_obstructed"
    shown = _model_tool_payload("use_on_block", result.to_payload(), trace_ref="blocked")
    probe = Result.from_payload("use_on_block", shown).report()["failure"]["bucket_probe"]
    assert probe["target"] == list(CELL) and probe["first_hit"] == [1, 64, 0]
    assert probe["first_hit_pickup_fluid"] == "water" and not probe["use_sent"]


def test_dry_coordinate_keeps_the_nearer_source_in_the_same_ray_sample():
    from minebot.app.body_program import Result
    from minebot.app.runner import _model_tool_payload

    dry = sample(block="stone", fluid=None, source=False, pickup=False, hit=[1, 64, 0])
    dry.data["bucket_probe"].update(hit_block="lava", first_hit_pickup_fluid="lava")
    result, use = _plain_scoop(dry, expected_block_types=["lava"])
    assert not use.called and result.reason == "bucket_no_fluid"
    assert "[1, 64, 0]" in result.next_suggestion
    shown = _model_tool_payload("use_on_block", result.to_payload(), trace_ref="dry")
    probe = Result.from_payload("use_on_block", shown).report()["failure"]["bucket_probe"]
    assert probe["target_block"] == "stone" and not probe["use_sent"]
    assert probe["first_hit"] == [1, 64, 0] and probe["first_hit_pickup_fluid"] == "lava"


def test_unchanged_liquid_is_not_a_license_to_scoop_air():
    result, use = _plain_scoop(block_perception(CELL, "air", "CLEAR"),
                               expected_block_types=["lava"], allow_unchanged=True)
    assert not use.called and result.reason == "bucket_no_fluid"


def test_auto_scoop_uses_the_initial_ray_but_rechecks_after_approach():
    clear = sample()
    clear.data.update(fluid="water", fluid_source=True)
    blocked = sample(hit=[1, 64, 0], seq=25)
    body = FakeUseBody(states=[state_at(food=20, pos=(0.5, 64, 0.5))],
                       block_perceptions=[clear, blocked],
                       perceptions=[perception([slot(0, "bucket", 1)])], events=[])
    tool = UseTransactions(body, inventory=FakeEquipInventory(ToolResult(True, "equipped", False)),
                           navigator=FakeUseNavigator([]))
    result = tool.use_on_block(pos=CELL, item="bucket")
    assert result.reason == "bucket_obstructed"
    assert not [action for action in body.actions if action.name == "useItem"]


def test_wading_goal_needs_a_fresh_source_and_ray_even_if_feet_cannot_center(monkeypatch):
    from minebot.body import use
    monkeypatch.setattr(use, "ensure_interaction_range",
                        lambda *a, **kw: ToolResult(False, "use_navigation_failed:goal_reached", True))
    blocked = sample(hit=[1, 64, 0])
    result, uses, _, _ = attempt(blocked, arrived=sample(seq=31), feet=(10, 64, 0))
    assert result.success and len(uses) == 1
    assert result.metrics["approach"]["navigation_reason"] == "use_navigation_failed:goal_reached"
    assert result.metrics["approach"]["in_reach"] is True
    for changed in (sample(hit=[1, 64, 0]), sample(source=False), sample(fluid="lava")):
        result, uses, _, _ = attempt(blocked, arrived=changed, feet=(10, 64, 0))
        assert not result.success and not uses


def test_interrupted_approach_cannot_start_a_bucket_click(monkeypatch):
    from minebot.body import use
    monkeypatch.setattr(use, "ensure_interaction_range",
                        lambda *a, **kw: ToolResult(False, "use_navigation_failed:preempted", True))
    result, uses, _, _ = attempt(sample(hit=[1, 64, 0]), arrived=sample(seq=31), feet=(10, 64, 0))
    assert result.reason == "use_navigation_failed:preempted" and not uses


def test_observing_lava_under_a_platform_cannot_turn_the_platform_into_a_scoop_target():
    below = (2, 63, 0)
    result, use = _plain_scoop(block_perception(CELL, "cobblestone", "SOLID"),
                               observe_pos=below, expected_block_types=["minecraft:lava"])
    assert result.reason == "bucket_no_fluid" and not use.called
    assert "cobblestone" in result.next_suggestion and "observe_pos=[2, 63, 0]" in result.next_suggestion
    assert result.metrics["bucket_probe"]["target"] == list(CELL)
    # An empty bucket can still activate a control and observe a change elsewhere.
    _, use = _plain_scoop(block_perception(CELL, "lever", "SOLID"), observe_pos=below,
                          expected_block_types=["redstone_lamp"], expected_properties={"lit": "true"})
    assert use.called


def test_empty_bucket_expecting_air_still_needs_a_pickup_at_the_target():
    dry = block_perception(CELL, "cobblestone", "SOLID")
    result, use = _plain_scoop(dry, expected_block_types=["minecraft:air"])
    assert not use.called and result.reason == "bucket_no_fluid"
    assert result.metrics["bucket_probe"]["use_sent"] is False
    _, use = _plain_scoop(sample(), expected_block_types=["air"])
    assert use.call_args.kwargs["scoop"].fluid == "water"
    _, use = _plain_scoop(block_perception(CELL, "powder_snow", "SOLID"), expected_block_types=["air"])
    assert use.called
    _, use = _plain_scoop(block_perception(CELL, "lever", "SOLID"), observe_pos=(2, 63, 0),
                          expected_block_types=["air"])
    assert use.called
