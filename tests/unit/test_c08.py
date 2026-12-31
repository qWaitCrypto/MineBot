"""The movement constraint C persists across programs.

C is a versioned set of foot-cell boxes in one dimension. One binding (scope, policy_rev) is read by the method
filter before the ladder's cap, by the commit re-check at run_tool, by the leg resume and by the run monitor. A
restriction is a block, never a failure: the need stays, the attempt memory and the tries do not move. The monitor
stops a motion on an outward transition only.
"""
from __future__ import annotations

import asyncio

import pytest
from types import SimpleNamespace

from minebot.app import body_constraints as bc
from minebot.app import commit_next, ledger
from minebot.app import reflex_question as rq
from minebot.app.body_control import BodyControl
from minebot.app.body_loop import BodyLoop
from minebot.app.reflex_tools import ReflexManager
from minebot.brain.registry import RegisteredTool, ToolSidecar
from minebot.contract import ToolResult
from minebot.game.real_client_ipc import RealClientTerminal

from tests.unit.test_agent_runner_spine import FakeBody
from tests.unit.test_body_arbiter import _runtime
from tests.unit.test_body_program_manager import _program_runtime
from tests.unit.test_real_client_body import MovementIpc, _real_client_registry_and_body
from tests.unit.test_reflex_tools import _until

OVERWORLD = "minecraft:overworld"


class _Trace:
    def __init__(self):
        self.rows = []

    def emit(self, event, **fields):
        self.rows.append((event, fields))

    def of(self, event, **match):
        return [fields for name, fields in self.rows
                if name == event and all(fields.get(key) == value for key, value in match.items())]


class _Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def _room(lo=(-3, 64, -3), hi=(-1, 65, -1), **extra):
    return {"add": {"room": {"dimension": "overworld", "min": list(lo), "max": list(hi), "timeout_s": 600, **extra}}}


def _store(*, watched=True, clock=None):
    store = bc.BodyConstraints(_Trace(), clock=clock or _Clock())
    store.publish = lambda binding: (watched, None if watched else "no_monitor")
    return store


def test_box_floors_negative_feet_and_survives_program_end(tmp_path):
    # Foot cells floor: -0.5 is cell -1, -3.01 is -4. The box is closed at its integer ends.
    assert bc.foot_cell([-0.5, 64.99, -3.01]) == (-1, 64, -4)
    box = bc.Box(OVERWORLD, (-3, 64, -3), (-1, 65, -1))
    assert box.d(bc.foot_cell([-0.5, 64.0, -0.5])) == 0 and box.d(bc.foot_cell([0.0, 64.0, -0.5])) == 1
    assert box.d(bc.foot_cell([-3.0, 64.0, -3.0])) == 0 and box.d(bc.foot_cell([-3.01, 64.0, -3.0])) == 1

    async def scenario():
        runtime, *_ = _program_runtime(tmp_path, route="sdk")
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        store = runtime.body_constraints
        # A delta whose expected_rev is stale is refused with the program: neither starts.
        stale = manager.agent_program("report('x')", "stale", constraints_delta=_room(), expected_rev=3)
        assert stale["success"] is False and stale["reason"] == "constraints_rev_mismatch"
        assert store.binding().rev == 0 and manager._program_running is None
        started = manager.agent_program("report('in the room')", "work in the room",
                                        constraints_delta=_room(), expected_rev=0)
        assert started["success"] is True
        receipt = started["metrics"]["constraints"]
        # The fake Body has no scope monitor: C is accepted but pending, said unverified with the gap.
        assert receipt["policy_rev"] == 1 and receipt["status"] == "pending" and receipt["unverified"]
        assert receipt["scope"]["capability_gap"] == "no_monitor" and receipt["contract"] == bc.CONTRACT
        assert await _until(lambda: manager._program_running is None and not manager.unfinished_programs())
        # A failing program ends; C does not.
        failing = manager.agent_program("x = [][1]", "fails")
        assert failing["success"] is True, failing
        assert await _until(lambda: manager._program_running is None and not manager.unfinished_programs())
        await manager.close()
        return store.binding()

    after = asyncio.run(scenario())
    assert after.rev == 1 and [row.cid for row in after.constraints] == ["room"]
    assert after.region == bc.Box(OVERWORLD, (-3, 64, -3), (-1, 65, -1))


def test_queued_program_carrying_a_delta_is_refused(tmp_path):
    async def scenario():
        runtime, *_ = _program_runtime(tmp_path, route="sdk")
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        assert manager.agent_program("wait(5)", "hold on")["success"]
        queued = manager.agent_program("report('later')", "later", constraints_delta=_room(), expected_rev=0)
        stored = runtime.body_constraints.binding()
        await manager.close()
        return queued, stored

    queued, stored = asyncio.run(scenario())
    assert queued["success"] is False and queued["reason"] == "constraints_on_queued_program"
    assert stored.rev == 0 and not stored.constraints


