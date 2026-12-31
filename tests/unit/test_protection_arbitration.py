"""Who takes the Body from whom: instincts first; protection takes it only with
an action it can carry out now; an Agent program's step, stop_body included, waits for
protection that is acting and takes the Body from protection that only holds it still.

Each rule through the code's public entries, and the decision sequences of
three failures replayed through the control path: a protective move away cut
by the Agent's calls in turn, a protective fight cut by the Agent's dig down,
and a dodge from a perched dragon that pulled the Body off its fight.
"""

from __future__ import annotations

from minebot.app import commit_next

import asyncio
import json
import math
import re
import time
from types import SimpleNamespace

import pytest

import minebot.app.direct_call_supervision as supervision_module
from minebot.app import reflex_question as rq
from minebot.app.body_control import ADMISSION, admission
from minebot.app.body_loop import BodyLoop, same_body_call
from minebot.app.reflex_tools import ReflexManager, register_program_tool
from minebot.app.wake_channel import FACT, attention
from minebot.body import mob_facts
from minebot.body.threat_reach import DODGE_MARGIN
from minebot.brain.registry import RegisteredTool, ToolSidecar, execute_tool
from minebot.contract import ToolResult
from minebot.contract.execution import current_tool_observation, execution_checkpoint
from tests.unit.test_direct_call_supervision import ROUTES, ResetGenericCallIpc, make_runtime
from tests.unit.test_navigation_runtime import DodgeBody, dodge
from tests.unit.test_body_program_manager import _events, _program_runtime
from tests.unit.test_reflex_tools import _until
from tests.unit._exposure_facts import cell, facts as exposed, source
from tests.unit.frame_answers import answer, answering

PERCHED = 6  # EnderDragonPhase SITTING_SCANNING
CIRCLING = 0  # EnderDragonPhase HOLDING_PATTERN
STRAFING = 1
STEPS = [{"to": [dx * 4, 64, dz * 4]} for dx, dz in
         ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1))]


def _dragon(distance, phase_id):
    return {"id": "dragon", "type": "minecraft:ender_dragon", "boss": True, "hostile": True, "arena_wide_pursuit": True,
            "name": "Ender Dragon", "dist": distance, "pos": [distance + .5, 64.0, .5], "phase_id": phase_id}


def _zombie(distance):
    return {"id": "zombie", "type": "minecraft:zombie", "hostile": True, "name": "Zombie",
            "dist": distance, "pos": [distance + .5, 64.0, .5]}


def _facts(*mobs, steps=STEPS):
    return {"position": [.5, 64.0, .5], "health": 14, "health_before": 20,
            "hurt_source": {"id": mobs[0]["id"]}, "entities": list(mobs), "steps": steps}


# -- the table -------------------------------------------------------------

def test_protection_takes_only_with_an_action_it_can_carry_out_and_the_agent_waits_for_it():
    assert all(cell == "take_if_able" for cell in ADMISSION["protection"].values())
    assert admission("agent_now", "protection") == "wait"
    # Instincts live inside the Body and are no claimant; the Agent's call still
    # takes the Body from everything but protection.
    assert [admission("agent_now", held) for held in ("agent_now", "agent_work", "body_work")] == ["take"] * 3


# -- the reach a move away runs to -----------------------------------------

def test_a_perched_dragon_reaches_as_far_as_its_breath_not_as_far_as_it_flies():
    assert mob_facts.reach(_dragon(2, STRAFING)) == 64.0
    assert mob_facts.shoots(_dragon(2, CIRCLING)) is None
    assert mob_facts.reach(_dragon(2, PERCHED)) < 20
    assert mob_facts.reach(_zombie(2)) == 2.02


def test_the_dodge_from_a_perched_dragon_runs_to_its_breath_reach():
    _, params = supervision_module.CallSupervisor._default_action("move_away", {"facts": _facts(_dragon(2, PERCHED))})
    assert params["min_distance"] == mob_facts.reach(_dragon(2, PERCHED)) + DODGE_MARGIN
    _, flying = supervision_module.CallSupervisor._default_action("move_away", {"facts": _facts(_dragon(2, STRAFING))})
    assert flying["min_distance"] == 65.0


def test_the_body_dodges_a_perched_dragon_to_its_breath_reach():
    body = DodgeBody(distance=8)
    body.mob["phase_id"] = PERCHED
    result = dodge(body)
    assert result.metrics["required_distance"] == mob_facts.reach(body.mob) + DODGE_MARGIN


def test_the_dodge_uses_the_current_wing_span_when_not_strafing():
    body = DodgeBody(distance=10)
    body.mob.update(phase_id=CIRCLING, pushes_within=12.3)
    assert dodge(body).metrics["required_distance"] == 13.3


def test_the_move_away_option_says_a_step_does_not_leave_the_reach_of_a_perched_dragon():
    options = rq.protective_options(_facts(_dragon(2, PERCHED)))
    assert "move_away" in options
    assert f"reaches {mob_facts.reach(_dragon(2, PERCHED)):.0f} blocks" in options["move_away"]


# -- whether an action can be carried out now -------------------------------

def test_a_dodge_with_no_stand_at_its_distance_cannot_be_carried_out():
    facts = _facts(_dragon(2, PERCHED))
    action = supervision_module.CallSupervisor._default_action("move_away", {"facts": facts})
    why = rq.cannot_carry_out(action, facts)
    assert why is not None and "ender dragon" in why and f"{action[1]['min_distance']:.0f} blocks" in why


def test_a_dodge_with_a_stand_beyond_the_reach_can_be_carried_out():
    facts = _facts(_dragon(2, PERCHED), steps=[{"to": [-16, 64, 0]}])
    action = supervision_module.CallSupervisor._default_action("move_away", {"facts": facts})
    assert rq.cannot_carry_out(action, facts) is None


def test_a_dodge_from_a_creature_already_beyond_its_reach_cannot_be_carried_out():
    facts = _facts(_dragon(30, PERCHED))
    action = supervision_module.CallSupervisor._default_action("move_away", {"facts": facts})
    assert "already 30 blocks" in rq.cannot_carry_out(action, facts)


def test_a_run_from_every_hostile_and_other_actions_are_judged_by_their_own_results():
    facts = _facts(_zombie(2), steps=[])
    run = supervision_module.CallSupervisor._default_action("move_away", {"facts": facts})
    assert run[1].get("from_hostiles") is True
    assert rq.cannot_carry_out(run, facts) is None
    assert rq.cannot_carry_out(("engage_entity", {"target": "zombie"}), facts) is None
    # Facts that do not say where the Body can step say nothing either way.
    dodge_facts = _facts(_dragon(2, PERCHED))
    del dodge_facts["steps"]
    dodge_action = supervision_module.CallSupervisor._default_action("move_away", {"facts": dodge_facts})
    assert rq.cannot_carry_out(dodge_action, dodge_facts) is None


# -- protection meets running work ------------------------------------------

def _running_call(runtime, mobs, *, run_s=.6, seen=None, on_start=None):
    """A Body call that runs run_s seconds and sees the given mobs around it (or the facts seen); on_start is
    called as each run of it starts."""
    if seen is None:
        # These handoff tests exercise emergency preemption. The independent
        # client read must see the same health as the native progress stream.
        seen = dict(_facts(*mobs), health=6)

        async def observe(**kwargs):
            return dict(seen)

        runtime.body_loop._read_body_facts = observe

    def invoke(_params):
        if on_start is not None:
            on_start()
        _call_id, notify = current_tool_observation()
        deadline = time.monotonic() + run_s
        while time.monotonic() < deadline:
            notify({**seen, "pathing": True, "navigation": {"pathing": True, "path_position": 0},
                    "position": [.5, 64.0, .5], "moved": time.monotonic()})
            time.sleep(.02)
            execution_checkpoint()
        return ToolResult(True, "work_completed", False)

    tool = RegisteredTool("long_work", "Work for a while.", {"type": "object", "additionalProperties": True},
                          invoke, ToolSidecar("long_work", True, source="test", body_scope=("moveTo",), timeout_s=3),
                          supervision_explanation="Work until the declared result is reached.")
    runtime.registry.register(tool)
    return tool


