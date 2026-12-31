"""Missing and stale Body facts never pass for fresh numbers.

A sample without health or food says so instead of reading as 0; a real 0
stays 0; a failed native read keeps the last good sample, marked stale with
its age, and that old sample proves neither a death nor a settled step.
"""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import replace

from minebot.app import reflex_question as rq
from minebot.brain.modes import signalize_body_state
from minebot.contract.messages import BodyState
from minebot.game.real_client_body import RealClientBody
from minebot.game.real_client_ipc import RealClientIpcError
from tests.unit.test_agent_runtime_facts import _runtime
from tests.unit.test_home_dimension import loop_with
from tests.unit.test_real_client_body import FakeClientIpc

DROP = object()


class SampleIpc(FakeClientIpc):
    """Answers each state read with the next sample; an exception there is a failed read."""

    def __init__(self, *samples):
        super().__init__()
        self.samples = list(samples)

    def state(self):
        sample = self.samples.pop(0) if len(self.samples) > 1 else self.samples[0]
        if isinstance(sample, Exception):
            raise sample
        full = {**super().state(), **sample}
        return {key: value for key, value in full.items() if value is not DROP}


class Lane:
    async def run(self, function, *args):
        return function(*args)


def failed_read():
    return RealClientIpcError("IPC receive failed")


def context_states(*samples):
    body = RealClientBody("Bot", SampleIpc(*samples))
    try:
        return [body.get_context_state() for _ in samples]
    finally:
        body.close()


def agent_state_line(*samples):
    """The Agent's STATE line after one live-context refresh per sample, and what the work record observed."""
    runtime, wrapper, _ = _runtime(RealClientBody("Bot", SampleIpc(*samples)))
    observed = []
    records = runtime.work_records
    original = records.observe
    records.observe = lambda facts, **kw: (observed.append(dict(facts)), original(facts, **kw))[1]
    try:
        for _ in samples:
            asyncio.run(runtime._refresh_live_context(wrapper.context))
        text = wrapper.context.instruction_preamble
        return next(line for line in text.splitlines() if line.startswith("STATE: ")), observed
    finally:
        runtime.close()


def idle_body_words(facts):
    return rq.idle_state(facts, {"stay": "Stay where the Body is."})["body"]


def test_missing_health_and_food_are_not_zero():
    without = {"health": DROP, "food": DROP}
    body = RealClientBody("Bot", SampleIpc(without))
    try:
        state, facts = body.get_state(), body.get_reflex_facts()
    finally:
        body.close()
    assert state.health is None and state.food is None
    # Neither a death nor hunger nor low health comes from a value the client never sent.
    assert signalize_body_state(state) == []
    line, _ = agent_state_line(without)
    assert "health=unknown" in line and "food=unknown" in line
    assert not rq.dead(facts)
    words = idle_body_words(facts)
    assert "died" not in words and "Health is 0" not in words and "Hunger is 0" not in words
    assert "not reported" in words
    envelope = BodyState.from_envelope_data("Bot", True, {"pos": [0, 64, 0], "time": 0})
    assert envelope.health is None and envelope.food is None


def test_real_zero_survives_projection():
    zero = {"health": 0.0, "food": 0}
    body = RealClientBody("Bot", SampleIpc(zero))
    try:
        state, facts = body.get_state(), body.get_reflex_facts()
    finally:
        body.close()
    assert (state.health, state.food) == (0.0, 0)
    assert [signal.kind for signal in signalize_body_state(state)] == ["death_detected"]
    assert [signal.kind for signal in signalize_body_state(replace(state, health=20.0))] == ["survival_metric_red"]
    line, _ = agent_state_line(zero)
    assert "health=0.0 food=0 " in line
    assert rq.dead(facts)
    envelope = BodyState.from_envelope_data("Bot", True, {"pos": [0, 64, 0], "time": 0, "health": 0, "food": 0})
    assert (envelope.health, envelope.food) == (0.0, 0)