def test_update_is_whole_versioned_and_conflicts_refuse_the_batch():
    store = _store()
    assert store.apply(_room(), 0, via="t")["ok"]
    # Several boxes intersect; one sharing no cell refuses the whole batch.
    far = {"add": {"far": {"dimension": "overworld", "min": [50, 64, 50], "max": [52, 65, 52], "timeout_s": 60}},
           "remove": ["room"]}
    clash = {"add": {"far": {"dimension": "overworld", "min": [50, 64, 50], "max": [52, 65, 52], "timeout_s": 60}}}
    refused = store.apply(clash, 1, via="t")
    assert refused == {"ok": False, "reason": "conflict", "detail": refused["detail"], "policy_rev": 1}
    assert store.apply(far, 0, via="t")["reason"] == "rev_mismatch"
    assert store.apply({"add": {"x": {"dimension": "overworld", "min": [0, 0, 0], "max": [1, 1, 1]}}}, 1,
                       via="t")["reason"] == "invalid"   # no hard deadline
    moved = store.apply(far, 1, via="t")
    assert moved["ok"] and moved["policy_rev"] == 2 and store.binding().region.lo == (50, 64, 50)
    assert store.apply({"remove": ["far"]}, 2, via="t")["ok"] and store.binding().status == "none"


def test_no_c_leaves_every_call_and_option_as_it_was():
    call = dict(tool="move_to", arguments={"pos": [900, 70, 900]}, moves=True, position=[0, 64, 0],
                dimension=OVERWORLD)
    assert bc.judge(bc.NO_C, **call) is bc.ALLOW
    assert bc.option_verdict(bc.NO_C, source={"pos": [900, 70, 900]}, dimension=OVERWORLD) is bc.ALLOW
    options = {"seek_player": "s", "follow_player": "f", "go_home": "g"}
    rq.scoped_out(options, {"position": [0, 64, 0]})
    assert set(options) == {"seek_player", "follow_player", "go_home"}


def test_pending_c_refuses_moves_and_keeps_in_place_work():
    store = _store(watched=False)
    store.apply(_room(), 0, via="t")
    binding = store.binding()
    assert binding.status == "pending"
    here = dict(position=[-1.5, 64, -1.5], dimension=OVERWORLD)
    move = bc.judge(binding, tool="move_to", arguments={"pos": [-2, 64, -2]}, moves=True, **here)
    assert not move.ok and move.reason == bc.UNVERIFIED and move.detail["why"] == "no_monitor"
    assert bc.judge(binding, tool="craft_item", arguments={"item": "torch"}, moves=False, **here).ok


def test_moves_are_bound_narrowed_or_refused():
    store = _store()
    store.apply(_room(), 0, via="t")
    binding = store.binding()
    here = dict(position=[-1.5, 64, -1.5], dimension=OVERWORLD)
    assert bc.judge(binding, tool="move_to", arguments={"pos": [-2, 64, -2]}, moves=True, **here).ok
    # GoalNear: only the cells of R inside the arrival set; the target itself is not moved to pretend success.
    near = bc.judge(binding, tool="move_to", arguments={"pos": [1, 64, -2], "radius": 3}, moves=True, **here)
    assert near.ok and near.arguments == {"pos": [-1, 64, -2], "radius": 0}
    assert bc.judge(binding, tool="move_to", arguments={"pos": [9, 64, -2], "radius": 3}, moves=True,
                    **here).reason == bc.OUTSIDE
    # Touchable from R is kept; walking out to reach it is not.
    assert bc.judge(binding, tool="take_items", arguments={"pos": [1, 64, -2]}, moves=True, **here).ok
    assert bc.judge(binding, tool="take_items", arguments={"pos": [9, 64, -2]}, moves=True,
                    **here).reason == bc.OUTSIDE
    # An unrestricted height cannot certify an arrival within the authorized volume.
    horizontal = bc.judge(binding, tool="move_to", arguments={"xz": [-2, -2]}, moves=True, **here)
    assert horizontal.reason == bc.UNVERIFIED and horizontal.detail["why"] == "unbound_motion"
    unbound = bc.judge(binding, tool="explore_for", arguments={"target": "cow"}, moves=True, **here)
    assert unbound.reason == bc.UNVERIFIED and unbound.detail["why"] == "unbound_motion"
    assert bc.judge(binding, tool="move_to", arguments={"pos": [-2, 64, -2]}, moves=True,
                    position=None, dimension=OVERWORLD).reason == bc.UNVERIFIED
    assert bc.judge(binding, tool="move_to", arguments={"pos": [-2, 64, -2]}, moves=True,
                    position=[0, 64, 0], dimension="minecraft:the_nether").reason == bc.OUTSIDE


def _needs(*sources):
    needs = [{"id": f"n{index}", "says": f"need {index}", "state": {"workable": True, "source": {"pos": source}}}
             for index, source in enumerate(sources)]
    profile = {"projects": [{"id": need["id"], "intent": need["says"]} for need in needs]}
    return needs, profile


