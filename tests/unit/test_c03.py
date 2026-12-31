"""Which role takes the Body follows the danger the facts showed when the answer was taken, never the
act's name or the path that runs it: an ordinary answer runs as ordinary work and takes no Body it was
not offered; protection takes it only on danger the facts show or, inside a protective episode, while
the danger lasts."""

from minebot.app import commit_next
import asyncio
import time
from types import SimpleNamespace

from minebot.app import reflex_question as rq
from minebot.app.body_loop import BodyLoop
from minebot.app.decision_client import DecisionAnswer
from minebot.app.reflex_tools import ReflexManager
from minebot.brain.registry import RegisteredTool, ToolSidecar
from minebot.contract import ToolResult
from tests.unit.test_body_loop_danger_hold import BURNING
from tests.unit.test_body_program_manager import _program_runtime
from tests.unit.test_harm_loop import ZOMBIE_HIT, _runtime
from tests.unit.test_reflex_tools import _until
from tests.unit.test_successor_prepared import Decision

HUNGRY = {"health": 20.0, "food": 10, "food_item": "bread", "inventory": {"bread": 4}, "inventory_complete": True,
          "dimension": "minecraft:overworld", "pos": [0, 64, 0], "position": [0, 64, 0], "entities": []}


def _body_tool(runtime, name, ran):
    """A Body tool that says which lease it ran under."""
    def invoke(params):
        lease = runtime.body_control.snapshot()
        ran.append((name, lease.holder, lease.role, lease.claim_id))
        return ToolResult(True, "done", False)
    runtime.registry.register(RegisteredTool(name, name, {"type": "object"}, invoke,
                                             ToolSidecar(name, mutating=True)))


def _answer(questions, picks):
    """Each question answered with the first of picks it offers, else its first option."""
    answers = {}
    for name, question in questions.items():
        criteria = question.get("criteria") or {}
        answers[name] = next((pick for pick in picks if pick in criteria), next(iter(criteria), "unknown"))
    return DecisionAnswer(answers.get("act", answers.get("q", "unknown")),
                          {"answers": {k: {"choice": v} for k, v in answers.items()}}, 0.001, 1)


def test_waking_program_allows_one_borrowed_bite_before_reclaiming_the_hand(tmp_path):
    from minebot.contract.execution import execution_checkpoint

    async def scenario():
        runtime, _, calls, stops = _program_runtime(tmp_path, route="sdk")
        live = {**HUNGRY, "time": 14000}
        runtime.body.get_reflex_facts = lambda: {**live, "sampled_at_ms": time.time() * 1000}
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        loop = runtime.body_loop
        eating = asyncio.Event()

        def consume(params):
            while not eating.is_set():
                execution_checkpoint()
                time.sleep(.01)
            live["food"] = 20
            return ToolResult(True, "completed", False)

        runtime.registry.register(RegisteredTool("consume_item", "one bite", {"type": "object"}, consume,
                                                 ToolSidecar("consume_item", mutating=True)))

        class Hungry(Decision):
            async def ask(self, payload, **kwargs):
                if manager._program_waits:
                    return _answer(payload["questions"], ("eat", "continue"))
                return await super().ask(payload, **kwargs)

        loop._client = runtime.decision_client = Hungry(lambda: False)
        manager.agent_program("step(1)\nuntil(lambda: facts.time < 12000, timeout=60, meanwhile='free')\nstep(2)", "work")
        try:
            assert await _until(lambda: runtime.work_records.suspended)
            await loop.start()
            loop.frame_now()
            assert await _until(lambda: any(c["tool"] == "consume_item" for c in calls), steps=300)
            live["time"] = 11000
            manager.poke_waits()
            assert await _until(lambda: any(e["event"] == "body_program_wait" and e["phase"] == "ended"
                                            for e in runtime.trace.events))
            await asyncio.sleep(.08)
            assert runtime.body_control.snapshot().holder == "life" and not stops
            eating.set()
            assert await _until(lambda: any(c["x"] == 2 for c in calls), steps=300)
            assert live["food"] == 20
            assert [c["tool"] for c in calls].count("consume_item") == 1
        finally:
            eating.set()
            await loop.stop()
            await manager.close()

    asyncio.run(scenario())


