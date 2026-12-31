"""An attacker appearing during a lite movement must enter the next question."""
import asyncio
from types import SimpleNamespace

from minebot.app.body_loop import BodyLoop
from minebot.app.execution_snapshot import ExecutionSnapshots
from minebot.app import reflex_question as rq
from tests.unit.frame_answers import answering

# Waits on an effect (a frame asked, a monitor ended) end when it happens; this only bounds a hang.
GUARD_S = 10.0


def runtime_for(getter, perceive):
    async def read(callback, *args):
        return callback(*args)

    snapshots = ExecutionSnapshots()
    snapshots.begin("walk", "move_to", {"pos": [30, 64, 0]})
    snapshots.observe("walk", {"position": [0, 64, 0], "entities": [],
                               "inventory": {}, "health": 20, "oxygen": 300})
    return SimpleNamespace(decision_client=SimpleNamespace(),
        trace=SimpleNamespace(emit=lambda *a, **k: None), execution_snapshots=snapshots,
        body=SimpleNamespace(get_reflex_facts=getter, perceive=perceive),
        _read_lane=SimpleNamespace(run=read), direct_call_handoffs={})


def test_running_question_reads_new_attacker_instead_of_carrying_empty_entities():
    async def run():
        hostile = {"id": "new-attacker", "hostile": True, "name": "Hostile",
                   "pos": [4, 64, 0], "dist2": 9}
        owner = runtime_for(
            lambda: {"position": [1, 64, 0], "health": 6, "food": 10, "oxygen": 300,
                     "inventory": {}, "on_ground": True, "head_in_liquid": False},
            lambda *args: {"ok": True, "data": {"entities": [hostile]}},
        )
        loop = BodyLoop(owner)
        loop._life_profile = None
        record = {"call_id": "walk", "tool": "move_to", "params": {"pos": [30, 64, 0]},
                  "cancel_requested": False, "questions": 0, "reads": 0,
                  "unknown_answers": 0, "initial_reader_done": True,
                  "supervision_context": {"intent": "Reach [30,64,0]."}}
        loop.current = record
        finish = asyncio.Event()
        worker = asyncio.create_task(finish.wait())
        wake = asyncio.Event()
        wake.set()
        seen = []

        async def judge(call, tool, params, frame, idle_s, **kwargs):
            seen.append(frame)
            assert rq.hostiles(frame["facts"])[0]["id"] == "new-attacker"
            assert frame["facts"]["health"] == 6
            assert "move_away" in kwargs["options"]
            finish.set()
            return "keep_going"

        loop.judge = answering(judge)
        try:
            await asyncio.wait_for(loop._monitor(record, SimpleNamespace(name="move_to"),
                                                record["params"], wake, worker), GUARD_S)
            assert seen
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    asyncio.run(run())


def test_a_new_running_frame_measures_entities_and_the_body_together(monkeypatch):
    """A stale frame mixed a current walk position with sword reach measured before a turn."""
    from minebot.app import direct_call_supervision

    async def run():
        reads = []
        def sample():
            x = 1 if not reads else 8
            reads.append(x)
            return {"position": [x, 64, 0], "health": 10, "on_ground": True,
                    "snapshot_seq": len(reads), "sampled_at_ms": 1000 + x * 50,
                    "entities": [{"id": "a", "type": "zombie", "hostile": True,
                                  "pos": [10, 64, 0], "dist2": (10 - x) ** 2,
                                  "nearest_dist": 9.7 - x, "in_sight": True}]}
        owner = runtime_for(sample, lambda *args: None)
        loop = BodyLoop(owner)
        record = {"call_id": "walk", "tool": "move_to", "params": {"pos": [30, 64, 0]},
                  "cancel_requested": False, "questions": 0, "reads": 0,
                  "unknown_answers": 0, "initial_reader_done": True,
                  "supervision_context": {"intent": "Reach the ridge."}}
        loop.current = record
        wake, finish = asyncio.Event(), asyncio.Event()
        worker = asyncio.create_task(finish.wait())
        wake.set()
        seen = []

        async def judge(call, tool, params, frame, idle_s, **kwargs):
            facts = frame["facts"]
            seen.append((facts["position"][0], facts["entities"][0]["dist2"]))
            if len(seen) == 1:
                owner.execution_snapshots.observe("walk", {"position": [6, 64, 0], "phase": "turning",
                                                            "lite": True, "pathing": True})
                wake.set()
            else:
                finish.set()
            return "unknown"

        loop.judge = answering(judge)
        try:
            await asyncio.wait_for(loop._monitor(record, SimpleNamespace(name="move_to"),
                                                record["params"], wake, worker), 2)
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        assert seen == [(1, 81), (8, 4)]
        assert reads == [1, 8]
        # The two observations changed neither the path nor action progress.
        assert owner.execution_snapshots.current()["facts"]["position"] == [6, 64, 0]

    monkeypatch.setattr(direct_call_supervision, "FACT_FRAME_INTERVAL_S", 5)
    asyncio.run(run())


