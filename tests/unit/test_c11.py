"""Resuming an absolute goal requires evidence sampled after the previous stop.

A step protection stopped and handed back ("repeat") goes on by one decision (commit_next.hand_back), wherever it is
resumed: its run still live and its loan still lent, the old dispatch's stop answered, then a sample of the Body newer
than any it had when the step came back, in the same life. Arrived on it, the step settles; not there, it is sent again
toward the same cell from where the Body stands, with what is left of its own deadline and the program's locals intact.
A sample or a receipt that never comes ends the wait with a result, never a held stack. A replaced or terminated run cannot resume.
"""
import asyncio
import time

from minebot.app import commit_next
from minebot.brain.registry import RegisteredTool, ToolSidecar
from minebot.contract import ToolResult
from minebot.app.reflex_tools import ReflexManager
from tests.unit.test_body_program_manager import _handoff, _program_runtime, _programs

GOAL = [20, 64, 10]
BUDGET_S = 60.0
RESUMED = {"choice": "flee", "tool": "move_away", "then": "resume"}


def _repeat():
    out = _handoff("repeat", default_action=RESUMED)
    out["metrics"]["direct_call_handoff"]["settlement"] = {"settled": True, "native_stopped": True}
    return out


class _Body:
    """The client's samples: where the Body stands, stamped on each read while the client reports, frozen when not."""

    def __init__(self, position):
        self.position, self.reporting, self.at = list(position), True, time.time() * 1000

    def facts(self):
        if self.reporting:
            self.at += 1
        return {"health": 20.0, "position": list(self.position), "dimension": "minecraft:overworld",
                "sampled_at_ms": self.at}


def _runtime(tmp_path, steps, position=(0.5, 64, 0.5)):
    """The stand-in runtime with move_to; steps[i](arguments) answers the i-th dispatch, which it records."""
    runtime, facts, _calls, stops = _program_runtime(tmp_path)
    runtime.registry.register(RegisteredTool(
        "move_to", "Walk to pos.", {"type": "object", "properties": {"pos": {"type": "array"},
                                                                     "radius": {"type": "integer"}},
                                    "required": ["pos"], "additionalProperties": False},
        lambda params: ToolResult(True, "arrived", False).to_payload(),
        ToolSidecar("move_to", mutating=True, timeout_s=BUDGET_S)))
    body = _Body(position)
    runtime.body.get_reflex_facts = body.facts
    sent = []

    async def run_tool(tool, _callback, _tool, arguments, *_args, **kwargs):
        sent.append({"tool": tool.name, "pos": arguments.get("pos"), "timeout_s": kwargs.get("timeout_s")})
        answer = steps[len(sent) - 1] if len(sent) <= len(steps) else None
        out = await answer(arguments) if answer else None
        return out or {"success": True, "reason": "arrived", "metrics": {}}

    runtime.run_tool = run_tool
    return runtime, facts, sent, stops, body


async def _until(predicate, limit=3.0):
    async with asyncio.timeout(limit):
        while not predicate():
            await asyncio.sleep(0.005)


def _handbacks(runtime):
    return [row[1] for row in runtime.trace.events if row[0] == "handback"]


async def _program(runtime, facts, code):
    manager = ReflexManager(runtime)
    manager.bind_loop(asyncio.get_running_loop())
    manager.agent_program(code, "go there")
    await _until(lambda: _programs(facts))
    await manager.close()
    return _programs(facts)[0]


CODE = f"n = 7\nr = move_to(pos={GOAL})\nreport(n=n, ok=r.ok, why=r.reason)"