def test_scope_filters_before_ladder_truncation():
    outside = [40, 64, 40]
    inside = [-2, 64, -2]
    n = 4
    needs, profile = _needs(*[outside] * n, inside, inside)
    facts = {"needs": [dict(need) for need in needs], "position": [-1.5, 64, -1.5], "dimension": OVERWORLD}
    without = rq.ladder_options(facts, profile)
    assert len(without) == n + 2 and ledger.need_key("n0") in without

    store = _store()
    store.apply(_room(), 0, via="t")
    loop = SimpleNamespace(runtime=SimpleNamespace(body_constraints=store, scope_overdue=lambda: None))
    BodyLoop._scope_facts(loop, facts)
    BodyLoop._scope_facts(loop, facts)      # a second frame on the same facts records no second block
    offered = rq.ladder_options(facts, profile)
    # Only the inside needs remain selectable. The outside needs stay open.
    assert set(offered) == {ledger.need_key(f"n{n}"), ledger.need_key(f"n{n + 1}")}
    assert [need["id"] for need in facts["needs"]] == [need["id"] for need in needs]
    blocks = store.trace.of(bc.BLOCK_EVENT)
    assert len(blocks) == n and {row["reason"] for row in blocks} == {bc.OUTSIDE}
    # Unbound motion is not offered under C.
    options = {"seek_player": "s", "follow_player": "f", "stay": "x"}
    rq.scoped_out(options, facts)
    assert options == {"stay": "x"}


def test_outward_transition_not_outside_state():
    clock = _Clock()
    store = _store(clock=clock)
    store.apply({"add": {"box": {"dimension": "overworld", "min": [0, 64, 0], "max": [4, 66, 4],
                                 "timeout_s": 600}}}, 0, via="t")

    def run(motion, path):
        store.start_motion(motion, holder="agent_call", tool="move_to")
        seen = []
        for x in path:
            clock.now += 0.25
            seen.append(store.sample(motion, [x + 0.5, 64, 2.5], OVERWORLD))
        if motion != "leave":
            store.end_motion(motion)
        return seen

    # Inside, then the edge and along it: no stop. 0 -> 1 stops once; on and out it is not stopped again.
    assert run("leave", [2, 3, 4, 4, 5, 6, 7]) == [None, None, None, None, bc.STOP, None, None]
    # Outside coming in, 2 -> 1 -> 0, and sideways at equal distance: never stopped.
    assert run("enter", [6, 6, 5, 4, 3]) == [None] * 5
    # Outside going further out, 1 -> 2: stopped once.
    assert run("further", [5, 6, 7]) == [None, bc.STOP, None]
    # A sample that comes later than the watch window closes the motion out apart, its stretch unobserved.
    store.start_motion("gap", holder="agent_call", tool="move_to")
    assert store.sample("gap", [2.5, 64, 2.5], OVERWORLD) is None
    clock.now += bc.WATCH_S + 0.5
    assert store.sample("gap", [2.5, 64, 2.5], OVERWORLD) == bc.MISSED
    store.start_motion("quiet", holder="agent_call", tool="move_to")
    store.sample("quiet", [2.5, 64, 2.5], OVERWORLD)
    clock.now += bc.WATCH_S + 0.1
    assert store.overdue() == ["quiet"] and store.overdue() == []
    rows = [row for row in store.trace.of(bc.MONITOR_EVENT) if row["op"] in (bc.STOP, bc.MISSED)]
    assert [(row["op"], row["motion"]) for row in rows] == [
        ("stop", "leave"), ("stop", "further"), ("missed", "gap"), ("missed", "quiet")]
    assert rows[0]["d_from"] == 0 and rows[0]["d_to"] == 1 and rows[2]["unobserved"]
    # The stop's input and the landing are separate rows; the end reports the largest offset seen.
    store.landed("leave", [6.5, 64, 2.5], via="client")
    assert store.end_motion("leave").max_d == 3
    assert store.trace.of(bc.MONITOR_EVENT, op="landed")[0]["d"] == 2


def test_tighten_blocks_paused_legs_on_resume():
    store = _store()
    control = BodyControl()
    legs = commit_next.Legs(_Trace(), control, constraints=store)
    store.apply(_room(lo=(-9, 64, -9), hi=(9, 66, 9)), 0, via="t")
    leg = legs.commit("keep_moving", "agent-legs", None)
    assert leg.policy_rev == 1 and leg.scope == store.binding().digest
    assert leg.wire()["policy_rev"] == 1
    # Tightened while the legs were paused: the old setting does not walk again; it is chosen again.
    assert store.apply({"add": {"room": {"dimension": "overworld", "min": [-2, 64, -2], "max": [2, 66, 2],
                                         "timeout_s": 600}}}, 1, via="t")["tightened"] is True
    assert legs.ask({"setting": leg.setting, "pause": 1, "policy_rev": leg.policy_rev}) is None
    denied = legs.trace.of(commit_next.LEGS_EVENT)[-1]
    assert denied["reason"] == "policy_changed" and denied["policy_rev_now"] == 2
    # A setting committed at the new revision resumes.
    fresh = legs.commit("keep_moving", "agent-legs-2", None)
    assert legs.ask({"setting": fresh.setting, "pause": 1, "policy_rev": fresh.policy_rev}) is not None


