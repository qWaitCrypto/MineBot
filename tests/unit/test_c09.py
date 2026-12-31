"""Returning inside constraint C requires verified route progress.

return_into is the one motion that may take the Body farther from R on its way back: while it walks a route the
client bound (a version ending in R), each completed segment must leave the remaining length L strictly shorter
and a replan may not be longer than L left. Unbound, it is ordinary motion; after its first d = 0 sample the box
rules apply again. It is done only on a fresh d = 0 sample, and a return that ends otherwise is one block per
(C, cell, cause).
"""
from __future__ import annotations

import asyncio

from minebot.app import body_constraints as bc
from minebot.app import commit_next
from minebot.app import reflex_question as rq
from minebot.app.body_loop import BodyLoop
from minebot.brain.registry import RegisteredTool, ToolSidecar
from minebot.contract import ToolResult
from tools.check_trace_invariants import check_scope

from tests.unit.test_agent_runner_spine import FakeBody
from tests.unit.test_body_arbiter import _runtime
from tests.unit.test_c08 import OVERWORLD, _Clock, _Trace, _store

# R is the column x 0, z 0, y 64..65; the detour leaves it at S (1,64,0) and comes back over A (1,64,1).
COLUMN = {"add": {"home": {"dimension": "overworld", "min": [0, 64, 0], "max": [0, 65, 0], "timeout_s": 600}}}
S, A, B, E = [1.5, 64, 0.5], [1.5, 64, 1.5], [0.5, 65, 1.5], [0.5, 65, 0.5]


def _column(clock=None):
    store = _store(clock=clock or _Clock())
    store.apply(COLUMN, 0, via="t")
    return store


def _route(store, op, L_to, *, route="a1", version=1, L_from=None, end=(0, 65, 0), d=None, why=None):
    data = {"op": op, "route": route, "action_id": route, "version": version, "L_to": L_to, "unit": bc.ROUTE_UNIT,
            "end": list(end), "policy_rev": store.binding().rev}
    if L_from is not None:
        data["L_from"] = L_from
    if d is not None:
        data["d"] = d
    if why is not None:
        data["why"] = why
    return store.client_event(bc.ROUTE, data)


def _walk(store, motion, cells):
    out = []
    for cell in cells:
        store.clock.now += 0.25
        out.append(store.sample(motion, cell, OVERWORLD))
    return out


def _rows(trace):
    """(event, fields) of a test trace or of the runtime's own trace."""
    if hasattr(trace, "rows"):
        return list(trace.rows)
    return [(event[0], event[1]) if isinstance(event, tuple) else (event["event"], event) for event in trace.events]


def _k(store):
    rows = [{"event": name, "_line": line, **fields} for line, (name, fields) in enumerate(_rows(store.trace), 1)]
    return check_scope(rows)


def test_return_two_one_zero_does_not_brake():
    store = _column()
    # The ordinary walk out of S over A is stopped at its first segment: d 1 -> 2.
    store.start_motion("walk", holder="life", tool="move_to")
    assert _walk(store, "walk", [S, A]) == [None, bc.STOP]
    store.end_motion("walk")
    # The return over the same cells walks a bound route: L 4, 3, 1, 0 in cell edges, d 1, 2, 1, 0, no stop.
    store.start_motion("back", holder="life", tool=bc.RETURN)
    assert _route(store, "bind", 4, d=1) == []
    assert _walk(store, "back", [S]) == [None]
    assert _route(store, "segment", 3, L_from=4, d=2) == []
    assert _walk(store, "back", [A]) == [None]
    assert _route(store, "segment", 1, L_from=3, d=1) == []
    assert _walk(store, "back", [B]) == [None]
    assert _route(store, "inside", 0, L_from=1, d=0) == []
    assert _walk(store, "back", [E]) == [None]
    store.end_motion("back")
    # From A, d 2: 2, 1, 0 is never braked either.
    store.start_motion("in", holder="life", tool=bc.RETURN)
    _route(store, "bind", 3, route="a2", d=2)
    assert _walk(store, "in", [A, B, E]) == [None, None, None]
    k = _k(store)
    assert k["violations"] == 0
    assert k["counts"]["I5_return_shorter"] == {"pass": 3}
    assert k["counts"]["I5_return_end_in_scope"] == {"pass": 2}
    assert k["counts"]["I5_scope_outward"] == {"pass": 1}