def _arm(runtime, running_choice, then="resume"):
    loop = runtime.body_loop
    notices, protected = [], []
    runtime.notify_reflex_fact = notices.append
    post = runtime.post_wake

    def told(row):
        notices.append(row)
        post(row)

    runtime.post_wake = told

    async def protect(chosen, record=None, **_kwargs):
        protected.append((chosen.choice, chosen.bound_act[0]))
        commit_next.take(runtime.body_control, "protective-call", holder="threat")
        runtime.body_control.settle(claim_id="protective-call")
        return chosen, {"success": True, "reason": "moved_away"}, "protective-call"

    async def judge(call_id, tool, params, execution, idle_s, **kwargs):
        if kwargs["purpose"] == "default_result_frame":
            return then
        if kwargs["purpose"] == "result_frame":
            return "next_step"
        return running_choice if not protected else "keep_going"

    loop._execute_protection = protect
    loop.judge = answering(judge)
    runtime.registry.register(RegisteredTool(
        "move_away", "Move away from a threat.", {"type": "object", "additionalProperties": True},
        lambda _params: ToolResult(True, "moved_away", False),
        ToolSidecar("move_away", True, source="test", body_scope=("moveTo",), timeout_s=2)))
    return notices, protected


@pytest.fixture
def fast_frames(monkeypatch):
    monkeypatch.setattr(supervision_module, "FAST_COMPLETION_GRACE_S", 0)
    monkeypatch.setattr(supervision_module, "FACT_FRAME_INTERVAL_S", .01)


def test_a_dodge_no_stand_can_reach_leaves_the_agents_call_running_and_the_agent_hears_why(fast_frames):
    async def run():
        runtime, _ = make_runtime(ResetGenericCallIpc(progressing=False))
        notices, protected = _arm(runtime, "move_away")
        tool = _running_call(runtime, [_dragon(2, PERCHED)])
        try:
            result = await asyncio.wait_for(runtime.run_tool(
                tool, execute_tool, tool, {"intent": "mine the obsidian"}, runtime.weld_context,
                tool_call_id="agent-work", timeout_s=3), 4)
            assert result["success"] is True and result["reason"] == "work_completed"
            assert protected == []
            told = [n for n in notices if n["kind"] == "protection_could_not_act"]
            assert len(told) == 1 and attention(told[0]["kind"]) == FACT  # once, not every frame
            fact = told[0]["fact"]
            assert fact["call"].startswith("move_away(") and "ender dragon" in fact["why"]
            assert fact["work"].startswith("long_work(")
        finally:
            await runtime.aclose()

    asyncio.run(run())


def test_a_protective_action_it_can_carry_out_takes_the_body_and_the_agent_hears_what_and_why(fast_frames):
    async def run():
        runtime, _ = make_runtime(ResetGenericCallIpc(progressing=False))
        notices, protected = _arm(runtime, "move_away")
        tool = _running_call(runtime, [_zombie(2)])
        try:
            result = await asyncio.wait_for(runtime.run_tool(
                tool, execute_tool, tool, {"intent": "mine the stone"}, runtime.weld_context,
                tool_call_id="agent-work", timeout_s=3), 4)
            assert protected == [("move_away", "move_away")]
            took = [n for n in notices if n["kind"] == "body_taken_by_protection"]
            assert len(took) == 1 and attention(took[0]["kind"]) == FACT
            fact = took[0]["fact"]
            assert fact["call"].startswith("move_away(") and "Zombie" in fact["why"]
            assert fact["work"].startswith("long_work(")
        finally:
            await runtime.aclose()

    asyncio.run(run())


def test_a_dodge_no_stand_can_reach_does_not_pull_the_body_off_its_protective_fight(fast_frames):
    """A dragon perched two blocks away; protection's fight with it runs and a
    later frame chooses move away: the fight goes on."""
    async def run():
        runtime, _ = make_runtime(ResetGenericCallIpc(progressing=False))
        notices, protected = _arm(runtime, "move_away")
        tool = _running_call(runtime, [_dragon(2, PERCHED)])
        try:
            result = await asyncio.wait_for(runtime.run_tool(
                tool, execute_tool, tool, {}, runtime.weld_context, tool_call_id="reflex-fight",
                claim_holder="threat", timeout_s=3,
                supervision_context={"is_reflex_action": True, "reflex_action_choice": "engage",
                                     "intent": "Fight back against the selected hostile mob."}), 4)
            assert result["success"] is True and result["reason"] == "work_completed"
            assert runtime.body_loop._protective_redirect is None
            # Protection's own action: nothing of the Agent's was in its way.
            assert not [n for n in notices if n.get("kind") == "protection_could_not_act"]
        finally:
            await runtime.aclose()

    asyncio.run(run())


@pytest.mark.parametrize("then, status, said", [("resume", "completed", {"line": 2, "ok": True}),
                                                ("call_agent", "completed", {"line": 4, "caught": "call_agent"})])
@pytest.mark.parametrize("route", ROUTES)
def test_protection_takes_a_program_step_and_resumes_it_or_hands_it_back(fast_frames, monkeypatch, tmp_path, route,
                                                                         then, status, said):
    """A zombie two blocks away while the program's step works: protection takes the Body and moves away;
    then it resumes the step, which goes on unseen by the program, or hands it back, which the program
    hears as Interrupted."""
    from minebot.app.life_profile import LifeStore
    from minebot.app.runtime_state import RuntimeScope

    # Calm after the move away is its own rule (reflex_question.calm); here the zombie is left behind.
    monkeypatch.setattr(rq, "calm", lambda *_args, **_kwargs: True)

    async def run():
        runtime, _ = make_runtime(ResetGenericCallIpc(progressing=False), route=route)
        runtime.life_store = LifeStore(tmp_path, RuntimeScope("s", "w", "Bot"))
        notices, protected = _arm(runtime, "move_away", then=then)
        _running_call(runtime, [_zombie(2)])
        manager = ReflexManager(runtime)
        runtime.reflex_manager = manager
        manager.bind_loop(asyncio.get_running_loop())
        try:
            code = ("r = long_work()\nreport(ok=r.ok)" if then == "resume" else
                    "try:\n    long_work()\nexcept Interrupted as e:\n    report(caught=e.by)")
            assert manager.agent_program(code, "the stone is mined", tool_call_id="mine")["success"]
            assert await _until(lambda: [n for n in notices if n.get("kind") == "body_program"], steps=400)
            [fact] = [n for n in notices if n.get("kind") == "body_program"]
            assert protected == [("move_away", "move_away")]
            assert fact["execution_result"] == status and fact["program"]["reports"] == [said], fact["program"]
        finally:
            await manager.close()
            await runtime.aclose()

    asyncio.run(run())


# -- the Agent's call meets running protection ------------------------------

def _protection_stub(doing):
    ended = asyncio.get_running_loop().create_future()
    yielded = []

    async def yield_protection_to_agent():
        yielded.append(doing)
        if not ended.done():
            ended.set_result(None)
        return [{"kind": "protection", **doing, "now": "stopped"}]

    stub = SimpleNamespace(
        running_protection=lambda: None if ended.done() else ((ended,), dict(doing)),
        yield_protection_to_agent=yield_protection_to_agent,
        frame_now=lambda: None)
    return stub, ended, yielded


