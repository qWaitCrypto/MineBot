"""Two ways to delegate the same non-combat work through the public tool registrations."""
import asyncio
from types import SimpleNamespace

import pytest

from minebot.app import act_frame, reflex_question as rq, wake_channel
from minebot.app.body_loop import BodyLoop
from minebot.app.life_profile import register_life_tools
from minebot.app.phase1_runtime import _craft_tool
from minebot.app.reflex_tools import ReflexManager, register_program_tool
from minebot.brain.composition import collect_resource_tool
from tests.unit.test_body_program_manager import _program_runtime, _until
from tests.unit.test_need_ledger import _facts

JOB = {
    "id": "handles", "intent": "Have four sticks for tool handles.",
    "measure": {"count": "stick", "target": 4}, "standing": False,
    "rules": [
        {"when": "A log would help, and none is carried", "then": "Gather wood",
         "call": {"tool": "collect_resource", "arguments": {"item": "logs", "count": 2}}},
        {"when": "Wood is available", "where": {"item": "logs", "at_least": 1},
         "then": "Use the wood to make four sticks",
         "call": {"tool": "craft_item", "arguments": {"item": "stick", "count": 4}}},
    ],
}


def setup(tmp_path, *, plan=True):
    runtime, events, calls, _ = _program_runtime(tmp_path)
    for tool in (collect_resource_tool(SimpleNamespace(budget=SimpleNamespace(max_wall_s=60))), _craft_tool(SimpleNamespace())):
        runtime.registry.register(tool)
    register_life_tools(runtime.registry, runtime.life_store)
    runtime.body_loop = loop = BodyLoop(runtime)
    loop.attach_life_store(runtime.life_store)
    runtime.agent_thinking = True
    if plan:
        update = runtime.registry.get("update_life_project").callable
        result = update({"project": JOB, "expected_revision": 0})
        assert result.success, result.metrics
    return loop, events, calls


def idle(loop, **bag):
    facts = loop._frame({"facts": {**_facts(**bag), "inventory_complete": True, "food": 20}})["facts"]
    options = loop._idle_options(facts)
    return facts, loop._idle_frame(facts, options)


def select(loop, facts, frame, key):
    answer = act_frame.choice({"answers": {"act": {"choice": key}}}, frame)
    return loop._live_rule_answer(answer, facts)


def test_measured_project_offers_calls_and_expires_without_global_rules(tmp_path):
    async def scenario():
        loop, events, calls = setup(tmp_path)
        facts, frame = idle(loop)
        choices = frame.request["questions"]["act"]["criteria"]
        assert "rule_job_handles_1" in choices and "rule_job_handles_2" not in choices
        assert "need_handles" not in choices and not rq.own_rules(facts)
        assert loop._opportunity_now(facts, loop._idle_options(facts), 1) is None
        assert not set(choices) & loop._held_options(facts, choices).keys() & {"rule_job_handles_1"}
        for key, bag, tool in [("rule_job_handles_1", {}, "collect_resource"),
                               ("rule_job_handles_2", {"oak_log": 1}, "craft_item")]:
            facts, frame = idle(loop, **bag)
            if bag:
                assert {"rule_job_handles_1", "rule_job_handles_2"} <= frame.request["questions"]["act"]["criteria"].keys()
            answer = select(loop, facts, frame, key)
            assert answer.branch == "q" and not answer.evidence
            assert loop._revalidate(answer, facts, {**facts, "inventory": {"stick": 4}}, {}) is None
            await loop._run_idle_action(answer, facts)
            assert calls[-1]["tool"] == tool
        for stock in (4, 0):
            facts, frame = idle(loop, stick=stock)
            assert not rq.project_calls(facts) and not rq.own_rules(facts)
        assert len(calls) == 2
    asyncio.run(scenario())


def test_retiring_during_scoring_revokes_even_the_unchanged_call(tmp_path):
    loop, _, _ = setup(tmp_path)
    facts, frame = idle(loop, oak_log=1)
    answer = select(loop, facts, frame, "rule_job_handles_2")
    assert answer.source_rule
    loop.runtime.life_store.update_project("retire", {"id": "handles"}, expected_revision=1, reason="new task")
    assert loop._live_rule_answer(answer, facts) == rq.UNKNOWN


