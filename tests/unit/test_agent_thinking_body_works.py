"""Planning a turn leaves the Body free to carry out work.

While an Agent turn is in flight, the ladder item the Body works on keeps the Body in every frame; the
program the turn ends with takes the Body through the ordinary handoff, on the same logical attempt."""
import asyncio

from minebot.app.responses_kernel import ResponsesResult

from minebot.app.reflex_tools import ReflexManager
from tests.unit.test_body_program_manager import WOOD, _program_runtime


def test_the_body_keeps_working_while_the_agent_thinks_and_its_program_resumes_the_same_attempt(tmp_path):
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, _facts, calls, _stops = _program_runtime(tmp_path, route="responses", gates=gates)
        runtime.life_store.update_project("upsert", WOOD, expected_revision=0, reason="t")
        manager = ReflexManager(runtime)
        runtime.reflex_manager = manager
        manager.bind_loop(asyncio.get_running_loop())
        thinking, answer = asyncio.Event(), asyncio.Event()
        receipts = []

        async def model(*_args, **_kwargs):
            # The model blocks for the whole turn; its answer is a program for the item the Body works on.
            thinking.set()
            await answer.wait()
            receipts.append(manager.agent_program("step(2)", "wood is gathered", need="wood"))
            return ResponsesResult("", None)

        runtime.responses_kernel.run = model
        assert manager.start_project(WOOD) is not None
        while not calls:
            await asyncio.sleep(0.01)
        turn = asyncio.create_task(runtime._run_responses_turn([], body_actions_allowed=True,
                                                               wake={"reason": "test", "detail": {}}))
        await asyncio.wait_for(thinking.wait(), 5)
        frames = []
        for _frame in range(40):
            snapshot = runtime.body_control.snapshot()
            frames.append((runtime.agent_thinking, snapshot.holder, manager.project_running()))
            await asyncio.sleep(0.01)
        # Every frame of the turn: the Agent thinks and the item holds the Body, its step running.
        assert frames == [(True, "life", "wood")] * len(frames)
        rows = lambda: [payload for payload in _rows(runtime) if payload.get("event") == "work_record"]
        [started] = [row["record"] for row in rows() if row["transition"] == "start"]
        answer.set()
        await asyncio.wait_for(turn, 5)
        assert receipts and receipts[0]["success"]
        from tests.unit.test_reflex_tools import _until
        assert await _until(lambda: [call['x'] for call in calls] == [1, 2, 1])
        handoffs = [row["record"] for row in rows() if row["transition"] == "handoff"]
        assert handoffs, [row["transition"] for row in rows()]
        assert handoffs[0]["logical_attempt_id"] == started["logical_attempt_id"]
        # Serving the same need does not replace the ladder attempt.
        assert handoffs[0]["resume_count"] == 1 and handoffs[0]["controller"] == "decision_item"
        assert handoffs[0]['owner_id'] == started['owner_id']
        assert [row['record']['owner_id'] for row in rows() if row['transition'] == 'start'] == [
            started['owner_id'], receipts[0]['metrics']['activity_id']]
        gates[1].set()
        await manager.close()

    asyncio.run(scenario())


def _rows(runtime):
    return [row if isinstance(row, dict) else {"event": row[0], **row[1]} for row in runtime.trace.events]
