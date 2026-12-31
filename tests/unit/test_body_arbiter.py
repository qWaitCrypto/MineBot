"""One place decides who holds the Body.

Each cell of the state table, and the ways the Body's work used to be broken
off by something that was not a decision.
"""

from __future__ import annotations

from minebot.app import commit_next

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

from minebot.app.body_control import ADMISSION, BodyControl, admission, role_of
from minebot.app.body_loop import BodyLoop
from minebot.app.runner import AgentRuntime
from minebot.brain.context import AgentContext
from minebot.brain.lifecycle import LifecycleController
from minebot.brain.modes import ModeRuntime
from minebot.brain.progress import ProgressAuthority
from minebot.brain.registry import RegisteredTool, ToolRegistry, ToolSidecar
from minebot.contract import Result, ToolResult

from tests.unit.test_agent_runner_spine import FakeBody

ROLES = ("agent_now", "protection", "agent_work", "body_work")

# The Agent's call takes the Body from anything but
# protection, which it waits for; a protective episode takes it from anyone
# only with an action it can carry out now; the Agent's queued work takes it
# from the Body's own work, runs after the Agent's work before it and waits
# for the Agent's call and for protection; the Body's own work waits for
# everyone.
TABLE = {
    ("agent_now", "agent_now"): "take", ("agent_now", "protection"): "wait",
    ("agent_now", "agent_work"): "take", ("agent_now", "body_work"): "take",
    ("protection", "agent_now"): "take_if_able", ("protection", "protection"): "take_if_able",
    ("protection", "agent_work"): "take_if_able", ("protection", "body_work"): "take_if_able",
    ("agent_work", "agent_now"): "wait", ("agent_work", "protection"): "wait",
    ("agent_work", "agent_work"): "queue", ("agent_work", "body_work"): "take",
    ("body_work", "agent_now"): "wait", ("body_work", "protection"): "wait",
    ("body_work", "agent_work"): "wait", ("body_work", "body_work"): "wait",
}


@pytest.mark.parametrize("newcomer,held", sorted(TABLE))
def test_each_cell_of_the_state_table(newcomer, held):
    assert admission(newcomer, held) == TABLE[(newcomer, held)]


def test_the_table_has_every_cell_and_a_free_body_admits_anyone():
    assert {(row, col) for row in ADMISSION for col in ADMISSION[row]} == set(TABLE)
    assert all(admission(role, None) == "take" for role in ROLES)
    with pytest.raises(ValueError):
        admission("someone", None)


def test_holders_map_to_their_roles():
    assert role_of("agent_call") == "agent_now"
    assert role_of("agent_plan") == "agent_work"
    assert role_of("life") == "body_work"
    assert role_of("threat") == "protection"
    assert role_of("agent_plan", "agent_now") == "agent_now"


def test_an_agent_call_item_stays_agent_now_through_its_steps():
    control = BodyControl()
    commit_next.take(control, "activity-1", holder="agent_plan", role="agent_now")
    # Each plan step claims again under the same id without naming its role.
    again = commit_next.take(control, "activity-1", holder="agent_plan")
    assert again.role == "agent_now"
    control.settle(claim_id="activity-1")
    assert control.snapshot().role is None
    assert commit_next.take(control, "activity-2", holder="agent_plan").role == "agent_work"


def _runtime(body, runner_run=None) -> AgentRuntime:
    return AgentRuntime(
        body=body, registry=ToolRegistry(),
        agent_context=AgentContext(system_prompt="sys", goal_text="test"),
        lifecycle=LifecycleController(), mode_runtime=ModeRuntime(), authority=ProgressAuthority(),
        runner_run=runner_run or (lambda *_args, **_kwargs: None),
    )


def test_mutating_tool_records_body_action_boundaries():
    runtime = _runtime(FakeBody())
    tool = RegisteredTool(
        "craft_item", "Craft one item", {"type": "object"},
        lambda _params: ToolResult(True, "crafted", False),
        ToolSidecar("craft_item", mutating=True, body_scope=("inventory",)),
    )

    def execute(_tool, _params, _context):
        return ToolResult(True, "crafted", False).to_payload()

    try:
        asyncio.run(runtime.run_tool(
            tool, execute, tool, {"intent": "craft the requested item"}, runtime.weld_context,
            tool_call_id="craft-1",
        ))
    finally:
        runtime.close()

    spans = [row for row in runtime.trace.snapshot() if row["event"].startswith("body_action_")]
    assert [(row["event"], row["tool_call_id"], row["tool"]) for row in spans] == [
        ("body_action_started", "craft-1", "craft_item"),
        ("body_action_finished", "craft-1", "craft_item"),
    ]


