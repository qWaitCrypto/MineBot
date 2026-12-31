"""Movement, cancellation and recovery share one commit point and a stop barrier.

Every Body claim, scheduled write and directed stop spends one identity the commit point issued; a stop's
barrier lifts only with its own receipt; a protection episode keeps the Body from ordinary work between its
actions and settles its return token once. The seeded interleavings (tools/c06_races.py) run here on a
sample; the full 7,200 run on the command line.
"""
import asyncio
import threading
import time

import pytest

from minebot.app import commit_next
from minebot.app.body_control import BodyControl, Commit, CommitRefused
from minebot.app.reflex_tools import ReflexManager
from minebot.contract.execution import ExecutionCancelled
from tests.unit.test_body_arbiter import _runtime
from tests.unit.test_body_program_manager import _program_runtime
from tests.unit.test_d02 import _StoppableBody, _tool
from tools import c06_races


def _refused(control, op, reason):
    return [row for row in control.commits.refusals if (row["op"], row["reason"]) == (op, reason)]


def test_claim_and_dispatch_reject_missing_or_spent_commit():
    control = BodyControl()
    with pytest.raises(CommitRefused, match="claim:missing"):
        control.claim("a", holder="life")
    claim = commit_next.commit_claim(control, "test", "a", holder="life")
    generation = control.claim("a", holder="life", commit=claim).generation
    with pytest.raises(CommitRefused, match="claim:replayed"):
        control.claim("a", holder="life", commit=claim)
    forged = Commit("commit-forged", "claim", "test", "a", generation, holder="life")
    with pytest.raises(CommitRefused, match="claim:not_issued"):
        control.claim("a", holder="life", commit=forged)

    write = commit_next.commit_write(control, "test", "a", generation)
    with pytest.raises(CommitRefused, match="write:missing"):
        control.require_write(None, "a", generation)
    with pytest.raises(CommitRefused, match="claim:wrong_op"):
        control.claim("a", holder="life", commit=write)
    control.require_write(write, "a", generation)
    with pytest.raises(CommitRefused, match="write:replayed"):
        control.require_write(write, "a", generation)

    # A write committed before a stop revoked its claim is refused while the stop is under way; a claim
    # committed on a slot that moved before it was spent is stale.
    late = commit_next.commit_write(control, "test", "a", generation)
    stale = commit_next.commit_claim(control, "test", "b", holder="agent_plan")
    stopped = commit_next.stop(control, "a")
    with pytest.raises(CommitRefused, match="write:stopping"):
        control.require_write(late, "a", generation)
    control.stop_receipt(stopped.stop_id, True)
    with pytest.raises(CommitRefused, match="claim:stale"):
        control.claim("b", holder="agent_plan", commit=stale)
    assert {(row["op"], row["reason"]) for row in control.commits.refusals} >= {
        ("claim", "missing"), ("claim", "replayed"), ("claim", "not_issued"), ("claim", "wrong_op"),
        ("write", "missing"), ("write", "replayed"), ("write", "stopping"), ("claim", "stale")}


def test_a_second_dispatch_without_a_new_commit_is_refused_and_traced():
    """An internal direct call that writes again without passing the commit point (the old repeat bypass)
    is refused before it writes; the refusal is in the trace."""
    runtime = _runtime(_StoppableBody())
    tool, writes = _tool(), []

    class Twice:
        async def run(self, _tool, callback, args, *, readmit, claim_id, **_kw):
            callback(*args)
            return callback(*args)

    def quick(_tool, _params, _context):
        writes.append(1)
        return {"success": True, "reason": "crafted"}

    runtime.call_supervisor = Twice()
    try:
        with pytest.raises(ExecutionCancelled, match="commit_refused:write:missing"):
            asyncio.run(runtime.run_tool(tool, quick, tool, {"intent": "craft"}, runtime.weld_context,
                                         tool_call_id="twice"))
    finally:
        runtime.close()
    assert writes == [1]
    refused = [row for row in runtime.trace.snapshot() if row["event"] == "commit_refused"]
    assert [(row["op"], row["reason"]) for row in refused] == [("write", "missing")]


def test_readmit_waits_for_episode_even_without_lease(tmp_path):
    """Finding 4: a direct call's repeat after protection's episode began, its lease empty between actions,
    waits for the episode's end and then passes the commit point; it never writes inside E."""
    async def scenario():
        runtime, *_ = _program_runtime(tmp_path, route="sdk")
        loop, aio = runtime.body_loop, asyncio.get_running_loop()
        runtime.reflex_manager = ReflexManager(runtime)
        episode = aio.create_future()
        calls, gap = [], []

        def callback(*_):
            calls.append((aio.time(), loop.protection_episode() is not None))
            return {"success": True, "reason": "done"}

        async def decide(*_):
            if len(calls) == 1:
                runtime.body_control.settle(claim_id="legacy-direct")
                loop._protection_task, loop._protection_doing = episode, {"choice": "move_away"}
                loop._episodes.add(episode)  # protection's transaction on danger: an open E
                loop._between_actions = True
                gap.append((aio.time(), runtime.body_control.snapshot().holder, loop.running_protection()))
                aio.call_later(0.3, episode.set_result, None)
                return "repeat"
            return "step_done"

        loop._decide_result = decide
        tool = runtime.registry.get("step")
        await runtime.run_tool(tool, callback, tool, {"x": 1}, runtime.weld_context, tool_call_id="legacy-direct",
                               timeout_s=3, supervision_context={"intent": "write once"})
        return runtime, calls, gap

    runtime, calls, gap = asyncio.run(scenario())
    [(opened, holder, acting)] = gap
    assert holder == "none" and acting is None  # E between actions: no lease, nothing acting
    assert len(calls) == 2 and calls[1][1] is False and calls[1][0] - opened >= 0.29
    events = runtime.trace.events
    waiting = [row for row in events if (row[0] if isinstance(row, tuple) else row["event"]) == "body_call_waiting"]
    assert waiting and all((row[1] if isinstance(row, tuple) else row)["holder"] == "protection" for row in waiting)


