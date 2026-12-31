"""Start receipts identify the current work. Timing stays in the trace."""
import asyncio

from minebot.app import reflex_tools
from minebot.app.reflex_tools import ReflexManager
from tests.unit.test_body_program_manager import _program_runtime
from tests.unit.test_reflex_tools import _until


def _manager(runtime):
    manager = ReflexManager(runtime)
    manager.bind_loop(asyncio.get_running_loop())
    return manager


def _gaps(runtime):
    return [event for event in runtime.trace.events if event[0] == "agent_program_gap"]


async def _ended(manager, facts, count):
    assert await _until(lambda: len(facts) >= count and manager._program_running is None)


def test_the_first_started_receipt_says_nothing_is_queued_and_what_a_queued_program_does(tmp_path):
    async def scenario():
        runtime, facts, _, _ = _program_runtime(tmp_path)
        manager = _manager(runtime)
        receipt = manager.agent_program("step(1)", "one step")
        said = receipt["nextSuggestion"]
        assert receipt["reason"] == "started"
        assert said == "Running 'one step'. Its end wakes you. The queue is empty."
        # No program has followed another yet: there is nothing to count, and nothing is said of it.
        assert "Last hour" not in said
        # A fact and its consequence, not a direction.
        assert "end your turn" not in said and "should" not in said
        await _ended(manager, facts, 1)
        await manager.close()

    asyncio.run(scenario())


def test_gap_is_traced_but_receipt_names_only_the_current_program(tmp_path):
    async def scenario():
        runtime, facts, _, _ = _program_runtime(tmp_path)
        manager = _manager(runtime)
        manager.agent_program("step(1)", "first")
        await _ended(manager, facts, 1)
        await asyncio.sleep(0.05)
        receipt = manager.agent_program("step(2)", "second")
        said = receipt["nextSuggestion"]
        assert "second" in said and "Last hour" not in said
        [gap] = _gaps(runtime)
        assert 0.05 <= gap[1]["seconds"] < 5
        await _ended(manager, facts, 2)
        await manager.close()

    asyncio.run(scenario())


def test_a_program_queued_while_the_one_ahead_runs_leaves_no_gap(tmp_path):
    async def scenario():
        gate = asyncio.Event()
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates={1: gate})
        manager = _manager(runtime)
        manager.agent_program("step(1)", "first", goal="True")
        assert await _until(lambda: calls)
        queued = manager.agent_program("step(2)", "second")
        assert queued["reason"] == "queued"
        gate.set()
        await _ended(manager, facts, 2)
        assert _gaps(runtime) == []
        # The queued one ended with nothing behind it: the program after it is the first counted.
        receipt = manager.agent_program("step(3)", "third")
        assert "third" in receipt["nextSuggestion"] and len(_gaps(runtime)) == 1
        await _ended(manager, facts, 3)
        await manager.close()

    asyncio.run(scenario())


def test_an_inline_read_shows_the_open_gap_only_while_waiting_for_work(tmp_path):
    async def scenario():
        runtime, facts, _, _ = _program_runtime(tmp_path)
        manager = _manager(runtime)
        runtime.work_now = lambda: 'waiting_on_agent'

        async def read():
            receipt = manager.agent_program("report(facts.health)", "a read", answer_inline=True)
            return (await manager.program_answer(receipt)).get("nextSuggestion")

        assert not await read()
        manager.agent_program("step(1)", "an action")
        await _ended(manager, facts, 1)
        manager._agent_program_ended_at -= 150
        note = await read()
        assert "150 s" in note and "one program" in note and "waiting" in note
        assert _gaps(runtime) == []
        runtime.work_now = lambda: 'working'
        assert not await read()
        await manager.close()

    asyncio.run(scenario())