def test_program_runs_same_calls_in_sequence_without_permission_questions(tmp_path):
    async def scenario():
        loop, events, calls = setup(tmp_path, plan=False)
        runtime = loop.runtime
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        register_program_tool(runtime.registry, manager)
        code = "collect_resource(item='logs',count=2)\ncraft_item(item='stick',count=4)"
        receipt = manager.agent_program(code, JOB["intent"])
        assert receipt["success"]
        assert await _until(lambda: events)
        assert [entry["tool"] for entry in calls] == ["collect_resource", "craft_item"]
        assert not [event for event in runtime.trace.events if event[0] == "call_supervision_request"]
    asyncio.run(scenario())


def test_exploration_can_finish_on_position_or_sighting_without_inventory(tmp_path):
    from minebot.app.phase1_runtime import _move_to_tool

    loop, _, _ = setup(tmp_path, plan=False)
    registry = loop.runtime.registry
    registry.register(_move_to_tool(SimpleNamespace()))
    job = {"id": "scout", "intent": "Find a sheep in sight or reach the east ridge",
           "measure": {"holds": {"any": [{"entities": "sheep", "in_sight": True, "within": 16},
                                         {"x": {"at_least": 20}}]}},
           "rules": [{"when": "the way is open", "then": "go east",
                      "call": {"tool": "move_to", "arguments": {"pos": [21, 64, 0]}}}]}
    result = registry.get("update_life_project").callable({"project": job, "expected_revision": 0})
    assert result.success, result.metrics
    facts, frame = idle(loop)
    answer = select(loop, facts, frame, "rule_job_scout_1")
    assert answer.source_rule and answer.source_rule["project"] == "scout"
    assert not rq.project_calls(dict(facts, position=[21, 64, 0]))
    assert not rq.project_calls(dict(facts, nearby_entities=[dict(type="sheep", in_sight=True, dist=8)]))
    assert not rq.project_calls(dict(facts, scope_blocked={"scout": True}))
    assert not rq.project_calls(dict(facts, held_by_death={"items": ["scout"]}))


def test_old_rules_and_rules_inside_a_program_never_gain_idle_authority(tmp_path):
    from minebot.app.life_profile import normalize_project
    old = normalize_project(JOB, {})
    assert not rq.project_calls({"life_profile": {"projects": [old]}})
    loop, _, _ = setup(tmp_path, plan=False)
    project = dict(JOB, program={"code": "craft_item(item='stick',count=4)"})
    result = loop.runtime.registry.get("update_life_project").callable({"project": project, "expected_revision": 0})
    assert result.success, result.metrics
    facts, frame = idle(loop)
    assert not rq.project_calls(facts) and "need_handles" in loop._idle_options(facts)


def test_largest_authorized_plan_adds_methods_once_without_multiplying_combat_choices(tmp_path):
    from minebot.app.life_profile import MAX_OPEN_NEEDS, MAX_PROJECTS, MAX_RULES
    from tests.unit.test_act_frame import _facts as combat

    loop, _, _ = setup(tmp_path, plan=False)
    store = loop.runtime.life_store
    for index in range(MAX_OPEN_NEEDS):
        calls = [{**JOB["rules"][0], "call": {"tool": "collect_resource",
                                              "arguments": {"item": "logs", "count": n + 1}}}
                 for n in range(MAX_RULES)]
        store.update_project("upsert", dict(JOB, id=f"job-{index}", rules=calls),
                             expected_revision=index, reason="authorized batches")
    profile = store.profile()
    profile["projects"].extend(dict(id=f"default-{i}", owner="body", status="active", intent="gather",
                                    program={"code": "collect_resource(item='logs', count=1)"})
                               for i in range(MAX_PROJECTS - MAX_OPEN_NEEDS))
    facts = combat(life_profile=profile, inventory_complete=True)
    frame = loop._idle_frame(facts, loop._idle_options(facts))
    options = frame.request["questions"]["act"]["criteria"]
    assert sum(k.startswith(rq.PROJECT_CALL) for k in options) == MAX_OPEN_NEEDS * MAX_RULES
    assert "melee_H2" in options and "shoot_H1" in options and "move_away" in options
    assert len(options) <= 255