def test_wrong_stop_id_keeps_writes_quarantined():
    control = BodyControl()
    generation = commit_next.take(control, "E1", holder="threat").generation
    stopped = commit_next.stop(control, "E1")
    assert stopped.dispatch_id is None
    control.settle(claim_id="E1")  # protection gives its lease back before the stop's receipt
    assert control.snapshot().stop_state == "stopping" and control.pending_stops == (stopped.stop_id,)
    for wrong in ("foreign", None):
        control.stop_receipt(wrong, True)
        assert control.snapshot().stop_state == "stopping"
    assert len(_refused(control, "stop", "receipt_unmatched")) == 2
    with pytest.raises(RuntimeError, match="body_control_unknown"):
        commit_next.take(control, "plan", holder="agent_plan")
    with pytest.raises(CommitRefused, match="write:stopping"):
        control.require_write(commit_next.commit_write(control, "test", "E1", generation), "E1", generation)
    assert control.confirm_native_stopped(True).stop_state == "stopping"  # a probe is no receipt
    control.stop_receipt(stopped.stop_id, True)
    assert control.snapshot().stop_state == "settled"
    assert commit_next.take(control, "plan", holder="agent_plan").holder == "agent_plan"


def test_protection_release_before_its_stop_receipt_lets_no_new_claim_write():
    """The live trace: protection released the lease before the stop's receipt arrived, the receipt named no
    dispatch, and agent_plan then claimed and wrote stop_body. The new claim now writes only after it."""
    runtime = _runtime(_StoppableBody())
    tool, written, received = _tool(), [], []
    control = runtime.body_control

    def stop_body(_tool, _params, _context):
        written.append(bool(received))
        return {"success": True, "reason": "stopped"}

    async def scenario():
        commit_next.take(control, "E1", holder="threat")
        stopped = commit_next.stop(control, "E1")
        control.settle(claim_id="E1")
        call = asyncio.create_task(runtime.run_tool(
            tool, stop_body, tool, {"intent": "stop"}, runtime.weld_context, tool_call_id="plan-stop",
            claim_holder="agent_plan"))
        await asyncio.sleep(0.4)
        assert written == [] and not call.done()
        received.append(True)
        control.stop_receipt(stopped.stop_id, True)
        return await call

    try:
        asyncio.run(scenario())
    finally:
        runtime.close()
    assert written == [True]


def test_same_tick_wait_replace_release_resolves_once(tmp_path):
    """P's wait comes due, P is replaced and protection releases its lease in one tick, then E ends and the
    stop's receipt arrives: the replaced P never wakes, E's token is settled once, B resumes once."""
    case = {"trial": 0, "barrier": 1, "order": (1, 2, 5, 3, 0, 4), "omit": (4,), "dup": (), "foreign": (),
            "same_tick": (1, 2, 5)}
    row = asyncio.run(c06_races.run_case(case, tmp_path))
    assert c06_races.check(row) == []
    assert row["woken"] == ["Q"] and row["tokens"] == 1 and row["expected"] == "Q"


def test_seeded_races_sample_keeps_the_contract():
    """Every 30th case of the 7,200 (seed 121213): none breaks the contract."""
    cases = c06_races.plan(7200)[::30]
    rows = c06_races.run(cases)
    assert len(rows) == 240
    assert [(row["trial"], c06_races.check(row)) for row in rows if c06_races.check(row)] == []


def test_a_calm_result_frame_ends_the_episode_and_resumes_the_program(monkeypatch, tmp_path):
    """Protection moves away from a zombie that stopped the program's step (p), shelters while it still
    reaches the Body (q answered under danger), and then, the zombie gone, the result frame answers an
    ordinary rule (q, calm). That answer starts nothing inside E: E ends once, nothing ordinary takes the
    Body while it is open, and the stopped step goes on under a claim the commit point issued after E."""
    import time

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
    zombie = {"id": "zombie", "type": "minecraft:zombie", "hostile": True, "name": "Zombie", "dist": 1.0,
              "pos": [1.5, 64.0, .5], "melee_contact": True}
    danger = {"position": [.5, 64.0, .5], "health": 14, "health_before": 20, "hurt_source": {"id": "zombie"},
              "entities": [zombie]}
    calm = {"position": [.5, 64.0, .5], "health": 20, "entities": []}

    async def run():
        runtime, _ = make_runtime(ResetGenericCallIpc(progressing=False), route="sdk")
        runtime.life_store = LifeStore(tmp_path, RuntimeScope("s", "w", "Bot"))
        loop = runtime.body_loop
        runtime.notify_reflex_fact = lambda _fact: None
        acts, steps, seen = [], [], {"now": danger}

        async def protect(chosen, record=None, **_kwargs):
            # The act runs under the role its answer earns; the shelter leaves the zombie outside.
            acts.append((chosen.choice, chosen.bound_act[0], holder_of(chosen)))
            commit_next.take(runtime.body_control, f"act-{len(acts)}", holder=holder_of(chosen))
            runtime.body_control.settle(claim_id=f"act-{len(acts)}")
            if chosen.choice == "rule_1":
                seen["now"] = calm
            return chosen, {"success": True, "reason": "done"}, f"act-{len(acts)}"

        async def read_now(**_kwargs):
            return dict(seen["now"])

        results = iter((rq.FrameChoice("rule_1", "q", bound_act=("shelter_in_place", {})),
                        rq.FrameChoice("rule_3", "q", bound_act=("engage_entity", {"target": "zombie"}))))

        async def judge(call_id, tool, params, execution, idle_s, **kwargs):
            if kwargs["purpose"] == "default_result_frame":
                return next(results)
            if kwargs["purpose"] == "result_frame":
                return "next_step"
            if kwargs["purpose"] != "running_frame":
                return "unknown"
            return "move_away" if not acts else "keep_going"

        def work(_params):
            lease = runtime.body_control.snapshot()
            steps.append((loop.protection_episode() is None, lease.holder, lease.commit_id))
            _call_id, notify = current_tool_observation()
            deadline = time.monotonic() + .6
            while time.monotonic() < deadline:
                notify({**(danger if len(steps) == 1 else calm), "pathing": True,
                        "navigation": {"pathing": True, "path_position": 0}, "moved": time.monotonic()})
                time.sleep(.02)
                execution_checkpoint()
            return ToolResult(True, "work_completed", False)

        loop._execute_protection, loop._read_idle_facts, loop.judge = protect, read_now, answering(judge)
        runtime.registry.register(RegisteredTool(
            "long_work", "Work for a while.", {"type": "object", "additionalProperties": True}, work,
            ToolSidecar("long_work", True, source="test", body_scope=("moveTo",), timeout_s=3),
            supervision_explanation="Work until the declared result is reached."))
        for name in ("move_away", "shelter_in_place", "engage_entity"):
            runtime.registry.register(RegisteredTool(
                name, name, {"type": "object", "additionalProperties": True}, lambda _params: ToolResult(True, "done", False),
                ToolSidecar(name, True, source="test", body_scope=("moveTo",), timeout_s=2)))
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        try:
            assert manager.agent_program("r = long_work()\nreport(ok=r.ok)", "the stone is mined",
                                         tool_call_id="mine")["success"]
            assert await _until(lambda: manager._program_running is None and len(steps) == 2, steps=600)
            return runtime, acts, steps
        finally:
            await manager.close()
            await runtime.aclose()

    runtime, acts, steps = asyncio.run(run())
    assert acts == [("move_away", "move_away", "threat"), ("rule_1", "shelter_in_place", "threat")]
    rows = [row if isinstance(row, dict) else {"event": row[0], **row[1]} for row in runtime.trace.events]
    episodes = [row for row in rows if row["event"] == "protection_episode"]
    assert [row["phase"] for row in episodes] == ["begin", "end"]
    assert episodes[1]["outcome"] in {"resume", "delivered"}
    inside = rows[rows.index(episodes[0]):rows.index(episodes[1])]
    assert not [row for row in inside if row["event"] == "body_control" and row.get("op") == "claim"
                and row.get("holder") != "threat"]
    # The stopped step went on after E, under a claim the commit point issued for it.
    assert steps[1][0] is True and steps[1][1] == "agent_plan" and steps[1][2] not in (None, steps[0][2])