def test_a_program_that_only_reads_does_not_close_the_gap(tmp_path):
    async def scenario():
        runtime, facts, _, _ = _program_runtime(tmp_path)
        manager = _manager(runtime)
        manager.agent_program("step(1)", "first")
        await _ended(manager, facts, 1)
        manager.agent_program("report(facts.health)", "a read")
        assert await _until(lambda: manager._program_running is None)
        assert _gaps(runtime) == []
        await asyncio.sleep(0.05)
        manager.agent_program("step(2)", "second")
        [gap] = _gaps(runtime)
        # Measured from the end of the program that acted, across the read.
        assert gap[1]["seconds"] >= 0.05
        assert await _until(lambda: manager._program_running is None)
        await manager.close()

    asyncio.run(scenario())


def test_a_program_started_long_after_the_last_one_ended_does_not_follow_it(tmp_path, monkeypatch):
    async def scenario():
        monkeypatch.setattr(reflex_tools, "AGENT_GAP_MAX_S", 0.02)
        runtime, facts, _, _ = _program_runtime(tmp_path)
        manager = _manager(runtime)
        manager.agent_program("step(1)", "first")
        await _ended(manager, facts, 1)
        await asyncio.sleep(0.1)
        receipt = manager.agent_program("step(2)", "much later")
        assert _gaps(runtime) == [] and "Last hour" not in receipt["nextSuggestion"]
        await _ended(manager, facts, 2)
        await manager.close()

    asyncio.run(scenario())


def test_repeating_a_program_on_purpose_still_runs_twice(tmp_path):
    async def scenario():
        gate = asyncio.Event()
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates={1: gate})
        manager = _manager(runtime)
        manager.agent_program("step(1)", "first", goal="True")
        assert await _until(lambda: calls)
        receipt = manager.agent_program("step(1)", "first")
        assert receipt["reason"] == "queued"
        gate.set()
        await _ended(manager, facts, 2)
        await manager.close()

    asyncio.run(scenario())


def test_the_tool_description_says_what_the_body_does_after_an_end_with_nothing_queued():
    # The receipt stays short; the mechanism is said once, in the description: the Body goes on to its ladder.
    assert "after a program's end the Body turns to its ladder at once" in reflex_tools.PROGRAM_RULES


def test_survey_cost_is_local_to_the_turn_and_leaves_room_for_deliberate_waiting(tmp_path):
    from minebot.app.runtime_trace import program_origin

    async def scenario():
        runtime, facts, _, _ = _program_runtime(tmp_path)
        runtime.work_now = lambda: "waiting_on_agent"
        manager = _manager(runtime)

        async def read(turn, intent):
            token = program_origin.set({"caused_by": turn})
            try:
                receipt = manager.agent_program("report(facts.health)", intent, answer_inline=True)
                return (await manager.program_answer(receipt)).get("nextSuggestion") or ""
            finally:
                program_origin.reset(token)

        try:
            assert not await read("one", "survey the bridge")
            note = await read("one", "survey the far side")
            assert "2 read-only programs" in note and "survey the bridge" in note
            assert "since the first answer" in note
            assert "permission" not in note and "end the turn" not in note
            later = await read("one", "check clearance")
            assert "3 read-only programs" in later and "Body waiting" in later
            assert "Previous question" not in later and "hand back" not in later
            assert not await read("two", "check the landing")
            manager.agent_program("step(1)", "take one step")
            await _ended(manager, facts, 1)
            assert "read-only programs" not in await read("two", "see where we are")
            runtime.work_now = lambda: "working"
            assert not await read("two", "inspect while the Body works")
            manager._running_protection = lambda: (("episode",), {})
            assert not await read("three", "survey exposure")
            note = await read("three", "inspect threats")
            assert "2 read-only programs" in note and "protecting" in note and "waiting" not in note
            manager._running_protection = lambda: None
            runtime.work_now = lambda: "waiting_on_agent"
            assert "3 read-only programs" in await read("three", "look again")
        finally:
            await manager.close()

    asyncio.run(scenario())