@pytest.mark.parametrize("doing", [{"choice": "engage", "tool": "engage_entity"},
                                   {"choice": "move_away", "tool": "move_away"}])
@pytest.mark.parametrize("route", ROUTES)
def test_a_program_waits_for_acting_protection_and_takes_the_body_when_it_ends(tmp_path, doing, route):
    """The Agent's program (dig down, then a second step) arrived while protection fought the zombie at
    hand or ran from it: protection goes on, the program's first step waits and then starts by itself,
    and its next step follows it."""
    async def scenario():
        gates = {1: asyncio.Event(), 2: asyncio.Event()}
        runtime, facts, calls, _stops = _program_runtime(tmp_path, route=route, gates=gates)
        runtime.body_loop, ended, yielded = _protection_stub(dict(doing))
        taken = []

        async def take(tool_call_id):
            taken.append(tool_call_id)
            return []

        runtime._take_body_for_agent = take
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        receipt = manager.agent_program("step(1)\nstep(2)", "dig down to y 66", tool_call_id="dig")
        assert receipt["success"], receipt
        await asyncio.sleep(.05)
        assert calls == [] and taken == [] and yielded == []
        assert [payload["protection"] for payload in _events(runtime, "body_program_waits_for_protection")] == [doing]
        assert manager.program_work()["pending_intent"] == "dig down to y 66"
        assert manager.running_agent_call() is None
        ended.set_result(None)
        assert await _until(lambda: [call["x"] for call in calls] == [1])
        assert "pending_intent" not in manager.program_work()
        assert taken == ["dig"]
        gates[1].set()
        assert await _until(lambda: [call["x"] for call in calls] == [1, 2])
        gates[2].set()
        assert await _until(lambda: len(facts) == 1)
        await manager.close()

    asyncio.run(scenario())


def test_a_program_that_writes_to_the_body_reads_nothing_until_acting_protection_ends(tmp_path):
    """A program that writes to the Body and arrives while protection fights runs its first line
    after E, so its checks (a look, facts.exposure_here) read what E left, not the danger E answered. A program that
    only reads runs at once."""
    async def scenario():
        runtime, _facts, calls, _stops = _program_runtime(tmp_path)
        runtime.body_loop, ended, _yielded = _protection_stub({"choice": "engage", "tool": "engage_entity"})

        async def take(_tool_call_id):
            return []

        runtime._take_body_for_agent = take
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        assert manager.agent_program("look()", "what is around", tool_call_id="peek")["success"]
        assert await _until(lambda: [call["tool"] for call in calls] == ["look"])
        assert manager.agent_program("if look():\n    step(1)", "seal if still needed", tool_call_id="seal")["success"]
        await asyncio.sleep(.1)
        assert [call["tool"] for call in calls] == ["look"]
        ended.set_result(None)
        assert await _until(lambda: [call["tool"] for call in calls] == ["look", "look", "step"])
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("route", ROUTES)
def test_stop_body_waits_for_protection_that_is_acting(tmp_path, route):
    """stop_body() is a Body step like any other: a protective move away that is acting goes on, and the
    program's stop runs when it has ended (instincts > protection that can act > Agent)."""
    async def scenario():
        runtime, facts, calls, _stops = _program_runtime(tmp_path, route=route)
        runtime.body_loop, ended, yielded = _protection_stub({"choice": "move_away", "tool": "move_away"})
        runtime._take_body_for_agent = lambda _tool_call_id: runtime.body_loop.yield_protection_to_agent()
        manager = ReflexManager(runtime)
        register_program_tool(runtime.registry, manager)
        manager.bind_loop(asyncio.get_running_loop())
        assert manager.agent_program("stop_body()", "the Body stands still", tool_call_id="halt")["success"]
        await asyncio.sleep(.05)
        assert calls == [] and yielded == [] and not ended.done()
        assert [payload["protection"] for payload in _events(runtime, "body_program_waits_for_protection")] == [{"choice": "move_away", "tool": "move_away"}]
        ended.set_result(None)
        assert await _until(lambda: [call["tool"] for call in calls] == ["stop_body"])
        assert await _until(lambda: len(facts) == 1)
        assert facts[0]["execution_result"] == "completed"
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("route", ROUTES)
def test_stop_body_stops_protection_that_only_holds_the_body_still(tmp_path, route):
    """A hold (stay_put) does nothing the Agent's stop could not: stop_body() takes the Body from it at once,
    and the program's claim names what it took the Body from."""
    async def scenario():
        runtime, facts, calls, _stops = _program_runtime(tmp_path, route=route)
        hold = {"choice": "stay_put", "tool": "stay_put"}
        runtime.body_loop, ended, yielded = _protection_stub(dict(hold))
        async def yields(_waiting):
            return True

        runtime.body_loop.protection_yields = yields
        runtime._take_body_for_agent = lambda _tool_call_id: runtime.body_loop.yield_protection_to_agent()
        manager = ReflexManager(runtime)
        register_program_tool(runtime.registry, manager)
        manager.bind_loop(asyncio.get_running_loop())
        assert manager.agent_program("stop_body()", "the Body stands still", tool_call_id="halt")["success"]
        assert await _until(lambda: yielded == [hold])
        assert _events(runtime, "body_program_waits_for_protection") == []
        claimed = _events(runtime, "body_program_claimed")
        assert claimed and claimed[0]["took_body_from"][0]["tool"] == "stay_put"
        assert await _until(lambda: len(facts) == 1)
        assert facts[0]["execution_result"] == "completed" and [call["tool"] for call in calls] == ["stop_body"]
        await manager.close()

    asyncio.run(scenario())


def test_running_protection_is_a_protective_action_executing_not_a_life_action():
    async def scenario():
        never = asyncio.Event()
        task = asyncio.create_task(never.wait())
        done = asyncio.get_running_loop().create_future()
        # A life action (or a rule chosen as ordinary work) runs as the loop's task but opens no E.
        loop = SimpleNamespace(_protection_task=task, _result_protections=set(), _episodes=set(),
                               _protection_doing={"choice": "rule_1", "tool": "engage_entity"},
                               _protection_running={"choice": "rule_1", "tool": "engage_entity", "done": done})
        loop.protection_episode = lambda: BodyLoop.protection_episode(loop)
        assert BodyLoop.running_protection(loop) is None
        # The same act taken on danger is an E (_transaction, protective).
        loop._episodes.add(task)
        loop._protection_doing = {"choice": "engage", "tool": "engage_entity"}
        loop._protection_running = {"choice": "engage", "tool": "engage_entity", "done": done}
        tasks, doing = BodyLoop.running_protection(loop)
        assert tasks == (task, done) and doing == {"choice": "engage", "tool": "engage_entity"}
        # Before its first action runs, the transaction is stopping the work it takes the Body from.
        loop._protection_running = None
        assert BodyLoop.running_protection(loop) == ((task,), {"choice": "engage", "tool": "engage_entity"})
        # Its action stopped (_action_stopped): the transaction's supervision goes on, and holds no Body.
        done.set_result({"success": True})
        loop._between_actions = True
        assert BodyLoop.running_protection(loop) is None
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        loop._protection_doing = {"choice": "engage", "tool": "engage_entity"}
        assert BodyLoop.running_protection(loop) is None

    asyncio.run(scenario())


# -- protection that cannot carry out what it repeats ------------------------

SKELETON = {"id": "skeleton", "type": "minecraft:skeleton", "hostile": True, "aggressive": True,
            "name": "Skeleton", "dist": 4.3, "pos": [4.8, 61.0, .5]}
OUT_OF_REACH = {"success": False, "reason": "target_out_of_reach",
                "metrics": {"target_distance": 4.3, "max_range": 3.0, "attacks": 0}}
NO_ROUTE = {"success": False, "reason": "no_route_found", "metrics": {"walked": 0.0}}