def test_failed_native_read_preserves_stale_not_proof(tmp_path):
    sampled = time.time() * 1000 - 12_000
    good = {"health": 7.0, "food": 3, "snapshot_seq": 41, "sampled_at_ms": sampled}

    # The Body keeps the last good sample, marked stale, never a zeroed or empty one.
    (fresh, _), (old, radar) = context_states(good, failed_read())
    assert not fresh.stale and old.stale and radar == ""
    assert (old.health, old.food, old.snapshot_seq, old.sampled_at_ms) == (7.0, 3, 41, sampled)
    assert not old.missing

    # The Agent reads the old numbers said as old, with their age; the work record never sees them again.
    line, observed = agent_state_line(good, failed_read())
    assert "health=7.0 food=3" in line
    assert re.search(r"stale: the latest Body read failed; this sample is 1[2-9] s old", line)
    assert len(observed) == 1

    # A last sample that showed health 0 proves no death once the read after it fails.
    (_, _), (dead_then, _) = context_states({**good, "health": 0.0}, failed_read())
    assert dead_then.stale and signalize_body_state(dead_then) == []

    # Decision's idle frame falls back on the last known state only as old facts.
    loop, _, _ = loop_with(tmp_path)
    loop.runtime.last_known_body_state = {"dimension": "minecraft:overworld", "pos": [0.5, 64.0, 0.5],
                                          "health": 0.0, "food": 3, "sampled_at_ms": sampled}

    def fail():
        raise failed_read()

    loop.runtime.body = type("Body", (), {"get_reflex_facts": staticmethod(fail)})()
    loop.runtime._read_lane = Lane()
    read = asyncio.run(loop._read_body_facts())
    assert read["health"] == 0.0 and read["stale"] is True
    assert not rq.dead(read)
    words = idle_body_words(read)
    assert "died" not in words
    assert re.search(r"The latest Body read failed; these facts are 1[2-9] s old", words)


def test_stale_facts_prove_no_calm():
    quiet = {"health": 20.0, "food": 20, "position": {"x": 0, "y": 64, "z": 0}}
    assert rq.calm(quiet)
    assert not rq.calm({**quiet, "stale": True})
    assert not rq.calm({**quiet, "stale": True}, since_s=5.0)


def test_until_waits_out_a_vital_read_as_unknown(tmp_path):
    """One sample inside an until() wait lacks health (or food): the condition is not known then, so the wait goes on
    and the next sample, which meets it, lets the program run its next step."""
    from minebot.app.reflex_tools import ReflexManager
    from tests.unit.test_body_program_manager import _program_runtime
    from tests.unit.test_reflex_tools import _until

    async def run(field, threshold, root):
        runtime, _, calls, _ = _program_runtime(root, route="sdk")
        manager = runtime.reflex_manager = ReflexManager(runtime)
        unknown = []

        def sample():
            facts = {"position": [0, 64, 0], "health": 20, "food": 20, "sampled_at_ms": time.time() * 1000}
            if manager._program_waits and not unknown:
                facts[field] = None
                unknown.append(field)
            return facts

        runtime.body.get_reflex_facts = sample
        manager.bind_loop(asyncio.get_running_loop())
        try:
            manager.agent_program(f"step(1)\nuntil(lambda: facts.{field} >= {threshold}, timeout=4, every=0.2, meanwhile='hold')"
                                  "\nstep(2)", "resume after vitals")
            assert await _until(lambda: any(e["event"] == "body_program_finished" for e in runtime.trace.events), 300)
            end = next(e for e in runtime.trace.events if e["event"] == "body_program_finished")
            return unknown, [call["x"] for call in calls], end
        finally:
            await runtime.body_loop.stop()
            await manager.close()
            runtime.close()

    for field, threshold in (("health", 18), ("food", 15)):
        root = tmp_path / field
        root.mkdir()
        unknown, steps, end = asyncio.run(run(field, threshold, root))
        assert (unknown, steps) == ([field], [1, 2]), end
        assert "not known" not in str(end), end