def test_bound_successor_never_starts_as_stale_independent_work(tmp_path):
    async def scenario():
        gate = asyncio.Event()
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates={1: gate})
        manager = _manager(runtime)
        first = manager.agent_program("step(1)", "first", goal="True")
        pid = first["metrics"]["program_id"]
        assert await _until(lambda: calls)
        receipt = manager.agent_program("step(9)", "wrong", after_program="old")
        assert receipt["reason"] == "predecessor_changed" and pid in receipt["nextSuggestion"]
        assert manager.agent_program("step(9)", "replace", after_program=pid, replace=True)["reason"] == "invalid_successor"
        assert manager.agent_program("step(2)", "second", after_program=pid)["reason"] == "queued"
        receipt = manager.agent_program("step(9)", "extra", after_program=pid)
        assert receipt["reason"] == "predecessor_changed" and "Next queued" in receipt["nextSuggestion"]
        gate.set()
        await _ended(manager, facts, 2)
        receipt = manager.agent_program("step(9)", "late", after_program=pid)
        assert receipt["reason"] == "predecessor_changed" and "without after_program" in receipt["nextSuggestion"]
        assert len(calls) == 2 and not _gaps(runtime)
        await manager.close()

    asyncio.run(scenario())


def test_only_a_successor_planned_while_its_uninterrupted_predecessor_was_running_can_join(tmp_path):
    import time
    from minebot.app.runtime_trace import program_origin

    async def scenario(mode):
        gate = asyncio.Event()
        runtime, facts, calls, _ = _program_runtime(tmp_path / mode, gates={1: gate})
        manager = _manager(runtime)
        try:
            goal = "facts.health < 20" if mode == "failed" else "facts.health == 20"
            pid = manager.agent_program("step(1)", "first", goal=goal)["metrics"]["program_id"]
            assert await _until(lambda: calls)
            at = time.monotonic()
            gate.set()
            await _ended(manager, facts, 1)
            if mode == "failed":
                assert facts[0]["goal_verdict"] == "false", facts[0]
            if mode == "other":
                manager.agent_program("step(5)", "another plan")
                await _ended(manager, facts, 2)
            elif mode == "revoked":
                runtime.body_control.authority.next_generation()
            elif mode == "released_again":
                runtime.body_control.settle()
            elif mode == "death":
                runtime.body_control.authority.invalidate_generation("death")
            elif mode == "late":
                at = time.monotonic()
            token = program_origin.set({"context_at": at})
            try:
                reply = manager.agent_program("step(2)", "continue", after_program=pid)
                if mode == "join":
                    assert reply["reason"] == "started"
                    await _ended(manager, facts, 2)
                    assert [c["x"] for c in calls] == [1, 2]
                    assert manager.agent_program("step(3)", "duplicate", after_program=pid)["reason"] == "predecessor_changed"
                else:
                    assert reply["reason"] == "predecessor_changed", mode
                    assert not any(c["x"] == 2 for c in calls)
            finally:
                program_origin.reset(token)
        finally:
            await manager.close()

    for mode in ("join", "failed", "late", "other", "revoked", "released_again", "death"):
        asyncio.run(scenario(mode))


def test_bound_survey_waits_for_its_predecessor_and_observes_the_new_state(tmp_path):
    async def scenario():
        gate = asyncio.Event()
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates={1: gate})
        manager = _manager(runtime)
        try:
            pid = manager.agent_program("step(1)", "walk", goal="True")["metrics"]["program_id"]
            assert await _until(lambda: calls)
            assert manager.agent_program("look()", "inspect arrival", after_program=pid)["reason"] == "queued"
            assert [c["tool"] for c in calls] == ["step"]
            gate.set()
            await _ended(manager, facts, 2)
            assert [c["tool"] for c in calls] == ["step", "look"]
            assert not calls[-1]["owned"]
        finally:
            await manager.close()

    asyncio.run(scenario())