def test_absolute_goal_replanned_from_post_stop_position(tmp_path):
    """Protection carried the Body onto the goal: a sample after the stop shows it there, and the step settles as
    arrived without another dispatch. Carried elsewhere, the same cell is asked again from there, once, within the
    step's own deadline, and the program's locals are as they were."""
    async def stopped_at(name, where):
        holder = {}

        async def stopped(_arguments):
            await asyncio.sleep(0.05)       # the stop and protection took time out of the step's deadline
            holder["body"].position = list(where)
            holder["runtime"].body_control.settle()
            return _repeat()

        runtime, facts, sent, _stops, body = _runtime(tmp_path / name, [stopped])
        holder.update(body=body, runtime=runtime)
        return await _program(runtime, facts, CODE), sent, runtime

    fact, sent, runtime = asyncio.run(stopped_at("on", [20.5, 64, 10.5]))
    assert len(sent) == 1
    assert fact["program"]["reports"] == [{"line": 3, "n": 7, "ok": True, "why": "arrived"}]
    [row] = _handbacks(runtime)
    assert (row["kind"], row["reason"], row["position"]) == ("settle", "arrived", GOAL)

    fact, sent, runtime = asyncio.run(stopped_at("short", [12.5, 64, 10.5]))
    assert [call["pos"] for call in sent] == [GOAL, GOAL]
    assert sent[1]["timeout_s"] is not None and sent[1]["timeout_s"] <= BUDGET_S - 0.05
    assert fact["program"]["reports"] == [{"line": 3, "n": 7, "ok": True, "why": "arrived"}]
    [row] = _handbacks(runtime)
    assert (row["kind"], row["position"]) == ("redispatch", [12, 64, 10])
    from tools.check_trace_invariants import check_handback
    assert check_handback(runtime_rows(runtime))["violations"] == 0


def runtime_rows(runtime):
    return [{"event": name, **payload} for name, payload in runtime.trace.events]


def test_pre_stop_sample_cannot_resume(tmp_path):
    """The last sample before the step came back is no evidence of where the stop left the Body: on it, a Body seen
    short of the goal is not sent again, nor one seen on it settled. Only the next sample decides."""
    def scenario(before, after):
        holder = {}

        async def stopped(_arguments):
            body = holder["body"]
            body.position, body.reporting = list(before), False
            holder["runtime"].body_control.settle()

            async def report_later():
                await asyncio.sleep(0.2)
                body.position, body.reporting = list(after), True
            holder["later"] = asyncio.create_task(report_later())
            return _repeat()

        runtime, facts, sent, _stops, body = _runtime(tmp_path / str(before[0]), [stopped])
        holder.update(body=body, runtime=runtime)

        async def run():
            fact = await _program(runtime, facts, CODE)
            return fact, sent, runtime
        return asyncio.run(run())

    # The old sample shows the Body short of the goal; the first one after the stop shows it there.
    fact, sent, runtime = scenario([12.5, 64, 10.5], [20.5, 64, 10.5])
    assert len(sent) == 1 and fact["program"]["reports"][0]["why"] == "arrived"
    [row] = _handbacks(runtime)
    assert row["sample_version"] > row["barrier"] and row["waited_s"] >= 0.15
    # The old sample shows it on the goal; after the stop it stands short, so the cell is asked again.
    fact, sent, runtime = scenario([20.5, 64, 10.5], [12.5, 64, 10.5])
    assert len(sent) == 2
    [row] = _handbacks(runtime)
    assert (row["kind"], row["position"]) == ("redispatch", [12, 64, 10])


