"""A free Body works its ladder at once: nothing holds it back for the Agent's answer.

When the Agent's program lets go of the Body, or Decision calls the Agent, the Agent's next turn may take a while.
Meanwhile the Body is free and its own work (the ladder's items, started by the idle opportunity) goes on, the items
that walk as well as the ones in place. Only the Agent's own word keeps a free Body still: a program wait with
meanwhile='hold' keeps the ladder's items off it until the program goes on.
"""

from __future__ import annotations

import asyncio
import time

from minebot.app import body_constraints, commit_next, wake_channel
from minebot.app import reflex_question as rq
from minebot.app.reflex_tools import ReflexManager
from minebot.brain.registry import RegisteredTool, ToolSidecar
from minebot.contract import ToolResult

from tests.unit.test_agent_runner_spine import FakeBody
from tests.unit.test_body_arbiter import _runtime
from tests.unit.test_body_program_manager import _events, _program_runtime
from tests.unit.test_reflex_tools import _until
from tests.unit.test_successor_prepared import Decision, STONE

HERE = [0.5, 64.0, 0.5]
IRON = "r = look()\nmove_to(pos=[80, 12, 3])"


def _tool(name):
    return RegisteredTool(name, name, {"type": "object"}, lambda _p: ToolResult(True, "ok", False),
                          ToolSidecar(name, mutating=True, body_scope=("blocks",)))


def _agent_program_ends(runtime, cause=None):
    """The Agent's program held the Body and let go of it."""
    commit_next.take(runtime.body_control, "agent-program", holder="agent_plan", role="agent_now")
    runtime.body_control.settle(claim_id="agent-program", cause=cause)


def _decision_calls_agent(runtime):
    runtime.post_wake(wake_channel.event(None, wake_channel.DECISION_CALLED, "Decision called you."))


async def _life_step(runtime, name, sent, call_id, **arguments):
    tool = _tool(name)

    def execute(_tool, params, _context):
        sent.append(name)
        return ToolResult(True, "done", False).to_payload()

    runtime.last_known_body_state = {"position": list(HERE), "dimension": "minecraft:overworld"}
    return await runtime.run_tool(tool, execute, tool, {"intent": "the ladder's item", **arguments},
                                  runtime.weld_context, tool_call_id=call_id, claim_holder="life")


def _run(runtime, scenario):
    try:
        return asyncio.run(scenario())
    finally:
        runtime.close()


def test_the_idle_options_offer_a_walking_ladder_item_at_once_while_the_agent_decides(monkeypatch):
    """The Agent's program has just let go of the Body and the turn it woke is still in progress: the ladder's item
    whose program walks off is offered in the very next frame, beside the items that work in place."""
    runtime = _runtime(FakeBody())
    projects = [{"id": "torches", "program": {"code": "craft_item(item='torch', count=8)"}},
                {"id": "iron", "program": {"code": IRON}}]
    assert body_constraints.program_moves(IRON, HERE)
    offered = {"need_torches": "", "need_iron": "", "return_into": "", "stay": "", "call_agent": "", "engage": ""}
    monkeypatch.setattr(rq, "idle_options", lambda _facts: dict(offered))
    facts = {"position": list(HERE), "dimension": "minecraft:overworld", "life_profile": {"projects": projects}}
    try:
        loop = runtime.body_loop
        _agent_program_ends(runtime)
        runtime.agent_thinking = True      # the turn the program's end woke
        assert loop._idle_options(facts) == offered
        _decision_calls_agent(runtime)     # Decision calling the Agent holds nothing back either
        assert loop._idle_options(facts) == offered
    finally:
        runtime.close()


def test_the_body_s_own_walk_is_sent_at_once_while_the_agent_decides():
    runtime = _runtime(FakeBody())
    sent = []

    async def scenario():
        runtime.agent_thinking = True
        _agent_program_ends(runtime)
        first = await asyncio.wait_for(_life_step(runtime, "move_to", sent, "life-walk", pos=[40, 64, 0]), 1.0)
        _decision_calls_agent(runtime)
        second = await asyncio.wait_for(_life_step(runtime, "explore_for", sent, "life-explore",
                                                   entity_targets=["sheep"]), 1.0)
        return first, second

    first, second = _run(runtime, scenario)
    assert sent == ["move_to", "explore_for"]
    assert first["success"] is True and second["success"] is True