def test_fresh_perception_clears_disappeared_target_and_read_after_terminal_is_ignored():
    async def run():
        entities = [{"id": "old", "hostile": True, "dist2": 4}]
        owner = runtime_for(lambda: {"health": 20, "inventory": {}},
                            lambda *args: {"ok": True, "data": {"entities": list(entities)}})
        loop = BodyLoop(owner)
        await loop._refresh_running_facts("walk")
        assert rq.hostiles(owner.execution_snapshots.current()["facts"])
        entities.clear()
        await loop._refresh_running_facts("walk")
        assert not rq.hostiles(owner.execution_snapshots.current()["facts"])
        owner.execution_snapshots.finish("walk", state="succeeded", reason="arrived", control="ended")
        terminal = owner.execution_snapshots.last()
        entities.append({"id": "late", "hostile": True, "dist2": 1})
        await loop._refresh_running_facts("walk")
        assert owner.execution_snapshots.current() is None
        assert owner.execution_snapshots.last() == terminal

    asyncio.run(run())


def test_body_read_refreshes_inventory_without_overwriting_action_motion_or_phase():
    async def run():
        owner = runtime_for(lambda: {"position": [0, 64, 0], "pathing": False,
            "inventory": {"apple": 1}, "inventory_complete": True, "selected_item": "apple"},
            lambda *args: {"ok": True, "data": {"entities": []}})
        owner.execution_snapshots.observe("walk", {"position": [8, 64, 0], "pathing": True,
            "phase": "moving", "navigation": {"src": [8, 64, 0], "dest": [9, 64, 0]}})
        loop = BodyLoop(owner)
        await loop._refresh_running_facts("walk")
        snapshot = owner.execution_snapshots.current()
        assert snapshot["phase"] == "moving"
        assert snapshot["facts"]["position"] == [8, 64, 0]
        assert snapshot["facts"]["pathing"] is True
        assert rq._inventory(snapshot["facts"]) == {"apple": 1}
        assert snapshot["facts"]["selected_item"] == "apple"
    asyncio.run(run())


def test_running_frame_carries_the_fall_and_drops_place_facts_a_fresh_read_lacks():
    """Thrown while shooting, the running frame said a
    stale breath cloud and no fall, so cushion_fall was never offered."""
    async def run():
        state = {"health": 9, "inventory": {"water_bucket": 1}, "inventory_complete": True, "on_ground": False,
                 "dimension": "minecraft:the_end",
                 "fall": {"fallen": 4.0, "ground_below": 30.0, "lands_on": "end_stone"},
                 "water_source_in_reach": [1, 63, 0], "hurt_here": {"times": 1, "seconds": 1}}
        owner = runtime_for(lambda: dict(state), lambda *args: {"ok": True, "data": {"entities": []}})
        owner.execution_snapshots.observe("walk", {"hurting_place": {"inside": True}})
        loop = BodyLoop(owner)
        await loop._refresh_running_facts("walk")
        facts = owner.execution_snapshots.current()["facts"]
        assert facts["fall"]["ground_below"] == 30.0
        assert facts["water_source_in_reach"] == [1, 63, 0] and facts["hurt_here"]["times"] == 1
        assert "hurting_place" not in facts
        assert "cushion_fall" in rq.protective_options(facts)
        # Lite progress between reads says nothing of the place: the fall stays.
        owner.execution_snapshots.observe("walk", {"position": [0, 50, 0], "on_ground": False})
        assert "fall" in owner.execution_snapshots.current()["facts"]
        for key in ("fall", "water_source_in_reach", "hurt_here"):
            state.pop(key)
        state["on_ground"] = True
        await loop._refresh_running_facts("walk")
        facts = owner.execution_snapshots.current()["facts"]
        assert not {"fall", "water_source_in_reach", "hurt_here"} & set(facts)

    asyncio.run(run())