def test_expired_free_result_q_cannot_stop_craft(tmp_path):
    """An ordinary eat chosen while the program waits with the Body free runs as the Body's own work.
    Once the wait ended and the program's next step has the Body, a later eat answer takes no lease,
    stops nothing and sends nothing."""
    async def scenario():
        craft = asyncio.Event()
        runtime, _, calls, stops = _program_runtime(tmp_path, route="sdk", gates={2: craft})
        clock = {"time": 14000}
        runtime.body.get_reflex_facts = lambda: {**HUNGRY, **clock, "sampled_at_ms": time.time() * 1000}
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        loop = runtime.body_loop
        ran, eats = [], []
        _body_tool(runtime, "consume_item", ran)

        def crafting():
            return any(call["x"] == 2 for call in calls)

        class Hungry(Decision):
            async def ask(self, payload, **kwargs):
                questions = payload.get("questions") or {}
                offered = {key for question in questions.values() for key in question.get("criteria") or {}}
                if "eat" not in offered or "keep_going" in offered:
                    # The program's own step goes on as its running frames are answered.
                    return await super().ask(payload, **kwargs)
                if eats:
                    # The later answer arrives once the program's step has the Body again.
                    await _until(crafting, steps=500)
                eats.append(crafting())
                return _answer(questions, ("eat",))

        loop._client = runtime.decision_client = Hungry(lambda: False)
        manager.agent_program("step(1)\nuntil(lambda: facts.time < 12000, timeout=600, meanwhile='free')\nstep(2)",
                              "craft")
        try:
            assert await _until(lambda: runtime.work_records.suspended)
            await loop.start()
            loop.frame_now()
            assert await _until(lambda: ran, steps=300)
            assert ran[0][1:3] == ("life", "body_work")
            clock["time"] = 11000
            manager.poke_waits()
            assert await _until(crafting, steps=300)
            stopped_before = len(stops)
            await _until(lambda: True in eats, steps=300)
            await asyncio.sleep(.5)
            assert [row[0] for row in ran] == ["consume_item"]
            assert stops[stopped_before:] == []
            assert runtime.body_control.snapshot().holder == "agent_plan"
        finally:
            craft.set()
            await loop.stop()
            await manager.close()

    asyncio.run(scenario())


def test_a_held_wait_offers_eating_while_burning_and_takes_it_as_protection(tmp_path):
    """A run waiting with the Body held is watched by idle frames built from the situation: burning with
    food, eating is offered, and taken while the Body is harmed it runs as protection."""
    async def scenario():
        runtime, *_ = _program_runtime(tmp_path, route="sdk")
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        loop = runtime.body_loop
        ran, held = [], []
        _body_tool(runtime, "consume_item", ran)

        class Burning(Decision):
            async def ask(self, payload, **kwargs):
                questions = payload.get("questions") or {}
                if manager._program_waits and "act" in questions:
                    held.append(questions)
                    return _answer(questions, ("eat",))
                return await super().ask(payload, **kwargs)

        runtime.body.get_reflex_facts = lambda: {**BURNING, "sampled_at_ms": time.time() * 1000,
                                                "inventory_complete": True, "time": 14000}
        loop._client = runtime.decision_client = Burning(lambda: False)
        manager.agent_program("step(1)\nuntil(lambda: facts.time < 12000, timeout=600, meanwhile='hold')", "hold")
        try:
            assert await _until(lambda: manager._program_waits)
            loop.frame_now()
            assert await _until(lambda: held)
            assert "eat" in held[0]["act"]["criteria"]
            assert await _until(lambda: ran, steps=300)
            assert ran[0][:3] == ("consume_item", "threat", "protection")
        finally:
            await loop.stop()
            await manager.close()

    asyncio.run(scenario())


