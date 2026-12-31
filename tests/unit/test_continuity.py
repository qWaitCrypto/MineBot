"""Exercise Decision questions, action bindings and pause boundaries in combat."""
import asyncio
from types import SimpleNamespace

from minebot.app import act_frame, body_program, reflex_question as rq
from minebot.app.body_loop import BodyLoop, holder_of
from minebot.app.execution_snapshot import ExecutionSnapshots
from minebot.app.runner import AgentRuntime
from minebot.app.direct_call_supervision import CallSupervisor
from minebot.app.reflex_tools import ReflexManager, register_reflex_tools
from minebot.brain.registry import ToolRegistry
from tests.unit.frame_answers import answer


def make_loop():
    runtime = SimpleNamespace(decision_client=SimpleNamespace(), registry=ToolRegistry(),
                              trace=SimpleNamespace(emit=lambda *a, **kw: None))
    runtime.body_loop = BodyLoop(runtime)
    return runtime.body_loop


def test_suspension_keeps_why_and_which_call_without_turning_retreat_into_an_agent_order():
    async def run():
        loop = make_loop()
        goal = "collect at least 6 blaze_rod"
        original = {"call_id": "p-3", "cancel_requested": True, "tool": "engage_entity", "params": {"target": "blaze", "within": 14},
                    "supervision_context": {"intent": goal + " (program line 7)", "is_plan": True, "goal": goal}}
        from time import monotonic
        original.update(paused_at=monotonic() - 27, paused_inventory={"blaze_rod": 4})
        loop._suspended = original
        loop.runtime.registry = SimpleNamespace(get=lambda name: SimpleNamespace(name=name))
        frames = []

        async def judge(*args, **kw):
            frames.append(loop._question(*args[:4], idle_s=0, purpose=kw["purpose"],
                                         supervision_context=kw["supervision_context"]))
            return rq.UNKNOWN

        async def call(tool, *args, **kw):
            for complete in (True, False, True):
                state = {"agent_thinking": True, "inventory": {"blaze_rod": 5}, "inventory_complete": complete}
                await loop._judge_frame("temp", tool, {}, {"facts": state}, 0, purpose="running_frame",
                                        supervision_context=kw["supervision_context"])
                if not complete:
                    loop._revoke_return(original, "program_deadline")
            return {"success": True}

        loop.judge = judge
        loop.runtime.run_tool = call
        await loop._execute_protection(answer("move_away", action=("move_away", {})), original)
        before, partial, after = [f["state"] for f in frames]
        assert "blaze_rod +1 (now 5)" in before["agent"] and "27 s" in before["agent"]
        assert "blaze_rod +1" not in str(partial) and goal in partial["agent"]
        assert "blaze_rod +1" not in str(after)
        assert goal in before["agent"] and "within=14" in before["agent"]
        assert "open turn" in before["agent"] and "Move away" not in before["agent"]
        assert "Running:" in before["work"] and "_done" not in frames[0]
        assert goal not in after.get("agent", "") and "within" not in after.get("agent", "")
    asyncio.run(run())


def shots():
    return {"position": [73.37, 65., -132.50], "health": .56, "food": 20, "entities": [],
            "agent_thinking": True, "projectiles": [{"id": "a", "name": "Small Fireball", "in_ticks": 23,
                                                    "from_pos": [80, 67, -132], "health": 5}],
            "steps": [{"direction": "north", "to": [73, 66, -135], "edge_drop": 5},
                      {"direction": "east", "to": [77, 66, -133], "hurts": True}]}


def test_incoming_without_shooter_allows_measured_motion_but_does_not_pick_it():
    facts = shots()
    frame = act_frame.frame(facts, {})
    choices = frame.request["questions"]["act"]["criteria"]
    assert set(choices) == {"continue", "step_north"} and "drops 5" in choices["step_north"]
    assert frame.request["state"]["combat_facts"]["projectiles"][0]["from_pos"] == [80, 67, -132]
    assert "area_impacts" not in frame.request["state"]
    move = act_frame.choice({"answers": {"act": {"choice": "step_north"}}}, frame)
    assert holder_of(move) == "threat"
    assert CallSupervisor._default_action(move.choice, {"facts": facts})[1]["pos"] == [73, 66, -135]
    assert not rq.step_options({**facts, "projectiles": [{"in_ticks": -1}]}, str)
    assert not rq.step_options({**facts, "projectiles": []}, str)


