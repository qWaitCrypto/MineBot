"""Every Body action the Agent hears of names who started it: one of its rules, a ladder item, its own
call, or the Body's own fight-back, as words in the live context and notices and as started_by."""

from __future__ import annotations

import asyncio
import time

import pytest

import minebot.app.direct_call_supervision as supervision_module
from minebot.app.wake_channel import event_lines
from minebot.brain.registry import execute_tool
from tests.unit.test_body_loop_agent_where import FIGHT, HurtIpc, _fighting, _ledger
from tests.unit.test_direct_call_supervision import make_runtime
from tests.unit.test_reflex_tools import _until
from tests.unit.frame_answers import answering


@pytest.fixture
def fast_frames(monkeypatch):
    monkeypatch.setattr(supervision_module, "FAST_COMPLETION_GRACE_S", 0)
    monkeypatch.setattr(supervision_module, "FACT_FRAME_INTERVAL_S", .01)


def _running_source(tmp_path, context, *, project=None):
    """What the live context says of a fight started under this supervision context, while it runs."""
    async def run():
        runtime, _ = make_runtime(HurtIpc(progressing=False))
        loop = runtime.body_loop
        ledger = _ledger(tmp_path)
        ledger.update({"rules": [FIGHT]}, expected_revision=0, reason="fight blazes")
        if project is not None:
            ledger.update_project("upsert", project, expected_revision=1, reason="rods")
        loop._life_store = ledger

        async def judge(*_args, **_kwargs):
            return "keep_going"

        loop.judge = answering(judge)
        tool = _fighting(runtime, [], .6)
        try:
            job = asyncio.create_task(runtime.run_tool(
                tool, execute_tool, tool, {"target": "nearest_hostile", "intent": "the blaze is dead"},
                runtime.weld_context, tool_call_id="fight", timeout_s=4, supervision_context=context))
            assert await _until(lambda: (runtime.background_work() or {}).get("body_action") is not None)
            source = runtime.background_work()["body_action"]
            await asyncio.wait_for(job, 4)
            return source
        finally:
            await runtime.aclose()

    return asyncio.run(run())


def test_a_fight_started_from_rule_1_names_rule_1_with_its_words(fast_frames, tmp_path):
    source = _running_source(tmp_path, {"is_reflex_action": True, "reflex_action_choice": "rule_1"})
    assert source["started_by"] == "rule:1" and source["written_at"]
    assert source["started_by_words"].startswith('started by your rule 1 ("a blaze comes at the Body", written ')


def test_a_built_in_fight_is_the_bodys_own_fight_back(fast_frames, tmp_path):
    source = _running_source(tmp_path, {"is_reflex_action": True, "reflex_action_choice": "engage"})
    assert source == {"started_by": "builtin:engage",
                      "started_by_words": "started by the Body's own fight-back (no rule of yours)"}


def test_a_ladder_item_step_names_its_item(fast_frames, tmp_path):
    source = _running_source(tmp_path, {"is_ladder_item": True, "item_id": "rods"},
                             project={"id": "rods", "intent": "6 blaze_rod in the inventory"})
    assert source["started_by"] == "item:rods" and source["written_at"]
    assert source["started_by_words"].startswith("started by your ladder item rods (written ")


def test_an_agent_call_says_it_is_the_agents_call(fast_frames, tmp_path):
    source = _running_source(tmp_path, {"is_agent_call": True})
    assert source == {"started_by": "agent_call", "started_by_words": "started by your call"}


def test_a_protection_result_notice_names_the_rule_that_started_it(fast_frames, tmp_path):
    async def run():
        runtime, _ = make_runtime(HurtIpc(progressing=False))
        loop = runtime.body_loop
        ledger = _ledger(tmp_path)
        ledger.update({"rules": [FIGHT]}, expected_revision=0, reason="fight blazes")
        loop._life_store = ledger
        async def judge(*_args, **_kwargs):
            return "keep_going"

        loop.judge = answering(judge)
        tool = _fighting(runtime, [], .8)
        try:
            job = asyncio.create_task(runtime.run_tool(
                tool, execute_tool, tool, {"target": "nearest_hostile", "intent": "the blaze is dead"},
                runtime.weld_context, tool_call_id="rule-fight", timeout_s=4,
                supervision_context={"is_reflex_action": True, "reflex_action_choice": "rule_1"}))
            await asyncio.sleep(.3)
            # The Agent heals first: the running fight's rule no longer holds, and protection ends.
            ledger.update({"rules": [{**FIGHT, "where": {"health": {"at_least": 16}}}]}, expected_revision=1,
                          reason="heal first")
            await asyncio.wait_for(job, 4)
            return [row for row in runtime.wake_channel.log.since(0) if row["kind"] == "protection_result"]
        finally:
            await runtime.aclose()

    ended = asyncio.run(run())
    assert ended
    [line] = event_lines(ended[:1])
    assert 'started by your rule 1 ("a blaze comes at the Body", written ' in line


@pytest.mark.parametrize("order", [(0, 1), (1, 0), (1, 2, 0), (0, 1, 2), (2, 1, 0)])
def test_only_still_live_supervisors_are_restored_on_handoff(monkeypatch, order):
    # The interrupted food walk finished before its protective move.
    # Expiring the parent must also work with a second overlapping handoff.
    async def run():
        from types import SimpleNamespace

        runtime, _ = make_runtime(HurtIpc(progressing=False))
        loop = runtime.body_loop
        gates = [asyncio.Event() for _ in order]
        entered = [asyncio.Event() for _ in order]
        indices = iter(range(len(order)))
        jobs = []

        async def gated(invoke, **kwargs):
            i = next(indices)
            entered[i].set()
            await gates[i].wait()
            return invoke()

        monkeypatch.setattr(supervision_module, "FAST_COMPLETION_GRACE_S", 10)
        monkeypatch.setattr(runtime.execution_lane, "run", gated)
        sources = ["item:food", "builtin:move_away", "builtin:melee"]
        try:
            for i in range(len(order)):
                context = ({"is_plan": True, "is_ladder_item": True, "item_id": "food"} if i == 0 else
                           {"is_reflex_action": True, "started_by": sources[i]})
                tool = SimpleNamespace(name=("move_to", "move_away", "engage_entity")[i])
                jobs.append(asyncio.create_task(loop.run(tool, lambda: None, (), call_id=str(i), timeout_s=4,
                                                         supervision_context=context)))
                await asyncio.wait_for(entered[i].wait(), 2)
            active = set(order)
            for i in order:
                gates[i].set()
                await asyncio.wait_for(jobs[i], 2)
                active.remove(i)
                work = runtime.background_work() or {}
                if active:
                    assert work["body_action"]["started_by"] == sources[max(active)]
                else:
                    assert "body_action" not in work and loop.current is None
        finally:
            for gate in gates:
                gate.set()
            await asyncio.gather(*jobs, return_exceptions=True)
            await runtime.aclose()
    asyncio.run(run())