def test_a_held_wait_offers_going_on_and_calls_the_agent_once(tmp_path):
    """While the Agent's program waits holding the Body, the idle frames offer going on with
    the wait beside calling the Agent, even when the ladder has items (taken out there, they left calling the
    Agent as the only choice). A Decision that calls the Agent on every frame wakes it once for the wait, as a
    decision_called_agent event, and the wait goes on: an Agent that answered nothing is not woken again for
    the same unchanged wait."""
    from minebot.app import wake_channel

    async def scenario():
        runtime, facts, _, _ = _program_runtime(tmp_path, route="sdk")
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        loop = runtime.body_loop
        held = []

        class Caller(Decision):
            async def ask(self, payload, **kwargs):
                questions = payload.get("questions") or {}
                if manager._program_waits and "act" in questions:
                    held.append(questions)
                    return _answer(questions, ("call_agent",))
                return await super().ask(payload, **kwargs)

        # The Agent's ladder has an item, so the Body's own frames would offer it in place of staying.
        profile = {"projects": [{"id": "walk", "intent": "two steps made", "status": "active"}]}
        runtime.body.get_reflex_facts = lambda: {**HUNGRY, "food": 20, "sampled_at_ms": time.time() * 1000,
                                                "time": 14000, "life_profile": profile,
                                                "needs": [{"id": "walk", "state": {"workable": True}}]}
        loop._client = runtime.decision_client = Caller(lambda: False)
        manager.agent_program("step(1)\nuntil(lambda: facts.time < 12000, timeout=600, meanwhile='hold')", "hold")
        try:
            assert await _until(lambda: manager._program_waits)
            await loop.start()
            assert await _until(lambda: held)
            for _ in range(8):
                loop.frame_now()
                await asyncio.sleep(0.02)
            asked = [q for q in held if "call_agent" in q["act"]["criteria"]]
            assert len(asked) == 1
            # Going on with the wait (continue keeps the Body where it is) stands beside calling the Agent.
            assert all("continue" in q["act"]["criteria"] for q in asked)
            wakes = [fact for fact in facts if fact.get("status") in ("handoff_requested", "deviation")]
            called = [row for row in runtime.wake_channel.log.since(0) if row["kind"] == wake_channel.DECISION_CALLED]
            assert len(wakes) == 1 and len(called) == 1
            assert manager._program_waits and runtime.body_control.snapshot().holder == "agent_plan"
        finally:
            await loop.stop()
            await manager.close()

    asyncio.run(scenario())


def test_a_held_wait_looping_short_waits_calls_the_agent_once(tmp_path):
    """A program looping short held waits starts a new wait each time; a Decision calling the Agent on every
    frame still wakes it once for that wait's purpose, not once per short wait."""
    from minebot.app import wake_channel

    async def scenario():
        runtime, _, _, _ = _program_runtime(tmp_path, route="sdk")
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        loop = runtime.body_loop
        held, waits = [], []

        class Caller(Decision):
            async def ask(self, payload, **kwargs):
                questions = payload.get("questions") or {}
                if manager._program_waits and "act" in questions:
                    held.append(questions)
                    return _answer(questions, ("call_agent",))
                return await super().ask(payload, **kwargs)

        emit = runtime.trace.emit

        def tracing(kind, **fields):
            if kind == "body_program_wait" and fields.get("phase") == "registered":
                waits.append(fields)
            return emit(kind, **fields)

        runtime.trace.emit = tracing
        runtime.body.get_reflex_facts = lambda: {**HUNGRY, "food": 20, "sampled_at_ms": time.time() * 1000,
                                                "time": 14000}
        loop._client = runtime.decision_client = Caller(lambda: False)
        manager.agent_program("step(1)\nfor i in range(40):\n    wait(0.3, meanwhile='hold')", "hold")
        try:
            assert await _until(lambda: manager._program_waits)
            await loop.start()
            for _ in range(400):
                if len(waits) >= 4 and held:
                    break
                loop.frame_now()
                await asyncio.sleep(0.02)
            assert len(waits) >= 4
            assert len([q for q in held if "call_agent" in q["act"]["criteria"]]) == 1
            called = [row for row in runtime.wake_channel.log.since(0) if row["kind"] == wake_channel.DECISION_CALLED]
            assert len(called) == 1
        finally:
            await loop.stop()
            await manager.close()

    asyncio.run(scenario())


