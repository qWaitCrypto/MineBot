"""The event loop keeps its beat while the state and conversation stores write under load.

A loaded disk holds a SQLite write lock for a long time. The conversation's
commits must not hold the state store's lock (they keep their own file), and
the Body's per-tick writes (work records, tool observations) must not wait for
any commit on the loop. LoopWatchdog is the judge, at a 50 ms threshold.
"""

import asyncio
import sqlite3
import threading
import time

from minebot.app.conversation import PersistentWindowedConversationSession, conversation_db_path
from minebot.app.life_profile import LifeStore
from minebot.app.loop_watchdog import LoopWatchdog
from minebot.app.runtime_state import RuntimeScope, RuntimeStateStore
from minebot.app.observability import JsonlObservationSink
from minebot.app.progress_epochs import PersistentProgressEpochArchive
from minebot.app.runtime_trace import RuntimeTrace
from minebot.app.work_queue import PersistentWorkIntentQueue, WorkIntentKind, WorkIntentState
from minebot.app.work_record import Execution, GoalCondition, WorkRecordStore

SCOPE = RuntimeScope("server", "world", "StressBot")
STALL_S = 0.05


class Trace:
    def __init__(self):
        self.events = []

    def emit(self, name, **fields):
        self.events.append({"event": name, **fields})


def hold_write_lock(path, stop, hold_s=0.3):
    """A slow disk: each commit keeps the file's write lock for hold_s."""
    connection = sqlite3.connect(str(path), isolation_level=None, timeout=10)
    try:
        while not stop.is_set():
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("CREATE TABLE IF NOT EXISTS slow_disk (n INTEGER)")
            connection.execute("INSERT INTO slow_disk VALUES (1)")
            time.sleep(hold_s)
            connection.execute("COMMIT")
            time.sleep(0.005)
    finally:
        connection.close()


async def run_load(tmp_path, *, seconds=3.0):
    state_path = tmp_path / "state.sqlite3"
    store = RuntimeStateStore(state_path)
    store.register_scope(SCOPE)
    queue = PersistentWorkIntentQueue(store, SCOPE)
    conversation = PersistentWindowedConversationSession(
        SCOPE.conversation_session_id, state_path, archive_store=store, scope=SCOPE)
    await conversation.sync_archive()
    life = LifeStore(tmp_path / "life", SCOPE)
    trace = Trace()
    store.trace = trace
    watchdog = LoopWatchdog(trace, threshold_s=STALL_S, interval_s=0.01, sample_at_s=(STALL_S,))
    stop = threading.Event()
    slow = threading.Thread(target=hold_write_lock, args=(conversation_db_path(state_path), stop))
    text = "x" * 20_000
    record = {"id": "record-1", "result": "active", "latest": {"version": 1}, "terminal_at": None,
              "facts": {"seen": text[:4000]}}

    async def agent_turns():
        turn = 0
        while not stop.is_set():
            await conversation.add_items([{"role": "user", "content": f"{text}{turn}"},
                                          {"role": "assistant", "content": text}])
            turn += 1

    async def model_turn_bookkeeping():
        while not stop.is_set():
            queue.enqueue(WorkIntentKind.REFLEX_FACT, source="stress", payload={"at": time.monotonic()})
            intent = await asyncio.to_thread(queue.lease_next)
            if intent is not None:
                await asyncio.to_thread(queue.renew, intent)
                await asyncio.to_thread(queue.complete, intent)
            await asyncio.sleep(0.02)

    watchdog.start()
    slow.start()
    tasks = [asyncio.create_task(agent_turns()), asyncio.create_task(model_turn_bookkeeping())]
    ticks = 0
    deadline = time.monotonic() + seconds
    try:
        while time.monotonic() < deadline:
            store.save_work_record(SCOPE, record, "goal")
            store.create_tool_observation(SCOPE, tool_name="mine", tool_call_id=f"call-{ticks}",
                                          result={"success": True, "cells": text[:8000]}, complete=True)
            life.record_project_event("mine", "started", by="agent", tick=ticks)
            if ticks % 20 == 0:
                revision = life.read()["revision"]
                life.update({"routine": f"mine, tick {ticks}"}, expected_revision=revision, reason="my day moves on")
            ticks += 1
            await asyncio.sleep(0.005)
    finally:
        stop.set()
        await asyncio.gather(*tasks)
        slow.join()
        await watchdog.stop()
        conversation.close()
        queue.close()
        store.flush()
        written = store.query_tool_observations(SCOPE, tool_name="mine", limit=1)["total_matches"]
        store.close()
        life.flush()
    return trace.events, ticks, written, life


def test_loop_never_stalls_while_both_stores_write_under_a_slow_disk(tmp_path):
    events, ticks, written, life = asyncio.run(run_load(tmp_path))
    stalls = [event for event in events if event["event"] == "event_loop_stalled"]
    assert stalls == [], [(event["stalled_s"], event["samples"][:1]) for event in stalls]
    assert [event for event in events if event["event"] == "state_loop_wait"] == []
    account = events[-1]
    assert account["event"] == "event_loop_stalls" and account["count"] == 0 and account["longest_s"] < STALL_S
    # Every life write reached its files, the last revision on disk.
    assert LifeStore(life.path.parent, SCOPE).read()["revision"] == life.read()["revision"] > 1
    # The Body ticked at its pace and every deferred write reached the database.
    assert ticks > 200
    assert written == ticks