def _place(*mobs, x=.5, reach=None, **more):
    """The Body at x on the rim with these hostiles near; exposure says when the first can hurt the Body there
    (reach seconds; None: none can)."""
    first = mobs[0]
    way = {"skeleton": "shot", "creeper": "blast"}.get(first["type"].removeprefix("minecraft:"), "melee")
    return {"position": [x, 64.0, .5], "dimension": "minecraft:overworld", "health": 12,
            "entities": [dict(mob, dist=round(math.dist([x, 64.0, .5], mob["pos"]), 1)) for mob in mobs],
            **exposed(here=cell([source(first["id"], first["name"], way, reach)])), **more}


def _rim(x=.5):
    """The Body on a rim, a skeleton in the pit below: never within a sword's reach, and no line of fire up."""
    return _place(SKELETON, x=x)


class Rim:
    """A BodyLoop on the rim. Each protective call ends with the next queued
    result; a future in the queue runs its call until it is set."""

    def __init__(self):
        self.events, self.results, self.running = [], [], None
        self.runtime = SimpleNamespace(
            trace=SimpleNamespace(emit=lambda event, **kw: self.events.append((event, kw))),
            decision_client=SimpleNamespace(), direct_call_handoffs={}, agent_thinking=True,
            registry=SimpleNamespace(get=lambda name: SimpleNamespace(name=name)),
            run_tool=self._run_tool, notify_reflex_fact=lambda fact: None)
        self.loop = BodyLoop(self.runtime)
        # What a fresh read of the Body says: the facts of the latest protective call, unless a test changes them.
        self.now = None
        self.loop._read_body_facts = self._read

    async def _read(self, **_kwargs):
        return dict(self.now or {})

    async def _run_tool(self, tool, _execute, _again, arguments, *_rest, **_kwargs):
        result = self.results.pop(0)
        if isinstance(result, asyncio.Future):
            self.running = result
            result = await result
        # As the Body gateway (AgentRuntime.run_tool) does for every call.
        self.loop.note_attempt((tool.name, dict(arguments)), self.loop._latest_facts or {}, dict(result))
        return dict(result)

    async def protect(self, *steps):
        """One protective transaction: each (choice, result[, x]) runs in turn."""
        for choice, result, *at in steps:
            seen = at[0] if at and isinstance(at[0], dict) else _rim(*at)
            self.now = seen
            facts = self.loop._frame({"facts": seen})["facts"]
            action = self.loop._default_action(choice, {"facts": facts})
            self.results.append(result)
            await self.loop._execute_protection(answer(choice, action=action))

    def start(self, *steps):
        """Run a protective transaction until its first call is running."""
        self.loop._protection_task = self.loop._transaction(self.protect(*steps), steps[0][0], protective=True)
        return _until(lambda: self.running is not None)

    def yields(self):
        return [(kw["tool_call_id"], kw["tool"], kw["reason"], kw["repeats"])
                for event, kw in self.events if event == "protection_yields_to_agent"]


def _eat_manager(tmp_path, rim):
    gates = {1: asyncio.Event()}
    runtime, _facts_now, steps, _stops = _program_runtime(tmp_path, gates=gates)
    runtime.body_loop = rim.loop
    taken = []

    async def take(tool_call_id):
        taken.append(tool_call_id)
        return await rim.loop.yield_protection_to_agent()

    runtime._take_body_for_agent = take
    manager = ReflexManager(runtime)
    manager.bind_loop(asyncio.get_running_loop())

    class Calls(list):
        def __eq__(self, other):
            return [step["x"] for step in steps] == other

    return manager, Calls(), taken, gates


@pytest.mark.parametrize("failed, x, goes_first", [(2, .5, True), (1, .5, False), (2, 6.5, False)])
def test_a_program_goes_first_when_protection_repeats_a_call_that_failed_the_same_way_here(
        tmp_path, failed, x, goes_first):
    """Protection's engage on a skeleton in a pit ended target_out_of_reach on
    each try, and the Agent's eat arrives during the next one. After two such
    failures with the Body still on the rim the eat starts now and the trace
    says so with the count; after one, or with the Body moved off, it waits."""
    async def scenario():
        rim = Rim()
        await rim.protect(*[("engage", OUT_OF_REACH)] * failed)
        fight = asyncio.get_running_loop().create_future()
        assert await rim.start(("engage", fight, x))
        manager, calls, taken, release = _eat_manager(tmp_path, rim)
        assert manager.agent_program("step(1)", "fed", tool_call_id="eat")["success"]
        if goes_first:
            assert await _until(lambda: calls == [1]) and taken == ["eat"]
            assert rim.loop.running_protection() is None
            assert rim.yields() == [("eat", "engage_entity", "target_out_of_reach", 2)]
        else:
            await asyncio.sleep(.6)
            assert calls == [] and rim.yields() == []
            fight.set_result(OUT_OF_REACH)
            assert await _until(lambda: calls == [1])
        release[1].set()
        await manager.close()

    asyncio.run(scenario())


def test_a_waiting_program_goes_first_when_protection_turns_to_a_call_that_failed_the_same_way(tmp_path):
    """The eat arrived while protection ran from the skeleton, and waits. The
    run found no route and protection turned to the engage that had ended
    target_out_of_reach twice on this rim: the eat starts instead."""
    async def scenario():
        rim = Rim()
        await rim.protect(("engage", OUT_OF_REACH), ("engage", OUT_OF_REACH))
        run_off = asyncio.get_running_loop().create_future()
        fight = asyncio.get_running_loop().create_future()
        assert await rim.start(("move_away", run_off), ("engage", fight))
        manager, calls, taken, release = _eat_manager(tmp_path, rim)
        assert manager.agent_program("step(1)", "fed", tool_call_id="eat")["success"]
        await asyncio.sleep(.4)
        assert calls == [] and rim.yields() == []
        run_off.set_result(NO_ROUTE)
        assert await _until(lambda: calls == [1]) and taken == ["eat"]
        assert rim.yields() == [("eat", "engage_entity", "target_out_of_reach", 2)]
        assert fight.cancelled()  # the engage was stopped, not run to its end
        release[1].set()
        await manager.close()

    asyncio.run(scenario())


ALREADY_OUT = {"success": False, "reason": "already_out_of_reach", "metrics": {"moved": False}}
SAID_AWAY = {"success": True, "reason": "away", "metrics": {"moved": False}}
NOT_FARTHER = {"success": False, "reason": "not_farther", "metrics": {"moved": True}}
CREEPER = {"id": "creeper", "type": "minecraft:creeper", "hostile": True, "name": "Creeper", "in_sight": False,
           "pos": [9.5, 64.0, .5]}
ZOMBIE = {"id": "zombie", "type": "minecraft:zombie", "hostile": True, "name": "Zombie", "pos": [6.5, 64.0, .5]}


def _creeper_at(x):
    return dict(CREEPER, pos=[x, 64.0, .5])