def test_cancelled_protection_call_holds_the_barrier_until_its_dispatch_ends():
    """Protection's move_away is dispatched and still running natively when the Agent's program replaces the
    running one: protection's call is cancelled, the replaced program's end stops the Body, and the native
    end of protection's dispatch comes late. No new claim writes before that end; the stop names the dispatch;
    the Body settles once."""
    from tools.check_trace_invariants import check_causal

    runtime = _runtime(_StoppableBody())
    tool, native_end, written = _tool(), threading.Event(), []
    control = runtime.body_control

    def move_away(_tool, _params, _context):
        native_end.wait(5)
        return {"success": True, "reason": "moved"}

    def set_movement(_tool, _params, _context):
        written.append(native_end.is_set())
        return {"success": True, "reason": "set"}

    def rows():
        return runtime.trace.snapshot()

    async def scenario():
        protection = asyncio.create_task(runtime.run_tool(
            tool, move_away, tool, {"intent": "move away"}, runtime.weld_context,
            tool_call_id="reflex-default-1", claim_holder="threat"))
        while not any(row["event"] == "body_action_started" for row in rows()):
            await asyncio.sleep(0.01)
        protection.cancel()
        await asyncio.gather(protection, return_exceptions=True)
        await runtime.cancel_active_execution_with_facts(
            "body_program_cancelled", invalidate_generation=False, cancel_reflex=False)
        program = asyncio.create_task(runtime.run_tool(
            tool, set_movement, tool, {"intent": "walk"}, runtime.weld_context,
            tool_call_id="program-2", claim_holder="agent_plan"))
        await asyncio.sleep(0.4)
        assert written == [] and not program.done()
        native_end.set()
        return await asyncio.wait_for(program, 5)

    try:
        asyncio.run(scenario())
    finally:
        native_end.set()
        runtime.close()
    assert written == [True]
    events = rows()
    started = [row for row in events if row["event"] == "body_action_started"]
    dispatch = started[0]["dispatch_id"]
    stops = [row for row in events if row["event"] == "execution_cancel_started" and row["dispatch_id"] == dispatch]
    assert [(row["claim_id"], row["generation"]) for row in stops] == [
        ("reflex-default-1", started[0]["generation"])]
    new_claim = next(i for i, row in enumerate(events) if row["event"] == "body_control" and row["op"] == "claim"
                     and row["claim_id"] == "program-2")
    settles = [row for row in events[:new_claim] if row["event"] == "body_control" and row["op"] == "settle"]
    assert len(settles) == 1
    causal = check_causal(events)
    assert causal["violations"] == 0, causal["samples"]


def test_a_program_takes_the_body_after_a_cancelled_protection_dispatch_ends():
    """The replacing program's take (the path its first claim goes through) waits for the receipt of the stop
    that released protection's still-running dispatch, then claims; it is not refused on the barrier."""
    runtime = _runtime(_StoppableBody())
    tool, native_end = _tool(), threading.Event()
    control, claimed = runtime.body_control, []

    def move_away(_tool, _params, _context):
        native_end.wait(5)
        return {"success": True, "reason": "moved"}

    async def scenario():
        protection = asyncio.create_task(runtime.run_tool(
            tool, move_away, tool, {"intent": "move away"}, runtime.weld_context,
            tool_call_id="reflex-default-1", claim_holder="threat"))
        while not runtime._dispatching:
            await asyncio.sleep(0.01)
        protection.cancel()
        await asyncio.gather(protection, return_exceptions=True)
        asyncio.get_running_loop().call_later(0.3, native_end.set)
        await runtime._take_body_for_agent("program-2")
        claimed.append(native_end.is_set())
        return commit_next.take(control, "program-2", holder="agent_plan")

    try:
        taken = asyncio.run(scenario())
    finally:
        native_end.set()
        runtime.close()
    assert claimed == [True] and taken.holder == "agent_plan"