def test_project_measure_outlives_the_method_and_obsolete_answers(tmp_path):
    async def scenario():
        loop, _, calls = setup(tmp_path)
        runtime = loop.runtime
        original = runtime.run_tool
        contexts = []

        async def run(tool, *args, **kwargs):
            contexts.append(kwargs["supervision_context"])
            bag = {"oak_log": 1} if tool.name == "collect_resource" else {"stick": 4}
            runtime.last_known_body_state.update(**_facts(**bag), inventory_complete=True)
            return await original(tool, *args, **kwargs)

        runtime.run_tool = run
        facts, frame = idle(loop)
        answer = select(loop, facts, frame, "rule_job_handles_1")
        assert loop._revalidate(answer, facts, {**facts, "inventory": {"oak_log": 1}}, {}) is None
        assert loop._revalidate(answer, facts, facts, {}) is not None
        await loop._run_idle_action(answer, facts)
        assert contexts[0]["goal"] == JOB["intent"] and contexts[0]["intent"] == "Gather wood"
        assert "collect_resource" in contexts[0]["reflex_action_text"]
        running = loop._question("collect", runtime.registry.get("collect_resource"), answer.source_rule["call"]["arguments"],
                                 {"facts": facts, "state": "running"}, idle_s=1, purpose="running_frame",
                                 supervision_context=contexts[0], options={"keep_going": "Continue", "call_agent": "Stop"})
        assert JOB["intent"] in running["state"]["agent"]
        assert running["state"]["method"]["intent"] == "Gather wood"
        assert "4 short" in running["state"]["method"]["progress"]
        assert "collect_resource" in running["questions"]["act"]["criteria"]["continue"]
        first, = runtime.work_records.pending_changes()[0]
        assert first.parent_goal_id == "handles" and first.goal.expression == JOB["intent"]
        assert first.method_key == answer.choice and first.execution.step == "collect_resource"
        assert first.execution_result == "completed" and first.result == "not_completed"
        assert first.verdict == "false" and first.deciding_facts["gap"] == 4
        assert "1 oak_log" in str(runtime.life_store.tries("handles"))
        loop._idle_sequence += 1
        facts, frame = idle(loop, oak_log=1)
        assert "1 oak_log" in str(frame.request)
        await loop._run_idle_action(select(loop, facts, frame, "rule_job_handles_2"), facts)
        last = runtime.work_records.pending_changes()[0][-1]
        assert last.goal == first.goal and last.execution.step == "craft_item"
        assert last.result == "completed" and last.verdict == "proven"
        assert last.deciding_facts["gap"] == 0 and last.proof
        assert runtime.life_store.need_marks("handles")["closed_at"]
        assert not rq.project_calls(idle(loop)[0])
        assert len(calls) == 2

    asyncio.run(scenario())


def test_protection_success_and_old_samples_cannot_prove_project_completion(tmp_path):
    async def scenario():
        loop, _, _ = setup(tmp_path)
        runtime = loop.runtime
        facts, frame = idle(loop)
        answer = select(loop, facts, frame, "rule_job_handles_1")
        runtime.last_known_body_state.update(**_facts(stick=4), sampled_at_ms=1, inventory_complete=True)

        async def redirect(*args, **kwargs):
            loop._protective_verdict = "call_agent"
            return (rq.FrameChoice("move_away", "p", bound_act=("move_away", {})),
                    {"success": True, "reason": "escaped"}, "other-call")

        channel = runtime.wake_channel = wake_channel.WakeChannel()
        runtime.post_wake = channel.post
        loop._execute_protection = redirect
        await loop._run_idle_action(answer, facts)
        end, = runtime.work_records.pending_changes()[0]
        assert end.execution.step == "collect_resource" and end.execution_result == "not_completed"
        assert end.verdict == "unprovable" and end.result == "not_completed"
        assert end.deciding_facts["reason"] == "interrupted_by_protection"
        assert not runtime.life_store.need_marks("handles").get("closed_at")
        assert "escaped" not in str(runtime.life_store.tries("handles"))
        assert "gap" not in end.deciding_facts
        assert channel.method_reviews() == {"handles": 1}
        wake = str(channel.unread())
        assert "progress unknown" in wake and "collect_resource" in wake and "move_away" in wake
        assert not rq.project_calls(idle(loop)[0])
        channel.take_events()
        assert not rq.project_calls(idle(loop)[0])
        channel.turn_ended()
        assert rq.project_calls(idle(loop)[0])

    asyncio.run(scenario())


def test_carried_inputs_and_requested_outputs_share_inventory_semantics():
    empty = {"inventory": {}, "inventory_complete": True}
    args = {"item": "stick"}
    for tool in ("craft_item", "collect_resource"):
        assert rq.bind_rule_arguments(args, empty, tool=tool) == args
    for tool in ("use_item", "discard_item", "equip_item"):
        assert rq.bind_rule_arguments(args, empty, tool=tool) is None
        assert rq.bind_rule_arguments(args, dict(empty, inventory_complete=False), tool=tool) == args
    effect = rq.work_effects(dict(empty, inventory={"minecraft:oak_log": 1}), {"item": "logs"})
    assert "logs 1" in effect


