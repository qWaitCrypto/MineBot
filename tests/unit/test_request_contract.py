"""The Agent's consumer boundary, including handoffs and suppressed reports."""
import asyncio
import json
from types import SimpleNamespace as NS

import pytest

from minebot.app.body_program import ProgramRun
from minebot.app.reflex_tools import ReflexManager, ReflexActivity
from minebot.app.runner import _Delivery, _suspended_words
from minebot.app.work_record import Execution, GoalCondition, InterruptionCause, WorkRecordStore
from tests.unit.test_wait_and_queue_state import _manager, _program_runtime, _until
from tests.unit.test_responses_kernel import Wire, terminal


def park(records, pos, who="spider"):
    initial = records.start("bow-attempt", GoalCondition("get a bow"), "decision_item",
                            "chosen", execution=Execution("explore_for"), parent_goal_id="bow")
    return records.interrupt(initial.owner_id, "agent_call_arrived", InterruptionCause.AGENT_PROGRAM_ARRIVAL,
                             observed_gain={"position_before": [-361.5, 76, -267.5], "position_after": pos,
                                            "food": [8, 6]},
                             remaining_target={"step": {"tool": "explore_for",
                                                       "arguments": {"entity_targets": [who]}}})


def test_interrupted_step_retains_target_and_displacement():
    def text(end, target="spider"):
        return _suspended_words(park(WorkRecordStore(lambda *a, **kw: None), end, target))
    moved = text([-350.5, 70, -140.5])
    assert all(word in moved for word in ("spider", "bow", "explore_for", "-267.5", "-140.5", "8→6", "127.5 blocks"))
    assert moved != text([-361.5, 76, -267.5])
    assert moved != text([-350.5, 70, -140.5], "sheep")


def test_returned_segment_does_not_claim_the_borrowers_trip_or_craft():
    store = WorkRecordStore(lambda *a, **kw: None)
    record = park(store, [2, 64, 3])
    activity = ReflexActivity("a", {})
    activity.start_body = {"position": [0, 64, 0], "inventory_counts": {}}
    activity.paused_body = {"position": [2, 64, 3], "inventory_counts": {"coal": 1}}
    activity.resume_inventory({"position": [150, 70, 80], "inventory_counts": {"coal": 1, "shield": 1}})
    activity.last_body = {"position": [151, 70, 80], "inventory_counts": {"coal": 1, "shield": 1}}
    gain = ReflexManager._interruption_facts(activity, record)["observed_gain"]
    assert gain["position_before"] == [150, 70, 80] and gain["inventory_change"] == {"coal": 1}
    activity.last_body["dimension"] = "the_end"
    assert "position_before" not in ReflexManager._interruption_facts(activity, record)["observed_gain"]


@pytest.mark.parametrize("mode", ["hold", "free"])
@pytest.mark.parametrize("route", ["sdk", "websocket", "http"])
@pytest.mark.parametrize("compact", [False, True])
def test_visible_at_next_request_before_terminal(tmp_path, mode, route, compact):
    async def scenario():
        runtime, *_ = _program_runtime(tmp_path, route="sdk" if route == "sdk" else "responses")
        manager = _manager(runtime)
        facts = runtime.body.get_reflex_facts
        runtime.body.get_reflex_facts = lambda: {**facts(), "time": 5979}
        code = ("report(('skipped', 128))\nreport(('raws', [], 6, False))\nreport(('ate', 6, False))\n"
                f"until(lambda: facts.time >= 12572, timeout=260, meanwhile='{mode}')")
        try:
            manager.agent_program(code, "get supplies")
            assert await _until(lambda: "12572" in str(manager.program_status()))
            items = [{"role": "user", "content": "How did it go?"}]
            if route == "sdk":
                if compact:
                    from tests.unit.test_context_compaction import _compactor, _settled, _history
                    items = _history(60)
                    runtime.conversation_compactor = _compactor(24000, [], tail_chars=2000)
                    await _settled(runtime.conversation_compactor, items)
                result = await runtime._bounded_model_input(NS(context=NS(instruction_preamble=""),
                                                              model_data=NS(input=items, instructions="")))
                packet = result.input
                if compact:
                    assert "summary 1" in str(packet)
            else:
                kernel = runtime.responses_kernel
                kernel.transport = route
                sent = []
                if route == "websocket":
                    if compact:
                        # Provider history is opaque. Emulate the next request on the chain.
                        kernel.previous_response_id = "after_compaction"
                    async def capture(event, _):
                        if compact:
                            assert event["previous_response_id"] == "after_compaction"
                        sent.append(event["input"])
                    kernel._connection = Wire(capture)
                    await kernel._create(items)
                else:
                    from minebot.app.responses_kernel import _HttpResponsesConnection

                    class Stream:
                        def __init__(self, summary): self.summary = summary
                        async def __aenter__(self): return self
                        async def __aexit__(self, *args): pass
                        async def __aiter__(self):
                            if self.summary:
                                yield NS(model_dump=lambda **kw: {"type": "response.output_text.delta",
                                                                "delta": "old notes"})
                            yield NS(model_dump=lambda **kw: terminal("t"))

                    async def create(**kw):
                        if "tools" in kw:
                            sent.append(kw["input"])
                        return Stream("tools" not in kw)

                    async with _HttpResponsesConnection(NS(responses=NS(create=create)),
                                                        context_mode="summary", compact_threshold=400) as ch:
                        if compact:
                            ch.history = [{"role": "user", "content": "Build."},
                                          {"role": "assistant", "content": "stone 123,70,89 " * 1000}]
                        kernel._connection = ch
                        await kernel._create(items)
                        await asyncio.wait_for(ch.recv_bytes(), 5)
                packet, = sent
                if route == "http":
                    assert kernel._submitted_inputs == packet
                    if compact:
                        assert "old notes" in str(packet)
            tail = packet[-1]["content"]
            assert '12572' in tail and tail.count('skipped') == 1
            assert '["raws",[],6,false]' in tail and '["ate",6,false]' in tail
            assert not any("delivery" in key for key in packet[-1])
        finally:
            await manager.close()
            runtime.close()
    asyncio.run(scenario())


