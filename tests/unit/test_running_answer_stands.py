"""A running frame of ordinary work is asked only when there is something for Decision to decide.

A frame of the Agent's work or a ladder act that offers nothing but going on and calling the Agent is not asked
while the facts show no danger or fresh evidence of returning over a previous leg. When it offers more of what the facts build (eat, fight, move away) or the facts
show danger, Decision's keep_going stands while the frame offers the same, its vitals read the same and the
threat it saw stays the same, the Body unharmed and nothing close. A frame with an option of the Agent's plan, and
the Body's own protective acts, are asked as before.
"""
import asyncio
from types import SimpleNamespace

import pytest

from minebot.app import direct_call_supervision, execution_snapshot
from minebot.app.body_loop import BodyLoop
from minebot.app.execution_snapshot import ExecutionSnapshots
from tests.unit import _exposure_facts as ex
from tests.unit.frame_answers import answering

# Waits on an effect end when it happens; this only bounds a hang.
GUARD_S = 10.0
FRAMES = 10
CHANGE_AT = 5
LATER_AT = 8

QUIET = {"position": [0, 64, 0], "health": 20, "food": 20, "oxygen": 300, "on_ground": True,
         "inventory": {"oak_log": 3}, "inventory_complete": True, "selected_item": "oak_log"}
# A zombie far off, not after the Body, that can walk to it within the Body's horizon.
FAR_ZOMBIE = {"id": "zombie-1", "type": "zombie", "name": "Zombie", "hostile": True, "pos": [14, 64, 0],
              "dist2": 196, "in_sight": True}
CLOSE_ZOMBIE = {**FAR_ZOMBIE, "pos": [3, 64, 0], "dist2": 9}


def _run(change, *, context=None, tool="move_to", first=(), later=None):
    """Run one call's monitor for FRAMES frames; change(body, entities, loop) moves a fact from frame CHANGE_AT on,
    in the Body read, its entities or the facts the Body loop keeps across reads, and later(...) from LATER_AT on.
    Decision answers first, then
    keep_going. Returns the frame numbers Decision was asked on and the trace."""
    body = dict(QUIET)
    entities: list = []
    reads = {"n": 0}
    asked: list = []
    events: list = []
    held = {}

    def get_facts():
        reads["n"] += 1
        if reads["n"] == CHANGE_AT:
            change(body, entities, held["loop"])
        if reads["n"] == LATER_AT and later is not None:
            later(body, entities, held["loop"])
        return dict(body)

    async def run():
        async def read(callback, *args):
            return callback(*args)

        snapshots = ExecutionSnapshots()
        snapshots.begin("walk", tool, {"pos": [30, 64, 0]})
        snapshots.observe("walk", {"position": [0, 64, 0], "entities": [], "inventory": {"oak_log": 3},
                                   "health": 20, "oxygen": 300, "on_ground": True})
        runtime = SimpleNamespace(
            decision_client=SimpleNamespace(), trace=SimpleNamespace(emit=lambda e, **k: events.append((e, k))),
            execution_snapshots=snapshots,
            body=SimpleNamespace(get_reflex_facts=get_facts,
                                 perceive=lambda *a: {"ok": True, "data": {"entities": list(entities)}}),
            _read_lane=SimpleNamespace(run=read), direct_call_handoffs={})
        loop = BodyLoop(runtime)
        loop._life_profile = None
        loop._ambient_facts["time"] = 1000
        held["loop"] = loop
        record = {"call_id": "walk", "tool": tool, "params": {"pos": [30, 64, 0]}, "cancel_requested": False,
                  "questions": 0, "reads": 0, "unknown_answers": 0, "initial_reader_done": True,
                  "supervision_context": context or {"intent": "Reach [30,64,0].", "is_agent_call": True}}
        loop.current = record
        finish = asyncio.Event()
        worker = asyncio.create_task(finish.wait())
        wake = asyncio.Event()
        wake.set()
        answers = iter(first)

        async def judge(call, tool, params, frame, idle_s, **kwargs):
            asked.append(reads["n"])
            return next(answers, "keep_going")

        async def handoff(record, execution, details, **kwargs):
            record["cancel_requested"] = True

        async def end_after_frames():
            while reads["n"] < FRAMES:
                await asyncio.sleep(0.005)
            await asyncio.sleep(0.05)
            finish.set()

        loop.judge = answering(judge)
        loop._handoff = handoff
        ender = asyncio.create_task(end_after_frames())
        try:
            await asyncio.wait_for(loop._monitor(record, SimpleNamespace(name=tool), record["params"], wake, worker),
                                   GUARD_S)
        finally:
            for task in (worker, ender):
                task.cancel()
            await asyncio.gather(worker, ender, return_exceptions=True)

    asyncio.run(run())
    return asked, events


def _withheld(events):
    return [k["reason"] for e, k in events if e == "running_frames_withheld"]


@pytest.fixture(autouse=True)
def fast_frames(monkeypatch):
    monkeypatch.setattr(direct_call_supervision, "FACT_FRAME_INTERVAL_S", 0.03)
    monkeypatch.setattr(execution_snapshot, "FACT_FRAME_INTERVAL_S", 0.03)


def test_quiet_frames_of_running_work_are_not_asked():
    asked, events = _run(lambda *facts: None)
    assert asked == []
    assert _withheld(events) == ["no_danger"]