def test_encounter_reopens_once_for_a_new_direct_flight():
    controller = make_loop().encounter_controller
    facts = shots()
    facts["entities"] = [{"id": "z", "type": "zombie", "dist": 3, "hostile": True, "pos": [76, 65, -132]}]
    quiet = {**facts, "projectiles": []}
    controller.start(quiet, target="z", mode="fight")
    controller.tick(quiet)
    controller.request_mode("fight", quiet, target="z")
    assert "incoming_shot" in controller.tick(facts).critical_events
    frame = act_frame.frame(facts, {}, encounter=controller)
    assert "step_north" in frame.request["questions"]["encounter"]["criteria"]
    assert controller.request_mode("step_north", facts).action == "step_north"
    assert "incoming_shot" not in controller.tick(facts).critical_events


def test_pause_can_be_limited_to_one_live_program_and_rejects_a_late_request():
    loop = make_loop()
    manager = ReflexManager(loop.runtime)
    run = SimpleNamespace(program_id="program-abc", status=body_program.ProgramStatus.RUNNING, line=7)
    activity = SimpleNamespace(program=run, status="running")
    manager._program_running = activity
    register_reflex_tools(loop.runtime.registry, manager)
    pause = loop.runtime.registry.get("pause_protection").callable
    request = {"seconds": 60, "program_id": run.program_id}
    receipt = pause(request)
    assert receipt["success"] and receipt["program_id"] == run.program_id
    line = AgentRuntime._protection_pause_line(loop.runtime)
    assert run.program_id in line and "line 7" in line and "Existing protection" in line
    assert loop.protection_paused("plan-program-abc-3") and loop.protection_paused(run.program_id + "-read-1")
    assert not loop.protection_paused("plan-program-other-3") and not loop.protection_paused(blanket_only=True)
    assert not pause({**request, "program_id": "other"})["success"]
    assert loop.protection_paused("plan-program-abc-4")
    run.status = body_program.ProgramStatus.FAILED
    assert not loop.protection_paused() and not pause(request)["success"]
    assert pause({"seconds": 60})["success"] and loop.protection_paused("other-3")
    assert pause({"seconds": 0})["success"] and not loop.protection_paused()


def test_fresh_body_reads_replace_projectiles_and_steps_while_a_call_is_running():
    loop = make_loop()
    snapshots = ExecutionSnapshots()
    snapshots.begin("p-3", "move_away")
    sample = {**shots(), "shield_raised": True, "shield_effective": False}
    snapshots.observe("p-3", {"body_read": True, **{k: v for k, v in sample.items() if k in loop._AMBIENT_KEYS}})
    facts = snapshots.current()["facts"]
    assert facts["shield_raised"] and not facts["shield_effective"]
    assert rq.step_options(facts, str).keys() == {"step_north"}
    snapshots.observe("p-3", {"body_read": True, "projectiles": []})
    assert not rq.step_options(snapshots.current()["facts"], str)
    snapshots.observe("p-3", {"body_read": True, "projectiles": sample["projectiles"]})
    assert not rq.step_options(snapshots.current()["facts"], str)


def test_a_failed_route_query_without_footing_cannot_offer_the_previous_steps():
    snapshots = ExecutionSnapshots()
    snapshots.begin("p-4", "engage_entity")
    scene = {"in_lava": True, "escape": {"reason": "no_escape", "budget_ticks": 40}}
    snapshots.observe("p-4", {**scene, "steps": [{"direction": "north", "to": [0, 64, -4], "hurts": False}]})
    assert "step_north" in rq.step_options(snapshots.current()["facts"], str)
    snapshots.observe("p-4", scene)
    assert not rq.step_options(snapshots.current()["facts"], str)


def test_losing_the_shooter_does_not_settle_the_encounter_before_impact():
    controller = make_loop().encounter_controller
    facts = shots()
    encounter = controller.start(facts, mode="retreat")
    assert controller.tick(facts).ask_decision and encounter.active
    choices = act_frame.frame(facts, {}, encounter=controller).request["questions"]["encounter"]["criteria"]
    assert "step_north" in choices and "retreat" not in choices
    controller.request_mode("step_north", facts)
    assert controller.tick({**facts, "projectiles": []}).action == "done"