def test_a_body_step_of_its_own_does_not_wait_for_another_holder():
    """body_work over agent_now is "wait" for a program, but a single step the Body chose on the facts of
    now answers body_busy at once: run minutes later, it would act on old facts."""
    runtime = _runtime(FakeBody())
    ran = []
    tool = RegisteredTool(
        "craft_item", "Craft one item", {"type": "object"},
        lambda _params: ToolResult(True, "crafted", False),
        ToolSidecar("craft_item", mutating=True, body_scope=("inventory",)),
    )

    async def execute(_tool, _params, _context):
        ran.append(1)
        return ToolResult(True, "crafted", False).to_payload()

    commit_next.take(runtime.body_control, "agent-program", holder="agent_plan", role="agent_now")
    try:
        result = asyncio.run(asyncio.wait_for(runtime.run_tool(
            tool, execute, tool, {"intent": "craft"}, runtime.weld_context,
            tool_call_id="life-1", claim_holder="life"), 5))
    finally:
        runtime.close()
    assert ("body_busy" in str(result), ran) == (True, [])
    assert runtime.body_control.owns("agent-program")


class _OrphanBody(FakeBody):
    """A native action nobody owns runs on until it is told to stop."""

    def __init__(self, stops: bool = True):
        super().__init__()
        self.running = True
        self.stops = stops

    def confirm_control_idle(self):
        return {"native_stopped": not self.running, "control_unknown": self.running}

    def interrupt(self, reason=None):
        self.interrupt_reasons.append(reason)
        if self.stops:
            self.running = False
        return Result(None, self.bot_name, "result", True, True, False)


def test_unknown_control_is_settled_by_stopping_the_native_action():
    body = _OrphanBody()
    runtime = _runtime(body)
    commit_next.take(runtime.body_control, "old", holder="agent_plan")
    runtime.body_control.mark_unknown(claim_id="old")
    try:
        settled = asyncio.run(runtime.settle_unknown_control(reason="test"))
    finally:
        runtime.close()
    assert settled
    assert body.interrupt_reasons == ["control_unknown:test"]
    assert not runtime.body_control.unknown
    assert commit_next.take(runtime.body_control, "new", holder="life").holder == "life"


def test_unknown_control_that_does_not_stop_is_reported_not_waited_on_forever(monkeypatch):
    import minebot.app.runner as runner_module
    monkeypatch.setattr(runner_module, "UNKNOWN_CONTROL_POLL_S", 0.01)
    body = _OrphanBody(stops=False)
    runtime = _runtime(body)
    commit_next.take(runtime.body_control, "old", holder="agent_plan")
    runtime.body_control.mark_unknown(claim_id="old")
    try:
        settled = asyncio.run(runtime.settle_unknown_control(reason="test", timeout_s=0.1))
    finally:
        runtime.close()
    assert not settled and runtime.body_control.unknown
    assert body.interrupt_reasons == ["control_unknown:test"]
    assert any(row["event"] == "body_control_unsettled" for row in runtime.trace.snapshot())


def test_the_recovery_interrupt_spends_a_stop_identity_and_only_its_receipt_settles():
    """Every stop spends one stop identity. The recovery interrupt of unknown control is committed on the
    Body as held, raises its barrier, and its receipt (the native stop confirmed) is what settles the Body."""
    from tools.check_trace_invariants import check_causal

    body = _OrphanBody()
    runtime = _runtime(body)
    commit_next.take(runtime.body_control, "old", holder="agent_plan")
    runtime.body_control.mark_unknown(claim_id="old")
    try:
        assert asyncio.run(runtime.settle_unknown_control(reason="test"))
    finally:
        runtime.close()
    rows = runtime.trace.snapshot()
    started = [row for row in rows if row["event"] == "execution_cancel_started"]
    receipts = [row for row in rows if row["event"] == "execution_cancelled"]
    assert [(row["entry"], row["claim_id"]) for row in started] == [("runner.settle_unknown_control", "old")]
    assert [(row["stop_id"], row["native_stopped"]) for row in receipts] == [(started[0]["stop_id"], True)]
    assert runtime.body_control.pending_stops == () and runtime.body_control.snapshot().stop_state == "settled"
    assert check_causal(rows)["counts"]["I2_stop_receipt"] == {"pass": 1}