def epoch_record(step, *, keys=()):
    return {
        "epoch_id": f"epoch-{step}", "run_id": "run-1", "model_turn": step + 1,
        "members": [{"tool_call_id": f"call-{step}", "tool": "mine", "status": "success"}],
        "evidence_refs": [f"observation:{step}"], "epistemic_keys": list(keys),
        "material_changed": step % 2 == 0,
        "commit_input": {"version": 1, "task_identity_bound": True, "task_id": None, "apply": True,
                         "steps": [], "pending_stop_reasons": []},
    }


class SlowWriterStore(RuntimeStateStore):
    """A writer thread that takes 200 ms for every write while slow is set."""

    def __init__(self, path):
        self.slow = threading.Event()
        super().__init__(path)

    def _writer_loop(self):
        while (item := self._writes.get()) is not None:
            if self.slow.is_set():
                time.sleep(0.2)
            write, args = item
            try:
                write(*args)
            except Exception:
                self._write_failures += 1


async def run_slow_writer(tmp_path, *, seconds=2.0):
    path = tmp_path / "state.sqlite3"
    store = SlowWriterStore(path)
    store.register_scope(SCOPE)
    queue = PersistentWorkIntentQueue(store, SCOPE)
    trace = Trace()
    records = WorkRecordStore(trace.emit, db=store, scope=SCOPE)
    records.observe({"health": 20, "cells": ["stone"] * 2000}, source="body_state", sampled_at=time.time())
    records.start("program-1", GoalCondition("facts.health == 20", "program_facts"), "agent_program",
                  "admitted", execution=Execution("entry", "program-1", 1))
    store.trace = trace
    epochs = PersistentProgressEpochArchive(store, SCOPE)
    watchdog = LoopWatchdog(trace, threshold_s=STALL_S, interval_s=0.01, sample_at_s=(STALL_S,))
    longest: dict[str, float] = {}
    staged: list[dict] = []

    def timed(name, call, *args, **kwargs):
        started = time.perf_counter()
        result = call(*args, **kwargs)
        longest[name] = max(longest.get(name, 0.0), time.perf_counter() - started)
        return result

    store.slow.set()
    watchdog.start()
    leased = []
    step = 0
    deadline = time.monotonic() + seconds
    try:
        while time.monotonic() < deadline:
            timed("register_scope", store.register_scope, SCOPE)
            timed("create_tool_observation", store.create_tool_observation, SCOPE, tool_name="mine",
                  tool_call_id=f"call-{step}", result={"success": True, "cells": "x" * 8000}, complete=True)
            timed("enqueue", queue.enqueue, WorkIntentKind.REFLEX_FACT, source="stress", payload={"step": step})
            intent = timed("lease_next", queue.lease_next, kind=WorkIntentKind.REFLEX_FACT)
            timed("renew", queue.renew, intent)
            leased.append(timed("complete", queue.complete, intent))
            timed("cursor", records.cursor, "program-1", Execution("program line", "program-1", 2 + step % 7))
            # A model response's tool batch settles: its epoch, and a stop on every third.
            epoch = timed("progress_epoch", epochs.store,
                          epoch_record(step, keys=(f"region:{step % 3}", f"item:{step}")))
            if step % 3 == 0:
                timed("progress_abort", epochs.mark_progress_aborted, epoch["epoch_id"])
            # Read after write: the settled epoch is visible before the writer reaches it.
            assert timed("latest_cursor", epochs.latest_cursor) == epoch["cursor"]
            assert timed("list_after", epochs.list_after, epoch["cursor"] - 1)[0]["epoch_id"] == epoch["epoch_id"]
            staged.append(epoch)
            step += 1
            await asyncio.sleep(0.01)
    finally:
        await watchdog.stop()
        store.slow.clear()
        queue.close()
        store.close()
    assert epochs.take_failures() == []
    return trace.events, longest, leased, path, staged