def test_a_replaced_programs_stop_names_its_own_claim_or_stops_nothing():
    """The replaced program's end stops its own step. When its claim no longer holds the Body (protection
    took it), its stop would bind no claim and no dispatch: nothing is stopped and the holder runs on."""
    runtime = _runtime(_StoppableBody())
    control = runtime.body_control
    try:
        commit_next.take(control, "E1", holder="threat")
        facts = asyncio.run(runtime.cancel_active_execution_with_facts(
            "body_program_cancelled", invalidate_generation=False, cancel_reflex=False, claim_id="P"))
        assert facts["stopped"] is False
        assert control.snapshot().holder == "threat" and control.snapshot().stop_state == "running"
        assert not [row for row in runtime.trace.snapshot() if row["event"] == "execution_cancel_started"]
        control.settle(claim_id="E1")
        commit_next.take(control, "P", holder="agent_plan")
        asyncio.run(runtime.cancel_active_execution_with_facts(
            "body_program_cancelled", invalidate_generation=False, cancel_reflex=False, claim_id="P"))
    finally:
        runtime.close()
    [stop] = [row for row in runtime.trace.snapshot() if row["event"] == "execution_cancel_started"]
    assert stop["claim_id"] == "P" and control.snapshot().stop_state == "settled"


def test_a_dispatch_that_never_ends_leaves_control_unknown_not_held(monkeypatch):
    """No native end within the stop's budget: the stop's receipt says it is unconfirmed and control turns
    unknown (writes stay quarantined until recovery), rather than a barrier no receipt will ever lift."""
    from minebot.app import runner

    monkeypatch.setattr(runner, "EXECUTION_LANE_CANCEL_TIMEOUT_S", 0.2)
    runtime = _runtime(_StoppableBody())
    tool, native_end = _tool(), threading.Event()

    def stuck(_tool, _params, _context):
        native_end.wait(5)
        return {"success": True, "reason": "moved"}

    async def scenario():
        call = asyncio.create_task(runtime.run_tool(
            tool, stuck, tool, {"intent": "move away"}, runtime.weld_context,
            tool_call_id="reflex-default-1", claim_holder="threat"))
        while not runtime._dispatching:
            await asyncio.sleep(0.01)
        call.cancel()
        await asyncio.gather(call, return_exceptions=True)
        assert runtime.body_control.snapshot().stop_state == "stopping"
        await asyncio.sleep(0.4)
        return runtime.body_control.snapshot()

    try:
        held = asyncio.run(scenario())
    finally:
        native_end.set()
        runtime.close()
    assert held.stop_state == "unknown" and runtime.body_control.pending_stops == ()
    [receipt] = [row for row in runtime.trace.snapshot() if row["event"] == "execution_cancelled"]
    assert receipt["native_stopped"] is False and receipt["claim_id"] == "reflex-default-1"


def _stop_rows(runtime):
    return [row for row in runtime.trace.snapshot() if row["event"] in {"execution_cancel_started", "execution_cancel_skipped"}]


async def _stopped_or_skipped(runtime):
    for _ in range(300):
        if any(row["event"] in {"execution_cancelled", "execution_cancel_skipped"} for row in runtime.trace.snapshot()):
            return
        await asyncio.sleep(0.01)
    raise AssertionError("no stop ended")


def _another_holder_took(control, claim_id):
    """The stopped work gave its claim back (its call unwound) and protection took the Body."""
    control.settle(claim_id=claim_id)
    commit_next.take(control, "E1", holder="threat")


def _stopped_only_its_own(runtime, claim_id, taken):
    control = runtime.body_control
    rows = _stop_rows(runtime)
    if taken:
        assert [row["event"] for row in rows] == ["execution_cancel_skipped"]
        assert control.snapshot().holder == "threat" and control.snapshot().stop_state == "running"
    else:
        assert [(row["event"], row["claim_id"]) for row in rows] == [("execution_cancel_started", claim_id)]
        assert control.snapshot().claim_id != claim_id and not control.unsettled


@pytest.mark.parametrize("taken", [False, True])
def test_a_yielding_life_item_stops_its_own_claim_and_no_other_holder(taken):
    from minebot.app.reflex_tools import ReflexActivity
    from minebot.app.work_record import InterruptionCause

    runtime = _runtime(_StoppableBody())
    manager = ReflexManager(runtime)
    manager._activities["life-1"] = ReflexActivity(activity_id="life-1", plan={"goal": "eat"}, holder="life",
                                                   status="running", project_id="food")

    async def scenario():
        manager.bind_loop(asyncio.get_running_loop())
        commit_next.take(runtime.body_control, "life-1", holder="life")
        assert manager.yield_life("agent_call_arrived", cause=InterruptionCause.AGENT_PROGRAM_ARRIVAL)
        if taken:
            _another_holder_took(runtime.body_control, "life-1")
        await _stopped_or_skipped(runtime)

    try:
        asyncio.run(scenario())
    finally:
        runtime.close()
    _stopped_only_its_own(runtime, "life-1", taken)


@pytest.mark.parametrize("taken", [False, True])
def test_a_program_wait_ending_stops_the_inserted_item_and_no_other_holder(taken):
    """The wait ends while a ladder item inserted in it holds the Body: the item's call is suspended and its
    claim stopped. While that call unwound, protection may have taken the Body: then nothing is stopped."""
    from minebot.app.reflex_tools import ReflexActivity

    runtime = _runtime(_StoppableBody())
    manager = ReflexManager(runtime)
    inserted = ReflexActivity(activity_id="life-1", plan={"goal": "eat"}, holder="life", status="running",
                              project_id="food")
    program = ReflexActivity(activity_id="prog-1", plan={"goal": "wait"}, holder="agent_plan", status="waiting")
    manager._activities.update({"life-1": inserted, "prog-1": program})
    runtime.work_records = type("Records", (), {"current": type("Record", (), {"owner_id": "life-1"})})()

    async def admit(_activity):
        return "body_work"

    async def suspend(_activity, _reason, _cause):
        if taken:
            _another_holder_took(runtime.body_control, "life-1")
        return True

    manager._admit_program, manager._suspend_call = admit, suspend

    async def scenario():
        manager.bind_loop(asyncio.get_running_loop())
        commit_next.take(runtime.body_control, "life-1", holder="life")
        try:
            await manager._wake_program(program)
        except Exception:
            pass  # what the woken program does next is not this test's question
        await _stopped_or_skipped(runtime)

    try:
        asyncio.run(scenario())
    finally:
        runtime.close()
    _stopped_only_its_own(runtime, "life-1", taken)