def test_a_critical_body_fact_stops_on_its_own_identity_and_leaves_control_unknown():
    """The turn's critical-fact stop has no native confirmation: it spends a stop identity and its receipt, not
    confirmed, leaves control unknown for recovery to settle."""
    body = _OrphanBody()
    runtime = _runtime(body)
    commit_next.take(runtime.body_control, "old", holder="agent_plan")

    async def scenario():
        stop = await runtime._directed_stop("low_health", "runner._supervise_streamed_run", revoke="control_lost")
        assert runtime.body_control.pending_stops == (stop["stop_id"],)
        runtime._stop_receipt(stop, native_stopped=False)

    try:
        asyncio.run(scenario())
    finally:
        runtime.close()
    assert body.interrupt_reasons == ["low_health"]
    assert runtime.body_control.pending_stops == () and runtime.body_control.unknown
    receipts = [row for row in runtime.trace.snapshot() if row["event"] == "execution_cancelled"]
    assert [(row["claim_id"], row["settled"]) for row in receipts] == [("old", False)]


def test_a_stop_under_way_is_waited_for_and_then_admits_the_claimant(monkeypatch):
    import minebot.app.runner as runner_module
    monkeypatch.setattr(runner_module, "UNKNOWN_CONTROL_POLL_S", 0.01)
    body = _OrphanBody()
    runtime = _runtime(body)
    commit_next.take(runtime.body_control, "old", holder="agent_plan")
    stopped = commit_next.stop(runtime.body_control)
    assert runtime.body_control.unsettled and not runtime.body_control.unknown

    async def scenario():
        async def stopper():
            await asyncio.sleep(0.05)
            # The old run releasing its claim is no receipt: the barrier stays until the stop's own receipt.
            runtime.body_control.settle(claim_id="old")
            assert runtime.body_control.unsettled
            await asyncio.sleep(0.05)
            runtime.body_control.stop_receipt(stopped.stop_id, True)

        stop = asyncio.create_task(stopper())
        settled = await runtime.settle_unknown_control(reason="test")
        await stop
        return settled

    try:
        settled = asyncio.run(scenario())
    finally:
        runtime.close()
    assert settled
    # The stopper stops the Body; the claimant does not stop it again.
    assert body.interrupt_reasons == []
    assert commit_next.take(runtime.body_control, "new", holder="life").holder == "life"


def test_a_cancelled_turn_does_not_revoke_the_bodys_work():
    started = threading.Event()

    async def thinking(*_args, **_kwargs):
        started.set()
        await asyncio.sleep(30)

    runtime = _runtime(FakeBody(), runner_run=thinking)
    revoked: list[str] = []
    runtime.authority.add_generation_listener(lambda reason, _generation: revoked.append(reason))
    item = commit_next.take(runtime.body_control, "ladder-item", holder="life")

    async def scenario():
        turn = asyncio.create_task(runtime.run_turn())
        while not started.is_set():
            await asyncio.sleep(0.01)
        turn.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn

    try:
        asyncio.run(scenario())
    finally:
        runtime.close()
    assert revoked == []
    assert runtime.body_control.owns("ladder-item", item.generation)
    assert not runtime.agent_thinking


