"""A move made while harm is on the Body leaves the Agent's soft scope C unbound, as protection is: decided by the
facts (the Body harmed now, or its exposure saying harm is due), never by the tool's name. With no harm, C applies as
before."""
from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

from minebot.app import body_constraints as bc
from minebot.app import commit_next
from minebot.app.runner import _scope_ended
from minebot.game.real_client_ipc import SCOPE_EXEMPT

from tests.unit import _exposure_facts as ex
from tests.unit.test_agent_runner_spine import FakeBody
from tests.unit.test_body_arbiter import _runtime
from tests.unit.test_c08 import OVERWORLD, _events, _move_tool, _room

HARMED = {"health": 12.0, "health_lost_ago_s": 0.5}


def _scoped(here):
    runtime = _runtime(FakeBody())
    store = runtime.body_constraints
    store.publish = lambda binding: (True, None)
    runtime.last_known_body_state = dict(here)
    store.apply(_room(lo=(-2, 64, -2), hi=(2, 66, 2)), 0, via="t")
    return runtime


def _walk(runtime, here, pos=(40, 64, 40)):
    sent = []

    def execute(_tool, params, _context):
        sent.append((dict(params), SCOPE_EXEMPT.get()))
        return {"success": True, "reason": "arrived", "metrics": {}}

    async def go():
        runtime.body_loop._latest_facts = dict(here)
        return await runtime.run_tool(_move_tool(), execute, _move_tool(), {"pos": list(pos), "intent": "get out"},
                                      runtime.weld_context, tool_call_id="call-out", claim_holder="agent_call")

    return asyncio.run(go()), sent


def test_a_move_while_the_body_is_harmed_passes_c_and_says_it_left_the_scope():
    here = {"position": [0.5, 64.0, 0.5], "dimension": OVERWORLD, **HARMED}
    runtime = _scoped(here)
    out, sent = _walk(runtime, here)
    # Sent as asked, not narrowed, and exempt from the client's monitor too.
    assert out["success"] and sent == [({"pos": [40, 64, 40]}, True)]
    left = out["metrics"]["scope_left"]
    assert left["left"] is True and left["why"] == "harm_now" and left["refused_otherwise"] == bc.OUTSIDE
    assert not _events(runtime, bc.BLOCK_EVENT)
    assert [row["why"] for row in _events(runtime, bc.EVENT) if row.get("op") == "left_for_harm"] == ["harm_now"]
    # Not watched: no motion of it is left for the monitor to stop.
    assert not runtime.body_constraints.motions


def test_with_no_harm_the_same_move_is_refused_by_c_as_before():
    here = {"position": [0.5, 64.0, 0.5], "dimension": OVERWORLD, "health": 20.0}
    runtime = _scoped(here)
    out, sent = _walk(runtime, here)
    assert not sent and out["reason"] == bc.OUTSIDE and "scope_left" not in out["metrics"]


def test_harm_due_by_exposure_counts_and_a_far_threat_does_not():
    lethal = ex.facts(ex.cell([ex.creeper(earliest=1.0, health=14.0)]), health=10.0)
    assert bc.leaving_harm(lethal) == "harm_due"
    survivable = ex.facts(ex.cell([ex.source(earliest=6.0, health=3.0)]), health=20.0)
    assert bc.leaving_harm(survivable) is None
    swelling = {"hostiles": [{"id": "c1", "name": "creeper", "hostile": True, "dist": 3.0, "swelling": True}]}
    assert bc.leaving_harm(swelling) == "harm_due"
    assert bc.leaving_harm({"health": 20.0}) is None and bc.leaving_harm({}) is None


def _monitored(facts):
    runtime = _runtime(FakeBody())
    control, store = runtime.body_control, runtime.body_constraints
    store.publish = lambda binding: (True, None)
    store.apply({"add": {"box": {"dimension": "overworld", "min": [0, 64, 0], "max": [4, 66, 4],
                                 "timeout_s": 600}}}, 0, via="t")

    async def scenario():
        runtime._scope_loop = asyncio.get_running_loop()
        commit_next.take(control, "swim", holder="agent_call")
        runtime._dispatching["swim"] = "dispatch-swim"
        store.start_motion("swim", holder="agent_call", tool="swim", arguments={"pos": [9, 64, 2]})
        runtime.body_loop._latest_facts = dict(facts)
        runtime._scope_heard("state", {"pos": [2.5, 64, 2.5], "dimension": OVERWORLD})
        runtime._scope_heard("state", {"pos": [5.5, 64, 2.5], "dimension": OVERWORLD})
        for _ in range(50):
            await asyncio.sleep(0.01)
        return _scope_ended(runtime, "swim", {"success": False, "reason": "no_path", "metrics": {}})

    try:
        return runtime, asyncio.run(scenario())
    finally:
        runtime.close()


def test_the_monitor_does_not_stop_a_move_while_harm_is_on_the_body_and_its_result_says_so():
    runtime, ended = _monitored({"position": [5.5, 64, 2.5], "dimension": OVERWORLD, **HARMED})
    assert not _events(runtime, "execution_cancel_started")
    assert [row["why"] for row in _events(runtime, bc.MONITOR_EVENT) if row.get("op") == "stop_waived_for_harm"] == [
        "harm_now"]
    # Its own failure stays its own, not a scope block, and it says the scope was left.
    assert ended["reason"] == "no_path" and ended["metrics"]["scope_left"]["why"] == "harm_now"