def test_handback_without_new_sample_or_receipt_is_told_not_held(tmp_path, monkeypatch):
    """Every wait of a hand-back has an exit: a client that stops reporting, or a stop whose receipt never comes,
    ends the step with a result the program can act on within SAMPLE_WAIT_S. Nothing is sent again meanwhile."""
    monkeypatch.setattr(commit_next, "SAMPLE_WAIT_S", 0.3, raising=False)

    def scenario(name, lost):
        holder = {}

        async def stopped(_arguments):
            lost(holder)
            return _repeat()

        runtime, facts, sent, _stops, body = _runtime(tmp_path / name, [stopped])
        holder.update(body=body, runtime=runtime)

        async def run():
            began = time.monotonic()
            fact = await _program(runtime, facts, CODE)
            return fact, sent, runtime, time.monotonic() - began
        return asyncio.run(run())

    def no_sample(holder):
        holder["body"].reporting = False
        holder["runtime"].body_control.settle()

    def no_receipt(holder):
        holder["runtime"].body_control.mark_unknown()

    for name, lost, why in (("sample", no_sample, "position_unverified"), ("receipt", no_receipt, "control_unknown")):
        fact, sent, runtime, took = scenario(name, lost)
        assert len(sent) == 1, name
        assert fact["program"]["reports"] == [{"line": 3, "n": 7, "ok": False, "why": why}], name
        assert took < 2.0, name
        [row] = _handbacks(runtime)
        assert row["kind"] == "deny" and 0.3 <= row["waited_s"] < 0.3 + 0.5, name


def test_wait_ready_during_episode_reclaims_once(tmp_path, monkeypatch):
    """P's free wait lent the Body to the item B; E took it from B, and while E runs P's wait comes due. E is not cut
    short and no stop is sent while it runs; at E's end P takes the Body back once and goes on, and B, handed back by
    E, does not take it again before P has."""
    import minebot.app.reflex_tools as reflex_tools
    from types import SimpleNamespace
    from tests.unit.test_c07 import WOOD, _idle_body, _SlowDecision

    first = {**WOOD, "id": "first", "program": {"code": "step(x=1)\nwait(60)\nstep(x=2)", "timeout_s": 120}}
    second = {**WOOD, "id": "second", "program": {"code": "step(x=3)\nstep(x=4)", "timeout_s": 120}}
    runtime, calls, _ = _idle_body(tmp_path, _SlowDecision(0.01, "need_first"), items=(first, second))
    stamp = [time.monotonic()]
    monkeypatch.setattr(reflex_tools, "time", SimpleNamespace(time=time.time, monotonic=lambda: stamp[0]))
    episode, stops = [None], []
    e_over = asyncio.Event()

    async def never_yields(_waiting):
        return False

    runtime.body_loop = SimpleNamespace(protection_episode=lambda: episode[0], protection_yields=never_yields)
    run_tool, stop = runtime.run_tool, runtime.cancel_active_execution_with_facts
    acts = []

    async def taken_by_e(tool, callback, _tool, arguments, *args, **kwargs):
        if arguments.get("x") == 3 and not acts:
            # B's step: E stops it and acts inside its call; E hands it back when it ends.
            await run_tool(tool, callback, _tool, arguments, *args, **kwargs)
            act = asyncio.create_task(e_over.wait())
            acts.append(act)
            episode[0] = ((act,), {"choice": "flee"})
            await act
            return _repeat()
        return await run_tool(tool, callback, _tool, arguments, *args, **kwargs)

    async def recorded_stop(reason, **kwargs):
        stops.append((reason, episode[0] is not None))
        return await stop(reason, **kwargs)

    runtime.run_tool = taken_by_e
    runtime.cancel_active_execution_with_facts = recorded_stop

    def waits():
        return [row for row in runtime.trace.events if row["event"] == "body_program_wait"]

    async def scenario():
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        try:
            assert manager.start_project(first)
            await _until(waits)
            deadline = waits()[0]["deadline"]
            assert manager.start_project(second)
            await _until(lambda: acts)
            stamp[0] = deadline + 1
            manager.poke_waits()
            await asyncio.sleep(0.15)
            during = [call["x"] for call in calls]
            e_over.set()
            await _until(acts[0].done)
            episode[0] = None
            manager.protection_ended(None)
            await _until(lambda: [call["x"] for call in calls].count(4) == 1)
            return during
        finally:
            e_over.set()
            await manager.close()

    during = asyncio.run(scenario())
    assert during == [1, 3]
    assert not acts[0].cancelled()
    assert [reason for reason, in_e in stops if in_e] == []
    after = [call["x"] for call in calls][2:]
    assert after[0] == 2 and after.count(2) == 1 and calls[2]["owned"]
    # B goes on only after P's run ended, from its own step again.
    assert after == [2, 3, 4]