def test_tightening_withdraws_ordinary_motion_but_not_protection():
    runtime = _runtime(FakeBody())
    store = runtime.body_constraints
    store.publish = lambda binding: (True, None)
    runtime.last_known_body_state = {"position": [0.5, 64.0, 0.5], "dimension": OVERWORLD}
    stopped = []
    runtime._scope_stop = stopped.append
    store.apply(_room(lo=(-9, 64, -9), hi=(9, 66, 9)), 0, via="t")
    store.start_motion("walk", holder="agent_call", tool="move_to", arguments={"pos": [8, 64, 8]})
    store.start_motion("flee", holder="threat", tool="move_to", arguments={"pos": [8, 64, 8]})
    store.motions.pop("flee")   # protection's motions are never registered: run_tool skips C for E
    store.apply(_room(lo=(-2, 64, -2), hi=(2, 66, 2)), 1, via="t")
    assert stopped == ["walk"]
    # Loosening stops nothing.
    store.apply(_room(lo=(-20, 64, -20), hi=(20, 66, 20)), 2, via="t")
    assert stopped == ["walk"]


def _events(runtime, name):
    return [event[1] if isinstance(event, tuple) else event for event in runtime.trace.events
            if (event[0] if isinstance(event, tuple) else event["event"]) == name]


def _move_tool():
    return RegisteredTool("move_to", "move_to", {"type": "object"}, lambda _p: ToolResult(True, "ok", False),
                          ToolSidecar("move_to", mutating=True, body_scope=("navigation",)))


def test_block_does_not_count_as_same_failure():
    runtime = _runtime(FakeBody())
    store = runtime.body_constraints
    store.publish = lambda binding: (True, None)
    here = {"position": [0.5, 64.0, 0.5], "dimension": OVERWORLD}
    runtime.last_known_body_state = dict(here)
    store.apply(_room(lo=(-2, 64, -2), hi=(2, 66, 2)), 0, via="t")
    sent = []

    def execute(_tool, params, _context):
        sent.append(params)
        if params["pos"] == [1, 64, 1]:
            # The client's monitor stops the walk on its way out; the call ends failed.
            store.client_event("scopeStop", {"motion": "a1", "policy_rev": 1, "d_from": 0, "d_to": 1,
                                             "pos": [3, 64, 1]})
            return ToolResult(False, "cancelled", True).to_payload()
        return ToolResult(True, "arrived", False).to_payload()

    async def go(pos, index):
        runtime.body_loop._latest_facts = dict(here)
        return await runtime.run_tool(_move_tool(), execute, _move_tool(), {"pos": pos, "intent": "walk"},
                                      runtime.weld_context, tool_call_id=f"call-{index}", claim_holder="life")

    outs = [asyncio.run(go([40, 64, 40], index)) for index in range(4)]
    # Never sent, never same_as_before: each is the same block, recorded once.
    assert not sent and {out["reason"] for out in outs} == {bc.OUTSIDE}
    assert outs[0]["metrics"]["scope_block"] and outs[0]["metrics"]["dispatched"] is False
    assert outs[0]["metrics"]["constraint_ids"] == ["room"] and outs[0]["metrics"]["outside"] is False
    assert len(_events(runtime, bc.BLOCK_EVENT)) == 1
    watched = [asyncio.run(go([1, 64, 1], 10 + index)) for index in range(3)]
    assert len(sent) == 3 and {out["reason"] for out in watched} == {bc.CHANGED}
    assert watched[0]["metrics"]["scope"]["dispatched"] is True and watched[0]["metrics"]["scope"]["cause"] == "cancelled"
    assert runtime.body_loop._same_failures == []
    assert runtime.body_loop.repeat_of(("move_to", {"pos": [1, 64, 1]}), here) is None
    # A step C stopped is no try on its need.
    assert ledger.try_entry({"outcome": "stalled", "stopped_at": {"tool": "move_to", "reason": bc.OUTSIDE}}) is None
    assert ledger.try_entry({"outcome": "stalled", "stopped_at": {"tool": "move_to", "reason": "no_path"}})