@pytest.mark.parametrize("ended, goes_first", [(ALREADY_OUT, True), (SAID_AWAY, False)])
def test_a_program_goes_first_when_protection_runs_again_from_where_runs_moved_nothing(tmp_path, ended, goes_first):
    """A creeper behind blocks: protection ran from it again and again and the
    Body never moved, while the Agent's program waited. Each run said so
    (already_out_of_reach): after two the program's step starts during the
    next run. Each said "away" as a success, the step waited behind them all."""
    async def scenario():
        rim = Rim()
        # The creeper shifts behind its blocks from run to run: the same danger.
        await rim.protect(("move_away", ended, _place(_creeper_at(9.5))), ("move_away", ended, _place(_creeper_at(10.5))))
        run_off = asyncio.get_running_loop().create_future()
        assert await rim.start(("move_away", run_off, _place(_creeper_at(11))))
        manager, calls, taken, release = _eat_manager(tmp_path, rim)
        assert manager.agent_program("step(1)", "fed", tool_call_id="eat")["success"]
        if goes_first:
            assert await _until(lambda: calls == [1]) and taken == ["eat"]
            assert rim.loop.running_protection() is None
            assert rim.yields() == [("eat", "move_away", "already_out_of_reach", 2)]
        else:
            await asyncio.sleep(.6)
            assert calls == [] and rim.yields() == []
            run_off.set_result(ended)
            assert await _until(lambda: calls == [1])
        release[1].set()
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("ended, counted, now", [
    (NO_ROUTE, _place(SKELETON, reach=.5), _place(SKELETON, reach=.5)),
    (NOT_FARTHER, _place(ZOMBIE, reach=2.0), _place(ZOMBIE, reach=2.0)),
    (ALREADY_OUT, _place(CREEPER), _place(CREEPER, health_lost_ago_s=1.0)),
], ids=["skeleton_line_of_fire", "zombie_with_a_route", "hit_at_the_hand_off"])
def test_no_program_takes_the_body_from_runs_that_failed_while_something_can_still_hurt_it(
        tmp_path, ended, counted, now):
    """Two runs failed where the Body stands and the Agent's program waits.
    A skeleton with a line of fire on the Body, a zombie with a way to it, or
    a hit a second ago as the step would take the Body: protection keeps the
    Body, and the step starts only when the run ends."""
    async def scenario():
        rim = Rim()
        await rim.protect(("move_away", ended, counted), ("move_away", ended, counted))
        run_off = asyncio.get_running_loop().create_future()
        assert await rim.start(("move_away", run_off, now))
        manager, calls, taken, release = _eat_manager(tmp_path, rim)
        assert manager.agent_program("step(1)", "fed", tool_call_id="eat")["success"]
        await asyncio.sleep(.6)
        assert calls == [] and rim.yields() == []
        run_off.set_result(ended)
        assert await _until(lambda: calls == [1])
        release[1].set()
        await manager.close()

    asyncio.run(scenario())


def test_a_new_hostile_where_runs_failed_starts_their_count_over_and_the_program_waits(tmp_path):
    """Two runs from a creeper behind blocks stood where nothing could reach
    the Body. A zombie comes up behind blocks too, the Body still where it
    stood: the next run is a first one against a new danger, and the waiting
    step starts only when it ends."""
    async def scenario():
        rim = Rim()
        await rim.protect(("move_away", ALREADY_OUT, _place(CREEPER)), ("move_away", ALREADY_OUT, _place(CREEPER)))
        run_off = asyncio.get_running_loop().create_future()
        assert await rim.start(("move_away", run_off, _place(CREEPER, ZOMBIE)))
        manager, calls, taken, release = _eat_manager(tmp_path, rim)
        assert manager.agent_program("step(1)", "fed", tool_call_id="eat")["success"]
        await asyncio.sleep(.6)
        assert calls == [] and rim.yields() == []
        run_off.set_result(ALREADY_OUT)
        assert await _until(lambda: calls == [1])
        release[1].set()
        await manager.close()

    asyncio.run(scenario())


# The repeat sentence of the frame's tries line (act_frame.tries_line) for runs that each reported failure.
_MOVED_AWAY_TRIES = re.compile(r"Moved away (\d+) times in the last \d+ seconds?: (\d+) reported failure\.")


@pytest.mark.parametrize("heeds_tries", [False, True], ids=["keeps_moving_away", "keeps_going_once_told"])
def test_runs_that_did_nothing_against_a_danger_that_still_reaches_are_counted_and_said_and_protection_keeps_the_body(
        fast_frames, heeds_tries):
    """The Agent's program digs while a creeper can reach the Body. Each run
    from it moves nothing and ends already out of reach; the step resumes and
    the creeper's reach is back. Those runs are one streak against one danger
    at one place, counted and said in the frame Decision is asked on (its tries
    line). Protection does not yield while the danger reaches the Body: a
    Decision that keeps choosing the run ends the step at the program's own
    takeover limit, and the Agent decides; one that keeps the work going once
    told lets the step finish."""
    async def run():
        runtime, _ = make_runtime(ResetGenericCallIpc(progressing=False))
        ended, runs, told, counts = [], [], [], []
        retries = []
        runtime.notify_reflex_fact = ended.append
        # Where the Body works the creeper can reach it; where a run leaves it, nothing does.
        stood = {"away": False}

        def move_away(params):
            runs.append(dict(params))
            stood["away"] = True
            return ToolResult(False, "already_out_of_reach", False, metrics={"moved": False})

        runtime.registry.register(RegisteredTool(
            "move_away", "Move away from a threat.", {"type": "object", "additionalProperties": True}, move_away,
            ToolSidecar("move_away", True, source="test", body_scope=("moveTo",), timeout_s=2)))
        loop = runtime.body_loop

        async def judge(call_id, tool, params, execution, idle_s, **kwargs):
            if kwargs["purpose"] != "running_frame":
                return {"default_result_frame": "resume", "result_frame": "next_step"}.get(kwargs["purpose"], "unknown")
            # The request the frame sends Decision, as the judge compiles it.
            request = loop._question(call_id, tool, params, execution, idle_s=idle_s, purpose=kwargs["purpose"],
                                     supervision_context=kwargs.get("supervision_context"),
                                     options=kwargs.get("options"), decision_context=kwargs.get("decision_context"))
            if tool.name == "long_work" and "Last interruption" in request["state"]["work"]:
                retries.append(request["state"]["work"])
            counts.append([run["count"] for run in loop._same_failures if run["action"][0] == "move_away"])
            tries = _MOVED_AWAY_TRIES.fullmatch(str(request["state"].get("tries") or ""))
            if tries:
                told.append((int(tries.group(1)), int(tries.group(2)), [
                    (run["count"], run["danger"]) for run in loop._same_failures if run["action"][0] == "move_away"]))
            return "keep_going" if heeds_tries and tries else "move_away"

        loop.judge = answering(judge)
        async def body_facts(**_kwargs):
            return _place(CREEPER, reach=None if stood["away"] else 4.0, health=6)

        loop._read_body_facts = body_facts
        # Each run of the step is where the Body works again.
        _running_call(runtime, [], seen=_place(CREEPER, reach=4.0, health=6), run_s=.3, on_start=lambda: stood.update(away=False))
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        try:
            assert manager.agent_program("r = long_work()\nreport(ok=r.ok)", "dug", tool_call_id="dig")["success"]
            assert await _until(lambda: any(fact.get("kind") == "body_program" for fact in ended), steps=1000)
            program = next(fact for fact in ended if fact.get("kind") == "body_program")
            # The streak counts on from run to run: after the second run the next frame finds it at 2.
            assert [1] in counts and [2] in counts
            # Once the runs repeat, the frame Decision is asked on says them (each reported failure), and the
            # streak against the creeper's danger counts the same runs.
            assert told
            said, failed, streak = told[0]
            assert said >= 2 and failed == said
            assert streak == [(said, {"threats": ["creeper"], "reach": ["creeper:blast"]})]
            assert not [e for e in runtime.trace.events if e["event"] == "protection_yields_to_agent"]
            if heeds_tries:
                assert len(runs) == said
                assert program["execution_result"] == "completed" and program["program"]["reports"][0]["ok"] is True
            else:
                assert len(runs) == 4
                assert any("Same step interrupted 3" in r and "move away" in r for r in retries)
                end = program["program"]["end_reason"]
                assert "Same step interrupted 4" in end and "move away" in end and "already_out_of_reach" in end
                assert program["program"]["status"] == "interrupted"
        finally:
            await manager.close()
            await runtime.aclose()

    asyncio.run(run())


