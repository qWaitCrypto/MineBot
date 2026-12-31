"""An Agent's program waiting for the Body while protection's episode only waits for calm takes the Body.

Between protection's actions its result frame can leave nothing but going back to the work it stopped, and a resume
waits for calm. Under a skeleton's fire calm never comes: the Agent's seal waited behind the episode until the Body
died. The waiting program is newer work of the Agent's, so it takes the Body then, through the one table, and the
episode ends with it."""
import asyncio
import time

import pytest

from minebot.app import commit_next
from minebot.app.reflex_tools import ReflexManager
from tests.unit._exposure_facts import cell, facts as exposed, source


def _rows(runtime):
    return [row if isinstance(row, dict) else {"event": row[0], **row[1]} for row in runtime.trace.events]


def test_a_waiting_program_takes_the_body_from_an_episode_that_only_waits_for_calm(monkeypatch, tmp_path):
    import minebot.app.direct_call_supervision as supervision_module
    from minebot.app import reflex_question as rq
    from minebot.app.body_loop import holder_of
    from minebot.app.life_profile import LifeStore
    from minebot.app.runtime_state import RuntimeScope
    from minebot.brain.registry import RegisteredTool, ToolSidecar
    from minebot.contract import ToolResult
    from minebot.contract.execution import current_tool_observation, execution_checkpoint
    from tests.unit.frame_answers import answering
    from tests.unit.test_direct_call_supervision import ResetGenericCallIpc, make_runtime
    from tests.unit.test_reflex_tools import _until

    monkeypatch.setattr(supervision_module, "FAST_COMPLETION_GRACE_S", 0)
    monkeypatch.setattr(supervision_module, "FACT_FRAME_INTERVAL_S", .01)
    skeleton = {"id": "skeleton", "type": "minecraft:skeleton", "hostile": True, "name": "Skeleton", "dist": 15.1,
                "pos": [15.5, 64.0, .5]}
    # Hurt a moment ago and still in the skeleton's line of fire: never calm.
    danger = {"position": [.5, 64.0, .5], "health": 4, "health_before": 8, "hurt_source": {"id": "skeleton"},
              "entities": [skeleton], **exposed(here=cell([source("skeleton", "Skeleton", "shot", 1.3, 4.0)]))}

    async def run():
        runtime, _ = make_runtime(ResetGenericCallIpc(progressing=False), route="sdk")
        runtime.life_store = LifeStore(tmp_path, RuntimeScope("s", "w", "Bot"))
        loop = runtime.body_loop
        runtime.notify_reflex_fact = lambda _fact: None
        acts, sealed = [], []

        async def protect(chosen, record=None, **_kwargs):
            acts.append(chosen.choice)
            commit_next.take(runtime.body_control, f"act-{len(acts)}", holder=holder_of(chosen))
            runtime.body_control.settle(claim_id=f"act-{len(acts)}")
            return chosen, {"success": False, "reason": "not_farther"}, f"act-{len(acts)}"

        async def read_now(**_kwargs):
            return dict(danger)

        async def judge(call_id, tool, params, execution, idle_s, **kwargs):
            if kwargs["purpose"] == "default_result_frame":
                # Only going back is offered between actions: the frame's resume, which waits for calm.
                return rq.FrameChoice("resume", "q")
            if kwargs["purpose"] == "result_frame":
                return "next_step"
            if kwargs["purpose"] != "running_frame":
                return "unknown"
            return "move_away" if not acts else "keep_going"

        def work(_params):
            _call_id, notify = current_tool_observation()
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                notify({**danger, "pathing": True, "navigation": {"pathing": True, "path_position": 0},
                        "moved": time.monotonic()})
                time.sleep(.02)
                execution_checkpoint()
            return ToolResult(True, "work_completed", False)

        def seal(_params):
            sealed.append(loop.protection_episode() is None)
            return ToolResult(True, "sealed", False)

        loop._execute_protection, loop._read_idle_facts, loop.judge = protect, read_now, answering(judge)
        for name, call, about in (("go_to_surface", work, "Climb to the surface."), ("seal_here", seal, "Seal in.")):
            runtime.registry.register(RegisteredTool(
                name, about, {"type": "object", "additionalProperties": True}, call,
                ToolSidecar(name, True, source="test", body_scope=("moveTo",), timeout_s=5),
                supervision_explanation="Work until the declared result is reached."))
        runtime.registry.register(RegisteredTool(
            "move_away", "move_away", {"type": "object", "additionalProperties": True},
            lambda _params: ToolResult(True, "done", False),
            ToolSidecar("move_away", True, source="test", body_scope=("moveTo",), timeout_s=2)))
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        try:
            assert manager.agent_program("go_to_surface()", "on the surface", tool_call_id="climb")["success"]
            assert await _until(lambda: acts == ["move_away"], steps=400)
            assert await _until(lambda: getattr(loop, "_waiting_for_calm", None) is not None, steps=400)
            receipt = manager.agent_program("seal_here()", "sealed in", tool_call_id="seal", replace=True)
            assert receipt["success"], receipt
            # Within moments, not at the episode's deadline: the seal ran on a Body the episode had let go.
            assert await _until(lambda: sealed, steps=300)
            return runtime, sealed, receipt
        finally:
            await manager.close()
            await runtime.aclose()

    runtime, sealed, receipt = asyncio.run(run())
    assert sealed == [True]
    rows = _rows(runtime)
    assert [(row["choice"], row["reason"]) for row in rows if row["event"] == "protection_yields_to_agent"] == [
        ("resume", "waits_for_calm")]
    episodes = [row["phase"] for row in rows if row["event"] == "protection_episode"]
    assert episodes[0] == "begin" and "end" in episodes