def test_k_scope_clauses():
    from tools.check_trace_invariants import check_scope

    store = _store(clock=_Clock())
    store.apply(_room(), 0, via="t")
    store.start_motion("m", holder="agent_call", tool="move_to")
    store.sample("m", [-1.5, 64, -1.5], OVERWORLD)
    store.clock.now += 0.5
    store.sample("m", [0.5, 64, -1.5], OVERWORLD)
    store.landed("m", [1.5, 64, -1.5], via="client")
    store.start_motion("q", holder="agent_call", tool="move_to")
    store.sample("q", [-1.5, 64, -1.5], OVERWORLD)
    store.clock.now += bc.WATCH_S + 0.5
    store.overdue()
    rows = [{"event": name, "_line": line, **fields} for line, (name, fields) in enumerate(store.trace.rows, 1)]
    k = check_scope(rows)
    assert k["violations"] == 0 and k["max_offset"] == 2
    assert k["counts"]["I5_scope_outward"] == {"pass": 1} and k["counts"]["I5_scope_missed"] == {"pass": 1}
    assert k["counts"]["I5_scope_landing"] == {"pass": 1, "censored": 1}
    # A stop on an inward sample, a second stop of one motion and a block counted as a failure are violations.
    bad = rows + [
        {"event": bc.MONITOR_EVENT, "op": "stop", "motion": "in", "d_from": 2, "d_to": 1, "_line": 90},
        {"event": bc.MONITOR_EVENT, "op": "stop", "motion": "m", "d_from": 0, "d_to": 1, "_line": 91},
        {"event": "same_as_before", "reason": "same_as_before:outside_constraint", "tool": "move_to", "_line": 92}]
    assert check_scope(bad)["violations"] == 3


def test_until_unknown_expires_on_monotonic_deadline():
    clock = _Clock()
    store = _store(clock=clock)
    store.apply(_room(until={"daylight": "day"}, timeout_s=60), 0, via="t")
    # No time fact: the until reads unknown and is sampled again; C stays.
    assert store.expire({}).rev == 1
    clock.now += 30
    assert store.expire({}).rev == 1 and store.binding().constraints
    clock.now += 31
    released = store.expire({})
    assert released.rev == 2 and not released.constraints
    assert store.trace.of(bc.EVENT, op="release")[0]["released"] == [["room", "deadline"]]

    # next_edge day counts only entering day: installed by day it holds through the day and the night.
    store.apply(_room(until={"next_edge": "day"}, timeout_s=10_000), 2, via="t")
    day = {"dimension": OVERWORLD, "time": 6000}
    night = {"dimension": OVERWORLD, "time": 18000}
    assert store.expire(day).constraints and store.expire(day).constraints
    assert store.expire(night).constraints
    assert not store.expire(day).constraints
    assert store.binding().rev == 4


@pytest.mark.parametrize("taken", [False, True])
def test_a_monitor_stop_names_the_motions_claim_and_stops_no_other_holder(taken):
    """An outward sample stops the watched motion through the directed stop of its own claim. Once that claim
    gave the Body back and another claim holds it, the stop is skipped and the holder runs on."""
    from tests.unit.test_d02 import _StoppableBody

    runtime = _runtime(_StoppableBody())
    control, store = runtime.body_control, runtime.body_constraints
    store.publish = lambda binding: (True, None)
    store.apply({"add": {"box": {"dimension": "overworld", "min": [0, 64, 0], "max": [4, 66, 4],
                                 "timeout_s": 600}}}, 0, via="t")

    async def scenario():
        runtime._scope_loop = asyncio.get_running_loop()
        commit_next.take(control, "walk", holder="agent_call")
        runtime._dispatching["walk"] = "dispatch-walk"
        store.start_motion("walk", holder="agent_call", tool="move_to", arguments={"pos": [9, 64, 2]})
        runtime._scope_heard("state", {"pos": [2.5, 64, 2.5], "dimension": OVERWORLD})
        if taken:
            control.settle(claim_id="walk")
            commit_next.take(control, "other", holder="agent_plan")
        runtime._scope_heard("state", {"pos": [5.5, 64, 2.5], "dimension": OVERWORLD})
        for _ in range(300):
            if _events(runtime, "execution_cancelled") or _events(runtime, "execution_cancel_skipped"):
                return
            await asyncio.sleep(0.01)
        raise AssertionError("no stop ended")

    try:
        asyncio.run(scenario())
    finally:
        runtime.close()
    if taken:
        assert not _events(runtime, "execution_cancel_started")
        assert [row["claim_id"] for row in _events(runtime, "execution_cancel_skipped")] == ["walk"]
        assert control.snapshot().claim_id == "other" and control.snapshot().stop_state == "running"
    else:
        [stop] = _events(runtime, "execution_cancel_started")
        assert stop["claim_id"] == "walk" and stop["reason"] == bc.CHANGED
        assert control.snapshot().claim_id != "walk"


def test_watch_window_runs_from_the_motion_start_and_ends_with_c():
    """A motion never sampled is closed out once its window passes; once C is released, no motion is closed out for
    samples it no longer takes, and a C set again later watches every motion afresh."""
    clock = _Clock()
    store = _store(clock=clock)
    store.apply(_room(timeout_s=3), 0, via="t")
    store.start_motion("silent", holder="life", tool="move_to")
    store.start_motion("walk", holder="life", tool="move_to")
    assert store.sample("walk", [-1.5, 64, -1.5], OVERWORLD) is None
    clock.now += bc.WATCH_S + 0.1
    assert store.overdue() == ["silent", "walk"]

    store.start_motion("moving", holder="life", tool="move_to")
    assert store.sample("moving", [-1.5, 64, -1.5], OVERWORLD) is None
    clock.now += 3
    assert not store.expire({}).constraints
    clock.now += bc.WATCH_S + 1
    assert store.overdue() == []
    assert store.sample("moving", [-1.5, 64, -1.5], OVERWORLD) is None
    clock.now += 60
    store.apply(_room(), store.binding().rev, via="t")
    assert store.sample("moving", [-1.5, 64, -1.5], OVERWORLD) is None
    assert store.motions["moving"].stopped is None
    # A change of C while C stays does not forgive a stretch already unobserved.
    clock.now += bc.WATCH_S - 0.5
    store.apply(_room(lo=(-4, 64, -4)), store.binding().rev, via="t")
    clock.now += 0.6
    assert store.overdue() == ["moving"]