def test_replaced_or_dead_stack_never_receives_return(tmp_path):
    """While protection holds a step, its program is replaced, or the Body dies (its attempt yielded, its run cancelled
    a moment later): the old program gets no result, no report, and sends nothing more."""
    async def replaced():
        gate = asyncio.Event()

        async def held(_arguments):
            await gate.wait()
            runtime.body_control.settle()
            return _repeat()

        runtime, facts, sent, _stops, _body = _runtime(tmp_path / "replaced", [held])
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        manager.agent_program(CODE + "\nmove_to(pos=[1, 64, 1])", "go there")
        await _until(lambda: sent)
        manager.agent_program("move_to(pos=[5, 64, 5])", "elsewhere", replace=True)
        await asyncio.sleep(0.05)
        gate.set()
        await _until(lambda: len(_programs(facts)) == 2)
        await asyncio.sleep(0.1)
        await manager.close()
        return _programs(facts), sent, runtime

    async def died(answer):
        holder = {}

        async def killed(_arguments):
            runtime = holder["runtime"]
            current = runtime.work_records.current
            runtime.work_records.finish(current.owner_id, "yielded", "death")
            runtime.body_control.settle()

            async def cancel_later():
                await asyncio.sleep(0.05)
                holder["manager"].request_cancel("death")
            holder["cancel"] = asyncio.create_task(cancel_later())
            return answer()

        runtime, facts, sent, _stops, _body = _runtime(tmp_path / f"died-{len(answer.__name__)}", [killed])
        manager = ReflexManager(runtime)
        holder.update(runtime=runtime, manager=manager)
        manager.bind_loop(asyncio.get_running_loop())
        manager.agent_program(CODE + "\nmove_to(pos=[1, 64, 1])", "go there")
        await _until(lambda: _programs(facts))
        await asyncio.sleep(0.1)
        await manager.close()
        return _programs(facts), sent, runtime

    def cut_short():
        return {"success": False, "reason": "stopped_by_decision", "canRetry": True, "metrics": {}}

    programs, sent, runtime = asyncio.run(replaced())
    assert [call["pos"] for call in sent] == [GOAL, [5, 64, 5]]
    assert programs[0]["status"] == "cancelled" and not programs[0]["program"].get("reports")
    assert all(row["kind"] == "none" for row in _handbacks(runtime))
    for answer in (cut_short, _repeat):
        programs, sent, runtime = asyncio.run(died(answer))
        assert [call["pos"] for call in sent] == [GOAL], answer.__name__
        assert not programs[0]["program"].get("reports"), answer.__name__
        assert programs[0]["status"] != "completed", answer.__name__


def test_horizontal_goal_rechecks_the_same_column_after_an_interruption():
    from dataclasses import replace

    # A threat interrupted a long surface leg. The measured walk's coordinates
    # floor toward negative infinity. No implicit Y may enter the radius.
    goal = commit_next.Goal.of("move_to", {"xz": [-458.748, -778.043], "radius": 12})
    assert goal is not None and goal.cell == (-459, -779)
    here = commit_next.Sample((-447, -42, -779), "minecraft:overworld", 10.0, 1)
    base = commit_next.Handback(goal, 1, 9.0, True, None, 100.0, sample=here)
    assert commit_next.hand_back(base, 40.0).reason == "arrived"
    off = replace(here, cell=(-447, 127, -780))
    assert commit_next.hand_back(replace(base, sample=off), 40.0).payload() == {
        "kind": "redispatch", "remaining": 60.0}
    assert commit_next.hand_back(replace(base, barrier=10.0), 40.0).reason == "no_sample_after_stop"
    assert commit_next.hand_back(replace(base, sample=off, blocked="outside_constraint"), 40.0).kind == "deny"
    exact = commit_next.Goal.of("move_to", {"xz": [0, 0]})
    assert exact.reached((0, 255, 0)) and not exact.reached((1, 255, 0))
    assert not commit_next.Goal.of("move_to", {"pos": [0, 64, 0]}).reached((0, 255, 0))