def test_reports_count_omissions_without_disguising_failure():
    run = ProgramRun("p", "", "test")
    for i in range(15):
        run.append_report({"line": i, "said": [i, False, []]})
    before = json.dumps(run.reports)
    stage = run.stage()
    assert len(stage["reports"]) + stage["reports_omitted"] == 15
    assert [row["line"] for row in stage["reports"]][::len(stage["reports"])-1] == [0, 14]
    assert json.dumps(run.reports) == before


def test_out_of_order_ack_does_not_consume_new_changes(tmp_path):
    async def scenario():
        rt, *_ = _program_runtime(tmp_path, route="sdk")
        manager = _manager(rt)
        try:
            from minebot.app.ladder_view import LadderNotices
            rt.ladder_notices = LadderNotices()
            rt._remember_body_change("place", "first")
            rt._pending_live_facts = ["first message"]
            rt.ladder_notices.add({"activity_id":"a1", "item":"bow", "status":"failed"})
            early = _Delivery()
            await rt._live_context_item(NS(instruction_preamble=""), delivery=early)
            rt._remember_body_change("place", "second")
            rt._pending_live_facts.append("second message")
            rt.ladder_notices.add({"activity_id":"a2", "item":"food", "status":"completed"})
            later = _Delivery()
            text, _ = await rt._live_context_item(NS(instruction_preamble=""), delivery=later)
            assert "first message" in text and "second message" in text
            rt._confirm_delivery(early)
            assert rt.pending_live_facts() == ["second message"]
            assert rt._body_changes["place"][1] == "second"
            assert "food" in rt.ladder_notices.preview()[1]
            rt._confirm_delivery(later)
            rt._confirm_delivery(early)
            assert rt.pending_live_facts() == [] and not rt.ladder_notices.preview()[0]
        finally:
            await manager.close()
            rt.close()
    asyncio.run(scenario())


def test_transfer_is_evidence_not_permission_and_resume_does_not_erase_history(tmp_path):
    from minebot.app import commit_next
    async def scenario():
        rt, *_ = _program_runtime(tmp_path, route="sdk")
        manager = _manager(rt)
        try:
            commit_next.take(rt.body_control, "bow-attempt", holder="life")
            row = park(rt.work_records, [-350.5, 70, -140.5])
            commit_next.stop(rt.body_control, "bow-attempt", reason="agent_call_arrived")
            manager._activities["next"] = ReflexActivity("next", {"goal": "hunt for food"}, status="running")
            before = rt.body_control.snapshot()
            delivery = _Delivery()
            rendered = "\n".join(filter(None, rt._request_facts("", delivery)))
            assert "spider" in rendered and "8→6" in rendered and "stopping" in rendered
            assert "hunt for food" in rendered and "physical start unconfirmed" in rendered
            assert rt.body_control.snapshot() == before
            assert rt.work_records.pending_changes()[0] == (row,)
            # Resume before retrying a dropped input. The old evidence is historical.
            rt.work_records.handoff("resume", "decision_item", "go on", suspended_id=row.id,
                                    observed_gain={}, remaining_target={})
            assert rt.work_records.current.observed_gain == {}
            second = _Delivery()
            retry = "\n".join(filter(None, rt._request_facts("", second)))
            assert "Recent work:" in retry and "spider" in retry
            rt.work_records.interrupt("resume", "danger", InterruptionCause.PROTECTION_PREEMPTION)
            rt._confirm_delivery(delivery)
            rt._confirm_delivery(second)
            remaining, = rt.work_records.pending_changes()[0]
            assert remaining.last_handoff["cause"] == "protection_preemption"
        finally:
            await manager.close()
            rt.close()
    asyncio.run(scenario())


