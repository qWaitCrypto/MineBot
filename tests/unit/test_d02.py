"""Each physical write is traced with the claim, generation and dispatch it runs under, and each stop
with the dispatch it stops; the checker joins them by those keys and says pass, violation, unknown or
censored for each assertion, never a pass for a key it could not read."""
import asyncio
import threading

from minebot.brain.registry import RegisteredTool, ToolSidecar
from minebot.contract import ToolResult
from tools.check_trace_invariants import check_causal

from tests.unit.test_agent_runner_spine import FakeBody
from tests.unit.test_body_arbiter import _runtime


class _StoppableBody(FakeBody):
    """The native action reports itself stopped at once; the Python call unwinds later."""

    def confirm_control_idle(self):
        return {"native_stopped": True, "control_unknown": False}


def _tool():
    return RegisteredTool("craft_item", "Craft one item", {"type": "object"},
                          lambda _params: ToolResult(True, "crafted", False),
                          ToolSidecar("craft_item", mutating=True, body_scope=("inventory",)))


def _stopped_then_new_write():
    """A dispatch is stopped while its call is still unwinding, and another claim writes before it ends."""
    runtime = _runtime(_StoppableBody())
    tool, release = _tool(), threading.Event()

    def slow(_tool, _params, _context):
        release.wait(5)
        return ToolResult(True, "crafted", False).to_payload()

    def quick(_tool, _params, _context):
        return ToolResult(True, "crafted", False).to_payload()

    async def scenario():
        first = asyncio.create_task(runtime.run_tool(tool, slow, tool, {"intent": "craft"}, runtime.weld_context,
                                                     tool_call_id="old"))
        while not any(e["event"] == "body_action_started" for e in runtime.trace.snapshot()):
            await asyncio.sleep(0.01)
        await runtime.cancel_active_execution_with_facts("agent_call_arrived", claim_id="old")
        await runtime.run_tool(tool, quick, tool, {"intent": "craft"}, runtime.weld_context, tool_call_id="new")
        release.set()
        await asyncio.gather(first, return_exceptions=True)
        while sum(e["event"] == "body_action_finished" for e in runtime.trace.snapshot()) < 2:
            await asyncio.sleep(0.01)

    try:
        asyncio.run(asyncio.wait_for(scenario(), 10))
    finally:
        runtime.close()
    return runtime.trace.snapshot()


def verdicts(events, assertion):
    return [(r["verdict"], r["line"], r["cause_line"]) for r in check_causal(events)["results"]
            if r["assertion"] == assertion]


def line(events, event, **match):
    return next(i for i, e in enumerate(events, 1) if e["event"] == event
                and all(e.get(k) == v for k, v in match.items()))


def test_dispatch_stop_terminal_links_exact_generation():
    events = _stopped_then_new_write()
    old = line(events, "body_action_started", tool_call_id="old")
    new = line(events, "body_action_started", tool_call_id="new")
    stop, receipt = line(events, "execution_cancel_started"), line(events, "execution_cancelled")
    dispatch = events[old - 1]
    assert events[stop - 1]["dispatch_id"] == dispatch["dispatch_id"]
    assert events[stop - 1]["generation"] == dispatch["generation"]
    # The old call ends after the new write: only the stop receipt, by its keys, closes it first.
    assert line(events, "body_action_finished", tool_call_id="old") > new
    assert verdicts(events, "I2_stop_receipt") == [("pass", receipt, stop)]
    claimed = line(events, "body_control", op="claim", claim_id="old")
    assert verdicts(events, "I2_dispatch_closed")[0] == ("pass", old, claimed)

    # A receipt for another generation stops nothing of this dispatch: the new write overlaps it.
    for event in events:
        if event["event"] in ("execution_cancel_started", "execution_cancelled"):
            event["generation"] += 100
    assert ("violation", new, old) in verdicts(events, "I2_dispatch_closed")


def test_cut_interval_is_censored_missing_key_unknown():
    events = _stopped_then_new_write()
    new = line(events, "body_action_started", tool_call_id="new")
    cut = events[:new]
    assert verdicts(cut, "I2_dispatch_closed")[-1][:2] == ("censored", new)
    stop = line(events, "execution_cancel_started")
    assert verdicts(events[:stop - 1], "I2_stop_receipt") == []
    assert verdicts(events[:stop], "I2_stop_receipt") == [("censored", stop, None)]

    old = line(events, "body_action_started", tool_call_id="old")
    del events[old - 1]["dispatch_id"]
    assert verdicts(events, "I2_dispatch_closed")[0][:2] == ("unknown", old)
    counts = check_causal(events)["counts"]["I2_dispatch_closed"]
    assert counts.get("unknown") == 1 and "violation" not in counts


def test_duplicate_tool_call_id_is_not_a_step_key():
    """A call admitted again after its Body was released dispatches twice under one tool_call_id."""
    runtime = _runtime(FakeBody())
    tool = _tool()

    class Again:
        async def run(self, _tool, callback, args, *, readmit, claim_id, **_kw):
            callback(*args)
            runtime.body_control.settle(claim_id=claim_id)
            await readmit()
            return callback(*args)

    def quick(_tool, _params, _context):
        return ToolResult(True, "crafted", False).to_payload()

    runtime.call_supervisor = Again()
    try:
        asyncio.run(runtime.run_tool(tool, quick, tool, {"intent": "craft"}, runtime.weld_context,
                                     tool_call_id="same"))
    finally:
        runtime.close()
    events = runtime.trace.snapshot()
    starts = [e for e in events if e["event"] == "body_action_started"]
    assert [e["tool_call_id"] for e in starts] == ["same", "same"]
    assert len({e["dispatch_id"] for e in starts}) == 2
    assert starts[0]["generation"] != starts[1]["generation"]
    closed = verdicts(events, "I2_dispatch_closed")
    assert [v for v, *_ in closed] == ["pass", "pass"]
    assert closed[0][2] != closed[1][2]  # each dispatch answers to its own claim