def test_with_no_harm_the_monitor_stops_the_outward_move_as_before():
    runtime, ended = _monitored({"position": [5.5, 64, 2.5], "dimension": OVERWORLD, "health": 20.0})
    [stop] = _events(runtime, "execution_cancel_started")
    assert stop["claim_id"] == "swim" and stop["reason"] == bc.CHANGED
    assert ended["reason"] == bc.CHANGED and "scope_left" not in ended["metrics"]


def test_exit_after_a_stopped_swim_on_a_lite_sample():
    def exit_call(tool_name, args, health, air):
        facts = {"health": health, "oxygen": air, "position": [0.42, 64.87, 0.57], "dimension": OVERWORLD}
        runtime = _scoped(facts)
        tool = replace(_move_tool(), name=tool_name)
        dispatched = []

        def execute(_tool, params, _context):
            dispatched.append(SCOPE_EXEMPT.get())
            return {"success": True, "reason": "arrived", "metrics": {}}

        async def go():
            runtime.body_loop._latest_facts = facts
            return await runtime.run_tool(tool, execute, tool, dict(args, intent="get to dry land"),
                                          runtime.weld_context, tool_call_id="exit", claim_holder="agent_call")

        try:
            return asyncio.run(go()), dispatched
        finally:
            runtime.close()

    # Neither sample includes an eye-in-liquid flag. A full-air, unbound surface request
    # does not establish danger. Coming up for air on the depleted sample does.
    ordinary, sent = exit_call("go_to_surface", {"timeout_s": 25}, 18, 300)
    assert not sent and ordinary["reason"] == bc.UNVERIFIED
    ashore = {"goal": "go_ashore", "depth": "surface", "keep_air_s": 8, "hold_s": 1, "radius": 1, "timeout_s": 25}
    rescue, sent = exit_call("swim", ashore, 16, 15)
    assert sent == [True] and rescue["success"]
    assert rescue["metrics"]["scope_left"]["refused_otherwise"] == bc.UNVERIFIED
    ordinary, sent = exit_call("swim", {"goal": "dive"}, 16, 15)
    assert not sent and ordinary["reason"] == bc.UNVERIFIED


@pytest.mark.parametrize(
    "revision,gap_ms,stopped_at,recovery_at,oxygen,health,tool_name,args,expected",
    [
        (1, 14599, [172.318559, 61.549031, -155.319003], [172.364753, 61.499919, -155.365081],
         300, 18, "go_to_surface", {"timeout_s": 25}, bc.UNVERIFIED),
        (2, 16441, [172.378629, 61.282229, -155.378923], [172.424823, 61.874291, -155.425002],
         15, 16, "swim",
         {"goal": "go_ashore", "depth": "surface", "keep_air_s": 8, "hold_s": 1,
          "radius": 1, "timeout_s": 25}, "arrived"),
    ],
)
def test_scope_sample_gap_then_exit(revision, gap_ms, stopped_at, recovery_at, oxygen, health,
                                         tool_name, args, expected):
    """Replay the client stop and subsequent program request in trace order.

    The box and coast are reduced to a scoped state at the recorded foot cell.
    Both samples preserve the original delay and recovery tool.
    """
    here = {"position": recovery_at, "dimension": OVERWORLD, "health": health, "oxygen": oxygen}
    runtime = _runtime(FakeBody())
    store = runtime.body_constraints
    store.publish = lambda binding: (True, None)
    store.apply(_room(lo=(170, 61, -160), hi=(173, 64, -145)), 0, via="t")
    if revision == 2:
        store.apply(_room(lo=(171, 61, -160), hi=(173, 64, -145)), 1, via="t")
    runtime.last_known_body_state = here
    runtime.body_loop._latest_facts = here
    tool = replace(_move_tool(), name=tool_name)
    dispatched = []

    def execute(_tool, _params, _context):
        dispatched.append(SCOPE_EXEMPT.get())
        return {"success": True, "reason": "arrived", "metrics": {}}

    async def replay():
        store.start_motion("previous-swim", holder="agent_plan", tool="swim",
                           arguments={"goal": "swim_to", "depth": "surface", "pos": [171, 63, -146]})
        runtime._scope_heard("scopeMissed", {"motion": "client-swim", "action_id": "client-swim",
                                            "policy_rev": revision, "pos": stopped_at, "gap_ms": gap_ms})
        stopped = _scope_ended(runtime, "previous-swim", {"success": False, "reason": bc.CHANGED, "metrics": {}})
        assert stopped["metrics"]["scope"]["stopped"] == bc.MISSED
        return await runtime.run_tool(tool, execute, tool, dict(args, intent="reach dry ground"),
                                      runtime.weld_context, tool_call_id="next-exit", claim_holder="agent_plan")

    try:
        result = asyncio.run(replay())
    finally:
        runtime.close()
    assert result["reason"] == expected
    if expected == "arrived":
        assert dispatched == [True] and result["metrics"]["scope_left"]["why"] == "low_air"
    else:
        assert not dispatched