def test_two_runs_from_every_hostile_are_one_call_wherever_the_mob_stood():
    runs = [supervision_module.CallSupervisor._default_action("move_away", {"facts": _facts(_zombie(distance))})
            for distance in (12, 13.5)]
    assert runs[0][1]["danger_pos"] != runs[1][1]["danger_pos"]
    assert same_body_call(runs[0], runs[1], _facts(_zombie(12)))


def _seed_out_of_reach(runtime, failed):
    runtime.registry.register(RegisteredTool(
        "engage_entity", "Fight a mob.", {"type": "object", "additionalProperties": True},
        lambda _params: ToolResult(False, "target_out_of_reach", True),
        ToolSidecar("engage_entity", True, source="test", body_scope=("moveTo",), timeout_s=2)))
    engage = supervision_module.CallSupervisor._default_action("engage", {"facts": _facts(SKELETON)})
    for _ in range(failed):
        runtime.body_loop._note_same_failure(engage, _facts(SKELETON), OUT_OF_REACH)


@pytest.mark.parametrize("failed", [2, 1])
def test_protection_leaves_the_agents_call_running_when_its_call_failed_the_same_way_twice_here(
        fast_frames, failed):
    """The Agent's eat runs on the rim and protection chooses the engage that
    ended target_out_of_reach before: after two such failures the eat goes on
    and the Agent hears why; after one, protection takes the Body."""
    async def run():
        runtime, _ = make_runtime(ResetGenericCallIpc(progressing=False))
        notices, protected = _arm(runtime, "engage")
        tool = _running_call(runtime, [SKELETON], seen=dict(_rim(), health=8))

        async def body_facts(**_kwargs):
            return dict(_rim(), health=8)

        # Read afresh as the answer comes, the Body still stands on the rim, unhurt.
        runtime.body_loop._read_body_facts = body_facts
        _seed_out_of_reach(runtime, failed)
        try:
            result = await asyncio.wait_for(runtime.run_tool(
                tool, execute_tool, tool, {"intent": "fed"}, runtime.weld_context,
                tool_call_id="eat", timeout_s=3), 4)
            if failed == 1:
                assert protected == [("engage", "engage_entity")]
                return
            assert result["success"] is True and result["reason"] == "work_completed"
            assert protected == []
            told = [n for n in notices if n["kind"] == "protection_could_not_act"]
            assert len(told) == 1 and "target_out_of_reach" in told[0]["fact"]["why"]
            yielded = [e for e in runtime.trace.events if e["event"] == "protection_yields_to_agent"]
            assert yielded and yielded[0]["tool_call_id"] == "eat" and yielded[0]["repeats"] == 2
        finally:
            await runtime.aclose()

    asyncio.run(run())


def test_the_agents_call_ends_without_protection_repeating_a_call_that_failed_the_same_way_twice(fast_frames):
    """The eat ended and its result question chose the engage that ended
    target_out_of_reach twice on this rim: the engage does not run, and the
    call's own result goes back so the Agent's next call can start."""
    async def run():
        runtime, _ = make_runtime(ResetGenericCallIpc(progressing=False))
        notices, protected = _arm(runtime, "keep_going")
        asked = []

        async def judge(call_id, tool, params, execution, idle_s, **kwargs):
            if kwargs["purpose"] == "result_frame":
                asked.append(call_id)
                return "engage" if len(asked) == 1 else "next_step"
            return "keep_going"

        runtime.body_loop.judge = answering(judge)
        runtime.reflex_manager = ReflexManager(runtime)  # an Agent's direct call: its result is judged
        runtime.reflex_manager.bind_loop(asyncio.get_running_loop())
        tool = _running_call(runtime, [SKELETON], run_s=.1, seen=_rim())

        async def body_facts(**_kwargs):
            return _rim()

        # The call's result is judged on the Body as it stands on the rim.
        runtime.body_loop._read_body_facts = body_facts
        _seed_out_of_reach(runtime, 2)
        try:
            result = await asyncio.wait_for(runtime.run_tool(
                tool, execute_tool, tool, {"intent": "fed"}, runtime.weld_context,
                tool_call_id="eat", timeout_s=3), 4)
            assert asked and protected == []
            assert result["success"] is True
            yielded = [e for e in runtime.trace.events if e["event"] == "protection_yields_to_agent"]
            assert yielded and yielded[0]["tool_call_id"] == "eat" and yielded[0]["repeats"] == 2
        finally:
            await runtime.aclose()

    asyncio.run(run())



# -- the yield is admitted on the Body as it is when it would take effect -----

def test_a_line_of_fire_that_opens_after_the_last_frame_keeps_the_body_with_protection(tmp_path):
    """Two engages on the skeleton in the pit ended target_out_of_reach and a third runs; the Agent's eat waits.
    The latest frame was calm, but the skeleton has stepped into a firing lane since: read afresh, the Body is not
    safe, and the eat waits for the fight to end."""
    async def scenario():
        rim = Rim()
        await rim.protect(("engage", OUT_OF_REACH), ("engage", OUT_OF_REACH))
        fight = asyncio.get_running_loop().create_future()
        assert await rim.start(("engage", fight))
        rim.now = _place(SKELETON, reach=.5)
        manager, calls, taken, release = _eat_manager(tmp_path, rim)
        assert manager.agent_program("step(1)", "fed", tool_call_id="eat")["success"]
        await asyncio.sleep(.6)
        assert calls == [] and rim.yields() == []
        fight.set_result(OUT_OF_REACH)
        assert await _until(lambda: calls == [1], steps=300)
        release[1].set()
        await manager.close()

    asyncio.run(scenario())


def test_a_line_of_fire_that_opens_while_decision_answers_the_result_question_lets_protection_act(fast_frames):
    """The eat ended on the rim and its result question was sent while the skeleton had no shot. While Decision
    answered, the skeleton stepped into a firing lane: the engage it chose runs, though it failed twice here."""
    async def run():
        runtime, _ = make_runtime(ResetGenericCallIpc(progressing=False))
        notices, protected = _arm(runtime, "keep_going")
        now = {"facts": _rim()}
        asked = []

        async def judge(call_id, tool, params, execution, idle_s, **kwargs):
            if kwargs["purpose"] == "result_frame":
                asked.append(call_id)
                now["facts"] = _place(SKELETON, reach=.5)
                return "engage" if len(asked) == 1 else "next_step"
            return "keep_going"

        runtime.body_loop.judge = answering(judge)
        runtime.reflex_manager = ReflexManager(runtime)
        runtime.reflex_manager.bind_loop(asyncio.get_running_loop())
        tool = _running_call(runtime, [SKELETON], run_s=.1, seen=_rim())

        async def body_facts(**_kwargs):
            return dict(now["facts"])

        runtime.body_loop._read_body_facts = body_facts
        _seed_out_of_reach(runtime, 2)
        try:
            await asyncio.wait_for(runtime.run_tool(
                tool, execute_tool, tool, {"intent": "fed"}, runtime.weld_context,
                tool_call_id="eat", timeout_s=3), 4)
            assert protected == [("engage", "engage_entity")]
            assert not [e for e in runtime.trace.events if e["event"] == "protection_yields_to_agent"]
        finally:
            await runtime.aclose()

    asyncio.run(run())