def test_death_ends_the_c_its_life_set():
    """Death ends C. After the respawn, a step out from the spawn point is not held to the old life's box."""
    from minebot.contract import Event

    runtime = _runtime(FakeBody())
    store = runtime.body_constraints
    store.publish = lambda binding: (True, None)
    store.apply(_room(lo=(0, 64, 0), hi=(4, 66, 4)), 0, via="t")
    spawn = {"position": [101, 64, 101], "dimension": OVERWORLD}

    async def scenario():
        for seq, (name, data) in enumerate((("death", {"position": [1, 64, 1], "dimension": OVERWORLD}),
                                            ("respawned", spawn)), 1):
            runtime.body_loop._lifecycle_events.append(Event(seq=seq, tick=seq, bot="Bot", name=name, data=data))
        await runtime.body_loop._process_lifecycle_events()

    try:
        asyncio.run(scenario())
        binding = store.binding()
        assert not binding.constraints and binding.status == "none"
        verdict = bc.judge(binding, tool="move_to", arguments={"pos": [102, 64, 101]}, moves=True,
                           position=spawn["position"], dimension=OVERWORLD)
        assert verdict.ok
    finally:
        runtime.close()


class _ScopeIpc(MovementIpc):
    """A client that installs setScope; its answer can be lost after it installed, or the request before."""

    def __init__(self):
        super().__init__()
        self.region, self.revs, self.lose_answer, self.lose_request = None, [], False, False

    def action(self, name, params, *, action_id, timeout_ms, on_progress=None):
        if name != "setScope":
            return super().action(name, params, action_id=action_id, timeout_ms=timeout_ms, on_progress=on_progress)
        self.revs.append(params["policy_rev"])
        if self.lose_request:
            raise TimeoutError("setScope never reached the client")
        self.region = params["region"]
        if self.lose_answer:
            raise TimeoutError("setScope's answer was lost")
        return RealClientTerminal(action_id, "completed", "scope_set", {"scope_set": {
            "policy_rev": params["policy_rev"], "monitor": params["region"] is not None}})


def _until_true(check, seconds=2.0):
    import time

    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, "condition never held"
        time.sleep(0.01)


@pytest.mark.parametrize("lost", ["answer", "clear"])
def test_a_reconnect_tells_the_client_c_again(lost):
    """After a disconnect the client is told the binding now. A C whose answer was lost turns active
    once the client confirms it; a clear that never reached the client clears its scope."""
    ipc = _ScopeIpc()
    _, body = _real_client_registry_and_body(ipc)
    runtime = _runtime(body)
    store = runtime.body_constraints
    try:
        ipc.lose_answer = lost == "answer"
        store.apply(_room(), 0, via="t")
        if lost == "clear":
            ipc.lose_request = True
            store.apply({"remove": ["room"]}, 1, via="t")
            assert store.binding().status == "none" and ipc.region is not None
        else:
            assert store.binding().status == "pending" and ipc.region is not None
        ipc.lose_answer = ipc.lose_request = False
        body._on_lifecycle_event({"name": "world_disconnected", "epoch": "client", "seq": 1, "data": {}})
        body._on_lifecycle_event({"name": "world_ready", "epoch": "client", "seq": 2, "data": {}})
        if lost == "clear":
            _until_true(lambda: ipc.region is None)
            assert ipc.revs[-1] == store.binding().rev == 2
        else:
            _until_true(lambda: store.binding().status == "active")
            assert ipc.revs == [1, 1]
    finally:
        runtime.close()


def test_c_is_released_on_client_state_while_no_frame_is_built():
    """The hard deadline and an until are read on the client's state snapshots, so a long action that holds
    the full frame back does not hold C past its release."""
    from tests.unit.test_body_arbiter import _OrphanBody

    runtime = _runtime(_OrphanBody())
    store = runtime.body_constraints
    store.clock = clock = _Clock()
    store.publish = lambda binding: (True, None)
    store.apply({"add": {"edge": _room(until={"next_edge": "day"})["add"]["room"],
                         "hard": _room(timeout_s=3)["add"]["room"]}}, 0, via="t")
    night = {"pos": [-1.5, 64, -1.5], "dimension": OVERWORLD, "time": 18000}

    async def released(ids):
        for _ in range(200):
            if [row.cid for row in store.binding().constraints] == ids:
                return
            await asyncio.sleep(0.01)
        raise AssertionError(f"C is {[row.cid for row in store.binding().constraints]}, not {ids}")

    async def scenario():
        runtime._scope_loop = asyncio.get_running_loop()
        runtime._scope_heard("state", night)
        await asyncio.sleep(0.05)
        clock.now += 5
        runtime._scope_heard("state", night)
        await released(["edge"])
        runtime._scope_heard("state", {**night, "time": 1000})
        await released([])

    try:
        asyncio.run(scenario())
        assert [row["released"] for row in _events(runtime, bc.EVENT) if row["op"] == "release"] == [
            [["hard", "deadline"]], [["edge", "entered_day"]]]
    finally:
        runtime.close()


