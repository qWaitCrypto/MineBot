"""A stop does not make the next Body call wait for the stopped one to unwind.

The next action waits only for the native Body to say it stopped; the stopped
Python call finishes on its own retired thread and can write nothing more.
"""

from __future__ import annotations

from minebot.app import commit_next

import asyncio
import threading
import time

import pytest

from minebot.app.execution_lane import SerialExecutionLane
from minebot.app.runner import AgentRuntime
from minebot.brain.context import AgentContext
from minebot.brain.lifecycle import LifecycleController
from minebot.brain.modes import ModeRuntime
from minebot.brain.progress import ProgressAuthority
from minebot.brain.registry import RegisteredTool, SingleWriterGuard, ToolRegistry, ToolSidecar
from minebot.contract import Action, ExecutionCancelled, Result, ToolResult
from minebot.contract.execution import ExecutionCancellation
from minebot.game.real_client_body import RealClientBody

from tests.unit.test_agent_runner_spine import FakeBody
from tests.unit.test_real_client_body import FakeClientIpc


def test_next_call_starts_while_the_stopped_call_still_unwinds() -> None:
    lane = SerialExecutionLane(thread_name="swap-lane-test")
    unwinding, release = threading.Event(), threading.Event()

    def stopped_call() -> str:
        unwinding.set()
        release.wait(5)  # between two checkpoints: it notices the stop only later
        return "old"

    async def scenario() -> tuple[str, float]:
        old = asyncio.create_task(lane.run(stopped_call))
        while not unwinding.is_set():
            await asyncio.sleep(0.005)
        lane.request_cancel("swap")
        began = time.monotonic()
        new = await lane.run(lambda: "new")
        elapsed = time.monotonic() - began
        release.set()
        await asyncio.gather(old, return_exceptions=True)
        return new, elapsed

    try:
        new, elapsed = asyncio.run(scenario())
    finally:
        release.set()
        lane.close()
    assert new == "new"
    assert elapsed < 1.0


def test_a_stopped_call_starts_no_native_action() -> None:
    ipc = FakeClientIpc()
    body = RealClientBody("Bot", ipc)  # type: ignore[arg-type]
    stopped = ExecutionCancellation()
    stopped.cancel("swap")
    with _scope_after_checkpoint(stopped):
        with pytest.raises(ExecutionCancelled):
            body.execute(Action.create("goto", {"x": 1, "y": 64, "z": 1}))
    assert ipc.commands == [] and ipc.actions == []


class _scope_after_checkpoint:
    """Bind an already cancelled token the way a retired thread holds it."""

    def __init__(self, cancellation: ExecutionCancellation) -> None:
        from minebot.contract import execution
        self._var = execution._CURRENT_EXECUTION_CANCELLATION
        self._cancellation = cancellation

    def __enter__(self) -> None:
        self._token = self._var.set(self._cancellation)

    def __exit__(self, *_exc: object) -> None:
        self._var.reset(self._token)


def test_a_superseded_writer_yields_to_the_newer_claim() -> None:
    authority = ProgressAuthority()
    old = authority.next_generation()
    guard = SingleWriterGuard()
    assert guard.try_acquire("mine", generation=old, superseded=lambda g: not authority.generation_current(g))
    new = authority.next_generation()
    superseded = lambda g: not authority.generation_current(g)  # noqa: E731
    assert guard.try_acquire("move", generation=new, superseded=superseded)
    guard.release("mine", generation=old)
    assert guard.holder == "move"
    assert not guard.try_acquire("mine", generation=old, superseded=superseded)
    guard.release("move", generation=new)
    assert guard.holder is None


class _StoppingBody(FakeBody):
    """Native stop is confirmed at once; the Python call ignores the stop."""

    def confirm_control_idle(self) -> dict[str, object]:
        return {"native_stopped": True, "control_unknown": False}

    def interrupt(self, reason=None):
        self.interrupt_reasons.append(reason)
        return Result(None, self.bot_name, "result", True, True, False)


def test_a_stop_settles_on_the_native_stop_not_on_the_stopped_call() -> None:
    body = _StoppingBody()
    runtime = AgentRuntime(
        body=body, registry=ToolRegistry(),
        agent_context=AgentContext(system_prompt="sys", goal_text="test"),
        lifecycle=LifecycleController(), mode_runtime=ModeRuntime(), authority=ProgressAuthority(),
        runner_run=lambda *_args, **_kwargs: None,
    )
    started, release = threading.Event(), threading.Event()

    def stuck(_tool, _params):
        started.set()
        release.wait(5)
        return ToolResult(False, "preempted", True).to_payload()

    tool = RegisteredTool(
        name="long_walk", description="walk", input_schema={"type": "object"}, callable=lambda _p: None,
        sidecar=ToolSidecar(progress_key="long_walk", mutating=True),
    )

    async def scenario():
        old = asyncio.create_task(runtime.run_tool(tool, stuck, tool, {"intent": "walk far"},
                                                   tool_call_id="old-call"))
        while not started.is_set():
            await asyncio.sleep(0.005)
        began = time.monotonic()
        facts = await runtime.cancel_active_execution_with_facts(
            "swap", invalidate_generation=False, cancel_reflex=False, claim_id="old-call")
        elapsed = time.monotonic() - began
        claim = commit_next.take(runtime.body_control, "new-call", holder="agent_call")
        release.set()
        await asyncio.gather(old, return_exceptions=True)
        return facts, elapsed, claim, runtime.body_control.snapshot()

    try:
        facts, elapsed, claim, after = asyncio.run(scenario())
    finally:
        release.set()
        runtime.close()
    assert facts["settled"] is True
    assert elapsed < 1.0
    assert claim.claim_id == "new-call"
    # The stopped call's end does not release the newer claim.
    assert after.claim_id == "new-call"