def test_a_hit_that_lands_after_the_running_frame_lets_protection_take_the_body(fast_frames):
    """The eat runs on the rim and protection chooses the engage that failed twice here. The running frame was
    calm; the Body read as the answer comes has lost health since: protection takes the Body."""
    async def run():
        runtime, _ = make_runtime(ResetGenericCallIpc(progressing=False))
        notices, protected = _arm(runtime, "engage")
        tool = _running_call(runtime, [SKELETON], seen=dict(_rim(), health=8))
        answered = []
        frame_judge = runtime.body_loop.judge

        async def judge(*args, **kwargs):
            choice = await frame_judge(*args, **kwargs)
            answered.append(choice.choice)
            return choice

        runtime.body_loop.judge = answering(judge)
        async def body_facts(**_kwargs):
            # The skeleton's arrow lands as Decision's answer comes.
            return dict(_rim(), health=4 if "engage" in answered else 8)

        runtime.body_loop._read_body_facts = body_facts
        _seed_out_of_reach(runtime, 2)
        try:
            await asyncio.wait_for(runtime.run_tool(
                tool, execute_tool, tool, {"intent": "fed"}, runtime.weld_context,
                tool_call_id="eat", timeout_s=3), 4)
            assert protected == [("engage", "engage_entity")]
        finally:
            await runtime.aclose()

    asyncio.run(run())


# -- exposure that cannot be read -------------------------------------------

def _unknown(*mobs, **more):
    """The Body on the rim with these hostiles in the entity sample and no exposure reading at all."""
    return {"position": [.5, 64.0, .5], "dimension": "minecraft:overworld", "health": 12,
            "entities": [dict(mob, dist=round(math.dist([.5, 64.0, .5], mob["pos"]), 1)) for mob in mobs], **more}


PIT_SKELETON = dict(SKELETON, in_sight=False)
SHOOTING_SKELETON = dict(SKELETON, id="skeleton", in_sight=True, pos=[8.5, 64.0, .5],
                         shoots={"range": 15.0, "needs_sight": True})


def test_a_harmless_fight_with_exposure_never_read_gives_the_body_to_a_waiting_program(tmp_path):
    """The skeleton in a dry pit, out of sight; exposure reads keep failing. Two engages ended target_out_of_reach
    and a third runs: no damage and no hostile within reach in the sample, so the eat goes first."""
    async def scenario():
        rim = Rim()
        await rim.protect(*[("engage", OUT_OF_REACH, _unknown(PIT_SKELETON))] * 2)
        fight = asyncio.get_running_loop().create_future()
        assert await rim.start(("engage", fight, _unknown(PIT_SKELETON)))
        manager, calls, taken, release = _eat_manager(tmp_path, rim)
        assert manager.agent_program("step(1)", "fed", tool_call_id="eat")["success"]
        assert await _until(lambda: calls == [1], steps=400) and taken == ["eat"]
        assert rim.yields() == [("eat", "engage_entity", "target_out_of_reach", 2)]
        release[1].set()
        await manager.close()

    asyncio.run(scenario())


def test_a_live_shooter_with_exposure_unknown_keeps_protection_and_the_exhausted_call(tmp_path):
    """Exposure cannot be read and a skeleton in sight eight blocks off can shoot the Body. Two engages ended
    target_out_of_reach: the eat waits behind protection, and the next frame keeps the attempt and its history."""
    async def scenario():
        rim = Rim()
        seen = _unknown(SHOOTING_SKELETON)
        await rim.protect(*[("engage", OUT_OF_REACH, seen)] * 2)
        fight = asyncio.get_running_loop().create_future()
        assert await rim.start(("engage", fight, seen))
        manager, calls, taken, release = _eat_manager(tmp_path, rim)
        assert manager.agent_program("step(1)", "fed", tool_call_id="eat")["success"]
        await asyncio.sleep(1.5)
        assert calls == [] and rim.yields() == []
        facts = rim.loop._frame({"facts": seen})["facts"]
        options = rim.loop._without_failed_repeat(facts, {"engage": "Fight the Skeleton.", "move_away": "Run.",
                                                          "stay": "Stay."}, frame="result")
        assert "engage" in options and "move_away" in options
        assert "target_out_of_reach" in rq.with_same_failure(options, facts)["engage"]
        fight.set_result(OUT_OF_REACH)
        assert await _until(lambda: calls == [1], steps=300)
        release[1].set()
        await manager.close()

    asyncio.run(scenario())


# -- the failure count follows the threats the run is about ---------------------

FAR_ZOMBIE = dict(ZOMBIE, id="far-zombie", pos=[30.5, 64.0, .5])


def _runs_counted(rim, *seen):
    """Runs from every hostile each ending already_out_of_reach on these facts in turn; the count the next frame
    on the last of them says (0 for none said)."""
    asyncio.run(rim.protect(*[("move_away", ALREADY_OUT, facts) for facts in seen]))
    said = rim.loop._same_failure_fact(rim.loop._frame({"facts": seen[-1]})["facts"]) or []
    return max((run["count"] for run in said), default=0)


def _no_reading(facts):
    return {key: value for key, value in facts.items() if not key.startswith("exposure_")}


@pytest.mark.parametrize("seen, count", [
    ([_place(CREEPER), _place(CREEPER, FAR_ZOMBIE), _place(CREEPER)], 3),
    ([_place(CREEPER, ZOMBIE), _place(ZOMBIE), _place(CREEPER, ZOMBIE)], 3),
    # A new danger resets the streak; the first failure against it is already visible.
    ([_place(CREEPER), _place(CREEPER), _place(dict(CREEPER, id="creeper-2"))], 1),
    ([_place(ZOMBIE), _place(ZOMBIE), _place(ZOMBIE, reach=2.0)], 1),
    ([_place(ZOMBIE, reach=2.0), _no_reading(_place(ZOMBIE)), _place(ZOMBIE)], 1),
    ([_no_reading(_place(ZOMBIE)), _place(ZOMBIE, reach=2.0), _place(ZOMBIE)], 1),
], ids=["unrelated_mob_far_off", "one_threat_out_of_the_sample", "target_replaced", "newly_reachable",
        "reachable_unknown_clear", "unknown_reachable_clear"])
def test_runs_from_the_same_threats_count_on_and_another_danger_starts_over(seen, count):
    assert _runs_counted(Rim(), *seen) == count


def test_a_sample_that_misses_the_threat_for_a_while_keeps_the_count():
    rim = Rim()
    _runs_counted(rim, _place(CREEPER))
    gone = {**_place(CREEPER), "entities": []}
    rim.loop._same_failure_fact(rim.loop._frame({"facts": gone})["facts"])
    assert _runs_counted(rim, _place(CREEPER)) == 2


def test_the_failure_count_and_the_run_history_write_as_json():
    rim = Rim()
    _runs_counted(rim, _place(CREEPER), _place(CREEPER))
    facts = rim.loop._frame({"facts": _place(CREEPER)})["facts"]
    said = rim.loop._same_failure_fact(facts)
    assert said and "danger" not in said[0]
    json.dumps(said)
    json.loads(json.dumps(rim.loop._vitals._protections))
    assert json.loads(json.dumps(rim.loop._vitals._runs_short))[0]["where"]["danger"]["threats"] == ["creeper"]


# -- one record of each run, whichever path ran it -----------------------------