def test_late_result_keeps_old_goal_without_closing_rewritten_project(tmp_path):
    async def scenario():
        loop, _, _ = setup(tmp_path)
        runtime = loop.runtime
        facts, frame = idle(loop)
        answer = select(loop, facts, frame, "rule_job_handles_1")
        original = runtime.run_tool

        async def replace_job(*args, **kwargs):
            runtime.life_store.update_project("upsert", {**JOB, "intent": "Have eight sticks.",
                                              "measure": {"count": "stick", "target": 8}},
                                              expected_revision=1, reason="expanded project")
            runtime.last_known_body_state.update(**_facts(stick=4), inventory_complete=True)
            return await original(*args, **kwargs)

        runtime.run_tool = replace_job
        await loop._run_idle_action(answer, facts)
        end, = runtime.work_records.pending_changes()[0]
        assert end.goal.expression == JOB["intent"] and end.verdict == "proven"
        assert not runtime.life_store.tries("handles")
        assert not runtime.life_store.need_marks("handles").get("closed_at")
        assert rq.project_calls(idle(loop, stick=4)[0])

    asyncio.run(scenario())


def test_takeover_preserves_fresh_stock_without_crediting_pickups_to_the_interrupted_method(tmp_path):
    async def scenario():
        loop, _, _ = setup(tmp_path)
        runtime = loop.runtime
        facts, frame = idle(loop)
        answer = select(loop, facts, frame, "rule_job_handles_1")

        async def redirect(*args, **kwargs):
            runtime.last_known_body_state.update(**_facts(stick=2), inventory_complete=True)
            return (rq.FrameChoice("move_away", "p", bound_act=("move_away", {})),
                    {"success": True, "reason": "escaped"}, "protective-call")

        loop._execute_protection = redirect
        await loop._run_idle_action(answer, facts)
        end, = runtime.work_records.pending_changes()[0]
        assert end.deciding_facts["have"] == 2 and end.deciding_facts["gap"] == 2
        assert end.execution_result == "not_completed" and end.verdict == "false"
        attempt, = runtime.life_store.tries("handles")
        assert "collect_resource" in attempt["way"] and "brought" not in attempt["fact"]
        assert "2 stick of 4" in str(idle(loop, stick=2)[1].request)

    asyncio.run(scenario())


@pytest.mark.parametrize("change", ["unchanged", "done", "missing", "retired", "rewritten", "changed_after_end", "new_method"])
def test_project_method_prepared_during_another_job_is_bound_only_on_fresh_handoff(tmp_path, change):
    from minebot.app.decision_client import DecisionAnswer
    from tests.unit.test_body_program_manager import _events
    from tests.unit.test_successor_prepared import _wait

    async def scenario():
        loop, _, calls = setup(tmp_path)
        runtime = loop.runtime
        runtime.last_known_body_state.update(**_facts(oak_log=1), inventory_complete=True, nearby_entities=[])
        loop._mount_floor = lambda _: False
        job = {"id": "arrive", "intent": "Reach the path", "status": "active",
               "measure": {"holds": {"x": {"at_least": 2}}}, "program": {"code": "step(1)"}}
        runtime.life_store.update_project("upsert", job, expected_revision=1, reason="test")
        gate = asyncio.Event()
        original = runtime.run_tool
        order = []
        key = "rule_job_handles_1" if change == "new_method" else "rule_job_handles_2"
        if change == "new_method":
            runtime.last_known_body_state["inventory"] = {}

        async def run(tool, *args, **kw):
            order.append(tool.name)
            if tool.name == "step":
                await gate.wait()
            elif tool.name == "craft_item":
                runtime.last_known_body_state["inventory"] = {"stick": 4}
            return await original(tool, *args, **kw)

        async def ask(request, *, successor=False, **kwargs):
            if successor:
                choices = request["questions"]["q"]["criteria"]
                assert {key, "rule_job_handles_1", "stay"} <= choices.keys()
                assert JOB["intent"].rstrip(".") in str(request["state"])
                order.append("prepare")
                return DecisionAnswer(key, {"answers": {"q": {"choice": key}}}, 0, 1)
            order.append("idle")
            return DecisionAnswer("continue", {"answers": {"act": {"choice": "continue"}}}, 0, 2)

        def retire_or_edit(retire):
            runtime.life_store.update_project("retire" if retire else "upsert",
                                              {"id": "handles"} if retire else JOB,
                                              expected_revision=2, reason="change authority")

        runtime.run_tool = run
        loop._client = runtime.decision_client = SimpleNamespace(ask=ask)
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        try:
            assert manager.start_project(job)
            await _wait(lambda: "step" in order)
            await loop.start()
            await _wait(lambda: runtime.work_records.current and runtime.work_records.current.continuation.approved)
            current = runtime.work_records.current
            assert current.continuation.next_id == key and order == ["step", "prepare"]
            if change in ("retired", "rewritten"):
                retire_or_edit(change == "retired")
            elif change == "changed_after_end":
                offer = loop.offer_prepared_method

                def replace(end):
                    offer(end)
                    retire_or_edit(False)

                loop.offer_prepared_method = replace
            elif change == "new_method":
                runtime.last_known_body_state["inventory"] = {"oak_log": 1}
            elif change == "done":
                runtime.last_known_body_state["inventory"] = {"stick": 4}
            elif change == "missing":
                runtime.last_known_body_state.pop("inventory")
                runtime.last_known_body_state["inventory_complete"] = False
            runtime.last_known_body_state["position"] = [2, 64, 0]
            gate.set()
            await _wait(lambda: runtime.work_records.terminal(current.id))
            assert runtime.work_records.terminal(current.id).result == "completed"
            await _wait(lambda: "idle" in order or "craft_item" in order)
            if change == "unchanged":
                assert order[:3] == ["step", "prepare", "craft_item"]
                assert len(_events(runtime, "decision_successor_rechecked")) == 1
                await _wait(lambda: runtime.life_store.need_marks("handles").get("closed_at"))
                assert [row["tool"] for row in calls] == ["step", "craft_item"]
            else:
                assert "idle" in order and [row["tool"] for row in calls] == ["step"]
                assert not _events(runtime, "decision_successor_rechecked")
        finally:
            gate.set()
            await loop.stop()
            await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("resume", [False, True])