def test_detour_requires_shorter_remaining_route():
    store = _column()
    store.start_motion("back", holder="life", tool=bc.RETURN)
    _route(store, "bind", 4, d=1)
    _walk(store, "back", [S])
    # A completed segment that leaves L as long as before is no progress: the route no longer covers the return.
    assert _route(store, "segment", 4, L_from=4, d=2) == ["back"]
    assert store.motions["back"].route["ok"] is False
    # So the next step outward is an ordinary one, and stops (the stop was already sent once).
    store.motions["back"].stopped = None
    assert _walk(store, "back", [A]) == [bc.STOP]
    # A route whose end lies outside R is no return route at all.
    store.start_motion("far", holder="life", tool=bc.RETURN)
    assert _route(store, "bind", 6, route="a3", end=(5, 64, 0), d=1) == ["far"]
    k = _k(store)
    shorter = [r for r in k["results"] if r["assertion"] == "I5_return_shorter"]
    assert [r["verdict"] for r in shorter] == ["violation"]
    assert k["counts"]["I5_return_end_in_scope"] == {"pass": 1, "violation": 1}


def test_replan_cannot_reset_length_or_leave_after_entry():
    store = _column()
    store.start_motion("back", holder="life", tool=bc.RETURN)
    _route(store, "bind", 4, d=1)
    _route(store, "segment", 3, L_from=4, d=2)
    # A replan as short as what is left keeps the cover; a longer one would reset L and ends it.
    assert _route(store, "replan", 3, version=2, L_from=3, d=2) == []
    assert _route(store, "replan", 5, version=3, L_from=3, d=2) == ["back"]
    assert store.motions["back"].route["remaining"] == 3
    k = _k(store)
    assert [r["verdict"] for r in k["results"] if r["assertion"] == "I5_return_shorter"] == ["pass", "pass", "violation"]
    # In R once, the box rules hold again: a step back out stops it.
    store.start_motion("in", holder="life", tool=bc.RETURN)
    _route(store, "bind", 1, route="a4", d=1)
    assert _walk(store, "in", [B, E]) == [None, None]
    _route(store, "inside", 0, route="a4", L_from=1, d=0)
    assert _walk(store, "in", [B]) == [bc.STOP]


def test_unbound_route_is_not_a_return():
    store = _column()
    # No route bound: the return is ordinary motion, and its first step outward stops it.
    store.start_motion("back", holder="life", tool=bc.RETURN)
    assert _walk(store, "back", [S, A]) == [None, bc.STOP]
    # A route closed by the client covers nothing either.
    store.start_motion("lost", holder="life", tool=bc.RETURN)
    _route(store, "bind", 4, route="a5", d=1)
    _route(store, "closed", 4, route="a5", d=2, why="route_deviated")
    assert _walk(store, "lost", [S, A]) == [None, bc.STOP]
    # A stop sent while a route covered the return would be a violation of K.
    rows = [{"event": name, "_line": line, **fields} for line, (name, fields) in enumerate(store.trace.rows, 1)]
    rows += [{"event": bc.ROUTE_EVENT, "op": "bind", "route": "a9", "motion": "m9", "L_to": 3, "end": [0, 65, 0],
              "_line": 900},
             {"event": bc.MONITOR_EVENT, "op": "stop", "motion": "m9", "d_from": 1, "d_to": 2, "_line": 901}]
    assert [r["verdict"] for r in check_scope(rows)["results"] if r["assertion"] == "I5_return_not_braked"] == [
        "violation"]


def _return_tool():
    return RegisteredTool(bc.RETURN, "return_into", {"type": "object"}, lambda _p: ToolResult(True, "ok", False),
                          ToolSidecar(bc.RETURN, mutating=True, body_scope=("navigation",)))


def _scoped_runtime(position):
    runtime = _runtime(FakeBody())
    store = runtime.body_constraints
    store.publish = lambda binding: (True, None)
    runtime.last_known_body_state = {"position": list(position), "dimension": OVERWORLD}
    store.apply(COLUMN, 0, via="t")
    return runtime, store


def _call(runtime, execute, index, holder="life"):
    async def go():
        runtime.body_loop._latest_facts = dict(runtime.last_known_body_state)
        return await runtime.run_tool(_return_tool(), execute, _return_tool(), {"intent": "back into the room"},
                                      runtime.weld_context, tool_call_id=f"back-{index}", claim_holder=holder)
    return asyncio.run(go())


def test_return_is_done_only_on_a_fresh_inside_sample():
    runtime, store = _scoped_runtime(S)
    sent = []

    def arrived(scope):
        def execute(_tool, params, _context):
            sent.append(params)
            return ToolResult(True, "entered_scope", False, metrics={"scope": scope, "position": E}).to_payload()
        return execute

    done = _call(runtime, arrived({"d": 0, "policy_rev": 1, "pos": E}), 1)
    # The commit point bound the call to the revision of C it serves.
    assert sent[0]["policy_rev"] == 1
    assert done["success"] is True
    # A terminal with no fresh sample in R (or one under an older C) is not done.
    stale = _call(runtime, arrived({"d": 0, "policy_rev": 0, "pos": E}), 2)
    assert stale["success"] is False and stale["reason"] == bc.UNVERIFIED
    k = _k(store)
    assert k["counts"]["I5_return_fresh_inside"] == {"pass": 1}