def test_decision_starts_the_item_it_chose_while_an_agent_turn_runs(tmp_path, monkeypatch):
    """No rule makes Decision's work wait for the Agent's turn: the item
    it chose starts at once, also when the turn has already called the Body."""
    from minebot.app.decision_client import DecisionAnswer
    from minebot.app.life_profile import LifeStore
    from minebot.app.runtime_state import RuntimeScope
    from tests.unit.test_body_loop import _runtime as _loop_runtime

    monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", 0.001)
    store = LifeStore(tmp_path, RuntimeScope("s", "w", "ArbiterBot"))
    store.update_project("upsert", {"id": "iron", "intent": "raw_iron 8 in the inventory",
                                    "program": {"code": "fake()", "timeout_s": 60}},
                         expected_revision=0, reason="r")
    runtime, _trace, _decision = _loop_runtime()
    started = []

    class Picks:
        async def ask(self, request, *, priority=None):
            offered = request["questions"]["q"]["criteria"]
            choice = "need_iron" if "need_iron" in offered else "stay"
            return DecisionAnswer(choice, {"answers": {"q": {"choice": choice}}}, 0.001, 1)

        async def close(self):
            return None

    runtime.decision_client = Picks()
    runtime.notify_reflex_fact = lambda fact: None
    # A turn in progress that has already called the Body once.
    runtime.agent_thinking = True
    runtime.agent_turn_last_body_call = {"tool": "dig_down", "ended_at": time.monotonic()}
    runtime.agent_directing = lambda: True
    runtime.reflex_manager = SimpleNamespace(
        project_running=lambda: None, ladder_held=lambda: False,
        bind_loop=lambda loop: None,
        start_project=lambda project, **kwargs: started.append(project["id"]) or "run-iron")

    async def scenario():
        loop = BodyLoop(runtime)
        loop.attach_life_store(store)
        await loop.start()
        for _ in range(200):
            if started:
                break
            await asyncio.sleep(0.005)
        await loop.stop()

    asyncio.run(scenario())
    assert started and started[0] == "iron"



# -- the real call sites ask the table --------------------------------------

def _manager(runtime):
    from minebot.app.reflex_tools import ReflexManager

    manager = runtime.reflex_manager = ReflexManager(runtime)
    manager.bind_loop(asyncio.get_running_loop())
    return manager


@pytest.mark.parametrize("owner, role", [(None, "agent_work"), ("body", "body_work")])
def test_a_ladder_item_claims_the_body_as_its_owners_work_and_floor_work_cannot_take_it(tmp_path, owner, role):
    """The item the Agent wrote runs as the Agent's work (agent_work), the Body's floor item as
    body_work. A floor step that arrives while either holds is refused at once (body_busy), not queued behind it."""
    from minebot.brain.registry import RegisteredTool, ToolSidecar
    from minebot.contract import ToolResult
    from tests.unit.test_body_program_manager import WOOD, _program_runtime
    from tests.unit.test_reflex_tools import _until

    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, _facts, calls, _ = _program_runtime(tmp_path, route="sdk", gates=gates)
        item = {**WOOD, **({"owner": owner} if owner else {})}
        runtime.life_store.update_project("upsert", item, expected_revision=0, reason="t")
        manager = _manager(runtime)
        assert manager.start_project(item) is not None
        assert await _until(lambda: [call["x"] for call in calls] == [1])
        assert runtime.body_control.snapshot().role == role
        sent = []
        tool = RegisteredTool("craft_item", "craft_item", {"type": "object"}, lambda _p: ToolResult(True, "ok", False),
                              ToolSidecar("craft_item", mutating=True, body_scope=("hands",)))
        payload = await runtime.run_tool(tool, lambda *_a: sent.append(1), tool, {"intent": "a table is made"},
                                         runtime.weld_context, tool_call_id="floor-1", claim_holder="life",
                                         body_claim_id="project-floor-other")
        assert payload["reason"] == "body_busy" and sent == []
        assert runtime.body_control.snapshot().role == role
        gates[1].set()
        await manager.close()

    asyncio.run(scenario())


def test_an_agent_program_takes_the_body_from_a_running_ladder_item_and_the_item_runs_again(tmp_path):
    """agent_now over body_work: "take". The real runtime's take suspends the item; it runs again after."""
    from tests.unit.test_body_program_manager import WOOD, _program_runtime, _programs
    from tests.unit.test_reflex_tools import _until

    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, route="sdk", gates=gates)
        floor = {**WOOD, "owner": "body"}
        runtime.life_store.update_project("upsert", floor, expected_revision=0, reason="t")
        manager = _manager(runtime)
        assert manager.start_project(floor) is not None
        assert await _until(lambda: [call["x"] for call in calls] == [1])
        assert runtime.body_control.snapshot().role == "body_work"
        manager.agent_program("step(2)", "step two made")
        assert await _until(lambda: len(_programs(facts)) == 1)
        assert _programs(facts)[0]["execution_result"] == "completed"
        assert [row["taken"][0]["kind"] for row in runtime.trace.snapshot()
                if row["event"] == "body_taken_by_agent"][:1] == ["life_project"]
        assert await _until(lambda: [call["x"] for call in calls] == [1, 2, 1])
        assert runtime.body_control.snapshot().holder == "life"
        gates[1].set()
        await manager.close()

    asyncio.run(scenario())