def test_in_place_acts_inside_c_are_not_refused():
    """Inside R a shaft that keeps its column in R and a nearby placement or pickup run; the
    monitor still stops any outward step. A shaft that would leave R is a conflict; from outside, a nearby act
    has no stand point to check."""
    store = _store()
    store.apply(_room(lo=(7, 23, 0), hi=(13, 32, 6)), 0, via="t")
    binding = store.binding()
    inside = dict(position=[9.5, 26, 3.5], dimension=OVERWORLD)
    for tool, arguments in (("place_here", {"block_type": "torch"}), ("pickup_items", {"radius": 8}),
                            ("dig_down", {"target_y": 24}), ("dig_down", {"target_y": {"below_body": 2}}),
                            ("dig_down", {"target_y": 0, "max_steps": 3}), ("dig_up", {"target_y": 30})):
        assert bc.judge(binding, tool=tool, arguments=arguments, moves=True, **inside).ok, (tool, arguments)
    deep = bc.judge(binding, tool="dig_down", arguments={"target_y": 10}, moves=True, **inside)
    assert deep.reason == bc.OUTSIDE and deep.detail["why"] == "arrival_outside"
    assert bc.judge(binding, tool="dig_up", arguments={"target_y": 40}, moves=True, **inside).reason == bc.OUTSIDE
    beside = dict(position=[16.5, 26, 3.5], dimension=OVERWORLD)
    assert bc.judge(binding, tool="dig_up", arguments={"target_y": 30}, moves=True, **beside).reason == bc.OUTSIDE
    assert bc.judge(binding, tool="place_here", arguments={"block_type": "torch"}, moves=True,
                    **beside).reason == bc.UNVERIFIED
    assert bc.judge(binding, tool="explore_for", arguments={"target": "cow"}, moves=True,
                    **inside).reason == bc.UNVERIFIED


def test_a_furnace_clear_without_pos_from_inside_c_is_not_refused():
    """Calling clear_furnace with no pos finds its furnaces within search_radius of the Body, as a nearby
    pickup does; from a Body in R it runs and the monitor stops any outward step. Outside R it has no stand point
    to check, and a pos is judged by reach from R."""
    store = _store()
    store.apply(_room(lo=(-60, 63, 3), hi=(-56, 64, 7)), 0, via="t")
    binding = store.binding()
    inside = dict(position=[-57.5, 63, 5.5], dimension=OVERWORLD)
    search = {"search_radius": 8, "take": "output", "intent": "what the furnace finished is in the inventory"}
    assert bc.judge(binding, tool="clear_furnace", arguments=search, moves=True, **inside).ok
    beside = dict(position=[-50.5, 63, 5.5], dimension=OVERWORLD)
    assert bc.judge(binding, tool="clear_furnace", arguments=search, moves=True, **beside).reason == bc.UNVERIFIED
    assert bc.judge(binding, tool="clear_furnace", arguments={"pos": [-57, 63, 4]}, moves=True, **inside).ok
    assert bc.judge(binding, tool="clear_furnace", arguments={"pos": [-40, 63, 4]}, moves=True,
                    **inside).reason == bc.OUTSIDE


def test_every_tool_that_moves_is_checked_against_c_and_work_in_place_is_not():
    """C reads the one declared mobility (registry.MOBILITY): a fight, a flight or a build is checked at the commit
    point like a walk, whatever its body_scope says; crafting and a chest in reach run inside R as before."""
    runtime = _runtime(FakeBody())
    store = runtime.body_constraints
    store.publish = lambda binding: (True, None)
    here = {"position": [0.5, 64.0, 0.5], "dimension": OVERWORLD}
    runtime.last_known_body_state = dict(here)
    store.apply(_room(lo=(-2, 64, -2), hi=(2, 66, 2)), 0, via="t")
    sent = []

    def call(name, arguments):
        tool = RegisteredTool(name, name, {"type": "object"}, lambda _p: ToolResult(True, "ok", False),
                              ToolSidecar(name, mutating=True, body_scope=("blocks",)))

        def execute(_tool, params, _context):
            sent.append(name)
            return ToolResult(True, "done", False).to_payload()

        async def go():
            runtime.body_loop._latest_facts = dict(here)
            return await runtime.run_tool(tool, execute, tool, {**arguments, "intent": "work"},
                                          runtime.weld_context, tool_call_id=f"call-{name}", claim_holder="life")
        return asyncio.run(go())

    assert call("engage_entity", {"target": "zombie-1"})["reason"] == bc.UNVERIFIED
    assert call("elytra_travel", {"target": [300, 90, 0]})["reason"] == bc.OUTSIDE
    assert call("build_structure", {"anchor": [40, 64, 40], "size": [3, 3, 3]})["reason"] == bc.OUTSIDE
    assert call("build_structure", {"anchor": [1, 64, 1], "size": [1, 2, 1]})["success"]
    assert call("craft_item", {"item": "torch"})["success"]
    assert call("store_items", {"only": ["dirt"], "pos": [1, 64, 2]})["success"]
    assert sent == ["build_structure", "craft_item", "store_items"]