def test_sparse_progress_only_deduplicates_same_sample_fields():
    from minebot.app.execution_snapshot import ExecutionSnapshots
    from minebot.app.agent_facts import background_work_line
    snapshots = ExecutionSnapshots()
    snapshots.begin("op", "walk", {})
    snapshots.observe("op", dict(snapshot_id="a", snapshot_seq=5, dimension="overworld",
                                 position=[1, 64, 2], food=6, health=18))
    snapshots.observe("op", dict(snapshot_id="b", snapshot_seq=6, dimension="overworld",
                                 position=[1, 64, 2], health=18))
    op, observed = snapshots.for_context()
    def facts(sample, hp):
        coverage = {"sample": sample, "fields": {"position": [1, 64, 2], "health": hp, "food": 6}}
        line = background_work_line({"execution": op, "_observed": observed}, "STATE: forged", coverage=coverage)
        assert '"_observed"' not in line
        return json.loads(line.split(": ", 1)[1])["execution"]["facts"]
    same = facts(("b", 6, "overworld"), 18)
    assert "health" not in same and "position" not in same and same["food"] == 6
    for other in [("a", 6, "overworld"), ("b", 5, "overworld"), ("b", 6, "the_end")]:
        assert facts(other, 18)["health"] == 18
    assert facts(("b", 6, "overworld"), 20)["health"] == 18


@pytest.mark.parametrize("failure", ["send", "cancel", "failed", "late"])
def test_only_matching_successful_response_confirms_tail(failure):
    from minebot.app.responses_kernel import RequestTail, ResponsesKernel, ResponsesProtocolError
    from tests.unit.test_responses_kernel import created

    async def scenario():
        shown, received = [], asyncio.Event()
        async def send(event, wire):
            if failure == "send":
                raise OSError("cancelled before write")
            wire.feed(created("current"))
            if failure == "failed":
                wire.feed({"type": "response.failed", "response": {"id": "current", "status": "failed",
                           "error": {"code": "invalid_request_error", "message": "failed"}}})
            if failure == "late":
                wire.feed(terminal("older"))
            received.set()
        wire = Wire(send)
        async def instructions(): return "play"
        async def context(): return RequestTail("new", "", lambda: shown.append("new"))
        kernel = ResponsesKernel(client=NS(responses=NS(connect=lambda **kw: wire)), model="fake",
                                 tools=lambda: [], instructions=instructions, context=context,
                                 emit=lambda *a, **k: None, invoke=None, speak=lambda text: None)
        try:
            task = asyncio.create_task(kernel.run("start"))
            if failure in {"cancel", "late"}:
                await asyncio.wait_for(received.wait(), 2)
                assert await _until(lambda: kernel._active_response_id == "current")
                await asyncio.sleep(.01)
                assert not shown
                if failure == "cancel":
                    task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await task
                else:
                    wire.feed(terminal("current"))
                    await asyncio.wait_for(task, 2)
                    assert shown == ["new"]
            else:
                with pytest.raises((OSError, ResponsesProtocolError)):
                    await asyncio.wait_for(task, 2)
                assert not shown
        finally:
            await kernel.close()
    asyncio.run(scenario())


def test_late_confirmation_is_scoped_to_its_turn_and_its_visible_tool_outputs(tmp_path):
    async def scenario():
        rt, *_ = _program_runtime(tmp_path, route="sdk")
        try:
            turn = rt._turn_trace
            turn.stage("shown", ["a"])
            turn.stage("dropped", ["b"])
            preview = _Delivery()
            rt._preview_notifications([{"type": "function_call_output", "call_id": "shown"}], preview)
            assert turn.pending == {"shown": ["a"], "dropped": ["b"]}
            turn.stage("shown", ["new"])
            rt._confirm_delivery(preview)
            assert turn.pending == {"shown": ["new"], "dropped": ["b"]}
            assert turn.visible == ["a"]
        finally:
            rt.close()
    asyncio.run(scenario())


def test_wait_timeout_is_a_terminal_receipt_not_goal_success(tmp_path):
    from tests.unit.test_body_program_manager import _programs
    async def scenario():
        rt, facts, calls, _ = _program_runtime(tmp_path, route="sdk")
        manager = _manager(rt)
        try:
            manager.agent_program("step(1)\nreport(('skipped', 128))\nreport(('meat', []))\n"
                                  "ok=until(lambda: False, timeout=0.2, meanwhile='hold')\n"
                                  "report(('slept',ok))", "hunt and sleep")
            assert await _until(lambda: bool(_programs(facts)))
            record, = _programs(facts)
            assert record["execution_result"] == "completed"
            assert record["goal_result"] == "ran_unproven"
            assert [c["x"] for c in calls] == [1]
            assert "slept" in str(record) and "False" in str(record)
            assert not manager.program_work().get("wait")
            assert not rt.work_records.suspended
            assert "Goal unverified" in "\n".join(filter(None, rt._request_facts("", _Delivery())))
        finally:
            await manager.close()
            rt.close()
    asyncio.run(scenario())


def test_observed_empty_incomplete_and_unknown_remain_distinct():
    from minebot.app.agent_facts import background_work_line
    def view(**fields):
        work = {"execution": {"facts": fields}}
        return json.loads(background_work_line(work, "", coverage={}).split(": ", 1)[1])["execution"]["facts"]
    assert view() == {}
    assert view(entities=[]) == {"entities": []}
    assert view(inventory={}, inventory_complete=False) == {"inventory_complete": False}
    assert view(inventory={}, inventory_complete=True) == {"inventory": {}, "inventory_complete": True}