def test_scoped_pause_follows_a_real_program_dispatch_and_expires_on_return(tmp_path):
    from tests.unit.test_body_program_manager import _program_runtime, _until

    async def run():
        gate = asyncio.Event()
        runtime, _, _, _ = _program_runtime(tmp_path, route="sdk", gates={1: gate})
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        tools = ToolRegistry()
        register_reflex_tools(tools, manager)
        loop = runtime.body_loop
        try:
            receipt = manager.agent_program("step(1)", "finish this step", tool_call_id="once")
            assert await _until(lambda: loop.current is not None)
            ident = receipt["metrics"]["program_id"]
            assert ident in runtime._proprioception_line()
            pause = tools.get("pause_protection").callable
            assert pause({"program_id": ident, "seconds": 60})["success"]
            assert loop.protection_paused(loop.current["call_id"])
            gate.set()
            assert await _until(lambda: not manager.program_status())
            assert not loop.protection_paused() and not runtime._protection_pause_line()
        finally:
            gate.set()
            await manager.close()
            await runtime.aclose()

    asyncio.run(run())


def test_choices_belong_to_one_encounter_and_do_not_start_a_clock_or_order():
    from minebot.app.body_loop import _frame_words
    from minebot.app.body_control import BodyControl
    from unittest.mock import patch

    loop = make_loop()
    ctl = loop.encounter_controller
    scene = {"entities": [dict(id="s", type="skeleton", hostile=True, dist=5, eye_to_body_clear=False)],
             "health": 7, "position": [-1.5, 64, 0]}
    ctl.start(scene)
    def request():
        return loop._idle_frame(scene, {}, encounter=ctl).request
    with patch("minebot.app.body_encounter.time.monotonic", side_effect=[1, 3, 8]):
        for _ in range(3):
            ctl.request_mode("stay_put", scene)
    first = request()
    assert "3 consecutive choices over 7.0 s" in first["state"]["recent_choices"]
    assert ctl.current.mode is None and "stay_put" in first["questions"]["encounter"]["criteria"]
    ctl.request_mode("stay_put", scene)
    assert _frame_words(first) == _frame_words(request())
    scene.update(health=5, position=[2.5,64,0])
    assert "(-2, 64, 0) with 7 HP" in request()["state"]["recent_choices"]
    assert "5 of 20" in request()["state"]["health"]
    runtime = object.__new__(AgentRuntime)
    runtime.body_control = BodyControl()
    runtime.body_loop = loop
    assert "4 consecutive choices" in runtime._proprioception_line()
    ctl.request_mode("fight", scene, target="s")
    assert "stay put" not in request()["state"]["recent_choices"]
    ctl.finish("cancelled", "test")
    assert "Last choice" not in runtime._proprioception_line()
    ctl.start(scene)
    assert "recent_choices" not in request()["state"]


def test_a_defensive_action_ending_is_not_proof_of_a_block_or_landing():
    from minebot.app.body_control import BodyControl
    from minebot.app.body_loop import _frame_words

    last = dict(kind="avert_blow", outcome="cleared", ago_ticks=5,
                averted={"acts":{"shield":2}, "health_before":13.94, "health_after":9.94})
    facts = dict(health=9.94, on_ground=False, instinct={"last":last})
    runtime = object.__new__(AgentRuntime)
    runtime.body_control = BodyControl()
    import time
    facts["sampled_at_ms"] = time.time() * 1000
    runtime.body_loop = SimpleNamespace(_latest_facts=facts)
    frame = act_frame.frame(facts, {}).request
    text = frame["state"]["last_instinct"]
    assert "13.94 to 9.94" in text and "off the ground" in text and "got out" not in text
    assert text in runtime._proprioception_line()
    last["ago_ticks"] = 50
    assert _frame_words(frame) == _frame_words(act_frame.frame(facts, {}).request)
    facts["on_ground"] = True
    assert "off the ground" not in runtime._proprioception_line()
    last["ago_ticks"] = 220
    assert "last_instinct" not in act_frame.frame(facts, {}).request["state"]
    assert "defensive response" not in runtime._proprioception_line()