def test_protection_takes_the_body_from_a_running_agent_program(tmp_path):
    """protection over agent_now: "take_if_able" (able was judged where the Body facts are): the real
    run_tool stops the program's step and protection's action runs."""
    from minebot.brain.registry import execute_tool
    from tests.unit.test_body_program_manager import _program_runtime
    from tests.unit.test_reflex_tools import _until

    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, _facts, calls, _ = _program_runtime(tmp_path, route="sdk", gates=gates)
        manager = _manager(runtime)
        manager.agent_program("step(1)", "step one made")
        assert await _until(lambda: [call["x"] for call in calls] == [1])
        held = runtime.body_control.snapshot()
        assert held.role == "agent_now"
        tool = runtime.registry.get("step")
        result = await asyncio.wait_for(runtime.run_tool(
            tool, execute_tool, tool, {"x": 9, "intent": "the Body is away from the threat"},
            runtime.weld_context, tool_call_id="protect-1", claim_holder="threat"), 5)
        assert result["success"] is True, result
        took = [row for row in runtime.trace.snapshot() if row["event"] == "body_taken_by_protection"]
        assert took and took[0]["holder"]["claim_id"] == held.claim_id and took[0]["holder"]["role"] == "agent_now"
        assert [call["x"] for call in calls][-1] == 9
        gates[1].set()
        await manager.close()

    asyncio.run(scenario())


def test_an_item_program_arriving_while_the_body_is_held_waits_for_the_holder(tmp_path):
    """body_work over agent_now: "wait". The item's program runs no step while another holds the Body,
    and runs once it is free (it used to end as interrupted)."""
    from tests.unit.test_body_program_manager import _events, _program_runtime
    from tests.unit.test_reflex_tools import _until

    async def scenario():
        runtime, _facts, calls, _ = _program_runtime(tmp_path)
        item = {"id": "short", "intent": "brief task", "status": "active", "program": {"code": "step(3)"}}
        runtime.life_store.update_project("upsert", item, expected_revision=0, reason="t")
        commit_next.take(runtime.body_control, "agent-program", holder="agent_plan", role="agent_now")
        manager = _manager(runtime)
        assert manager.start_project(item)
        assert await _until(lambda: _events(runtime, "body_program_waits_for_holder"))
        assert _events(runtime, "body_program_waits_for_holder")[0]["held"] == "agent_now"
        await asyncio.sleep(.3)
        assert calls == []
        runtime.body_control.settle(claim_id="agent-program")
        assert await _until(lambda: [call["x"] for call in calls] == [3], steps=400)
        await manager.close()

    asyncio.run(scenario())


def test_a_wait_before_any_body_step_takes_nothing(tmp_path):
    """wait(..., meanwhile='hold') holds only a Body the program has used: a program that has not acted
    waits without a claim, and its first step takes the Body."""
    from tests.unit.test_body_program_manager import _events, _program_runtime
    from tests.unit.test_reflex_tools import _until

    async def scenario():
        runtime, _facts, calls, _ = _program_runtime(tmp_path)
        runtime.last_known_body_state.update(time=1)
        manager = _manager(runtime)
        receipt = manager.agent_program("until(lambda: facts.time > 2)\nstep(1)", "step one made")
        owner = receipt["metrics"]["activity_id"]
        assert await _until(lambda: _events(runtime, "body_program_wait"))
        await asyncio.sleep(.1)
        assert runtime.body_control.snapshot().holder == "none" and not runtime.body_control.owns(owner)
        assert not _events(runtime, "body_program_claimed")
        runtime.last_known_body_state.update(time=3)
        manager.poke_waits()
        assert await _until(lambda: [call["x"] for call in calls] == [1])
        assert _events(runtime, "body_program_claimed")
        await manager.close()

    asyncio.run(scenario())
