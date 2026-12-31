import time
from dataclasses import replace

import pytest

from minebot.body import BlockWork, UseTransactions
from minebot.body.objective_navigation import ObjectiveNavigationTransactions
from minebot.app.body_capability_tools import _use_on_block_tool
from minebot.app.phase1_runtime import _mine_collect_tool
from minebot.game.real_client_body import _timeout_ms
from minebot.contract import ToolResult
from tests.unit.test_use_runtime import FakeUseBody, block_perception, look_done, state_at, stop_done, use_done
from tests.unit.test_work_runtime import FakeBody


@pytest.fixture
def clock(monkeypatch):
    now = 0.0

    def advance(seconds):
        nonlocal now
        now += seconds

    monkeypatch.setattr(time, 'monotonic', lambda: now)
    monkeypatch.setattr(time, 'sleep', advance)
    return advance


@pytest.mark.parametrize("kind,explicit,budget", [
    ("obsidian", None, 30), ("stone", None, 30), ("obsidian", 3, 3),
    ("diamond_ore", None, 60), ("diamond_ore", 12, 12),
])
def test_exact_mine_budget_covers_approach_break_and_collection(clock, kind, explicit, budget):
    target = (0, 64, 11)
    work = BlockWork(FakeBody(blocks={target: (kind, "SOLID")}))
    seen = []
    def mine(pos, **kw):
        seen.append(kw["timeout_s"])
        return ToolResult(True, "collected", False)
    work.mine_block_collect = mine
    params = {"pos": list(target)}
    if explicit is not None:
        params["timeout_s"] = explicit
    tool = _mine_collect_tool(work, groups=True)
    assert tool.callable(params).success
    assert seen == [budget]


def test_mine_collect_stalled_objective_reports_progress_within_parent_deadline(clock):
    target = (0, 64, 15)
    body = FakeBody(blocks={target: ('dirt', 'SOLID')})
    goals = []

    class Stalled:
        def navigate_to(self, goal, *, config, timeout_s=None):
            goals.append(goal)
            # Same fallback as ObjectiveNavigation and the physical action cap.
            budget = timeout_s if timeout_s is not None else config.segment_timeout_s * config.max_segments
            clock(min(300, budget))
            return ToolResult(False, 'deadline_exceeded', True, metrics={'pathing': True})

    result = BlockWork(body, navigator=Stalled()).mine_block_collect(target, timeout_s=60)
    assert 0 < time.monotonic() <= 60
    assert not result.success and result.reason == 'deadline_exceeded'
    assert result.metrics['state_after'] == result.metrics['state_before']
    assert result.metrics['reach_distance'] > BlockWork.MINE_INTERACTION_RANGE
    assert goals and not body.actions


def test_use_on_block_long_walk_and_use_share_one_budget(clock):
    target = (20, 64, 0)
    body = FakeUseBody(states=[state_at(food=20)], perceptions=[],
                       events=[stop_done(), look_done(), use_done()],
                       block_perceptions=[block_perception(target, 'air', 'CLEAR'),
                                          block_perception(target, 'fire', 'SOLID')])

    class Walk:
        def navigate_to(self, goal, *, timeout_s, **kwargs):
            clock(min(21, timeout_s))
            if timeout_s < 21:
                return ToolResult(False, 'deadline_exceeded', True)
            body.states = [state_at(food=20, pos=(19, 64, 0))]
            return ToolResult(True, 'arrived', False)

    result = UseTransactions(body, navigator=Walk()).use_on_block(
        pos=target, item=None, expected_block_types=('fire',), stand_points=[(19, 64, 0)], timeout_s=24)
    assert result.success, result
    assert time.monotonic() == 21
    assert len(body.actions) == 3
    assert all(0 < action.params['timeout_ms'] <= 3000 for action in body.actions)


def test_mining_and_pickup_poll_do_not_restart_clock(clock):
    target = (0, 64, 12)
    body = FakeBody(blocks={target: ('dirt', 'SOLID')})

    class Walk:
        def navigate_to(self, goal, **kwargs):
            clock(4)
            body.state_pos = (0.5, 64, 11.5)
            return ToolResult(True, 'arrived', False)

    result = BlockWork(body, navigator=Walk()).mine_block_collect(target, timeout_s=5, pickup_timeout_s=2)
    assert time.monotonic() <= 5
    assert result.reason == 'deadline_exceeded'
    assert [action.name for action in body.actions] == ['mineBlock']
    assert 0 < body.actions[0].params['timeout_ms'] <= 700
    assert _timeout_ms(body.actions[0]) <= 700


@pytest.mark.parametrize('direct', [False, True])
def test_preflight_spending_the_last_second_leaves_no_action(clock, direct):
    class SlowRead(FakeBody):
        def perceive(self, scope, params):
            clock(1)
            return super().perceive(scope, params)

    body = SlowRead()
    tool = _mine_collect_tool(BlockWork(body), body if direct else None)
    result = tool.callable({'pos': [0, 64, 0], 'timeout_s': 1})
    assert not body.actions
    assert result.reason == 'deadline_exceeded'


@pytest.mark.parametrize('advance,edits,path_position,change_stand', [
    (6, 0, 0, False), (0, 1, 0, False), (0, 0, 0, True), (-3, 0, 4, False), (0, 0, 4, True),
])
def test_default_use_reconsiders_stands_on_objective_timeout(clock, advance, edits, path_position, change_stand):
    target = (20, 64, 0)
    goals = []

    class Client(FakeUseBody):
        def execute(self, action):
            result = super().execute(action)
            if action.name != 'navigate':
                return result
            goals.append(action.params['goal'])
            if len(goals) == 1:
                clock(action.params['timeout_ms'] / 1000)
                self.states = [state_at(food=20, pos=(advance, 64, 0))]
                return replace(result, ok=False, error='deadline_exceeded',
                               data={'pathing': True, 'world_edit_count': edits,
                                     'navigation': {'path_position': path_position}})
            clock(6)
            self.states = [state_at(food=20, pos=(19, 64, 1))]
            return result

    body = Client(states=[state_at(food=20)], perceptions=[], events=[stop_done(), look_done(), use_done()],
                  block_perceptions=[block_perception(target, 'air', 'CLEAR'),
                                     block_perception(target, 'fire', 'SOLID')])
    tool = _use_on_block_tool(UseTransactions(body, navigator=ObjectiveNavigationTransactions(body)))
    result = tool.callable({'pos': list(target), 'expected_block_types': ['fire'],
                            'stand_points': [[19, 64, 0], [19, 64, 1]]})
    assert result.success, result
    assert len(goals) == 2 and (goals[0] != goals[1]) == change_stand
    assert 15 < time.monotonic() <= tool.sidecar.timeout_s


def test_collection_cannot_use_another_world_to_verify_an_interrupted_vein(monkeypatch):
    import minebot.body.block_work as work

    end = ToolResult(False, "dimension_changed", False, metrics={"action_dimension": "minecraft:overworld"})
    monkeypatch.setattr(work, "collect_group", lambda *args, **kwargs: (None, end, None))
    monkeypatch.setattr(work, "read_block_facts", lambda *args, **kwargs: pytest.fail("wrong dimension"))
    body = FakeBody(blocks={})
    result = BlockWork(body, navigator=None)._mine_group(
        [(0, 70, 0), (0, 71, 0)], ("spruce_log",), ("spruce_log",), timeout_s=30)
    assert result is end