def test_loop_never_waits_for_a_slow_writer_thread(tmp_path):
    events, longest, leased, path, staged = asyncio.run(run_slow_writer(tmp_path))
    stalls = [event for event in events if event["event"] == "event_loop_stalled"]
    assert stalls == [], [(event["stalled_s"], event["samples"][:1]) for event in stalls]
    assert [event for event in events if event["event"] == "state_loop_wait"] == []
    assert len(leased) > 50
    print({name: round(seconds * 1000, 2) for name, seconds in longest.items()})
    assert max(longest.values()) < STALL_S, longest
    # Every intent's lease and completion reached the database, in order, once the writer caught up.
    reopened = RuntimeStateStore(path)
    try:
        states = {reopened.get_work_intent(intent.intent_id)["state"] for intent in leased}
        assert states == {WorkIntentState.COMPLETED.value}
        assert reopened.list_live_work_intents(SCOPE) == []
        assert reopened.query_tool_observations(SCOPE, tool_name="mine", limit=1)["total_matches"] == len(leased)
        # Every staged epoch reached the database as it was read on the loop: cursor,
        # first-seen keys, and the stop of every third.
        stored = reopened.list_progress_epochs_after(SCOPE, cursor=0, limit=500)
        assert [row["epoch_id"] for row in stored] == [epoch["epoch_id"] for epoch in staged]
        for row, epoch in zip(stored, staged):
            assert row["cursor"] == epoch["cursor"]
            assert row["novel_epistemic_keys"] == epoch["novel_epistemic_keys"]
            assert row["progress_aborted"] == (int(row["epoch_id"].split("-")[1]) % 3 == 0)
        assert staged[0]["novel_epistemic_keys"] == ["region:0", "item:0"]
        assert staged[3]["novel_epistemic_keys"] == ["item:3"]
    finally:
        reopened.close()


def test_a_loop_wait_on_the_writer_is_traced_with_its_stack(tmp_path):
    store = SlowWriterStore(tmp_path / "state.sqlite3")
    trace = Trace()
    store.trace = trace
    store.slow.set()

    async def on_loop():
        store.create_progress_epoch(SCOPE, record=epoch_record(0))  # still the waiting form
        await asyncio.to_thread(store.create_progress_epoch, SCOPE, record=epoch_record(1))  # not the loop

    try:
        asyncio.run(on_loop())
    finally:
        store.slow.clear()
        store.close()
    waits = [event for event in trace.events if event["event"] == "state_loop_wait"]
    assert [event["method"] for event in waits] == ["create_progress_epoch"]
    assert waits[0]["waited_s"] >= 0.2 and waits[0]["first"] is True
    assert waits[0]["stack"][-1].endswith("on_loop")
    assert list(store.write_account()["loop_waits"].values()) == [{"count": 1, "longest_s": waits[0]["waited_s"]}]


def test_a_slow_write_and_a_failed_staged_epoch_are_reported(tmp_path):
    store = RuntimeStateStore(tmp_path / "state.sqlite3")
    trace = Trace()
    store.trace = trace
    epochs = PersistentProgressEpochArchive(store, SCOPE)
    try:
        store.defer(time.sleep, 0.15)
        first = epochs.store(epoch_record(0))
        # The same run and turn under another id: the UNIQUE row the writer refuses.
        epochs.store({**epoch_record(0), "epoch_id": "epoch-again"})
        store.flush()
        assert epochs.take_failures() == [("epoch-again", "store", "IntegrityError")]
        assert epochs.take_failures() == []
        assert [row["epoch_id"] for row in epochs.list_after(0)] == [first["epoch_id"]]
        account = store.write_account()
    finally:
        store.close()
    slow = [event for event in trace.events if event["event"] == "state_write_slow"]
    assert [event["write"] for event in slow] == ["sleep"] and slow[0]["took_s"] >= 0.15
    assert account["slow"] == 1 and account["longest_write"] == "sleep"
    assert account["failures_by_write"] == {"RuntimeStateStore._commit_staged_progress_epoch": 1}


def test_a_long_program_loop_moves_its_cursor_in_well_under_a_millisecond_a_step(tmp_path):
    store = RuntimeStateStore(tmp_path / "state.sqlite3")
    store.register_scope(SCOPE)
    sink = JsonlObservationSink(tmp_path / "trace.jsonl", background=True)
    trace = RuntimeTrace(sink=sink)
    records = WorkRecordStore(trace.emit, db=store, scope=SCOPE)
    # A record as heavy as a live one: its latest facts carry the scanned cells.
    facts = {"health": 20, "cells": [{"pos": [x, 64, z], "block": "stone"} for x in range(40) for z in range(40)]}
    records.observe(facts, source="body_state", sampled_at=time.time())
    records.start("program-1", GoalCondition("facts.health == 20", "program_facts"), "agent_program",
                  "admitted", execution=Execution("entry", "program-1", 1))
    steps = 200
    started = time.thread_time()
    for step in range(steps):
        for line in (3, 4, 5):  # for-loop body: three statements a step
            records.cursor("program-1", Execution("program line", "program-1", line))
    per_step = (time.thread_time() - started) / steps
    try:
        print(f"cursor per step: {per_step * 1e6:.1f} us")
        assert per_step < 0.001, per_step
        assert records.current.execution == Execution("program line", "program-1", 5)
        moves = [event for event in trace.events if event["event"] == "work_record_cursor"]
        assert len(moves) == steps * 3
        assert moves[-1]["execution"]["source_line"] == 5 and "record" not in moves[-1]
        # The next whole-record write carries the position to the database.
        finished = records.finish("program-1", "failed", "stopped")
        store.flush()
        assert store.work_result(SCOPE, finished.id)["execution"]["source_line"] == 5
    finally:
        sink.close()
        store.close()
