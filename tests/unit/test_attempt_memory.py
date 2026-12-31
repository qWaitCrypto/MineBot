"""One attempt memory at the Body gateway: every controller's calls are remembered, and a
work call that would only repeat a failure from the same place is not sent."""

from __future__ import annotations

from minebot.app import commit_next

import asyncio

from minebot.app.body_program import Result as ProgramResult
from minebot.brain.registry import RegisteredTool, ToolSidecar
from minebot.contract import ToolResult

from tests.unit.test_agent_runner_spine import FakeBody
from tests.unit.test_body_arbiter import _runtime

HERE = {"position": [0.5, 64.0, 0.5], "dimension": "minecraft:overworld"}


def _tool(name="collect_resource"):
    return RegisteredTool(name, name, {"type": "object"}, lambda _p: ToolResult(True, "ok", False),
                          ToolSidecar(name, mutating=True, body_scope=("world",)))


def _calls(runtime, reasons, *, holder="life", facts=HERE, during=None, claim=None):
    """Send the same call once per reason; returns the payloads and how many reached the Body."""
    sent = []

    def execute(_tool, params, _context):
        sent.append(params)
        if during:
            during()
        reason = reasons[len(sent) - 1]
        return ToolResult(reason == "collected", reason, True).to_payload()

    async def go():
        out = []
        for index in range(len(reasons)):
            runtime.body_loop._latest_facts = dict(facts)
            out.append(await runtime.run_tool(
                _tool(), execute, _tool(), {"item": "coal", "count": 4, "intent": "coal for torches"},
                runtime.weld_context, tool_call_id=f"call-{index}", claim_holder=holder, body_claim_id=claim))
        return out

    return asyncio.run(go()), sent


def test_a_work_call_that_failed_twice_here_is_not_sent_a_third_time():
    payloads, sent = _calls(_runtime(FakeBody()), ["no_progress", "no_progress", "no_progress"])
    assert len(sent) == 2
    assert payloads[2]["success"] is False and payloads[2]["reason"] == "same_as_before:no_progress"
    program_view = ProgramResult.from_payload("collect_resource", payloads[2])
    assert not program_view and program_view.repeat == 2


def test_the_same_call_from_another_place_is_sent_again():
    runtime = _runtime(FakeBody())
    _calls(runtime, ["no_progress", "no_progress"])
    far = {**HERE, "position": [40.5, 64.0, 0.5]}
    payloads, sent = _calls(runtime, ["collected"], facts=far)
    assert len(sent) == 1 and payloads[0]["success"] is True


def test_a_completion_that_changed_nothing_is_a_no_effect_end_of_the_same_run():
    """A call that completes and says it changed nothing (a seal of a sealed shell, sent once a second through whole
    nights) is counted as the failures are, so the same loop's third call is not sent."""
    runtime = _runtime(FakeBody())
    sent = []

    def execute(_tool, params, _context):
        sent.append(params)
        return ToolResult(True, "already_enough", False).to_payload()

    async def go():
        out = []
        for index in range(3):
            runtime.body_loop._latest_facts = dict(HERE)
            out.append(await runtime.run_tool(
                _tool(), execute, _tool(), {"item": "coal", "count": 4, "intent": "coal for torches"},
                runtime.weld_context, tool_call_id=f"coal-{index}", claim_holder="life"))
        return out

    payloads = asyncio.run(go())
    assert len(sent) == 2 and payloads[2]["reason"] == "same_as_before:already_enough"


def test_only_a_measured_obstruction_withholds_the_walk_home_until_the_body_moves():
    """One memory for every controller: the Agent's own walk home that just failed is the walk an idle frame
    would offer, while the Body is where it was."""
    from tests.unit.test_home_arrival import TUNNEL, _facts

    loop = _runtime(FakeBody()).body_loop
    facts = _facts({"pos": [171, 70, 166]}, **TUNNEL)
    options = {"go_home": "Walk home.", "stay": "Stay."}
    action = loop._default_action("go_home", {"facts": facts})
    assert action is not None
    loop.note_attempt(action, facts, {"success": False, "reason": "no_route_found"})
    # A failed route search alone is not proof that the way is blocked.
    assert loop._without_failed_repeat(facts, dict(options)) == options
    loop.note_attempt(action, facts, {"success": False, "reason": "no_route_found",
                                     "metrics": {"blocked_cells": [[171, 66, 166]]}})
    assert list(loop._without_failed_repeat(facts, dict(options))) == ["stay"]
    moved = {**facts, "position": [171.5, 65.0, 165.5]}
    assert "go_home" in loop._without_failed_repeat(moved, dict(options))


def test_a_success_ends_the_run():
    payloads, sent = _calls(_runtime(FakeBody()), ["no_progress", "collected", "no_progress", "no_progress"])
    assert len(sent) == 4


def test_protection_is_never_held_back_by_the_memory():
    payloads, sent = _calls(_runtime(FakeBody()), ["no_progress"] * 4, holder="threat")
    assert len(sent) == 4


def test_work_protection_had_to_take_the_body_from_is_not_resumed_as_it_was():
    runtime = _runtime(FakeBody())

    def protection_takes():
        # Protection stops the work's call and holds the Body when the call ends.
        runtime.body_control.settle(claim_id="call-0")
        commit_next.take(runtime.body_control, "protect-1", holder="threat")

    _calls(runtime, ["cancel_requested"], during=protection_takes)
    runtime.body_control.settle(claim_id="protect-1")
    payloads, sent = _calls(runtime, ["collected"])
    assert sent == [] and payloads[0]["reason"] == "same_as_before:preempted:protection"