def test_a_free_wait_runs_as_ordinary_idle(tmp_path):
    """A program waiting with the Body free (before any Body step) lends the Body out: idle frames offer the
    Body's own work, eating while hungry, as when nothing runs (a held wait keeps it off the Body), and calling
    the Agent there is not a call away from a held wait."""
    async def scenario():
        runtime, _, _, _ = _program_runtime(tmp_path, route="sdk")
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        loop = runtime.body_loop
        asked, kinds = [], []

        class Caller(Decision):
            async def ask(self, payload, **kwargs):
                questions = payload.get("questions") or {}
                if manager._program_waits and "act" in questions:
                    asked.append(questions)
                    return _answer(questions, ("call_agent",))
                return await super().ask(payload, **kwargs)

        emit = runtime.trace.emit

        def tracing(kind, **fields):
            kinds.append(kind)
            return emit(kind, **fields)

        runtime.trace.emit = tracing
        runtime.body.get_reflex_facts = lambda: {**HUNGRY, "sampled_at_ms": time.time() * 1000, "time": 14000}
        loop._client = runtime.decision_client = Caller(lambda: False)
        manager.agent_program("until(lambda: facts.time < 12000, timeout=600, meanwhile='free')", "free")
        try:
            assert await _until(lambda: manager._program_waits)
            await loop.start()
            for _ in range(200):
                if len(asked) >= 3:
                    break
                loop.frame_now()
                await asyncio.sleep(0.02)
            assert asked
            assert all("eat" in q["act"]["criteria"] for q in asked)
            assert kinds.count("agent_wait_not_stopped") == 1
            assert sum("call_agent" in q["act"]["criteria"] for q in asked) == 1
        finally:
            await loop.stop()
            await manager.close()

    asyncio.run(scenario())


def test_result_equipment_inherits_root(tmp_path):
    """The equipment a result frame chooses for ordinary work runs under that work's own claim and
    role: no stop, no fresh claim of the Agent's."""
    async def scenario():
        runtime, _, _, stops = _program_runtime(tmp_path, route="sdk")
        loop = runtime.body_loop
        ran = []
        _body_tool(runtime, "equip_item", ran)

        async def calm():
            return {"health": 20, "food": 20, "position": [4, 64, 0]}

        async def judge(**_kwargs):
            return "next_step"

        loop._read_idle_facts = calm
        loop.decide_plan_result = judge
        commit_next.take(runtime.body_control, "root-step", holder="agent_plan")
        record = {"call_id": "root-step", "claim_id": "root-step", "started_at": time.monotonic(), "timeout_s": 4,
                  "supervision_context": {"intent": "finish ordinary work", "is_plan": True}}
        chosen = rq.FrameChoice("equip:stone_pickaxe", "q", "result_frame", "root-step")
        result = await loop._run_result_equipment(record, SimpleNamespace(name="dig"), {}, "stone_pickaxe",
                                                  answer=chosen)
        assert result == "repeat"
        assert ran == [("equip_item", "agent_plan", "agent_work", "root-step")]
        assert stops == []
        assert runtime.body_control.owns("root-step")

    asyncio.run(scenario())


def test_offline_rescue_keeps_evidence(monkeypatch):
    """With Decision away, the Body hit by a zombie moves away as protection, and what it ran says
    which branch chose it and on what danger."""
    async def run():
        runtime, trace = _runtime()
        runtime.registry = SimpleNamespace(get=lambda name: SimpleNamespace(name=name))
        holders = []

        async def run_tool(tool, _execute, _again, _arguments, *_args, **kwargs):
            holders.append((tool.name, kwargs.get("claim_holder")))
            return {"success": True}

        runtime.run_tool = run_tool
        monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", 0.001)
        loop = BodyLoop(runtime)

        async def read():
            return dict(ZOMBIE_HIT)

        loop._read_idle_facts = read
        await loop.start()
        await asyncio.sleep(0.05)
        await loop.stop()
        return holders, [event for event in trace.events if event["event"] == "call_supervision_default_requested"]

    holders, requested = asyncio.run(run())
    assert holders and set(holders) == {("move_away", "threat")}
    assert requested and all(event["branch"] == "p" and event["evidence"]["offline"] == "harm_now"
                             for event in requested)