def test_quiet_backtrack_can_be_reviewed_once_without_waking_on_each_frame_or_every_walk():
    from minebot.app.body_program import ProgramRun, StepRecord, step_motion

    def journey(z):
        run = ProgramRun("trip", "", "Reach the other side")
        for a, b in [(0, 25), (25, z)]:
            here = {"dimension": "minecraft:overworld", "position": [0, 64, a]}
            there = {**here, "position": [0, 64, b]}
            run.steps.append(StepRecord("move_to", True, "arrived", 4, 7, motion=step_motion(here, there)))
        return {"is_agent_call": True, "intent": run.intent, "recent_travel": run.recent_travel()}

    def observe(dimension):
        def changed(body, entities, loop):
            loop.runtime.execution_snapshots.observe("walk", {**body, "dimension": dimension})
        return changed

    here = observe("minecraft:overworld")
    asked, _ = _run(here, context=journey(1))
    assert len(asked) == 1 and asked[0] >= CHANGE_AT
    assert _run(here, context=journey(50))[0] == []
    assert _run(observe("minecraft:the_nether"), context=journey(1))[0] == []
    asked, _ = _run(here, context=journey(1), later=_far_zombie_can_reach)
    assert len(asked) == 2 and CHANGE_AT <= asked[0] < LATER_AT and asked[1] == LATER_AT


def _far_zombie_can_reach(body, entities, loop):
    entities.append(dict(FAR_ZOMBIE))
    body.update(ex.facts(ex.cell([ex.source(earliest=5.0)])))


def _unseen_source_can_reach(body, entities, loop):
    body.update(ex.facts(ex.cell([ex.source(earliest=5.0)])))


def test_a_reaching_hostile_in_view_is_asked_on_its_frame_and_its_keep_going_stands_while_it_stays():
    """A hostile in view that can reach the Body is offered to flee from: asked once while it stays as it was."""
    asked, events = _run(_far_zombie_can_reach)
    assert asked == [CHANGE_AT]
    assert _withheld(events) == ["no_danger", "unchanged"]


def _hungry_with_bread(body, entities, loop):
    body.update(food=6, inventory={"oak_log": 3, "bread": 2})


def _hungrier(body, entities, loop):
    body.update(food=5)


def test_eat_on_offer_is_asked_once_and_again_when_hunger_moves():
    # Ordinary work stays held. A planned walk can be resumed when hunger blocks sprinting.
    assert _run(_hungry_with_bread)[0] == []
    plan = {"is_plan": True, "intent": "Reach [30,64,0]."}
    asked, events = _run(_hungry_with_bread, context=plan)
    assert asked == [CHANGE_AT]
    assert _withheld(events) == ["no_danger", "unchanged"]
    asked, _ = _run(_hungry_with_bread, later=_hungrier, context=plan)
    assert asked == [CHANGE_AT, LATER_AT]


def test_a_reaching_source_is_asked_on_its_frame_and_its_keep_going_stands_while_it_stays():
    """A creature that can reach the Body, with nothing to fight in view, far and unchanged: asked once."""
    asked, events = _run(_unseen_source_can_reach)
    assert asked == [CHANGE_AT]
    assert _withheld(events) == ["no_danger", "unchanged"]


def test_an_answer_other_than_keep_going_leaves_nothing_standing():
    asked, _ = _run(_unseen_source_can_reach, first=("unknown",))
    assert asked[:2] == [CHANGE_AT, CHANGE_AT + 1]


def _hurt(body, entities, loop):
    body.update(health=14, health_lost_ago_s=0.2)


def _close_zombie(body, entities, loop):
    entities.append(dict(CLOSE_ZOMBIE))


@pytest.mark.parametrize("change", [_hurt, _close_zombie])
def test_harm_or_a_close_threat_is_asked_on_every_frame(change):
    asked, _ = _run(change)
    assert asked[:3] == [CHANGE_AT, CHANGE_AT + 1, CHANGE_AT + 2]


def test_a_frame_with_a_plan_tree_option_is_asked_as_before():
    asked, events = _run(lambda *facts: None, context={"intent": "Reach [30,64,0].", "is_agent_call": True,
                                                       "tree_options": {"build_wall": "Build the wall here."}})
    assert asked[:3] == [1, 2, 3]
    assert not _withheld(events)


def test_a_running_protective_act_is_asked_as_before():
    """The Body's own protective act keeps _protection_frame_due's asking: nothing here withholds its frames."""
    asked, events = _run(lambda *facts: None,
                         context={"intent": "Move away", "is_reflex_action": True, "reflex_action_choice": "move_away"},
                         tool="move_away")
    assert not _withheld(events)


@pytest.mark.parametrize("x,entered", [(1, False), (2, False), (1, True)])
def test_inner_miss_reviews_a_new_obstruction_not_every_destination(x, entered):
    def put(x, goal, wet=False):
        def miss(body, entities, loop):
            loop.current["supervision_context"]["composition_step"] = {
                "phase": "approach", "tool": "move_to", "ok": False, "reason": "swim_route_not_found",
                "stalled_at": [x, 64, 0], "stalled_mode": "dive", "entered_water": wet, "pos": [goal, 62, 2]}
        return miss

    asked, _ = _run(put(1, 5), later=put(x, 9, entered), tool="collect_resource")
    assert asked == ([CHANGE_AT, LATER_AT] if x != 1 or entered else [CHANGE_AT])


def test_inner_success_and_foreign_dimension_miss_do_not_interrupt():
    def put(body, entities, loop):
        loop.current["supervision_context"]["composition_step"] = {
            "phase": "mine", "tool": "mine_block_collect", "reason": "collected", "ok": True}

    asked, _ = _run(put, tool="collect_resource", context={
        "intent": "Collect", "is_agent_call": True, "composition_step": {"ok": False, "dimension": "the_end"}})
    assert asked == []
