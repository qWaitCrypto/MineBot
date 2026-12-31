"""A switch is one action stopped and the next one started. The Body stands
between them; the time it stands is made of waits, and these are the ones
that are ours: the stop settles when the stopping action's own native
terminal is in, and the next action does not wait for what is left of the
stopped tool's thread."""
import asyncio
import threading
import time

import minebot.app.direct_call_supervision as supervision_module
from minebot.app.client_body_tools import client_body_tools
from minebot.app.decision_client import DecisionAnswer
from minebot.app.wiring import build_agent_runtime
from minebot.brain.registry import RegisteredTool, ToolRegistry, ToolSidecar, execute_tool
from minebot.contract import Action, ToolResult
from minebot.game.real_client_body import RealClientBody
from minebot.game.real_client_ipc import RealClientTerminal

# A state read waits for the client's render thread and carries the whole
# state back: the client sampled it when the read started.
STATE_READ_S = 0.15
# The client takes this long from the cancel to its terminal.
CLIENT_STOP_S = 0.1


class ClientIpc:
    """A client whose action runs until cancelled and whose state reads are slow."""

    def __init__(self, *, state_read_s=0.0, at_risk=False):
        self.state_read_s = state_read_s
        # Hungry with bread: a running frame offers eat and is asked (BodyLoop._running_question).
        self.at_risk = at_risk
        self.cancelled = threading.Event()
        self.started = threading.Event()
        self.active = None
        self.terminal_at = None

    def connect(self):
        pass

    def close(self):
        pass

    def _sample(self):
        return {"position": [0, 5, 0], "health": 20, "food": 10 if self.at_risk else 20, "creative": False,
                "on_fire": self.at_risk,  # Real intervention available while the call owns the Body.
                "disposable_world": True, "inventory": {"bread": 3} if self.at_risk else {}, "inventory_complete": True,
                "inventory_includes_selected": True, "selected_item": "", "selected_item_known": True,
                "any_process_active": self.active is not None, "pathing": False,
                "active_action_known": True, "active_action_id": self.active}

    def state(self):
        sample = self._sample()
        time.sleep(self.state_read_s)
        return sample

    def command(self, objective, *, action_id, timeout_ms, on_progress, **extra):
        self.active = action_id
        self.started.set()
        while not self.cancelled.wait(.01):
            on_progress({**self._sample(), "type": "progress", "action_id": action_id})
        time.sleep(CLIENT_STOP_S)
        payload = {**self._sample(), "native_stopped": True}
        self.active = None
        self.terminal_at = time.monotonic()
        return RealClientTerminal(action_id, "canceled", "cancel_requested", payload)

    def cancel(self, action_id):
        assert action_id == self.active
        self.cancelled.set()


def _runtime(ipc):
    body = RealClientBody("Bot", ipc)
    registry = ToolRegistry()
    for tool in client_body_tools(body):
        registry.register(tool)
    return build_agent_runtime(body=body, registry=registry, goal_text="Hold the arena").runtime


def test_the_stop_settles_when_the_native_terminal_is_in_not_at_the_next_state_read():
    async def run():
        ipc = ClientIpc(state_read_s=STATE_READ_S)
        runtime = _runtime(ipc)
        body = runtime.body
        try:
            assert body.execute(Action.create("moveTo", {"target": [8, 5, 0]})).accepted
            assert await asyncio.to_thread(ipc.started.wait, 2)
            facts = await runtime.cancel_active_execution_with_facts("switch", invalidate_generation=False, revoke="user")
            settled_at = time.monotonic()
            assert facts["settled"] is True
            assert settled_at - ipc.terminal_at < 0.05
        finally:
            await runtime.aclose()
    asyncio.run(run())


class _StepDone:
    """Decision answers the running frame with "the step is done": the call stops."""

    async def ask(self, payload, *, priority):
        if set(payload.get("questions", {})) == {"a"}:
            return DecisionAnswer("a", {"answers": {"a": {"choice": "shown"}}}, 0.01, 1)
        # The act question goes on; the intent question that follows it says the result is shown.
        return DecisionAnswer("continue", {"answers": {"act": {"choice": "continue"}}}, 0.01, 1)

    async def close(self):
        return None


# What a tool still does after its native terminal (reading the Body to
# measure where it ended), in seconds.
TOOL_TAIL_S = 0.6


def test_a_stopped_call_returns_once_its_stop_settled_not_when_its_tool_ends(monkeypatch):
    monkeypatch.setattr(supervision_module, "FAST_COMPLETION_GRACE_S", 0)

    async def run():
        ipc = ClientIpc(at_risk=True)
        runtime = _runtime(ipc)
        body = runtime.body
        tail = {}

        def invoke(params):
            action = Action.create("moveTo", {"target": [8, 5, 0]})
            assert body.execute(action).accepted
            terminal = body.await_action_terminal(action.id)
            time.sleep(TOOL_TAIL_S)
            tail["ended_at"] = time.monotonic()
            return ToolResult(False, terminal.data.get("reason", "unknown"), True)

        tool = RegisteredTool("move_off", "Move away.", {"type": "object", "properties": {},
                              "additionalProperties": True}, invoke,
                              ToolSidecar("move_off", True, source="test", body_scope=("moveTo",), timeout_s=10),
                              supervision_explanation="Moves until it is away.")
        runtime.registry.register(tool)
        runtime.call_supervisor.suspicion_s = .04
        runtime.call_supervisor.review_interval_s = .02
        runtime.call_supervisor._client = _StepDone()
        try:
            await runtime.body_loop.start()
            result = await asyncio.wait_for(runtime.run_tool(
                tool, execute_tool, tool, {"intent": "get away"}, runtime.weld_context,
                tool_call_id="stopped-call", timeout_s=5), 5)
            returned_at = time.monotonic()
            assert result["metrics"]["direct_call_handoff"]["facts"]["reason"] == "decision_step_done"
            assert returned_at - ipc.terminal_at < 0.25
            assert "ended_at" not in tail
        finally:
            await runtime.aclose()
    asyncio.run(run())