def test_new_program_behind_idle_protection_is_visible_before_it_controls_the_body():
    # A request to return to camp waited behind successive fights.
    # There was no suspended parent and the old stance described attacking.
    loop = make_loop()
    intent = "walk down the stairs to the lit corridor and recover"
    facts = {"health": 15, "agent_waiting": True, "program_work": {"pending_intent": intent},
             "previous_stance": "Previously: take a short fight by the door."}
    live = act_frame.frame(facts, {"current_work": "pursuing a mob"}).request["state"]
    assert "pursuing a mob" in live["work"] and intent in live["agent"]
    assert "waiting" in live["agent"] and "short fight" in live["previous_stance"]
    result = {"success": False, "reason": "no_route_found"}
    options = rq.after_default_options(original_call="", intent="", default_call="engage_entity()",
                                       facts=facts, result=result)
    frame = loop._question("c", SimpleNamespace(name="engage_entity"), {}, {"facts": facts},
        idle_s=0, purpose="default_result_frame", supervision_context={"idle_protection": True},
        options=options, decision_context={"tool_result": result})["_frame"]
    assert intent in frame.request["state"]["agent"]
    meaning = frame.request["questions"]["act"]["criteria"]["continue"]
    assert "waiting program" in meaning and "idle" not in meaning
    assert act_frame.choice({"answers": {"act": {"choice": "continue"}}}, frame).choice == "stay"


def test_protection_result_says_what_continues_and_only_shows_live_parent():
    loop = make_loop()
    result = {"success": True, "reason": "legs_walked", "metrics": {"moved_blocks": 3}}
    options = rq.after_default_options(original_call="place_block(pos=[1, 62, 3])",
                intent="finish the east wall", default_call="move_away()", result=result)
    context = {"intent":"finish the east wall", "goal":"a house"}
    def ask(options, context, **extra):
        return loop._question("c", SimpleNamespace(name="move_away"), {}, {"facts":{"health":9}},
            idle_s=0, purpose="default_result_frame", supervision_context=context,
            options=options, decision_context={"tool_result":result, **extra})["_frame"]
    frame = ask(options, context, same_place="Repeated stop here.", on_the_way="Gained iron.")
    receipt = frame.request["state"]["finished_protection"]
    assert "3 blocks" in receipt and "Escape not confirmed" in receipt
    assert "Repeated stop here." in receipt and "Gained iron." in receipt
    a = {"body": {"position": [110.7, 187, 138.3]}}
    b = {"body": {"position": [114.4, 187, 134.6]}}
    returned = {"body": {"position": [110.5, 187, 138.5]}}
    again = ask(options, context, history=[a, b, b, returned])
    assert "[110, 187, 138] → [114, 187, 134] → [110, 187, 138]" in again.request["state"]["finished_protection"]
    assert again.request["questions"] == frame.request["questions"]
    for history in ([a, a, returned], [a, b], [a, b, {}, returned], [a, b, a, {"body":{"position":[0,0,0]}}]):
        assert not rq.protection_backtrack(history)
    assert "east wall" in frame.request["questions"]["act"]["criteria"]["continue"]
    go = {"answers":{"act":{"choice":"continue"}}}
    assert act_frame.choice(go,frame).choice == "resume"
    blocked = ask({"call_agent":"Ask"}, context, return_blocked="return_revoked")
    assert "east wall" not in str(blocked.request) and "a house" not in str(blocked.request)
    assert act_frame.choice(go, blocked) == rq.UNKNOWN
    idle = ask({"stay":rq.IDLE_AGAIN}, {"idle_protection":True,"intent":"Move away"})
    assert "idle" in idle.request["questions"]["act"]["criteria"]["continue"]
    assert "Running:" not in idle.request["state"]["work"]
    assert act_frame.choice(go, idle).choice == "stay"