def test_a_fight_named_by_kind_is_bound_to_where_that_mob_is_seen():
    """An ordinary engage_entity names its target by kind; under C it is bound to where the
    nearest mob of that kind is seen now. A mob in reach of R is fought, and the call carries that place so the
    fight is the one judged; one seen far outside R is refused; with none seen the call stays unbound and refused."""
    runtime = _runtime(FakeBody())
    store = runtime.body_constraints
    store.publish = lambda binding: (True, None)
    here = {"position": [0.5, 64.0, 0.5], "dimension": OVERWORLD}
    runtime.last_known_body_state = dict(here)
    store.apply(_room(lo=(-2, 64, -2), hi=(2, 66, 2)), 0, via="t")
    tool = RegisteredTool("engage_entity", "engage_entity", {"type": "object"},
                          lambda _p: ToolResult(True, "ok", False),
                          ToolSidecar("engage_entity", mutating=True, body_scope=("combat",)))

    def fight(target, *mobs):
        sent = []

        def execute(_tool, params, _context):
            sent.append(dict(params))
            return ToolResult(True, "killed", False).to_payload()

        async def go():
            runtime.body_loop._latest_facts = {**here, "hostiles": [
                {"id": f"m{index}", "name": kind, "type": kind, "hostile": True, "dist": dist, "pos": pos}
                for index, (kind, dist, pos) in enumerate(mobs)]}
            return await runtime.run_tool(tool, execute, tool, {"target": target, "intent": "the mob is dead"},
                                          runtime.weld_context, tool_call_id=f"fight-{target}-{len(mobs)}",
                                          claim_holder="life")
        return asyncio.run(go()), sent

    payload, sent = fight("zombie", ("skeleton", 3.0, [3.5, 64, 0.5]), ("zombie", 4.0, [4.5, 64, 0.5]))
    assert payload["success"] and sent[0]["near"] == [4.5, 64.0, 0.5]
    # A specific target must not silently bind the nearest mob of the same kind.
    first = ("blaze", 2.0, [2.5, 64, 0.5])
    payload, sent = fight("m1", first, ("blaze", 4.0, [4.5, 64, 0.5]))
    assert payload["success"] and sent[0]["target"] == "m1" and sent[0]["near"] == [4.5, 64.0, 0.5]
    payload, sent = fight("m1", first, ("blaze", 30.0, [30.5, 64, 0.5]))
    assert payload["reason"] == bc.OUTSIDE and sent == []
    payload, sent = fight("m1", first)
    assert payload["reason"] == bc.UNVERIFIED and sent == []
    payload, sent = fight("nearest_hostile", ("zombie", 30.0, [30.5, 64, 0.5]))
    assert payload["reason"] == bc.OUTSIDE and sent == []
    payload, sent = fight("zombie")
    assert payload["reason"] == bc.UNVERIFIED and sent == []



def test_a_queued_program_with_html_entities_and_a_delta_is_refused_cleanly(tmp_path):
    """The refusal carries no metrics; saying the entities were read used to raise a TypeError in its place."""
    async def scenario():
        runtime, *_ = _program_runtime(tmp_path, route="sdk")
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        assert manager.agent_program("wait(5)", "hold on")["success"]
        queued = manager.agent_program("if 1 &lt; 2:\n    report('later')", "later",
                                       constraints_delta=_room(), expected_rev=0)
        await manager.close()
        return queued

    queued = asyncio.run(scenario())
    assert queued["success"] is False and queued["reason"] == "constraints_on_queued_program"
    assert "read as" in queued["metrics"]["unescaped"]


def test_stationary_engagement_in_a_bound_shelter():
    store = _store()
    store.apply(_room(), 0, via="t")
    binding = store.binding()
    for hold in (True, False):
        args = {"target": "zombie", "hold_position": hold}
        moving = bc.moves("engage_entity", args, None)
        assert moving is not hold
        assert bc.judge(binding, tool="engage_entity", arguments=args, moves=moving,
                        position=[-1.5, 64, -1.5], dimension=OVERWORLD).ok is hold
    assert not bc.program_moves("engage_entity('zombie', hold_position=True)", None)
    assert bc.program_moves("engage_entity('zombie', hold_position=maybe)", None)