def test_no_route_is_said_once_and_not_offered_again_from_there():
    runtime, store = _scoped_runtime(S)
    calls = []

    def sealed(_tool, params, _context):
        calls.append(params)
        return ToolResult(False, "no_route_found", True, metrics={
            "position": S, "return_route": {"route": f"r{len(calls)}", "closed": True, "why": "no_route"}}).to_payload()

    outs = [_call(runtime, sealed, index) for index in range(2)]
    assert {out["reason"] for out in outs} == {"no_route_found"}
    blocks = [fields for name, fields in _rows(store.trace) if name == bc.BLOCK_EVENT]
    assert len(blocks) == 1 and blocks[0]["step"] == bc.RETURN and blocks[0]["why"] == "no_route"
    # The option is not offered from that cell under that C; one cell away it is.
    loop = BodyLoop.__new__(BodyLoop)
    loop.runtime = runtime
    here = {"position": S, "dimension": OVERWORLD}
    BodyLoop._scope_facts(loop, here)
    assert "scope_return" not in here
    there = {"position": A, "dimension": OVERWORLD}
    BodyLoop._scope_facts(loop, there)
    assert there["scope_return"] == {"d": 2, "policy_rev": 1}
    options = {"stay": "x"}
    rq.scoped_out(options, there)
    assert "return_into" in options
    assert _k(store)["counts"]["I5_return_block_once"] == {"pass": 1}


def test_without_c_return_into_is_a_capability_gap_not_a_walk():
    from minebot.app.client_body_tools import _return_into

    class Untouched:
        def execute(self, action):
            raise AssertionError("dispatched")

    out = _return_into(Untouched(), {})
    assert out.success is False and out.reason == bc.UNVERIFIED and out.metrics["why"] == "no_scope"
    # No C or a C not yet watched: the option is not offered at all.
    facts = {"position": S, "dimension": OVERWORLD}
    store = _store(watched=False)
    store.apply(COLUMN, 0, via="t")
    loop = BodyLoop.__new__(BodyLoop)
    loop.runtime = type("R", (), {"body_constraints": store, "scope_overdue": lambda self: None})()
    BodyLoop._scope_facts(loop, facts)
    assert "scope_return" not in facts


def test_return_does_not_take_a_body_a_program_holds():
    """Chosen in an ordinary opportunity the return is ordinary work: a Body a program holds (P.hold) is not
    taken from it; the return answers body_busy and leaves the program holding."""
    runtime, store = _scoped_runtime(S)
    commit_next.take(runtime.body_control, "program-1", holder="agent_plan", role="agent_now")
    sent = []

    def execute(_tool, params, _context):
        sent.append(params)
        return ToolResult(True, "entered_scope", False).to_payload()

    try:
        out = _call(runtime, execute, 1)
    finally:
        runtime.close()
    assert ("body_busy" in str(out), sent) == (True, [])
    assert runtime.body_control.owns("program-1")


def test_a_return_protection_took_over_is_offered_again_from_the_same_cell():
    """Protection taking the Body is no failure of the route: the return is offered again there."""
    runtime, store = _scoped_runtime(S)

    def preempted(_tool, _params, _context):
        return ToolResult(False, "preempted", True, metrics={"position": S}).to_payload()

    assert _call(runtime, preempted, 1)["reason"] == "preempted"
    loop = BodyLoop.__new__(BodyLoop)
    loop.runtime = runtime
    here = {"position": S, "dimension": OVERWORLD}
    BodyLoop._scope_facts(loop, here)
    assert here["scope_return"] == {"d": 1, "policy_rev": 1}
    assert not [fields for name, fields in _rows(store.trace) if name == bc.BLOCK_EVENT]


def test_entering_r_before_a_route_is_bound_does_not_stop_the_return():
    """The client may sample d = 0 before it binds a route (no L yet): that is the entry into R, after which the box
    rules apply, not a lost route."""
    store = _column()
    store.start_motion("back", holder="life", tool=bc.RETURN)
    assert store.client_event(bc.ROUTE, {"op": "inside", "route": "a1", "action_id": "a1", "version": 0, "d": 0,
                                         "pos": [0, 64, 0], "policy_rev": store.binding().rev}) == []
    motion = store.motions["back"]
    assert motion.stopped is None and motion.inside
    # Inside R the box rules hold: a step out is stopped.
    assert _walk(store, "back", [E, S]) == [None, bc.STOP]