def test_a_held_program_can_be_reviewed_once_while_protection_keeps_cover(tmp_path):
    from time import monotonic
    from tests.unit.test_body_program_manager import _program_runtime, _until

    async def run():
        gate = asyncio.Event()
        runtime, _, _, _ = _program_runtime(tmp_path, route="sdk", gates={1: gate})
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        loop = runtime.body_loop
        try:
            result = manager.agent_program("step(1)", "finish the east wall")
            ident = result["metrics"]["program_id"]
            assert await _until(lambda: loop.current is not None)
            # Use the write's actual transport id. Reads have the shorter id.
            call = loop.current["call_id"]
            assert call.startswith("plan-" + ident + "-")
            assert manager.note_program_step(call, "after taking cover")
            assert manager.note_program_step(ident + "-read-3", "after a read")
            assert not manager.note_program_step("plan-" + ident + "X-1", "another program")
            ctl = loop.encounter_controller
            scene = {"position": [21, 63, -176], "health": 20, "entities": [
                dict(id="s", type="skeleton", hostile=True, dist=3, eye_to_body_clear=False)]}
            enc = ctl.start(scene)
            rec = loop._suspended = loop.current
            rec["paused_at"] = monotonic()
            loop._protection_doing = {"choice": "stay_put", "tool": "__reflex_hold"}
            now = monotonic()
            enc.chose("stay_put", scene, now - 40)
            enc.chose("stay_put", scene, now)
            # Earlier choices predate this step. A fresh pause is no reason to interrupt a wait.
            assert (await manager.agent_wait(0))["reason"] == "no_news"
            rec["paused_at"] -= 45
            loop._suspended = {**rec, "call_id": "plan-" + ident + "X-2"}
            assert (await manager.agent_wait(0))["reason"] == "no_news"
            loop._suspended = rec
            assert "Protection paused step" in runtime._proprioception_line()
            assert "body_action" not in (runtime.background_work() or {})
            [line] = manager.program_status()
            assert "Protection paused step" in line and "calling step" not in line
            notice = await manager.agent_wait(.2)
            assert notice["reason"] == "work_paused"
            assert "Protection paused step" in notice["metrics"]["answer"] and ident in notice["metrics"]["answer"]
            assert (await manager.agent_wait(.05))["reason"] == "no_news"
            assert enc.active and enc.choices.choice == "stay_put" and loop._suspended is rec
            loop._suspended = {**rec, "return_revoked": "deadline"}
            assert "Protection paused step" not in runtime._proprioception_line()
        finally:
            loop._suspended = None
            loop.encounter_controller.finish("cancelled", "test")
            gate.set()
            await manager.close()
            await runtime.aclose()

    asyncio.run(run())


def test_hold_describes_the_interrupted_call_and_its_effect_separately():
    from time import monotonic

    async def run():
        loop = make_loop()
        ctl = loop.encounter_controller
        state = {"position": [22, 64, 15], "health": 20, "food": 20, "agent_waiting": True,
                 "inventory": {"cobblestone": 8}, "inventory_complete": True,
                 "entities": [dict(id="b", type="blaze", hostile=True, dist=2, eye_to_body_clear=False)]}
        enc = ctl.start(state)
        ctl.request_mode("stay_put", state)
        context = {"intent": "the arch is finished (program line 2)", "goal": "the arch is finished",
                   "encounter_id": enc.encounter_id, "is_agent_call": True, "is_plan": True}
        rec = loop._suspended = {"call_id": "plan-p-4", "tool": "place_block", "params": {"pos": [1,62,3]},
            "paused_at": monotonic() - 32, "paused_inventory": {"cobblestone": 9},
            "supervision_context": context, "questions": 0}
        frames = []
        loop.runtime.registry = SimpleNamespace(get=lambda name: SimpleNamespace(name=name))

        async def read():
            return state

        async def judge(*args, **kw):
            frame = loop._question(*args[:4], idle_s=0, **kw)["_frame"]
            frames.append(frame.request)
            return rq.FrameChoice("call_agent")

        loop._read_idle_facts = read
        loop._judge_terminal_frame = judge

        async def review():
            await loop._after_default_action(rec, ("__reflex_hold", {}), {"success": True, "reason": "harm_ended"},
                "default", protective_choice="stay_put", episode=True)
            return frames.pop()

        first = await review()
        work = first["state"]["work"]
        assert "Protection paused place_block" in work and "32 s" in work and "waiting" in work
        assert "cobblestone -1" in work
        assert "harm ended" not in first["state"]["finished_protection"]
        assert first["state"]["agent"].count("the arch is finished") == 1
        choices = first["questions"]["encounter"]["criteria"]
        assert "paused" in choices["stay_put"] and "review" in choices["agent"]
        state["inventory_complete"] = False
        assert "cobblestone -1" not in (await review())["state"]["work"]
        rec["return_revoked"] = "deadline"
        state["projectiles"] = [{"id":"a", "name":"Small Fireball", "in_ticks":20}]
        ended = await review()
        assert "place_block" not in str(ended) and "the arch" not in str(ended)
        assert "paused" not in ended["questions"]["encounter"]["criteria"]["stay_put"]

    asyncio.run(run())