def test_a_stop_by_the_work_itself_is_not_a_failure():
    payloads, sent = _calls(_runtime(FakeBody()), ["cancel_requested", "cancel_requested", "collected"])
    assert len(sent) == 3


def test_the_agents_new_program_after_protection_took_the_body_is_sent_and_hears_what_happened_before():
    """An explicit Agent call is the Agent's decision: the memory says what happened here before as a fact in
    its result, and does not refuse it. Protection took the Body from the old program's step; the Agent wrote
    a new program after seeing that."""
    runtime = _runtime(FakeBody())

    def protection_takes():
        runtime.body_control.settle(claim_id="activity-old")
        commit_next.take(runtime.body_control, "protect-1", holder="threat")

    _calls(runtime, ["cancel_requested"], holder="agent_plan", claim="activity-old", during=protection_takes)
    runtime.body_control.settle(claim_id="protect-1")
    payloads, sent = _calls(runtime, ["collected"], holder="agent_plan", claim="activity-new")
    assert len(sent) == 1 and payloads[0]["success"] is True
    assert payloads[0]["metrics"]["same_as_before"] == {"reason": "preempted:protection", "count": 1}
    program_view = ProgramResult.from_payload("collect_resource", payloads[0])
    assert program_view and program_view.repeat == 1


def test_a_loop_inside_one_agent_program_is_still_stopped_where_it_only_repeats():
    """An automatic retry (the same program calling again) is still not sent: the hard stop keeps a loop from
    spinning on a failure that nothing has changed."""
    payloads, sent = _calls(_runtime(FakeBody()), ["no_progress"] * 3, holder="agent_plan", claim="activity-1")
    assert len(sent) == 2 and payloads[2]["reason"] == "same_as_before:no_progress"


def test_a_failure_for_any_item_makes_a_loop_over_items_one_run():
    """A discard with no landing here fails for every item (fails_for_any): a program looping over junk kinds sends two
    and the rest come back same_as_before; a later program hears the run in its result."""
    runtime = _runtime(FakeBody())
    sent = []

    def execute(_tool, params, _context):
        sent.append(params)
        return ToolResult(False, "enclosed_tunnel", False,
                          metrics={"dropped_count": 0, "fails_for_any": ["item", "count"]}).to_payload()

    async def go(items, claim):
        out = []
        for index, item in enumerate(items):
            runtime.body_loop._latest_facts = dict(HERE)
            out.append(await runtime.run_tool(
                _tool("discard_item"), execute, _tool("discard_item"),
                {"item": item, "count": 8, "away_from": [[-5, 64, 0]], "intent": "a free slot"},
                runtime.weld_context, tool_call_id=f"{claim}-{index}", claim_holder="agent_plan", body_claim_id=claim))
        return out

    payloads = asyncio.run(go(["andesite", "diorite", "tuff", "gravel"], "program-1"))
    assert [params["item"] for params in sent] == ["andesite", "diorite"]
    assert [payload["reason"] for payload in payloads[2:]] == ["same_as_before:enclosed_tunnel"] * 2
    # Another program is the Agent's new decision: sent, with what happened here before in its result.
    payloads = asyncio.run(go(["granite"], "program-2"))
    assert sent[-1]["item"] == "granite"
    assert payloads[0]["metrics"]["same_as_before"]["reason"] == "enclosed_tunnel"


def test_frame_refresh_keeps_one_places_failure_only_for_the_same_unchanged_work():
    """A live frame normally lands between two calls of a ladder program, including in a shaft."""
    runtime = _runtime(FakeBody())
    sent = []
    loop = runtime.body_loop
    claim = "project-gear-1"

    def execute(tool, params, _context):
        sent.append((tool.name, params.get("item")))
        if tool.name != "discard_item":
            return ToolResult(True, "opened", False).to_payload()
        return ToolResult(False, "enclosed_tunnel", False,
                          metrics={"dropped_count": 0, "fails_for_any": ["item", "count"]}).to_payload()

    async def call(item, *, at=HERE, route=-5):
        # Rebuilding Decision's options is a read. The work just tried need not be an option there.
        loop._latest_facts = dict(at)
        loop._same_failure_fact(at)
        tool = _tool("discard_item" if item else "clear_area")
        params = {"item": item, "count": len(item), "away_from": [[route, 64, 0]]} if item else {}
        params["intent"] = "free a slot" if item else "open a side passage"
        return await runtime.run_tool(tool, execute, tool, params, runtime.weld_context,
                                      tool_call_id=f"{claim}-{item}", claim_holder="life", body_claim_id=claim,
                                      retain_claim=True)

    async def run():
        assert (await call("granite"))["reason"] == "enclosed_tunnel"
        assert (await call("andesite"))["reason"] == "enclosed_tunnel"
        assert (await call("dirt"))["reason"] == "same_as_before:enclosed_tunnel"
        assert len(sent) == 2
        await call("gravel", route=6)
        assert sent[-1][1] == "gravel"
        await call("sandstone", route=6)
        one_over = {**HERE, "position": [1.5, 64.0, 0.5]}
        await call("sand", at=one_over, route=6)
        assert sent[-1][1] == "sand"
        await call("coarse_dirt", at=one_over, route=6)
        await call(None, at=one_over)
        await call("terracotta", at=one_over, route=6)
        assert sent[-2:] == [("clear_area", None), ("discard_item", "terracotta")]
        await call("diorite", at=one_over, route=6)
        runtime.body_control.settle(claim_id=claim)
        loop._same_failure_fact(one_over)
        assert loop.repeat_of(("discard_item", {"item": "tuff", "count": 2, "away_from": [[6, 64, 0]]}),
                              one_over) is None

    asyncio.run(run())