def test_running_frame_says_a_block_in_the_head_until_a_fresh_read_says_the_body_is_out():
    """Gravel fell into the Body's cells during work: the running frame says
    so while the Body says it is inside, and stops once it is out."""
    async def run():
        buried = [{"part": "head", "block": "gravel", "pos": [0, 65, 0], "tool": None}]
        state = {"health": 15, "inventory": {}, "inventory_complete": True, "on_ground": True, "inside_block": buried}
        owner = runtime_for(lambda: dict(state), lambda *args: {"ok": True, "data": {"entities": []}})
        owner.execution_snapshots.observe("walk", {"position": [0, 64, 0]})
        loop = BodyLoop(owner)
        await loop._refresh_running_facts("walk")
        facts = owner.execution_snapshots.current()["facts"]
        assert facts["inside_block"] == buried
        assert rq.inside_block_sentence(facts)
        state.pop("inside_block")
        await loop._refresh_running_facts("walk")
        assert not rq.inside_block_sentence(owner.execution_snapshots.current()["facts"])

    asyncio.run(run())


def test_failed_body_read_does_not_clear_place_facts():
    async def run():
        def broken():
            raise RuntimeError("read failed")
        owner = runtime_for(broken, lambda *args: {"ok": True, "data": {"entities": []}})
        owner.execution_snapshots.observe("walk", {"fall": {"fallen": 2.0, "ground_below": 9.0, "lands_on": "stone"}})
        loop = BodyLoop(owner)
        await loop._refresh_running_facts("walk")
        assert "fall" in owner.execution_snapshots.current()["facts"]

    asyncio.run(run())


def _falling_frames(tool_name):
    """Frames asked while a reflex action runs and the Body falls, hurt."""
    async def run():
        owner = runtime_for(
            lambda: {"position": [0, 80, 0], "health": 8, "food": 16, "oxygen": 300, "inventory": {},
                     "on_ground": False, "head_in_liquid": False,
                     "fall": {"fallen": 11.6, "ground_below": 24, "lands_on": "end_stone"}},
            lambda *args: {"ok": True, "data": {"entities": []}},
        )
        loop = BodyLoop(owner)
        loop._life_profile = None
        record = {"call_id": "walk", "tool": tool_name, "params": {}, "cancel_requested": False,
                  "questions": 0, "reads": 0, "unknown_answers": 0, "initial_reader_done": True,
                  "supervision_context": {"intent": "Protect the Body.", "is_reflex_action": True}}
        loop.current = record
        worker = asyncio.create_task(asyncio.sleep(.6))
        wake = asyncio.Event()
        wake.set()
        seen = []

        async def judge(call, tool, params, frame, idle_s, **kwargs):
            seen.append(kwargs.get("purpose"))
            return "keep_going"

        loop.judge = answering(judge)
        try:
            await asyncio.wait_for(loop._monitor(record, SimpleNamespace(name=tool_name), {}, wake, worker), 2)
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        return seen

    return asyncio.run(run())


def test_no_running_frame_replaces_the_pour():
    # The running frame of the pour offered eat, Decision
    # chose it, the pour was cancelled and the Body died on landing.
    assert _falling_frames("__reflex_step") == ["running_frame"]
    assert _falling_frames("__reflex_cushion_fall") == []


