"""One writer of the last known Body state: the newest sample wins, whoever read it."""

from __future__ import annotations

from types import SimpleNamespace

from tests.unit.test_agent_runner_spine import FakeBody
from tests.unit.test_body_arbiter import _runtime


def _state(seq, health):
    return SimpleNamespace(bot="b", pos=(1.0, 64.0, 1.0), health=health, food=20, oxygen=300,
                           dimension="minecraft:overworld", time=1, inventory_counts={}, snapshot_seq=seq)


def test_an_older_sample_never_replaces_a_newer_one():
    runtime = _runtime(FakeBody())
    try:
        runtime._remember_body_state(_state(9, 12.0))
        runtime._remember_body_state(_state(8, 20.0))
        assert runtime.last_known_body_state["health"] == 12.0
        runtime._remember_body_state(_state(10, 18.0))
        assert runtime.last_known_body_state["health"] == 18.0
    finally:
        runtime.close()


def test_failed_refresh_without_a_sample_drops_the_old_context_text():
    import asyncio

    from minebot.app.runner import RuntimeRunContext

    runtime = _runtime(FakeBody())
    try:
        context = RuntimeRunContext(agent_context=runtime.agent_context, weld_context=runtime.weld_context,
                                    profile=None, runtime=runtime, instruction_preamble="STATE: health 20")

        async def fails(_read):
            raise TimeoutError

        runtime.run_read = fails
        asyncio.run(runtime._refresh_live_context(context))
        asyncio.run(runtime._refresh_live_context(context))
        assert context.instruction_preamble.startswith("BODY SAMPLE UNAVAILABLE")
        assert context.instruction_preamble.count("BODY SAMPLE UNAVAILABLE") == 1
        assert "STATE:" not in context.instruction_preamble
    finally:
        runtime.close()