def test_an_entrance_position_does_not_prove_the_transition():
    for args in ({"through_portal": True, "pos": [4, 64, 3]}, {"through_portal": True},
                 {"xz": [1, 3], "pos": [1, 64, 3]}, {"xz": [1]}, {"xz": [1, float("nan")]}):
        assert commit_next.Goal.of("move_to", args) is None
    assert commit_next.Goal.of("place_block", {"xz": [0, 2]}) is None


def test_hand_back_decides_revocation_and_loan_before_evidence_and_c_after_arrival():
    """The decision's order on frozen inputs: a revoked run or a loan that is up gets nothing whatever the evidence;
    an unanswered stop waits and unknown control is told; a sample from before the stop or another life is no
    evidence; arrival settles even where C would refuse the walk; C refuses only a walk still to make."""
    goal = commit_next.Goal("move_to", (20, 64, 10))
    here = commit_next.Sample((12, 64, 10), "minecraft:overworld", 10.0, 1)
    there = commit_next.Sample((20, 64, 10), "minecraft:overworld", 10.0, 1)
    base = commit_next.Handback(goal, 1, 5.0, True, None, 100.0, here)
    decide = commit_next.hand_back
    from dataclasses import replace
    assert decide(replace(base, revoked="loan_ended", stopped=None), 0).payload() == {"kind": "none",
                                                                                   "reason": "loan_ended"}
    assert decide(replace(base, stopped=False), 0).kind == "pending_evidence"
    assert decide(replace(base, stopped=None), 0).reason == "control_unknown"
    assert decide(replace(base, barrier=10.0), 0).reason == "no_sample_after_stop"
    assert decide(replace(base, sample=replace(here, scope=2)), 0).payload() == {"kind": "none",
                                                                                "reason": "scope_changed"}
    assert decide(replace(base, sample=there, blocked="outside_constraint"), 0).reason == "arrived"
    assert decide(replace(base, blocked="outside_constraint"), 0).payload() == {"kind": "deny",
                                                                               "reason": "outside_constraint"}
    assert decide(base, 40.0).payload() == {"kind": "redispatch", "remaining": 60.0}
    assert decide(base, 100.0).reason == "deadline_exceeded"


def test_k_handback_clauses():
    """K on handback rows: an arrival or a walk decided on a sample not newer than the barrier, a revoked run given a
    result, a second hand-back after a call was closed, and a wait past SAMPLE_WAIT_S are each a violation."""
    from tools.check_trace_invariants import check_handback
    ok = {"event": "handback", "kind": "settle", "reason": "arrived", "goal": GOAL, "barrier": 5.0,
          "sample_version": 6.0, "scope": 1, "sample_scope": 1, "call_id": "c1", "waited_s": 0.1, "revoked": None}
    rows = [ok,
            {**ok, "call_id": "c2", "sample_version": 5.0},
            {**ok, "call_id": "c3", "kind": "deny", "reason": "outside_constraint", "revoked": "replaced"},
            {**ok, "call_id": "c1", "kind": "redispatch"},
            {**ok, "call_id": "c4", "kind": "none", "reason": "loan_ended", "revoked": "loan_ended",
             "waited_s": commit_next.SAMPLE_WAIT_S + 1}]
    report = check_handback(rows)
    bad = [(r["assertion"], r["call_id"]) for r in report["results"] if r["verdict"] == "violation"]
    assert sorted(bad) == sorted([("I4_handback_post_stop", "c2"), ("I4_handback_live", "c3"),
                                  ("I4_handback_once", "c1"), ("I4_handback_bounded", "c4")])
