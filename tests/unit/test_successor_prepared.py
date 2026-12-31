"""Decision prepares the next ladder item while the running step works.

Its choice is asked before the step settles and kept on the running item's work record with the facts it
stood on; the item's end starts it with no Decision question and no idle frame. When those facts change
during the step the choice is withdrawn and Decision is asked again."""
import asyncio
import time

import pytest

from minebot.app.decision_client import DecisionAnswer
from minebot.app.reflex_tools import ReflexManager
from tests.unit.test_body_program_manager import _events, _program_runtime

WOOD = {"id": "wood", "intent": "a log is in the inventory", "status": "active",
        "measure": {"count": "oak_log", "target": 1},
        "program": {"code": "step(1)", "timeout_s": 60}}
STONE = {"id": "stone", "intent": "stone", "status": "active", "program": {"code": "step(3)", "timeout_s": 60}}
ZOMBIE = {"type": "zombie", "name": "Zombie", "hostile": True, "id": "z-1", "pos": [30.5, 64, 0.5], "dist": 30.0}


class Decision:
    """Running frames go on; an idle question (asked ahead for after the step) chooses the stone item."""

    def __init__(self, settled):
        self.settled = settled
        self.idle_asks = []

    async def ask(self, payload, *, priority=None, successor=False):
        answers = {}
        for name, question in (payload.get("questions") or {}).items():
            criteria = question.get("criteria") or {}
            if "keep_going" in criteria:
                answers[name] = "keep_going"
            elif "next_step" in criteria:
                answers[name] = "next_step"
            elif "need_stone" in criteria:
                if successor:
                    self.idle_asks.append(self.settled())
                answers[name] = "need_stone"
            elif name == "a":
                answers[name] = "not_shown"
            else:
                answers[name] = "safe" if "safe" in criteria else next(iter(criteria), "unknown")
        return DecisionAnswer(answers.get("q", "unknown"), {"answers": {k: {"choice": v} for k, v in answers.items()}},
                              0.001, 1)

    async def close(self):
        return None


def _scenario(tmp_path, *, hostile_appears, first=WOOD):
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, _facts, calls, _stops = _program_runtime(tmp_path, route="sdk", gates=gates)
        world = {"entities": []}
        body = runtime.body
        body.get_reflex_facts = lambda: {
            "health": 20.0, "food": 20, "pos": [body.x, 64, 0], "position": [body.x, 64, 0],
            "dimension": "minecraft:overworld", "sampled_at_ms": time.time() * 1000,
            "inventory": {"oak_log": 1} if gates[1].is_set() else {}, "inventory_complete": True,
            "nearby_entities": list(world["entities"])}
        for revision, item in enumerate((first, STONE)):
            runtime.life_store.update_project("upsert", item, expected_revision=revision, reason="t")
        manager = ReflexManager(runtime)
        runtime.reflex_manager = manager
        loop = runtime.body_loop
        loop.attach_life_store(runtime.life_store)
        loop._mount_floor = lambda _facts: False
        rows = lambda: [row for row in runtime.trace.events]
        settled = lambda: any(row.get("event") == "work_record" and row["transition"] == "terminal"
                              for row in rows())
        decision = Decision(settled)
        loop._client = runtime.decision_client = decision
        manager.bind_loop(asyncio.get_running_loop())
        assert manager.start_project(first) is not None
        await loop.start()
        approved = lambda: [row for row in rows() if row.get("event") == "work_record"
                            and row["transition"] == "continuation_approved"]
        await _wait(lambda: approved())
        if hostile_appears:
            world["entities"] = [{**ZOMBIE, "dist": 2.0}]
            await _wait(lambda: any(row.get("event") == "work_record" and row["transition"] == "continuation_withdrawn"
                                    for row in rows()))
            await _wait(lambda: len(approved()) == 2)
        asks_before_settle = len(decision.idle_asks)
        gates[1].set()
        await _wait(lambda: [call["x"] for call in calls] == [1, 3])
        events = rows()
        end = next(i for i, row in enumerate(events) if row.get("event") == "work_record"
                   and row["transition"] == "terminal")
        stone = next(i for i, row in enumerate(events) if row.get("event") == "life_project_started"
                     and row.get("project") == "stone")
        assert events[end]["record"]["result"] == "completed"
        assert events[end]["record"]["continuation"]["next_id"] == "stone"
        # The successor started from the settle itself: no idle frame was asked between them, and Decision
        # was asked only before the settle.
        assert end < stone
        assert events[stone]['successor_of'] == events[end]['record']['id']
        from tools.levers.causal import analyze
        assert analyze(events)['continuations']['next']['rate'] == 1
        assert not [row for row in events[end:stone] if row.get("event") == "call_supervision_request"
                    and row.get("purpose") == "idle_frame"]
        assert decision.idle_asks == [False] * asks_before_settle
        await loop.stop()
        await manager.close()
        return asks_before_settle

    return asyncio.run(scenario())


async def _wait(condition, seconds=5.0):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline
        await asyncio.sleep(0.01)


def test_the_choice_prepared_during_a_step_starts_on_its_settle_without_a_question(tmp_path):
    assert _scenario(tmp_path, hostile_appears=False) == 1


@pytest.mark.parametrize("changed", ["basis", "goal"])
def test_last_sample_can_invalidate_a_programs_approved_successor(tmp_path, changed):
    async def scenario():
        gate = asyncio.Event()
        runtime, _, calls, _ = _program_runtime(tmp_path, gates={1: gate})
        stone = {**STONE, "measure": {"count": "stone", "target": 1}}
        for revision, item in enumerate((WOOD, stone)):
            runtime.life_store.update_project("upsert", item, expected_revision=revision, reason="t")
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        try:
            owner = manager.start_project(WOOD)
            await _wait(lambda: calls)
            records = runtime.work_records
            records.prepare_continuation(owner, "stone", approval_required=True)
            approved = records.approve_continuation(owner, {"hostiles_in_view": [], "harmed_now": False})
            runtime.last_known_body_state = {
                "inventory_counts": {"oak_log": 1, "stone": int(changed == "goal")}, "inventory_complete": True,
                "nearby_entities": [ZOMBIE] if changed == "basis" else []}
            gate.set()
            await _wait(lambda: _events(runtime, "body_program_finished"))
            end = records.terminal(approved.id)
            assert end.result == "completed"
            assert [row["project"] for row in _events(runtime, "life_project_started")] == ["wood"]
            if changed == "basis":
                assert end.continuation.kind == "release"
                [withdrawal] = [row for row in _events(runtime, "work_record")
                                if row["transition"] == "continuation_withdrawn"]
                assert withdrawal["reason"] == "approval_facts_changed"
                assert withdrawal["changed"]["hostiles_in_view"] == {"before": [], "after": [ZOMBIE["id"]]}
            else:
                [skipped] = _events(runtime, "life_project_not_started")
                assert (skipped["project"], skipped["reason"]) == ("stone", "goal_already_holds")
        finally:
            await manager.close()

    asyncio.run(scenario())


def test_a_fact_change_during_the_step_withdraws_the_choice_and_decision_is_asked_again(tmp_path):
    assert _scenario(tmp_path, hostile_appears=True) == 2