def _episode_stub(doing, *, acting):
    """A body loop whose protection episode is open: its action running (acting) or between actions."""
    from types import SimpleNamespace
    ended = asyncio.get_running_loop().create_future()
    stub = SimpleNamespace(
        protection_episode=lambda: None if ended.done() else ((ended,), dict(doing)),
        running_protection=lambda: None if ended.done() or not acting else ((ended,), dict(doing)),
        frame_now=lambda: None)

    async def protection_yields(_waiting):
        return False

    async def yield_protection_to_agent():
        return []

    stub.protection_yields, stub.yield_protection_to_agent = protection_yields, yield_protection_to_agent
    return stub, ended



@pytest.mark.parametrize("acting, waits_for", [
    (True, "waiting for protection's move_away to end"),
    (False, "waiting for protection to finish (no action of protection's running)")])
def test_a_program_started_during_protection_says_it_waits_and_for_what(tmp_path, acting, waits_for):
    """The receipt of a program that writes to the Body while protection's episode is open says it waits, and its
    status says what for until it takes the Body; nothing tells the Agent it runs while it waits."""
    from tests.unit.test_body_program_manager import _program_runtime
    from tests.unit.test_reflex_tools import _until
    from minebot.app.reflex_tools import PROGRAM_WAITS_NOTE

    async def scenario():
        runtime, _facts, calls, _stops = _program_runtime(tmp_path)
        runtime.body_loop, ended = _episode_stub({"choice": "move_away", "tool": "move_away"}, acting=acting)

        async def take(_tool_call_id):
            return []

        runtime._take_body_for_agent = take
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        receipt = manager.agent_program("step(1)", "sealed in", tool_call_id="seal")
        assert receipt["success"] and receipt["nextSuggestion"] == PROGRAM_WAITS_NOTE
        assert receipt["metrics"]["waits_for"] == "protection"
        assert await _until(lambda: any(waits_for in line for line in manager.program_status()))
        assert calls == []
        ended.set_result(None)
        assert await _until(lambda: [call["x"] for call in calls] == [1])
        assert not any("waiting for protection" in line for line in manager.program_status())
        await manager.close()

    asyncio.run(scenario())


def test_the_queued_receipt_promises_only_what_replace_does():
    from minebot.app.reflex_tools import PROGRAM_QUEUED_NOTE
    assert "also while protection holds the Body" not in PROGRAM_QUEUED_NOTE
    assert "Protection's own action still runs to its end first" in PROGRAM_QUEUED_NOTE
