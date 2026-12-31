"""Held waits, idle action records and the timing of reactions."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

from minebot.app import reflex_question as rq
from minebot.app.body_loop import BodyLoop
from minebot.app.work_record import Execution, GoalCondition, WorkRecordStore


def test_run_idle_action_covers_dispatch_with_work_record():
    events = []
    store = WorkRecordStore(lambda name, **kw: events.append((name, kw)))

    class _FakeRuntime:
        def __init__(self):
            self.work_records = store
            self.trace = SimpleNamespace(emit=lambda name, **kw: events.append((name, kw)))
            self.decision_client = SimpleNamespace()
            self.registry = SimpleNamespace(get=lambda name: SimpleNamespace(name=name))
            self.body_control = SimpleNamespace()

    runtime = _FakeRuntime()
    loop = BodyLoop(runtime)
    loop._idle_sequence = 42

    observed_active_during_call = []

    async def fake_execute(answer, record=None, *, call_id=None, life_intent=None):
        current = store.current
        observed_active_during_call.append((current.owner_id if current else None, current.controller if current else None))
        return answer, {"success": True, "reason": "consumed"}, call_id

    loop._execute_protection = fake_execute
    loop._default_action = lambda choice, ctx, target=None: ("consume_item", {"item": "cooked_beef"})
    loop._remember_protection = lambda *_a, **_kw: None

    facts = {
        "snapshot_id": "snap-1",
        "snapshot_seq": 10,
        "sampled_at": 100.0,
        "health": 18.0,
        "food": 14,
        "position": [0.0, 64.0, 0.0],
    }
    answer = rq.FrameChoice("eat", "q", "idle_frame", "idle-42")
    asyncio.run(loop._run_idle_action(answer, facts))

    assert observed_active_during_call == [("reflex-life-42", "decision_item")]
    assert store.current is None
    work_events = [kw for name, kw in events if name == "work_record"]
    assert any(e.get("transition") == "start" and e["record"]["owner_id"] == "reflex-life-42" for e in work_events)
    assert any(e.get("transition") == "terminal" and e["record"]["owner_id"] == "reflex-life-42" for e in work_events)


def test_reaction_clock_skips_out_of_sight_unexposed_mob_and_resets_after_emission():
    events = []
    owner = SimpleNamespace(
        decision_client=SimpleNamespace(),
        trace=SimpleNamespace(emit=lambda event, **kw: events.append((event, kw))),
    )
    loop = BodyLoop(owner)

    hidden_facts = {
        "sampled_at_ms": 1000,
        "health": 20.0,
        "entities": [{"id": "mob-1", "name": "Zombie", "hostile": True, "dist": 10.0, "in_sight": False}],
    }
    loop._observe_reaction_frame(hidden_facts)
    assert "mob-1" not in loop._reaction_observations

    visible_facts = {
        "sampled_at_ms": 2000,
        "health": 20.0,
        "entities": [{"id": "mob-1", "name": "Zombie", "hostile": True, "dist": 8.0, "in_sight": True}],
    }
    loop._observe_reaction_frame(visible_facts)
    assert "mob-1" in loop._reaction_observations

    chain = loop._reaction_question(visible_facts, time.monotonic())
    loop._reaction_answer(chain, "engage")
    loop._reaction_actions["op-1"] = {**loop._reaction_selection, "tool": "engage_entity"}
    loop._reaction_progress("op-1", time.monotonic(), "native-1", 2100)
    assert len(events) == 1 and events[0][0] == "reflex_reaction_chain"
    # Observation is cleared on emission so subsequent actions measure fresh latency.
    assert "mob-1" not in loop._reaction_observations


def test_idle_frame_rechecks_held_wait_registered_while_decision_in_flight():
    store = WorkRecordStore(lambda *_a, **_kw: None)
    dispatched = []
    asked = 0

    async def run():
        class _Client:
            unreachable = False
            async def ask(self, payload):
                nonlocal asked
                asked += 1
                # While Decision is answering, a Body program registers a held wait (without calling frame_now).
                store.start(
                    "prog-owner",
                    GoalCondition("wait"),
                    "agent_program",
                    "program",
                    execution=Execution("program line", "program-1", 12,
                                        {"condition": "deadline", "deadline": time.monotonic() + 10.0, "meanwhile": "hold"},
                                        time.monotonic()),
                )
                return SimpleNamespace(raw={"answers": {"act": {"choice": "eat"}, "q": {"choice": "eat"}}})

        runtime = SimpleNamespace(
            work_records=store,
            decision_client=_Client(),
            trace=SimpleNamespace(emit=lambda *_a, **_kw: None),
            reflex_manager=SimpleNamespace(project_running=lambda: None, suspended_resumes=lambda: (), active_summary=lambda: None),
            body_control=SimpleNamespace(unknown=False, snapshot=lambda: SimpleNamespace(stop_state="settled", holder="none")),
            registry=SimpleNamespace(get=lambda name: SimpleNamespace(name=name)),
            has_agent_wake_listener=lambda: True,
        )
        loop = BodyLoop(runtime)
        loop._world_connected = True
        loop._lifecycle_started = True
        reads = 0

        async def fake_read_idle_facts():
            nonlocal reads
            reads += 1
            if reads > 1:
                loop._lifecycle_started = False
                raise asyncio.CancelledError
            return {
                "snapshot_id": "snap-1",
                "snapshot_seq": 1,
                "sampled_at": 100.0,
                "health": 18.0,
                "food": 12,
                "position": [0.0, 64.0, 0.0],
                "inventory": {"cooked_porkchop": 4},
                "entities": [],
            }

        loop._read_idle_facts = fake_read_idle_facts
        loop._idle_options = lambda facts, **kw: {"eat": "eat cooked porkchop", "stay": "stay"}
        loop._default_action = lambda choice, ctx, target=None: ("consume_item", {"item": "cooked_porkchop"}) if choice == "eat" else None

        async def fake_run_idle_action(answer, facts):
            dispatched.append(answer.choice)

        loop._run_idle_action = fake_run_idle_action
        try:
            await loop._idle_frames()
        except asyncio.CancelledError:
            pass

    asyncio.run(run())
    assert asked == 1
    assert dispatched == []