@pytest.mark.parametrize("taken", [False, True])
def test_an_item_stop_stops_its_own_run_and_no_other_holder(taken):
    """The Agent paused a ladder item (stop_item): its run's claim is stopped, never another holder's."""
    from minebot.app.reflex_tools import ReflexActivity

    runtime = _runtime(_StoppableBody())
    manager = ReflexManager(runtime)
    manager._activities["life-1"] = ReflexActivity(activity_id="life-1", plan={"goal": "mine"}, holder="life",
                                                   status="running", item_id="stone")

    async def scenario():
        manager.bind_loop(asyncio.get_running_loop())
        commit_next.take(runtime.body_control, "life-1", holder="life")
        manager.stop_item("stone")
        if taken:
            _another_holder_took(runtime.body_control, "life-1")
        await _stopped_or_skipped(runtime)

    try:
        asyncio.run(scenario())
    finally:
        runtime.close()
    _stopped_only_its_own(runtime, "life-1", taken)


def test_a_calm_running_frame_inside_the_episode_ends_it_and_dispatches_nothing_ordinary(monkeypatch, tmp_path):
    """Protection moves away from a zombie that stopped the program's step (p). While the move runs, its own
    running frame answers an ordinary choice with the zombie gone (q, calm). That answer starts nothing inside E:
    the move stops, E ends once with no Decision question after it, nothing ordinary takes the Body while it is
    open, and the stopped step goes on after E under a claim the commit point issued for it."""
    import time

    import minebot.app.direct_call_supervision as supervision_module
    from minebot.app import reflex_question as rq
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
    zombie = {"id": "zombie", "type": "minecraft:zombie", "hostile": True, "name": "Zombie", "dist": 1.0,
              "pos": [1.5, 64.0, .5], "melee_contact": True}
    danger = {"position": [.5, 64.0, .5], "health": 14, "health_before": 20, "hurt_source": {"id": "zombie"},
              "entities": [zombie]}
    calm = {"position": [.5, 64.0, .5], "health": 20, "entities": []}
    acts = {"move_away": ("move_away", {}), "rule_1": ("engage_entity", {"target": "zombie"})}

    def running(facts, until):
        _call_id, notify = current_tool_observation()
        deadline = time.monotonic() + until
        while time.monotonic() < deadline:
            notify({**facts, "pathing": True, "navigation": {"pathing": True, "path_position": 0},
                    "moved": time.monotonic()})
            time.sleep(.02)
            execution_checkpoint()
        return ToolResult(True, "done", False)

    async def run():
        runtime, _ = make_runtime(ResetGenericCallIpc(progressing=False), route="sdk")
        runtime.life_store = LifeStore(tmp_path, RuntimeScope("s", "w", "Bot"))
        loop = runtime.body_loop
        runtime.notify_reflex_fact = lambda _fact: None
        steps, asked = [], []

        async def read_now(**_kwargs):
            return dict(calm)

        async def judge(call_id, tool, params, execution, idle_s, **kwargs):
            asked.append((kwargs["purpose"], tool.name))
            if kwargs["purpose"] == "result_frame":
                return "next_step"
            if kwargs["purpose"] != "running_frame":
                return "unknown"
            if tool.name == "long_work" and len(steps) == 1:
                return "move_away"
            if tool.name == "move_away":
                return rq.FrameChoice("rule_1", "q")
            return "keep_going"

        async def can_take(*_args, **_kwargs):
            return False

        def work(_params):
            lease = runtime.body_control.snapshot()
            steps.append((loop.protection_episode() is None, lease.holder, lease.commit_id))
            return running(danger if len(steps) == 1 else calm, .6)

        loop._read_idle_facts, loop.judge, loop._cannot_take = read_now, answering(judge), can_take
        loop._default_action = lambda choice, _execution, _target=None: acts.get(choice)
        loop._protection_frame_due = lambda _record, _execution: True
        runtime.registry.register(RegisteredTool(
            "long_work", "Work for a while.", {"type": "object", "additionalProperties": True}, work,
            ToolSidecar("long_work", True, source="test", body_scope=("moveTo",), timeout_s=3),
            supervision_explanation="Work until the declared result is reached."))
        runtime.registry.register(RegisteredTool(
            "move_away", "move_away", {"type": "object", "additionalProperties": True},
            lambda _params: running(calm, 1.5),
            ToolSidecar("move_away", True, source="test", body_scope=("moveTo",), timeout_s=3)))
        runtime.registry.register(RegisteredTool(
            "engage_entity", "engage_entity", {"type": "object", "additionalProperties": True},
            lambda _params: ToolResult(True, "done", False),
            ToolSidecar("engage_entity", True, source="test", body_scope=("moveTo",), timeout_s=2)))
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        try:
            assert manager.agent_program("r = long_work()\nreport(ok=r.ok)", "the stone is mined",
                                         tool_call_id="mine")["success"]
            assert await _until(lambda: manager._program_running is None and len(steps) == 2, steps=600)
            return runtime, steps, asked
        finally:
            await manager.close()
            await runtime.aclose()

    runtime, steps, asked = asyncio.run(run())
    rows = [row if isinstance(row, dict) else {"event": row[0], **row[1]} for row in runtime.trace.events]
    episodes = [row for row in rows if row["event"] == "protection_episode"]
    assert [row["phase"] for row in episodes] == ["begin", "end"]
    assert episodes[1]["outcome"] in {"resume", "delivered"}
    inside = rows[rows.index(episodes[0]):rows.index(episodes[1])]
    assert not [row for row in inside if row["event"] == "body_control" and row.get("op") == "claim"
                and row.get("holder") != "threat"]
    assert not [row for row in rows if row["event"] == "body_action_started" and row.get("tool") == "engage_entity"]
    assert ("default_result_frame", "move_away") not in asked
    assert steps[1][0] is True and steps[1][1] == "agent_plan" and steps[1][2] not in (None, steps[0][2])