def test_ladder_move_reaches_tool_diagnostics_and_the_next_live_context(tmp_path):
    from types import SimpleNamespace

    from minebot.app.phase1_runtime import _read_state_tool
    from minebot.app.runner import RuntimeRunContext, sdk_tool_for
    from minebot.brain.lifecycle import LifecycleState
    from tests.unit.test_body_program_manager import _program_runtime, _until
    from tests.unit.test_item_programs import WOOD, _manager

    async def scenario():
        runtime, _, calls, _ = _program_runtime(tmp_path, route="sdk")
        # A read reply can be overtaken by a sample pushed while a ladder step runs.
        first = {"snapshot_seq": 1, "position": [4.5, 54.0, 9.5], "health": 20.0}
        ipc = SampleIpc(first)
        body = runtime.body = runtime.weld_context.body = RealClientBody("Bot", ipc)
        runtime_context = RuntimeRunContext(agent_context=runtime.agent_context, weld_context=runtime.weld_context,
                                            profile=runtime.mode_runtime.profile_for(LifecycleState.ACTIVE),
                                            trace=runtime.trace, runtime=runtime)
        wrapper = SimpleNamespace(context=runtime_context)
        manager = runtime.reflex_manager = _manager(runtime)
        run_tool = runtime.run_tool

        async def move(*args, **kwargs):
            result = await run_tool(*args, **kwargs)
            body._on_lifecycle_event({"name": "state_snapshot", "data": {
                **ipc.state(), "position": [4.5, 61.0, 9.5], "health": 17.0,
                "inventory": {"coal": 3}, "snapshot_seq": 2}})
            return result

        runtime.run_tool = move
        runtime.life_store.update_project("upsert", WOOD, expected_revision=0, reason="t")
        try:
            _, before = await runtime._live_context_item(runtime_context)
            assert "pos=(4.5, 54.0, 9.5)" in before["content"]
            assert manager.start_project(WOOD) is not None
            assert await _until(lambda: runtime.life_store.project_results("wood"))
            assert [(call["tool"], call["holder"]) for call in calls] == [("step", "life")]

            newest = runtime.last_known_body_state
            assert (newest["pos"], newest["snapshot_seq"]) == ([4.5, 61.0, 9.5], 2)
            assert (newest["health"], newest["inventory_counts"]) == (17.0, {"coal": 3})
            result = await sdk_tool_for(_read_state_tool(body)).on_invoke_tool(wrapper, '{}')
            assert result["summary"]["pos"] == newest["pos"]
            [decision] = [e for e in runtime.trace.events if e["event"] == "tool_decision_context"]
            assert decision["last_known_body_state"] == newest
            _, after = await runtime._live_context_item(runtime_context)
            state = next(line for line in after["content"].splitlines() if line.startswith("STATE:"))
            assert "pos=(4.5, 61.0, 9.5)" in state
            assert "health=17.0" in state
            assert "pos=(4.5, 54.0, 9.5)" not in after["content"]
        finally:
            await runtime.body_loop.stop()
            await manager.close()
            runtime.close()

    asyncio.run(scenario())


def test_a_failed_read_marks_responses_state_stale():
    """Both routes say the age of the latest available sample after a failed read."""
    from types import SimpleNamespace

    from minebot.app.prompt_cache import is_current_context_item
    from minebot.app.responses_kernel import ResponsesKernel
    from tests.unit.test_responses_kernel import created, terminal

    good = {"health": 7, "food": 6, "snapshot_seq": 1, "sampled_at_ms": time.time() * 1000 - 10_000}
    back = {**good, "health": 19, "food": 18, "snapshot_seq": 2, "sampled_at_ms": time.time() * 1000}

    class Stream:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def __aiter__(self):
            for event in (created("t"), terminal("t")):
                yield SimpleNamespace(model_dump=lambda event=event, **kw: event)

    async def bodies():
        runtime, _, _ = _runtime(RealClientBody("Bot", SampleIpc(good, failed_read(), back)))
        requests = []

        async def capture(**payload):
            requests.append(payload["input"])
            return Stream()

        kernel = ResponsesKernel(client=SimpleNamespace(responses=SimpleNamespace(create=capture)), model="test",
                                 instructions=runtime._responses_instructions, tools=runtime._responses_tools,
                                 context=runtime._responses_context_parts, invoke=None, speak=lambda text: None,
                                 emit=runtime.trace.emit, transport="http")
        try:
            lines = []
            for turn in range(3):
                await asyncio.wait_for(kernel.run(f"look {turn}"), timeout=5)
                [live] = [item for item in requests[-1] if is_current_context_item(item)]
                [state] = [line for line in live["content"].splitlines() if line.startswith("STATE: ")]
                lines.append(state)
            return lines
        finally:
            await kernel.close()
            runtime.close()

    fresh, old, again = asyncio.run(bodies())
    assert "stale:" not in fresh and "stale:" in old and "stale:" not in again
    assert "health=7.0" in old and "health=19.0" in again