def test_an_ordinary_q_does_not_stop_the_agents_program(tmp_path):
    """An ordinary snack can't interrupt this step. Don't ask for it, and
    refuse it even if a reply to a previous question arrives late."""
    async def scenario():
        gate = asyncio.Event()
        runtime, _, calls, stops = _program_runtime(tmp_path, route="sdk", gates={1: gate})
        runtime.body.get_reflex_facts = lambda: {**HUNGRY, "food": 6, "time": 14000,
                                                 "sampled_at_ms": time.time() * 1000}
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        loop = runtime.body_loop
        ran, eats = [], []
        _body_tool(runtime, "consume_item", ran)

        class Hungry(Decision):
            async def ask(self, payload, **kwargs):
                questions = payload.get("questions") or {}
                acts = (questions.get("act") or {}).get("criteria") or {}
                if "eat" in acts and payload["state"]["work"].startswith("Running:"):
                    eats.append(True)
                    return _answer(questions, ("eat",))
                return await super().ask(payload, **kwargs)

        loop._client = runtime.decision_client = Hungry(lambda: False)
        manager.agent_program("step(1)", "fed")
        try:
            await loop.start()
            assert await _until(lambda: any(call["x"] == 1 for call in calls), steps=300)
            assert await _until(lambda: any(row["event"] == "running_frames_withheld" and
                                            row["reason"] == "no_danger" for row in runtime.trace.events), steps=500)
            assert not eats
            delayed = rq.FrameChoice("eat", "q", bound_act=("consume_item", {"item": "bread"}))
            assert not loop._default_can_take(loop.current, delayed)
            assert ran == []
            assert stops == []
            assert runtime.body_control.snapshot().holder == "agent_plan"
        finally:
            gate.set()
            await loop.stop()
            await manager.close()

    asyncio.run(scenario())


def test_held_wait_can_restore_missing_healing_without_loaning_the_body(tmp_path):
    async def scenario():
        runtime, _, calls, _ = _program_runtime(tmp_path, route="sdk")
        live = {**HUNGRY, "health": 17.8, "food": 17, "time": 14000}
        runtime.body.get_reflex_facts = lambda: {**live, "sampled_at_ms": time.time() * 1000}
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        loop = runtime.body_loop

        def consume(params):
            live["food"] = 20
            return ToolResult(True, "completed", False)

        runtime.registry.register(RegisteredTool("consume_item", "one bite", {"type": "object"}, consume,
                                                 ToolSidecar("consume_item", mutating=True)))

        class Hungry(Decision):
            async def ask(self, payload, **kwargs):
                if manager._program_waits:
                    return _answer(payload["questions"], ("eat", "continue"))
                return await super().ask(payload, **kwargs)

        loop._client = runtime.decision_client = Hungry(lambda: False)
        manager.agent_program("step(1)\nuntil(lambda f: f.health >= 20, timeout=60, meanwhile='hold')\nstep(2)", "rest")
        try:
            assert await _until(lambda: manager._program_waits)
            await loop.start()
            loop.frame_now()
            assert await _until(lambda: live["food"] == 20, steps=250)
            assert not any(c.get("x") == 2 for c in calls)
            live["health"] = 20
            manager.poke_waits()
            assert await _until(lambda: any(c.get("x") == 2 for c in calls), steps=300)
            assert [c["tool"] for c in calls].count("consume_item") == 1
        finally:
            await loop.stop()
            await manager.close()
            await runtime.aclose()

    asyncio.run(scenario())


def test_wait_notices_follow_capability_changes_and_keep_the_blocking_fact():
    from minebot.app import wake_channel
    events = []
    record = SimpleNamespace(id="a", parent_goal_id=None, execution=SimpleNamespace(
        wait={"condition":"health == 20", "meanwhile":"hold"}, source_line=1))
    runtime = SimpleNamespace(work_records=SimpleNamespace(current=record),
                              trace=SimpleNamespace(emit=lambda *_a, **_k: None), post_wake=events.append)
    loop = BodyLoop(runtime)
    for food in (19, 19, 17, 16):
        loop._idle_call_agent(dict(HUNGRY, health=17, food=food), {})
    assert len(events) == 2
    assert "natural healing" in str(events[-1]) and "bread" in str(events[-1])
    assert wake_channel.DECISION_CALLED in str(events[-1])