def test_the_commit_point_refuses_an_ordinary_claim_while_the_episode_is_open():
    """Whatever path asks, a claim other than protection's is refused while E is open, the episode's own
    steps included; protection's claim goes on, and once E has ended the ordinary claim is taken."""
    control = BodyControl()
    open_episode = {"now": ((), {"choice": "move_away"})}

    def episode():
        return open_episode["now"]

    with pytest.raises(CommitRefused) as refused:
        commit_next.take(control, "life-1", holder="life", episode=episode)
    assert refused.value.reason == "episode_open" and control.snapshot().holder == "none"
    assert control.commits.refusals[-1]["reason"] == "episode_open"
    assert commit_next.take(control, "threat-1", holder="threat", episode=episode).holder == "threat"
    control.settle(claim_id="threat-1")
    open_episode["now"] = None
    assert commit_next.take(control, "life-1", holder="life", episode=episode).holder == "life"

def test_a_life_call_that_ended_before_its_dispatch_keeps_the_barrier_against_the_agents_program():
    """The order K found: the Body's own work (life) dispatches mine_block_collect, and its call ends while the
    dispatch still runs natively. The Agent's program arrives, its arrival stops the Body (agent_call_arrived),
    claims and writes. The call gave its claim back only through a stop of that dispatch, so the arrival waits for
    the dispatch's own end: the program's first write comes after it, and the trace contains no out-of-order dispatch."""
    from tools.check_trace_invariants import check_causal

    runtime = _runtime(_StoppableBody())
    tool, native_end, written = _tool(), threading.Event(), []

    def mine(_tool, _params, _context):
        native_end.wait(5)
        return {"success": True, "reason": "mined"}

    def craft(_tool, _params, _context):
        written.append(native_end.is_set())
        return {"success": True, "reason": "crafted"}

    def rows():
        return runtime.trace.snapshot()

    async def scenario():
        life = asyncio.create_task(runtime.run_tool(
            tool, mine, tool, {"intent": "mine"}, runtime.weld_context,
            tool_call_id="reflex-default-1", claim_holder="life"))
        while not runtime._dispatching:
            await asyncio.sleep(0.01)
        life.cancel()
        await asyncio.gather(life, return_exceptions=True)
        asyncio.get_running_loop().call_later(0.3, native_end.set)
        await runtime._take_body_for_agent("activity-2")
        return await asyncio.wait_for(runtime.run_tool(
            tool, craft, tool, {"intent": "craft"}, runtime.weld_context,
            tool_call_id="activity-2", claim_holder="agent_plan"), 5)

    try:
        asyncio.run(scenario())
    finally:
        native_end.set()
        runtime.close()
    events = rows()
    dispatch = next(row for row in events if row["event"] == "body_action_started")["dispatch_id"]
    ended = next(i for i, row in enumerate(events) if row["event"] == "body_action_finished"
                 and row.get("dispatch_id") == dispatch)
    claimed = next(i for i, row in enumerate(events) if row["event"] == "body_control" and row["op"] == "claim"
                   and row["claim_id"] == "activity-2")
    assert ended < claimed
    causal = check_causal(events)
    assert causal["violations"] == 0, causal["samples"]
    assert written == [True]
    assert [row["claim_id"] for row in events
            if row["event"] == "execution_cancel_started" and row.get("dispatch_id") == dispatch] == ["reflex-default-1"]


class _DyingBody(_StoppableBody):
    """The turn's interrupt for the death it saw is still in the control lane when the death cancels the turn."""

    def interrupt(self, reason=None):
        if reason == "death_detected":
            threading.Event().wait(0.2)
        return super().interrupt(reason)


@pytest.mark.parametrize("turn_stop", ["cancelled_before_its_receipt", "never_answered"])
def test_death_in_a_protection_ends_both_revoke_stops_and_the_agents_program_dispatches(turn_stop):
    """Protection's move_away is dispatched when the Body dies. The Agent's turn sees the death and stops the Body
    (a control_lost revoke), and the Body lifecycle stops it for the death (a death revoke). The turn's stop never
    gets its own receipt: the death cancels the turn first, or its stopper never answers. Death ends every dispatch
    of the old life, so the death's confirmed stop answers for both: control settles, and after respawn the
    Agent's program claims and dispatches within a bounded time, with no claimant refused on an unsettled Body."""
    from tools.check_trace_invariants import check_handoff

    runtime = _runtime(_DyingBody())
    tool, native_end, written = _tool(), threading.Event(), []
    control = runtime.body_control

    def move_away(_tool, _params, _context):
        native_end.wait(5)
        return {"success": True, "reason": "moved"}

    def craft(_tool, _params, _context):
        written.append(control.snapshot().holder)
        return {"success": True, "reason": "crafted"}

    async def program():
        await runtime._take_body_for_agent("program-2")
        return await runtime.run_tool(tool, craft, tool, {"intent": "craft"}, runtime.weld_context,
                                      tool_call_id="program-2", claim_holder="agent_plan")

    async def scenario():
        protection = asyncio.create_task(runtime.run_tool(
            tool, move_away, tool, {"intent": "move away"}, runtime.weld_context,
            tool_call_id="reflex-default-1", claim_holder="threat"))
        while not runtime._dispatching:
            await asyncio.sleep(0.01)
        if turn_stop == "cancelled_before_its_receipt":
            turn = asyncio.create_task(runtime._directed_stop(
                "death_detected", "runner._supervise_streamed_run", revoke="control_lost"))
            await asyncio.sleep(0.05)
            turn.cancel()
            await asyncio.gather(turn, return_exceptions=True)
        else:
            commit_next.stop(control, reason="death_detected", entry="runner._supervise_streamed_run")
        native_end.set()
        await runtime.cancel_active_execution_with_facts("death", revoke="death")
        await asyncio.gather(protection, return_exceptions=True)
        assert control.pending_stops == () and control.snapshot().stop_state == "settled"
        await asyncio.wait_for(program(), 5)

    try:
        asyncio.run(scenario())
    finally:
        native_end.set()
        runtime.close()
    assert written == ["agent_plan"]
    events = runtime.trace.snapshot()
    assert not [row for row in events if row["event"] == "body_control_unsettled"]
    assert check_handoff(events)["counts"].get("I2_live", {}).get("violation") is None