def test_a_run_a_result_question_chose_is_counted_and_said_on_the_next_run_option(fast_frames):
    """The eat ended beside a creeper behind blocks; its result question chose a run, which stood where nothing
    could reach the Body. The failure count and the run history each hold it once."""
    async def run():
        runtime, _ = make_runtime(ResetGenericCallIpc(progressing=False))
        runtime.notify_reflex_fact = lambda fact: None
        runtime.registry.register(RegisteredTool(
            "move_away", "Move away from a threat.", {"type": "object", "additionalProperties": True},
            lambda _params: ToolResult(False, "already_out_of_reach", False, metrics={"moved": False}),
            ToolSidecar("move_away", True, source="test", body_scope=("moveTo",), timeout_s=2)))
        asked = []

        async def judge(call_id, tool, params, execution, idle_s, **kwargs):
            if kwargs["purpose"] == "result_frame":
                asked.append(call_id)
                return "move_away" if len(asked) == 1 else "next_step"
            return "keep_going"

        runtime.body_loop.judge = answering(judge)
        runtime.reflex_manager = ReflexManager(runtime)
        runtime.reflex_manager.bind_loop(asyncio.get_running_loop())
        tool = _running_call(runtime, [], run_s=.1, seen=_place(CREEPER))

        async def body_facts(**_kwargs):
            return _place(CREEPER)

        runtime.body_loop._read_body_facts = body_facts
        try:
            await asyncio.wait_for(runtime.run_tool(
                tool, execute_tool, tool, {"intent": "fed"}, runtime.weld_context,
                tool_call_id="eat", timeout_s=3), 4)
            assert len(asked) == 2
            loop = runtime.body_loop
            assert [(run["reason"], run["count"]) for run in loop._same_failures] == [("already_out_of_reach", 1)]
            assert loop._vitals.add(time.monotonic(), _place(CREEPER))["runs_short"]["count"] == 1
        finally:
            await runtime.aclose()

    asyncio.run(run())


# -- a life-saving action is tried at every fall ------------------------------

FALL = {"position": [.5, 64.0, .5], "dimension": "minecraft:overworld", "health": 20,
        "inventory": {"water_bucket": 1}, "selected_item": "water_bucket",
        "fall": {"fallen": 4.0, "ground_below": 20.0, "lands_on": "stone"}, **exposed(here=cell([]))}


def test_a_pour_into_a_fall_is_not_kept_from_the_body_by_earlier_failures(fast_frames):
    """The Body falls toward stone; nothing can reach it and it is unhurt yet. Two pours at this spot failed
    before: protection still takes the Body for the pour while the fall lasts."""
    async def run():
        runtime, _ = make_runtime(ResetGenericCallIpc(progressing=False))
        notices, protected = _arm(runtime, "cushion_fall")
        runtime.registry.register(RegisteredTool(
            "__reflex_cushion_fall", "Pour water before landing.", {"type": "object", "additionalProperties": True},
            lambda _params: ToolResult(True, "poured", False),
            ToolSidecar("__reflex_cushion_fall", True, source="test", body_scope=("moveTo",), timeout_s=2)))
        tool = _running_call(runtime, [], seen=FALL)

        async def body_facts(**_kwargs):
            return dict(FALL)

        runtime.body_loop._read_body_facts = body_facts
        pour = supervision_module.CallSupervisor._default_action("cushion_fall", {"facts": FALL})
        assert pour is not None
        for _ in range(2):
            runtime.body_loop._note_same_failure(pour, FALL, {"success": False, "reason": "no_water_placed"})
        try:
            await asyncio.wait_for(runtime.run_tool(
                tool, execute_tool, tool, {"intent": "fed"}, runtime.weld_context,
                tool_call_id="eat", timeout_s=3), 4)
            assert protected and protected[0][0] == "cushion_fall"
        finally:
            await runtime.aclose()

    asyncio.run(run())


def test_a_waiting_program_waits_out_protections_whole_episode(tmp_path):
    """The Agent's program waited for protection's move away. The move ended and the Body had no holder,
    while the transaction's result supervision went on (Decision asked again): E is still on, so the program
    is not admitted in that gap even when the protection lease is empty. It is
    admitted when the episode ends, and the episode's token is settled once."""
    async def scenario():
        rim = Rim()
        run_off = asyncio.get_running_loop().create_future()
        judged = asyncio.Event()

        async def transaction():
            await rim.protect(("move_away", run_off))
            await judged.wait()  # the result judged, Decision asked again

        rim.loop._protection_doing = {"choice": "move_away", "tool": "move_away"}
        rim.loop._protection_task = chain = rim.loop._transaction(transaction(), "move_away", protective=True)
        assert await _until(lambda: rim.running is not None)
        manager, calls, taken, release = _eat_manager(tmp_path, rim)
        assert manager.agent_program("step(1)", "fed", tool_call_id="eat")["success"]
        await asyncio.sleep(.4)
        assert calls == [] and rim.loop.running_protection() is not None
        assert _events(manager.runtime, "body_program_waits_for_protection")
        run_off.set_result(SAID_AWAY)
        await asyncio.sleep(.4)
        # Between E's actions: nothing acts, nobody holds the Body, and the program still waits.
        assert calls == [] and rim.loop.running_protection() is None and rim.loop.protection_episode() is not None
        judged.set()
        assert await _until(lambda: calls == [1])
        [admitted] = _events(manager.runtime, "body_program_admitted")
        assert admitted["held"] is None and admitted["waited_s"] >= .7
        assert not chain.cancelled()
        names = [event for event, _ in rim.events]
        assert names.index("protection_action_stopped") < names.index("protection_supervision_ended")
        assert [kw["phase"] for event, kw in rim.events if event == "protection_episode"] == ["begin", "end"]
        release[1].set()
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("with_order", [True, False])
def test_instinct_order_encounter_and_agent_compete_on_one_sample(fast_frames, with_order):
    """The Agent's call is live as a hostile appears. The native instinct releases before either takeover."""
    async def scenario():
        runtime, _ = make_runtime(ResetGenericCallIpc(progressing=False))
        loop = runtime.body_loop
        danger = _facts(_zombie(2))
        danger["instinct"] = {"active": "surface"}
        records = []
        queried = []
        runtime.notify_reflex_fact = lambda notice: None

        async def judge(call_id, tool, params, execution, idle_s, **kwargs):
            if kwargs["purpose"] == "running_frame" and tool.name == "long_work":
                queried.append(execution["facts"]["instinct"]["active"])
                return "move_away" if not records else "keep_going"
            return "resume" if kwargs["purpose"] == "default_result_frame" else "next_step"

        loop.judge = answering(judge)
        if with_order:
            loop._life_profile = {"rules": [{"id": "watch", "when": "A hostile appears", "then": "Block",
                "where": {"hostiles": "any", "at_least": 1}, "valid_for": "session",
                "call": {"tool": "raise_shield", "arguments": {"target": "nearest_hostile"}}}]}

        def protective(name):
            def act(params):
                control = runtime.body_control.snapshot()
                records.append((name, control.role, danger["instinct"]["active"], params.get("target")))
                return ToolResult(True, "completed", False)
            return RegisteredTool(name, "Carry out protection.", {"type": "object", "additionalProperties": True},
                                  act, ToolSidecar(name, True, source="test", body_scope=("moveTo",), timeout_s=2))
        for name in ("raise_shield", "move_away"):
            runtime.registry.register(protective(name))
        tool = _running_call(runtime, [], seen=danger, run_s=2)
        try:
            job = asyncio.create_task(runtime.run_tool(tool, execute_tool, tool, {"intent": "mine stone"},
                runtime.weld_context, tool_call_id="agent-work", timeout_s=4))
            assert await _until(lambda: loop._active_monitor is not None)
            assert await _until(lambda: any(e["event"] == "body_call_continued" and e.get("by") == "instinct"
                                            for e in runtime.trace.events), steps=150)
            assert records == []
            assert runtime.body_control.snapshot().role in ("agent_work", "agent_now")
            danger["instinct"] = {"active": None}
            assert await _until(lambda: records, steps=200)
            await asyncio.wait_for(job, 6)
            expected = ("raise_shield", "protection", None, "nearest_hostile") if with_order else (
                "move_away", "protection", None, None)
            assert records == [expected], [(e["event"], e.get("choice"), e.get("reason"))
                for e in runtime.trace.events if "protection" in e["event"] or "decision" in e["event"]]
            assert with_order or queried
            assert bool([e for e in runtime.trace.events if e["event"] == "standing_order_fired"]) == with_order
        finally:
            await runtime.aclose()

    asyncio.run(scenario())