def _ladder_world(tmp_path):
    runtime, _, calls, _ = _program_runtime(tmp_path, route='sdk', gates={})
    runtime.body.get_reflex_facts = lambda: {
        'time': 1000, 'sampled_at_ms': time.time() * 1000, 'health': 20, 'food': 20,
        'dimension': 'minecraft:overworld', 'pos': [0, 64, 0], 'inventory': {}, 'inventory_complete': True}
    runtime.life_store.update_project('upsert', STONE, expected_revision=0, reason='test')
    manager = runtime.reflex_manager = ReflexManager(runtime)
    manager.bind_loop(asyncio.get_running_loop())
    loop = runtime.body_loop
    loop.attach_life_store(runtime.life_store)
    offered = []

    class Capture(Decision):
        async def ask(self, payload, **kwargs):
            for question in payload.get('questions', {}).values():
                if 'need_stone' in (question.get('criteria') or {}):
                    offered.append(time.monotonic())
            return await super().ask(payload, **kwargs)

    loop._client = runtime.decision_client = Capture(lambda: False)
    return runtime, manager, loop, calls, offered


def test_after_the_agent_s_program_lets_go_the_ladder_item_starts_at_once_while_the_turn_goes_on(tmp_path):
    async def scenario():
        runtime, manager, loop, calls, offered = _ladder_world(tmp_path)
        try:
            manager.agent_program("step(1)", "one step")
            assert await _until(lambda: _events(runtime, "body_program_finished"), steps=300)
            runtime.agent_thinking = True      # the turn the program's end woke is still deciding
            ended = time.monotonic()
            await loop.start()
            loop.frame_now()
            assert await _until(lambda: 3 in [call['x'] for call in calls], steps=300)
            assert time.monotonic() - ended < 2.0
            assert not [row for row in runtime.trace.snapshot() if row["event"] == "body_waits_for_agent"]
        finally:
            await loop.stop()
            await manager.close()

    asyncio.run(scenario())


def test_a_held_wait_keeps_the_ladder_item_off_the_body_while_the_agent_thinks(tmp_path):
    async def scenario():
        runtime, manager, loop, calls, offered = _ladder_world(tmp_path)
        try:
            manager.agent_program("step(1)\nuntil(lambda: facts.time >= 20000, timeout=600, meanwhile='hold')",
                                  "hold here")
            assert await _until(lambda: runtime.work_records.current is not None
                                and isinstance(runtime.work_records.current.execution.wait, dict), steps=300)
            runtime.agent_thinking = True
            await loop.start()
            loop.frame_now()
            await asyncio.sleep(0.3)
            assert offered == []
            assert 3 not in [call['x'] for call in calls]
        finally:
            await loop.stop()
            await manager.close()

    asyncio.run(scenario())


def test_decision_s_calls_on_an_unchanged_situation_wake_the_agent_once_until_it_reads_them():
    """Decision may answer call_agent frame after frame while nothing changes; each answer is kept in the log, and
    one wake is sent for all of them until the Agent reads the log (wake_channel.WakeChannel.announce)."""
    channel = wake_channel.WakeChannel()
    wakes = []
    for _ in range(5):
        channel.post(wake_channel.event(None, wake_channel.DECISION_CALLED, "Decision chose to call you."))
        wakes.append(channel.announce())
    assert wakes[0] is not None and wakes[0]["kinds"] == [wake_channel.DECISION_CALLED]
    assert wakes[1:] == [None] * 4
    channel.post(wake_channel.event(None, wake_channel.DECISION_CALLED, "Decision chose to call you."))
    assert channel.announce() is None      # still unread: the pending wake covers it
    assert channel.take_events() is not None
    channel.post(wake_channel.event(None, wake_channel.DECISION_CALLED, "Decision chose to call you."))
    assert channel.announce() is not None  # read, then called again: a new wake