def test_a_stop_whose_receipt_never_comes_is_recovered_once(monkeypatch):
    """A directed stop's stopper never gives its receipt. The claimant waiting on it (an Agent call arriving, again
    and again) does not loop on an unsettled Body: past the receipt's deadline the stop is given its receipt
    unconfirmed, control turns unknown, and the native probe settles it, once."""
    from minebot.app import runner
    from tests.unit.test_body_arbiter import _OrphanBody

    monkeypatch.setattr(runner, "UNKNOWN_CONTROL_POLL_S", 0.01)
    monkeypatch.setattr(runner, "EXECUTION_LANE_CANCEL_TIMEOUT_S", 0.2)
    monkeypatch.setattr(runner, "STOP_RECEIPT_DEADLINE_S", 0.2, raising=False)
    body = _OrphanBody()
    runtime = _runtime(body)
    control = runtime.body_control
    commit_next.take(control, "old", holder="agent_plan")
    stopped = commit_next.stop(control, reason="death_detected")
    body.running = False
    # Before its deadline a probe saying the Body idles does not stand in for the stop's receipt.
    control.confirm_native_stopped(True)
    assert control.pending_stops == (stopped.stop_id,)

    async def scenario():
        return [await runtime.settle_unknown_control(reason="agent_call_arrived") for _ in range(3)]

    try:
        settled = asyncio.run(asyncio.wait_for(scenario(), 5))
    finally:
        runtime.close()
    assert settled == [True, True, True]
    assert control.snapshot().stop_state == "settled" and control.pending_stops == ()
    events = runtime.trace.snapshot()
    assert [row["stop_id"] for row in events if row["event"] == "stop_receipt_overdue"] == [stopped.stop_id]
    assert len([row for row in events if row["event"] == "body_control_settled"]) == 1
    assert not [row for row in events if row["event"] == "body_control_unsettled"]
    assert commit_next.take(control, "new", holder="life").holder == "life"


class _SlowStopBody(_StoppableBody):
    """The interrupt of a dispatch takes a while in the control lane."""

    def __init__(self):
        super().__init__()
        self.interrupting, self.release, self.interrupts = threading.Event(), threading.Event(), []

    def interrupt(self, reason=None):
        self.interrupts.append(reason)
        self.interrupting.set()
        self.release.wait(2)
        return super().interrupt(reason)


def test_a_second_stop_of_one_dispatch_joins_the_first_and_its_cancelled_waiter_owes_no_receipt():
    """Protection takes the Body from an Agent call: it stops the call's dispatch. While the interrupt is in the
    control lane the call's turn is cancelled, which stops the same dispatch again, and protection's wait on its
    stop is cancelled too. One dispatch gets one stop: the second joins the first, the first still
    gives its own receipt, and the Body settles at the dispatch's native end, well before any receipt deadline."""
    body = _SlowStopBody()
    runtime = _runtime(body)
    tool, native_end = _tool(), threading.Event()
    control = runtime.body_control

    def slow(_tool, _params, _context):
        native_end.wait(5)
        return {"success": True, "reason": "crafted"}

    async def scenario():
        call = asyncio.create_task(runtime.run_tool(tool, slow, tool, {"intent": "craft"}, runtime.weld_context,
                                                    tool_call_id="call-1"))
        while not runtime._dispatching:
            await asyncio.sleep(0.01)
        takeover = asyncio.create_task(runtime.cancel_active_execution_with_facts(
            "direct_call:decision_default_tool", cancel_reflex=False, invalidate_generation=False,
            claim_id="call-1"))
        while not body.interrupting.is_set():
            await asyncio.sleep(0.01)
        turn = asyncio.create_task(runtime.cancel_active_execution_with_facts("tool_cancelled:craft_item",
                                                                              claim_id="call-1"))
        await asyncio.sleep(0.05)
        takeover.cancel()
        native_end.set()
        body.release.set()
        await asyncio.gather(takeover, return_exceptions=True)
        await asyncio.wait_for(turn, 3)
        await asyncio.gather(call, return_exceptions=True)
        async with asyncio.timeout(3):
            while control.pending_stops or control.unsettled:
                await asyncio.sleep(0.01)
        return commit_next.take(control, "next", holder="life").holder

    try:
        holder = asyncio.run(asyncio.wait_for(scenario(), 10))
    finally:
        native_end.set()
        body.release.set()
        runtime.close()
    assert holder == "life"
    events = runtime.trace.snapshot()
    started = [row for row in events if row["event"] == "execution_cancel_started"]
    assert [row["reason"] for row in started] == ["direct_call:decision_default_tool"]
    assert body.interrupts == ["direct_call:decision_default_tool"]
    assert not [row for row in events if row["event"] in {"stop_receipt_overdue", "body_control_unsettled"}]


def test_an_ordinary_act_an_idle_frame_chose_runs_as_the_bodys_own_work(tmp_path):
    """A calm idle frame chooses an act that protects nothing (eat while hungry and unharmed). It is the Body's own
    work, not protection: it opens no E, and its claim is not
    refused as if an E were open, so its call runs under the life lease."""
    from minebot.contract import ToolResult
    from minebot.brain.registry import RegisteredTool, ToolSidecar
    from minebot.app.decision_client import DecisionAnswer

    class Eat:
        timeout_s, unreachable = 10, False

        async def ask(self, payload, **_kwargs):
            acts = (payload.get("questions") or {}).get("act", {}).get("criteria", {})
            act = "eat" if "eat" in acts else "continue"
            return DecisionAnswer(act, {"answers": {"act": {"choice": act}}}, 0.001, 1)

        async def close(self):
            return None

    async def scenario():
        runtime, _, _, _ = _program_runtime(tmp_path, route="sdk")
        ran = []

        def eat(_params):
            lease = runtime.body_control.snapshot()
            ran.append((lease.holder, lease.role))
            return ToolResult(True, "eaten", False)

        runtime.registry.register(RegisteredTool("consume_item", "consume_item", {"type": "object"}, eat,
                                                 ToolSidecar("consume_item", mutating=True)))
        runtime.body.get_reflex_facts = lambda: {
            "health": 20.0, "food": 12, "food_item": "bread", "inventory": {"bread": 3}, "position": [0, 64, 0],
            "pos": [0, 64, 0], "entities": [], "dimension": "minecraft:overworld", "inventory_complete": True,
            "sampled_at_ms": time.time() * 1000}
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        loop = runtime.body_loop
        loop.attach_life_store(runtime.life_store)
        loop._client = runtime.decision_client = Eat()
        await loop.start()
        try:
            loop.frame_now()
            async with asyncio.timeout(4):
                while not ran:
                    await asyncio.sleep(0.01)
        finally:
            await loop.stop()
            await manager.close()
            runtime.close()
        return runtime, ran

    runtime, ran = asyncio.run(scenario())
    assert ran[0][0] == "life"
    events = runtime.trace.events
    rows = [row if isinstance(row, dict) else {"event": row[0], **row[1]} for row in events]
    assert not [row for row in rows if row["event"] == "commit_refused" and row.get("reason") == "episode_open"]
    assert not [row for row in rows if row["event"] == "protection_episode"]