def test_a_project_method_can_prepare_a_program_or_the_exact_paused_record(tmp_path, resume):
    from minebot.app.decision_client import DecisionAnswer
    from minebot.app.work_record import Execution, GoalCondition, InterruptionCause
    from tests.unit.test_successor_prepared import STONE, _wait

    async def scenario():
        loop, _, calls = setup(tmp_path)
        runtime = loop.runtime
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        runtime.last_known_body_state.update(**_facts(oak_log=1), inventory_complete=True, nearby_entities=[])
        if not resume:
            runtime.life_store.update_project("upsert", STONE, expected_revision=1, reason="next job")
        records = runtime.work_records
        paused = records.start("paused", GoalCondition("survey"), "decision_item", "ready", execution=Execution("step"))
        records.interrupt("paused", "new job", InterruptionCause.AGENT_PROGRAM_ARRIVAL)
        resumes = []
        manager._continue_work = lambda *args: resumes.append(args)
        original = runtime.run_tool
        choice = f"resume_{paused.id}" if resume else "need_stone"

        previews = []

        async def ask(request, *, successor=False, **kwargs):
            if not successor:
                key = "rule_job_handles_2" if not previews else "continue"
                return DecisionAnswer(key, {"answers": {"act": {"choice": key}}}, 0, 0)
            options = request["questions"]["q"]["criteria"]
            previews.append(options)
            assert {f"resume_{paused.id}", choice, "stay"} <= options.keys()
            assert not any(k.startswith(rq.PROJECT_CALL) for k in options)
            return DecisionAnswer(choice, {"answers": {"q": {"choice": choice}}}, 0, 1)

        async def run(tool, *args, **kwargs):
            if tool.name == "craft_item":
                await _wait(lambda: records.current and records.current.continuation.approved)
                runtime.last_known_body_state["inventory"] = {"stick": 4}
            return await original(tool, *args, **kwargs)

        runtime.run_tool = run
        loop._client = SimpleNamespace(ask=ask)
        loop._mount_floor = lambda _: False
        try:
            await loop.start()
            if resume:
                await _wait(lambda: resumes)
                assert len(resumes) == 1 and resumes[0][0] == paused.id
                assert records.terminal(resumes[0][1]).verdict == "proven"
                assert len(calls) == 1
            else:
                await _wait(lambda: len(calls) >= 2)
                assert [row["tool"] for row in calls] == ["craft_item", "step"]
            assert len(previews) == 1
        finally:
            await loop.stop()
            await manager.close()

    asyncio.run(scenario())