def test_agent_and_decision_read_the_same_leg_when_a_program_has_several_walks(tmp_path):
    from dataclasses import replace
    from threading import Event
    from minebot.app.phase1_runtime import _move_to_tool
    from minebot.contract import ToolResult
    from tests.unit.test_body_program_manager import _program_runtime, _until

    async def run():
        gate = Event()
        runtime, _, _, _ = _program_runtime(tmp_path, route="sdk")

        def walk(params):
            if params.get("xz"):
                gate.wait(5)
            return ToolResult(True, "arrived", False)

        runtime.registry.register(replace(_move_to_tool(None), callable=walk))
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        try:
            code = "move_to([400,80,140])\nmove_to(xz=[900,300], radius=3)"
            manager.agent_program(code, "progress east over a long journey", tool_call_id="trip")
            loop = runtime.body_loop
            assert await _until(lambda: loop.current and loop.current["params"].get("xz"))
            ident = loop.current["call_id"]
            snapshots = runtime.execution_snapshots
            for pos in ([400.5, 80, 140.2], [458.2, 63, 94.4]):
                snapshots.observe(ident, {"position": pos, "pathing": True, "dimension": "minecraft:overworld"})
            sample = snapshots.current()
            leg = rq.walk_observation("move_to", loop.current["params"], sample["facts"])
            assert "[400, 80, 140] → [458, 63, 94]" in leg and "horizontal distance to [900, 300]" in leg
            line = runtime._proprioception_line(sample)
            assert leg in line and "This leg" in line and "line 2" in line
            assert leg not in runtime._proprioception_line({**sample, "operation_id": "old"})
            state = rq.frame_state(goal="explore", intent="go east", tool="move_to", params=loop.current["params"],
                                   facts=sample["facts"], running=True, elapsed_s=sample["elapsed_s"])
            assert leg in state["current_work"]
            snapshots.observe(ident, {"position": [57, 66, 11], "dimension": "minecraft:the_nether"})
            assert "This leg" not in runtime._proprioception_line(snapshots.current())
        finally:
            gate.set()
            await manager.close()
            await runtime.aclose()

    asyncio.run(run())


def test_walking_reports_measurements_even_when_the_target_is_getting_farther_away():
    facts = dict(start_position=[-0.5, 71, 0], position=[-4.5, 74, 0],
                 dimension="minecraft:overworld", start_dimension="minecraft:overworld")
    pos = {"pos": [1, 80, 0]}
    text = rq.walk_observation("move_to", pos, facts)
    assert "2.0 → 6.0 blocks" in text and "[-1, 71, 0]" in text
    assert rq.walk_observation("explore_for", {}, facts) == "Foot cells [-1, 71, 0] → [-5, 74, 0]"
    assert rq.walk_observation("move_to", pos, {**facts, "stale": True}) == ""
    assert rq.walk_observation("move_to", pos, {**facts, "start_position": None}) == ""
    assert rq.walk_observation("place_block", pos, facts) == ""

def test_program_shows_what_the_recent_walks_achieved_together():
    # The player reached each temporary waypoint and kept coming back to the same bank.
    dim = "minecraft:overworld"
    program = body_program.ProgramRun("id", "", "get to the other side")
    for a, b in [(989, 1014), (1014, 989)] * 3:
        tool, reason = ("move_to", "arrived") if b > a else ("swim", "ashore")
        before = dict(dimension=dim, position=[656, 63, a])
        after = dict(dimension=dim, position=[656, 63, b])
        motion = body_program.step_motion(before, after)
        program.steps.append(body_program.StepRecord(tool, True, reason, 12, 10, motion=motion))
    trip = program.recent_travel()
    assert trip["dimension"] == dim
    assert "6 steps" in trip["text"] and "60s" in trip["text"]
    assert "150 blocks, net 0" in trip["text"] and trip["moved_back"]
    assert "swim ashore" in trip["text"] and "move_to arrived" in trip["text"]
    assert "stuck" not in trip["text"] and "failed" not in trip["text"]
    assert program.summary()["travel"] == trip["text"]
    assert not body_program.ProgramRun("another", "", "go on").recent_travel()
    assert body_program.step_motion({}, after) is None
    assert body_program.step_motion(before, dict(after, dimension="minecraft:the_nether")) is None
    assert body_program.step_motion(before, dict(after, stale=True)) is None
    program.steps.append(body_program.StepRecord("move_to", True, "arrived", 13, 5))
    assert not program.recent_travel()