def test_an_eat_chosen_on_danger_is_an_episode_until_its_result_is_judged(tmp_path):
    """The Agent's program holds while the Body burns; Decision answers p=eat. Protection by its source (the danger
    it was taken on), not by the act's name, is an E: it opens at the takeover and, while its result
    is still judged with the lease empty, ordinary work is not admitted."""
    from minebot.app.body_control import await_admission
    from tests.unit.test_body_loop_danger_hold import BURNING
    from tests.unit.test_c03 import _answer, _body_tool
    from tests.unit.test_reflex_tools import _until
    from tests.unit.test_successor_prepared import Decision

    async def scenario():
        runtime, _, _, _ = _program_runtime(tmp_path, route="sdk")
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        loop = runtime.body_loop
        ran = []
        _body_tool(runtime, "consume_item", ran)
        judged, release = asyncio.Event(), asyncio.Event()
        burning = {"now": True}
        runtime.body.get_reflex_facts = lambda: {**BURNING, "on_fire": burning["now"], "inventory_complete": True,
                                                 "sampled_at_ms": time.time() * 1000, "time": 14000}

        class Burning(Decision):
            async def ask(self, payload, **kwargs):
                questions = payload.get("questions") or {}
                if manager._program_waits and "eat" in questions.get("act", {}).get("criteria", {}):
                    return _answer(questions, ("eat",))
                return await super().ask(payload, **kwargs)

        async def result_judged_later(*_args, **_kwargs):
            burning["now"] = False
            judged.set()
            await release.wait()
            return "resume"

        loop._after_default_action = result_judged_later
        loop._client = runtime.decision_client = Burning(lambda: False)
        manager.agent_program("step(1)\nuntil(lambda: facts.time < 12000, timeout=10, meanwhile='hold')", "hold")
        try:
            assert await _until(lambda: manager._program_waits)
            loop.frame_now()
            await asyncio.wait_for(judged.wait(), 4)
            open_now = loop.protection_episode() is not None
            lease = runtime.body_control.snapshot().holder
            admitted = asyncio.create_task(await_admission("agent_now", "next-work", runtime.body_control,
                                                           running_protection=manager._running_protection))
            await asyncio.sleep(0.3)
            waited = not admitted.done()
            release.set()
            await asyncio.wait_for(admitted, 4)
        finally:
            release.set()
            await loop.stop()
            await manager.close()
            runtime.close()
        return runtime, ran, open_now, lease, waited

    runtime, ran, open_now, lease, waited = asyncio.run(scenario())
    assert ran and ran[0][1:3] == ("threat", "protection")
    assert lease == "none" and open_now and waited
    rows = [row if isinstance(row, dict) else {"event": row[0], **row[1]} for row in runtime.trace.events]
    assert [row["phase"] for row in rows if row["event"] == "protection_episode"] == ["begin", "end"]


def test_an_episode_ends_on_calm_when_decision_cannot_answer(tmp_path, monkeypatch):
    """Protection acted; the Body is calm on fresh facts, and Decision answers every result question unknown (it is
    down or late). E ends on calm (fresh harm, exposure, rq.calm), not on an answer: its token settles
    and the Agent's program waiting for it dispatches, instead of E holding the Body as long as Decision is silent."""
    from minebot.app import body_loop as body_loop_module, reflex_question as rq
    from minebot.app.body_loop import BodyLoop
    from tests.unit.test_reflex_tools import _until

    monkeypatch.setattr(body_loop_module, "FLOOR_DEFAULT", ())
    monkeypatch.setattr(body_loop_module, "FACT_FRAME_INTERVAL_S", 0.015)

    async def scenario():
        runtime, _, calls, _ = _program_runtime(tmp_path)
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        loop = runtime.body_loop = BodyLoop(runtime)
        loop.attach_life_store(runtime.life_store)
        record = {"call_id": "protection", "tool": "step", "params": {"x": 0}, "timeout_s": None,
                  "questions": 0, "supervision_context": {"idle_protection": True}}
        judged = []

        async def read():
            return {"position": [0, 64, 0], "health": 20}

        async def judge(*_args, **kwargs):
            judged.append(kwargs["purpose"])
            return rq.UNKNOWN

        loop._read_idle_facts = read
        loop._judge_frame = judge
        loop._protection_doing = {"choice": "engage", "tool": "step"}
        work = loop._after_default_action(record, ("step", {"x": 0}), {"success": True}, "p",
                                          protective_choice="engage", episode=True)
        task = loop._protection_task = loop._transaction(work, "engage", protective=True)
        try:
            assert await _until(lambda: judged)
            manager.agent_program("step(x=1)", "next work", timeout_s=8)
            assert await _until(lambda: calls, steps=200)
            return runtime, calls, await asyncio.wait_for(task, 1), len(judged)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await loop.stop()
            await manager.close()

    runtime, calls, after, questions = asyncio.run(scenario())
    assert after == "resume" and questions == 1 and calls[0]["x"] == 1
    rows = [row if isinstance(row, dict) else {"event": row[0], **row[1]} for row in runtime.trace.events]
    assert [row["phase"] for row in rows if row["event"] == "protection_episode"] == ["begin", "end"]