def test_a_running_call_keeps_going_while_decision_is_away():
    # A close threat prompts a running question even when a distant sighting would not.
    hostile = {"id": "near", "hostile": True, "type": "zombie", "name": "Zombie",
               "pos": [3, 64, 0], "dist": 2, "dist2": 4, "aggressive": True}

    async def run():
        events = []
        owner = runtime_for(lambda: {"position": [1, 64, 0], "health": 20, "inventory": {}, "on_ground": True},
                            lambda *args: {"ok": True, "data": {"entities": [hostile]}})
        owner.decision_client = SimpleNamespace(unreachable=True)
        owner.trace = SimpleNamespace(emit=lambda name, **fields: events.append((name, fields)))
        loop = BodyLoop(owner)
        loop._life_profile = None
        record = {"call_id": "walk", "tool": "move_to", "params": {"pos": [30, 64, 0]},
                  "cancel_requested": False, "questions": 0, "reads": 0,
                  "unknown_answers": 0, "initial_reader_done": True,
                  "supervision_context": {"intent": "Reach [30,64,0]."}}
        loop.current = record
        finish = asyncio.Event()
        worker = asyncio.create_task(finish.wait())
        wake = asyncio.Event()
        wake.set()
        asked = []

        async def judge(call, tool, params, frame, idle_s, **kwargs):
            asked.append(frame)
            if len(asked) == 2:
                finish.set()
            else:
                wake.set()
            return "unknown"

        loop.judge = answering(judge)
        try:
            await asyncio.wait_for(loop._monitor(record, SimpleNamespace(name="move_to"),
                                                record["params"], wake, worker), 2)
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        assert len(asked) == 2 and not worker.cancelled() and "decision" not in record
        fallbacks = [(fields["frame"], fields["action"]) for name, fields in events
                     if name == "decision_unavailable_fallback"]
        assert fallbacks and set(fallbacks) == {("running_frame", "keep_going")}

    asyncio.run(run())


def test_full_body_read_keeps_the_live_target_of_the_same_action():
    state = {"active_action_known": True, "active_action_id": "strike", "melee_target_id": "far"}
    owner = runtime_for(lambda: dict(state), lambda *args: {"ok": True, "data": {"entities": []}})
    owner.execution_snapshots = ExecutionSnapshots()
    owner.execution_snapshots.begin("fight", "engage_entity", {"target": "skeleton"})
    owner.execution_snapshots.observe("fight", {"action_id": "strike", "melee_target_id": "near"})
    loop = BodyLoop(owner)
    asyncio.run(loop._refresh_running_facts("fight"))
    assert owner.execution_snapshots.current()["facts"]["melee_target_id"] == "far"
    state["active_action_id"] = None
    asyncio.run(loop._refresh_running_facts("fight"))
    assert "melee_target_id" not in owner.execution_snapshots.current()["facts"]


def test_running_refresh_delivers_owned_obstruction_to_agent_fight_and_clears_it_on_handoff():
    progress = dict(owner="hit", strike_state="occluded", unreachable_ticks=24, swings=0,
                    target_distance=1.54, max_range=3, sight_blocked_by=dict(block="spawner", pos=[1,65,0]))
    raw = dict(active_action_known=True, active_action_id="hit", melee_target_id="enemy",
               combat_progress=progress, position=[0,64,0], entities=[], health=20, food=20)
    owner = runtime_for(lambda: raw, None)
    snaps = owner.execution_snapshots = ExecutionSnapshots()
    snaps.begin("fight", "engage_entity", {"target": "zombie", "stay_in_cell": True})
    snaps.observe("fight", dict(raw, action_id="hit"))
    loop = BodyLoop(owner)
    asyncio.run(loop._refresh_running_facts("fight"))
    view = loop._frame(snaps.current())
    request = loop._question("fight", SimpleNamespace(name="engage_entity"), {"target": "zombie"}, view,
                             idle_s=1, purpose="running_frame", supervision_context={"is_agent_call": True},
                             options={"keep_going": "Keep fighting."})
    assert request["state"]["combat_progress"] == {k: v for k, v in progress.items() if k != "owner"}
    assert "call_agent" in request["questions"]["act"]["criteria"]
    raw["active_action_id"] = "other"
    asyncio.run(loop._refresh_running_facts("fight"))
    assert "combat_progress" not in snaps.current()["facts"]