def test_previous_travel_reaches_the_live_question_only_for_its_own_world_and_call():
    loop = make_loop()
    dim = "minecraft:overworld"
    cue = "6 steps, 60s. Horizontal offsets total 150 blocks, net 0."
    ctx = dict(goal="go south", intent="cross the river", is_agent_call=True,
               recent_travel={"text": cue, "dimension": dim})

    def question(call_context, **update):
        facts = dict(dimension=dim, position=[656, 63, 989], health=20, food=20, agent_waiting=True)
        facts.update(update)
        req = loop._question("c", SimpleNamespace(name="move_to"), {"xz": [650, 1018]},
                             {"facts": facts}, idle_s=0, purpose="running_frame", supervision_context=call_context)
        return req["state"], req["questions"]["act"]

    state, act = question(ctx)
    assert cue in state["work"] and "net progress" in act["instructions"]
    assert "keeps running" in act["criteria"]["call_agent"]
    assert set(act["criteria"]) == {"continue", "call_agent"}
    for changed in ({"dimension": "minecraft:the_nether"}, {"missing": True}, {"stale": True}):
        assert cue not in str(question(ctx, **changed))
    from tests.unit import _exposure_facts as ex
    hostile = {"id": "z", "name": "Zombie", "type": "zombie", "hostile": True, "in_sight": True,
               "dist": 3, "dist2": 9, "pos": [659, 63, 989]}
    situation = {**ex.facts(ex.cell([ex.source(id="z", earliest=1.0)], at=(656, 63, 989))),
                 "entities": [hostile]}
    assert "move_away" not in question(ctx, **situation)[1]["criteria"]
    fighting, tactics = question(ctx, health=5, **situation)
    assert "move_away" in tactics["criteria"] and cue not in str(fighting)
    assert "together" not in tactics["instructions"]
    plain, normal = question({"goal": "collect", "intent": "collect"})
    assert cue not in str(plain) and "keeps running" not in normal["criteria"]["call_agent"]
    # The fact survives a wake even if the Agent has already seen the status delta.
    wakes = []
    loop.runtime.post_wake = wakes.append
    record = {"call_id": "c", "supervision_context": ctx, "tool": "move_to"}
    loop._agent_call_called(record)
    loop._agent_call_called(record)
    assert len(wakes) == 1 and cue in wakes[0]["fact"]


def test_live_program_passes_same_measured_return_to_supervision_status_and_receipt(tmp_path):
    from minebot.app.phase1_runtime import _move_to_tool
    from tests.unit.test_body_program_manager import _program_runtime, _until

    async def run():
        runtime, delivered, _, _ = _program_runtime(tmp_path)
        runtime.registry.register(_move_to_tool(None))
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        contexts = []
        dimension = "minecraft:overworld"

        def state(z):
            return {"dimension": dimension, "pos": [30., 72., float(z)]}

        runtime.last_known_body_state = state(10)
        gate = asyncio.Event()

        async def move(tool, callback, arg, params, *args, **kwargs):
            contexts.append(kwargs["supervision_context"])
            if len(contexts) == 3:
                await gate.wait()
            # The Body stops a block short of each waypoint.
            runtime.last_known_body_state = state((39, 10, 39)[len(contexts) - 1])
            return {"success": True, "reason": "arrived"}

        runtime.run_tool = move
        try:
            receipt = manager.agent_program("move_to(xz=[30,40])\nmove_to(xz=[30,9])\nmove_to(xz=[30,40])",
                                            "compare two crossings", tool_call_id="survey")
            assert receipt["success"], receipt
            assert await _until(lambda: len(contexts) == 3)
            assert all("recent_travel" not in c for c in contexts[:2])
            cue = contexts[-1]["recent_travel"]
            assert cue["dimension"] == dimension and "58 blocks, net 0" in cue["text"]
            assert cue["text"] in str(manager.program_status())
            gate.set()
            assert await _until(lambda: any(row.get("kind") == "body_program" for row in delivered))
            assert "87 blocks, net 29" in str(delivered)
        finally:
            gate.set()
            await manager.close()

    asyncio.run(run())


def test_pause_receipt_exposes_current_holder_scope_and_actual_duration():
    from minebot.app.runner import _model_tool_payload
    loop = make_loop()
    manager = ReflexManager(loop.runtime)
    register_reflex_tools(loop.runtime.registry, manager)
    tool = loop.runtime.registry.get("pause_protection")
    current = {"choice": "move_away", "tool": "move_away"}
    loop.protection_episode = lambda: ((), current)

    def read(**params):
        return _model_tool_payload(tool.name, tool.callable(params), trace_ref="pause", projector=tool.projector)
    shown = read(seconds=60, reason="Finish this wall before another retreat.")
    assert shown["reason"] == "protection_paused"
    assert shown["summary"]["paused_s"] == 60
    assert shown["summary"]["protection_active"] and shown["summary"]["current_protection"] == current
    assert "next" in shown["summary"]["said"] and "Decision" in shown["summary"]["said"]
    failed = read(seconds=20, program_id="already-ended")
    assert failed["reason"] == "program_not_running" and failed["summary"]["program_id"] == "already-ended"
    resumed = read(seconds=0)
    assert resumed["reason"] == "protection_resumed" and resumed["summary"]["paused_s"] == 0


def test_travel_reports_only_observed_site_changes_in_this_run():
    program = body_program.ProgramRun("id", "", "restore the floor")
    for z in range(7):
        motion = body_program.StepMotion("overworld", (128, 181, z), (128, 181, z+1))
        edit = {"before": "oak_planks" if z else "dirt", "after": "air", "pos": [128, 181, z+1]}
        program.steps.append(body_program.StepRecord("move_to", True, "arrived", 3, 1,
            {"cleared_for_arrival": [edit]}, motion))
    text = program.recent_travel()["text"]
    assert "broke oak_planks ×6" in text and "dirt" not in text
    assert "move_to arrived" in text and "broke oak_planks ×6" in program.summary()["travel"]
    from dataclasses import replace
    program.steps[-1] = replace(program.steps[-1], detail={"footing_change": {"before": "air", "after": "cobblestone"}})
    assert "placed cobblestone underfoot ×1" in program.recent_travel()["text"]
    program.steps[-1] = replace(program.steps[-1], motion=body_program.StepMotion("nether", (128, 181, 6), (128, 181, 7)))
    assert not program.recent_travel()


def test_idle_return_preserves_distinct_shooter_lines_after_protection():
    from tests.unit.test_act_frame import _facts, _skeleton
    facts = _facts(hostiles=[_skeleton(id="a", in_sight=False, eye_to_body_clear=False),
                             _skeleton(id="b", pos=[8., 64., 0.], dist2=64., in_sight=False, eye_to_body_clear=True)],
                   escape={"to": [3, 64, 1], "eye_at_destination": {"a": False, "b": False}})
    result = {"success": True, "reason": "legs_walked", "metrics": {"moved_blocks": 3}}
    for pending in (False, True):
        facts["program_work"] = {"pending_intent": "build" if pending else ""}
        options = rq.after_default_options(original_call="", intent="", default_call="move_away()",
                                           facts=facts, result=result)
        frame = make_loop()._question("c", SimpleNamespace(name="move_away"), {}, {"facts": facts},
            idle_s=0, purpose="default_result_frame", supervision_context={"idle_protection": True},
            options=options, decision_context={"tool_result": result})["_frame"]
        stay = frame.request["questions"]["act"]["criteria"]["continue"]
        assert ("waiting program" if pending else "idle") in stay
        assert "a blocked line" in stay and "a clear line" in stay and "H1" in stay and "H2" in stay
        assert "Blocks stand between" not in stay
        assert act_frame.choice({"answers": {"act": {"choice": "continue"}}}, frame).choice == "stay"


def test_ridge_walk_hint_is_for_adjacent_travel_not_construction_or_oscillation():
    from dataclasses import replace
    program = body_program.ProgramRun("ridge", "", "return")
    points = [(94.5, 91 if z >= 92 else 92, z + .5) for z in range(93, 87, -1)]
    for a, b in zip(points, points[1:]):
        assert "travel_hint" not in program.summary()
        program.steps.append(body_program.StepRecord("move_to", True, "arrived", 12, 1,
            motion=body_program.StepMotion("nether", a, b), inventory_delta={}))
    assert "max_fall=1" in program.summary()["travel_hint"]
    last = program.steps[-1]
    for change in (dict(tool="place_block"), dict(detail={"footing_change": {"after": "stone"}}),
                   dict(motion=None), dict(inventory_delta={"cobblestone": -1}),
                   dict(motion=body_program.StepMotion("nether", points[-2], points[-3]))):
        program.steps[-1] = replace(last, **change)
        assert "travel_hint" not in program.summary()
