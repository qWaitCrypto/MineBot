"""A decision to repeat a method must be informed by how it ended."""

import pytest

from minebot.app import act_frame, ledger, reflex_question as rq, wake_channel
from minebot.app.decision_client import settle_single_options
from minebot.app.life_profile import LifeStore
from tests.unit.test_continuity import make_loop
from tests.unit.test_need_ledger import SCOPE, _facts, _need


def setup_search(tmp_path):
    loop = make_loop()
    loop.runtime.agent_thinking = True
    store = loop._life_store = loop.runtime.life_store = LifeStore(tmp_path, SCOPE)
    channel = loop.runtime.wake_channel = wake_channel.WakeChannel()
    loop.runtime.post_wake = channel.post
    project = _need(
        "rods",
        intent="6 rods for eyes",
        measure={"count": "blaze_rod", "target": 6},
        when="Explore until the fortress is located, then inspect it.",
        why="private notes",
        standing=True,
        program={"code": "report('private code')"},
    )
    store.update_project("upsert", project, expected_revision=0, reason="expedition")
    return loop, store, channel


def read(loop, **changes):
    facts = loop._frame({"facts": {**_facts(blaze_rod=0), "food": 20, **changes}})["facts"]
    frame = loop._idle_frame(facts, loop._idle_options(facts))
    return facts, frame


def found():
    return dict(
        outcome="blocked",
        reason="goal_does_not_hold",
        execution_result="completed",
        goal_result="not_completed",
        goal_verdict="false",
        goal_facts=dict(have=0, gap=6, target=6),
        inventory_change={"basalt": 62},
        program=dict(
            counts={"steps": 10},
            reports=[
                {"line": 49, "said": "leg 5 bricks=6"},
                {"line": 51, "said": "FOUND nether_bricks at -387,61,48 " + "x" * 500},
                {"line": 53, "said": "done legs=5"},
            ],
        ),
    )


def decision(frame, work, act="continue"):
    if work and act == "continue" and "q" not in frame.request["questions"]:
        act = work
    return act_frame.choice({"answers": {"act": {"choice": act}, "q": {"choice": work}}}, frame)


def test_conditional_first_offer_can_start_or_wait_and_a_discovery_can_be_handed_back(tmp_path):
    loop, store, channel = setup_search(tmp_path)
    facts, first = read(loop)
    assert settle_single_options(first.request)[1] is not None
    assert decision(first, "need_rods").choice == "need_rods"
    assert decision(first, "stay").choice == "stay"
    assert decision(first, "review_rods") == rq.UNKNOWN
    store.record_project_result("rods", found())
    facts, frame = read(loop, position=[-325, 110, -4])
    _, request = settle_single_options(frame.request)
    assert request and "q" in request["questions"]
    assert "FOUND nether_bricks at -387,61,48" in str(request)
    assert "private" not in str(request) and "x" * 200 not in str(request)
    assert decision(frame, "need_rods").choice == "need_rods"
    answer = decision(frame, "review_rods")
    assert answer.choice == "review_rods"
    loop._return_method("rods", facts)
    assert channel.unanswered(wake_channel.DECISION_CALLED) == {"rods"}
    facts, frame = read(loop, position=[-327, 110, -4])
    assert facts["needs"][0]["state"]["gap"] == 6
    assert "need_rods" not in loop._idle_options(facts)
    assert "FOUND" in channel.take_events()
    assert "need_rods" not in loop._idle_options(read(loop)[0])
    channel.turn_ended()
    assert "need_rods" in loop._idle_options(read(loop)[0])


def test_rewrite_during_review_frees_new_method_only(tmp_path):
    loop, store, channel = setup_search(tmp_path)
    store.record_project_result("rods", found())
    facts, _ = read(loop)
    loop._return_method("rods", facts)
    store.update_project(
        "upsert",
        {"id": "rods", "program": {"code": "report('inspect')"}},
        expected_revision=1,
        reason="change method",
    )
    now, frame = read(loop)
    assert "need_rods" in loop._idle_options(now)
    assert "FOUND" not in str(frame.request)
    assert "review_rods" not in str(frame.request)
    assert not loop._method_current("rods", facts)
    assert loop._method_current("rods", now)


def test_other_work_and_protection_still_possible(tmp_path):
    loop, store, channel = setup_search(tmp_path)
    store.record_project_result("rods", found())
    store.update_project("upsert", _need("stone"), expected_revision=1, reason="supplies")
    facts, frame = read(loop, inventory={"cooked_beef": 2}, food=11)
    assert decision(frame, "review_rods", act="eat").choice == "eat"
    assert decision(frame, "review_stone") == rq.UNKNOWN
    assert decision(frame, "need_stone").choice == "need_stone"
    loop._return_method("rods", facts)
    remaining = loop._idle_options(read(loop)[0])
    assert "need_rods" not in remaining and "need_stone" in remaining
    assert not ledger.workable(read(loop, inventory={"blaze_rod": 6})[0]["needs"][0])


@pytest.mark.parametrize("reason", ["TypeError: object of type 'int' has no len()", "no_route"])
def test_failed_program_has_a_real_choice_even_without_reports(tmp_path, reason):
    loop, store, _ = setup_search(tmp_path)
    store.record_project_result("rods", dict(outcome="blocked", execution_result="failed", reason=reason))
    _, frame = read(loop)
    assert "review_rods" in str(frame.request) and reason in str(frame.request)


@pytest.mark.parametrize("origin", ["ladder", "agent", "read"])
def test_explicit_method_end_preserves_the_need_until_rewritten(tmp_path, origin):
    import asyncio
    from minebot.app.reflex_tools import ReflexManager
    from tests.unit.test_body_program_manager import _events, _program_runtime, _until

    async def scenario():
        runtime, _, calls, _ = _program_runtime(tmp_path)
        runtime.wake_channel = wake_channel.WakeChannel()
        runtime.post_wake = runtime.wake_channel.post
        store = runtime.life_store
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        code = "def finish():\n    handoff('signal reached the lamp')\nstep(1)\nfinish()\nstep(2)"
        project = _need(
            "circuit",
            measure={"count": "redstone", "target": 5},
            program={"code": code},
        )
        store.update_project("upsert", project, expected_revision=0, reason="wire circuit")
        try:
            if origin == "ladder":
                assert manager.start_project(project)
            else:
                if origin == "read":
                    code = "handoff('signal reached the lamp')"
                assert manager.agent_program(code, "test lamp", need="circuit")["success"]
            assert await _until(lambda: _events(runtime, "method_handoff"))
            assert [call["x"] for call in calls] == ([] if origin == "read" else [1])
            assert manager.start_project(project) is None
            assert "signal reached the lamp" in runtime.wake_channel.take_events()
            runtime.wake_channel.turn_ended()
            assert manager.start_project(project) is None
            store.flush()
            restored = LifeStore(tmp_path, store.scope)
            assert restored.need_marks("circuit")["method_handoff"] == "signal reached the lamp"
            facts = dict(
                _facts(redstone=1),
                life_profile=restored.profile(),
                ladder_need_marks={"circuit": restored.need_marks("circuit")},
            )
            [need] = ledger.needs_view(facts)
            assert not ledger.workable(need)
            assert need["state"]["gap"] == 4
            assert "signal reached" in need["state"]["not_workable_because"]
            store.update_project(
                "upsert",
                {"id": "circuit", "program": {"code": "step(3)"}},
                expected_revision=store.read()["revision"],
                reason="test next state",
            )
            assert manager.start_project(store.profile()["projects"][0])
            assert await _until(lambda: calls and calls[-1]["x"] == 3)
        finally:
            await manager.close()

    asyncio.run(scenario())


def test_late_handoff_cannot_stop_a_different_method_with_the_same_id(tmp_path):
    _, store, _ = setup_search(tmp_path)
    revision = store.need_marks("rods")["revision"]
    store.update_project(
        "upsert",
        {"id": "rods", "program": {"code": "step(2)"}},
        expected_revision=1,
        reason="inspect new site",
    )
    assert not store.handoff_method("rods", revision, "old result")
    assert "method_handoff" not in store.need_marks("rods")


def test_real_idle_dispatch_hands_back_without_falling_through_to_first_job(tmp_path):
    import asyncio
    from minebot.app.body_loop import BodyLoop
    from minebot.app.decision_client import DecisionAnswer
    from tests.unit.test_body_loop import _runtime
    from tests.unit.test_body_program_manager import _until

    async def scenario():
        runtime, trace, model = _runtime()
        channel = runtime.wake_channel = wake_channel.WakeChannel()
        runtime.post_wake = channel.post
        runtime.agent_thinking = True
        _, store, _ = setup_search(tmp_path)
        store.record_project_result("rods", found())
        loop = BodyLoop(runtime)
        loop.attach_life_store(store)
        loop.floor_items = ()
        attempts = []
        loop._start_project = lambda project_id, facts: attempts.append(project_id)

        async def ask(request, **kwargs):
            model.requests.append(request)
            answer = {"act": {"choice": "continue"}, "q": {"choice": "review_rods"}}
            return DecisionAnswer("review_rods", {"answers": answer}, 0.01, 1)

        model.ask = ask
        try:
            await loop.start()
            assert await _until(lambda: channel.method_reviews())
            assert not attempts
            assert channel.method_reviews() == {"rods": 1}
            assert any(e.get("choice") == "review_rods" for e in trace.events)
        finally:
            await loop.stop()

    asyncio.run(scenario())


def test_explicit_handoff_ends_dependent_queue_even_after_successful_step(tmp_path):
    import asyncio
    from minebot.app.reflex_tools import ReflexManager
    from tests.unit.test_body_program_manager import _events, _program_runtime, _until

    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates=gates)
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        try:
            assert manager.agent_program("step(1)\nhandoff('different site')", "check site")["success"]
            assert await _until(lambda: calls)
            assert manager.agent_program("step(2)", "extend here")["success"]
            gates[1].set()
            assert await _until(lambda: _events(runtime, "body_program_finished"))
            assert [c["x"] for c in calls] == [1]
            assert any(f.get("dropped_programs") for f in facts)
        finally:
            gates[1].set()
            await manager.close()

    asyncio.run(scenario())


def test_final_read_and_earlier_miss_are_distinct():
    from types import SimpleNamespace

    survey = ledger.Survey()

    def result(ok):
        return SimpleNamespace(
            ok=ok,
            reason="found" if ok else "not_seen",
            got={"complete": True},
            truncated=False,
            compact=lambda: {"ok": ok},
        )

    survey.observe("search_for_block", {}, result(False), read=True)
    survey.observe("search_for_block", {}, result(True), read=True)
    detail = survey.fact({}, {"count": "brick"}, {"have": 1, "target": 4, "gap": 3})
    assert detail["failure"] == "not_seen" and not detail["complete"]
    assert "Final read: search_for_block succeeded" in ledger.survey_words({**detail, "attempt": 1})
    survey.observe("move_to", {}, result(True))
    assert survey.last_read is None


def test_again_after_replenishment_is_a_new_batch_not_a_failed_method(tmp_path):
    loop, store, _ = setup_search(tmp_path)
    store.record_project_result(
        "rods", dict(found(), outcome="completed", goal_result="completed", goal_verdict="proven")
    )
    inventory = {"blaze_rod": 6}
    assert not ledger.workable(read(loop, inventory=inventory)[0]["needs"][0])
    facts, frame = read(loop, inventory={"blaze_rod": 2})
    assert "need_rods" in loop._idle_options(facts)
    assert "review_rods" not in str(frame.request)


def test_only_an_explicit_program_can_restart_a_handed_back_method(tmp_path):
    from minebot.app.life_profile import LifeProfileError

    _, store, _ = setup_search(tmp_path)
    # A late inventory annotation, the observation and a malformed
    # installation program must not cause a second site survey.
    first = store.need_marks("rods")["method_revision"]
    store.update_project("upsert", {"id": "rods", "note": "ready"}, expected_revision=1, reason="annotate")
    assert store.handoff_method("rods", first, "site confirmed")
    with pytest.raises(LifeProfileError, match=r"project\.program"):
        store.update_project(
            "upsert", {"id": "rods", "code": "step(4)"}, expected_revision=2, reason="change method"
        )
    store.update_project("upsert", {"id": "rods", "why": "expedition"}, expected_revision=2, reason="note")
    store.flush()
    restored = LifeStore(tmp_path, store.scope)
    assert restored.need_marks("rods")["method_handoff"] == "site confirmed"
    assert restored.need_marks("rods")["revision"] == 3
    assert restored.need_marks("rods")["method_revision"] == first
    restored.update_project(
        "upsert", {"id": "rods", "program": {"code": "step(4)"}}, expected_revision=3, reason="new method"
    )
    assert "method_handoff" not in restored.need_marks("rods")
    assert restored.need_marks("rods")["method_revision"] == 4
    assert not restored.handoff_method("rods", first, "obsolete")


@pytest.mark.parametrize("route", ["sdk", "responses"])
def test_handoff_during_planning_reaches_the_model_before_an_old_takeover(tmp_path, route):
    """Issuing the survey again crossed its actual hand-back."""
    import asyncio
    from minebot.app.reflex_tools import ReflexManager
    from minebot.app.runtime_trace import program_origin
    from tests.unit.test_body_program_manager import _events, _program_runtime, _until

    async def scenario():
        runtime, _, calls, _ = _program_runtime(tmp_path, route=route)
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        store = runtime.life_store
        project = _need("lamp", measure={"count": "redstone", "target": 1},
                        program={"code": "step(1)\nhandoff('verified the site')"})
        store.update_project("upsert", project, expected_revision=store.read()["revision"], reason="test site")
        store.update_project("upsert", _need("barn", program={"code": "step(3)"}),
                             expected_revision=store.read()["revision"], reason="independent job")

        def send(origin, code, **kw):
            token = program_origin.set(origin)
            try:
                return manager.agent_program(code, "work", **kw)
            finally:
                program_origin.reset(token)

        try:
            await runtime._read_live_body()
            old = runtime._turn_trace.origin("planning")
            assert manager.start_project(project)
            assert await _until(lambda: _events(runtime, "method_handoff"))
            await runtime._read_live_body()
            fresh = runtime._turn_trace.origin("fresh")
            for kwargs in ({"replace": True}, {"need": "lamp"}):
                result = send(old, "step(1)", **kwargs)
                assert result["reason"] == "method_handed_back"
                assert "verified the site" in result["nextSuggestion"]
            assert send(old, "print(1)")["success"]
            assert send(old, "step(3)", need="barn")["success"]
            assert send(fresh, "step(2)", need="lamp")["success"]
            assert await _until(lambda: len(calls) >= 3)
            assert [call["x"] for call in calls] == [1, 3, 2]
        finally:
            await manager.close()
            await runtime.body_loop.stop()
            await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("have,reason", [(0, None), (1, "method_handed_back")])
def test_late_install_after_a_ladder_method_requires_proof_to_supersede_it(tmp_path, have, reason):
    """A program was still being drafted when the lamp came on."""
    import asyncio
    import time
    from minebot.app.reflex_tools import ReflexManager
    from minebot.app.runtime_trace import program_origin
    from tests.unit.test_body_program_manager import _events, _program_runtime, _until

    async def scenario():
        gate = asyncio.Event()
        runtime, _, calls, _ = _program_runtime(tmp_path, gates={1: gate})
        runtime.last_known_body_state.update(inventory_counts={"coal": 0}, inventory_complete=True)
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        project = _need("fuel", measure={"count": "coal", "target": 1}, program={"code": "step(1)"})
        runtime.life_store.update_project("upsert", project, expected_revision=0, reason="fuel")
        token = program_origin.set({"tool_call_id": "old", "context_at": time.monotonic()})
        try:
            assert manager.start_project(project)
            assert await _until(lambda: calls)
            runtime.last_known_body_state.update(inventory_counts={"coal": have})
            gate.set()
            assert await _until(lambda: _events(runtime, "body_program_finished"))
            [row] = _events(runtime, "life_project_finished")
            assert row["goal_verdict"] == ("proven" if have else "false")
            result = manager.agent_program("step(2)", "collect fuel", need="fuel")
            if reason:
                assert result["reason"] == reason
                assert "objective was met" in result["nextSuggestion"]
                assert [call["x"] for call in calls] == [1]
            else:
                assert result["success"]
                assert await _until(lambda: len(calls) == 2)
        finally:
            program_origin.reset(token)
            await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("route", ["sdk", "responses"])
def test_a_proven_kill_reaches_an_old_unbound_program_only_when_the_encounter_is_over(tmp_path, route):
    """The old shelter order arrived after the last threat was killed."""
    import asyncio
    from minebot.app.reflex_tools import ReflexManager
    from minebot.app.runtime_trace import program_origin
    from tests.unit.test_body_program_manager import _program_runtime, _until

    async def scenario():
        runtime, _, calls, _ = _program_runtime(tmp_path, route=route)
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        controller = runtime.body_loop.encounter_controller
        skeleton = {"id": "s", "type": "skeleton", "health": 14, "hostile": True, "pos": [-3, 100, 1]}
        entities = [skeleton]
        runtime.body.get_context_entities = lambda: entities

        def send(origin, code, **kwargs):
            token = program_origin.set(origin)
            try:
                return manager.agent_program(code, "work", **kwargs)
            finally:
                program_origin.reset(token)

        try:
            await runtime._read_live_body()
            old = runtime._turn_trace.origin("shelter")
            assert old["context_hostiles"] == ("s",)
            controller.start({"entities": entities, "health": 2.57}, target="s")
            controller.action_result({"success": True, "reason": "killed", "metrics": {"target_id": "s"}})
            assert not manager._newer_handoff(old, None)  # other threats could still be present
            controller.finish("escaped", "no_threat_can_reach")
            assert not manager._newer_handoff({**old, "context_hostiles": ("another",)}, None)
            assert not manager._newer_handoff(old, "farm")
            result = send(old, "step(1)", replace=True)
            assert result["reason"] == "method_handed_back"
            assert "hostile in your STATE died" in result["nextSuggestion"]
            assert "Encounter ended" in runtime._proprioception_line()
            assert send(old, "print(1)")["success"]
            assert send(old, "step(3)")["success"]  # Independent work does not require a fresh request.
            assert await _until(lambda: len(calls) == 1)
            entities.clear()
            await runtime._read_live_body()
            fresh = runtime._turn_trace.origin("move on")
            assert not fresh.get("context_hostiles")
            assert send(fresh, "step(2)")["success"]
            assert await _until(lambda: len(calls) == 2)
            assert [c["x"] for c in calls] == [3, 2]
            controller.start({"entities": [skeleton]}, target="s")
            controller.finish("escaped", "no_threat_can_reach")
            assert not manager._newer_handoff(old, None)  # no inferred death from loss of sight
        finally:
            await manager.close()
            await runtime.body_loop.stop()
            await runtime.aclose()

    asyncio.run(scenario())


def test_stance_keeps_the_condition_at_the_end():
    stance = "watch the next opening " * 18 + "Stop when the train reaches the bridge."
    assert 360 < len(stance) <= 500
    assert stance in act_frame.agent_words({"agent_stance": stance}, None, None)


@pytest.mark.parametrize("change", ["open", "workshop", "description", "met", "start_changed", "required_missing"])
def test_unknown_completion_does_not_strand_an_authorized_step_after_review(tmp_path, change):
    """Both the original offer and the resumed offer have exactly the same evidence."""
    import asyncio
    from minebot.app import guards
    from minebot.app.body_loop import BodyLoop
    from minebot.app.reflex_tools import ReflexManager
    from tests.unit.test_body_program_manager import _program_runtime, _until

    async def scenario():
        gate = asyncio.Event()
        runtime, _, calls, _ = _program_runtime(tmp_path, gates={2: gate})
        runtime.agent_thinking = True
        runtime.last_known_body_state.update(**_facts(), inventory_complete=True)
        item = "furnace" if change == "workshop" else "bed"
        measure = {"holds": {"any": [{"item": item}, {"near_block": item}]}}
        if change == "description":
            measure = {"holds": {"text": "Reached the survey area and found a route to the valley"}}
        project = _need("supplies", intent="carry it or have placed it", measure=measure,
                        where={"hunger": {"at_least": 12}}, require_where=True, standing=True,
                        program={"code": "step(1)\nstep(2)\nstep(3)"})
        runtime.life_store.update_project("upsert", project, expected_revision=0, reason="test")
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        loop = runtime.body_loop = BodyLoop(runtime)
        loop.attach_life_store(runtime.life_store)
        loop.floor_items = ()
        try:
            owner = manager.start_project(project)
            assert await _until(lambda: len(calls) == 2)
            record = runtime.work_records.current.id
            manager.agent_program('step(4)\nreport("other business finished")', "take supplies")
            assert await _until(lambda: manager.resume_offers() and not manager.project_running())
            await manager._resume_stack_decided(None, None)
            assert [c["x"] for c in calls] == [1, 2, 4]
            facts, frame = read(loop, inventory_complete=True)
            assert ledger.goal_reading(project, facts) == guards.UNKNOWN
            assert decision(frame, "need_supplies").choice == "need_supplies"
            if change == "met":
                runtime.last_known_body_state["inventory"]["white_bed"] = 1
            elif change == "start_changed":
                runtime.last_known_body_state["food"] = 9
            elif change == "required_missing":
                runtime.last_known_body_state.pop("food")
            gate.set()
            assert loop._start_project("supplies", facts) == owner
            assert await _until(lambda: manager._continuing.done())
            if change == "met":
                assert runtime.work_records.terminal(record).verdict == "proven"
            elif change in {"start_changed", "required_missing"}:
                assert manager.resume_offers()
                assert [c["x"] for c in calls] == [1, 2, 4]
            else:
                assert await _until(lambda: runtime.work_records.terminal(record))
                assert [c["x"] for c in calls] == [1, 2, 4, 2, 3]
                end = runtime.work_records.terminal(record)
                assert end.verdict != "proven" and end.resume_count == 1
        finally:
            gate.set()
            await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("choice", ["resume", "review", "already_done", "rewrite", "cancel", "newer", "duplicate", "pickup"])
def test_discovery_during_takeover_reopens_the_exact_paused_step(tmp_path, choice):
    import asyncio
    from minebot.app.body_loop import BodyLoop
    from minebot.app.reflex_tools import ReflexManager
    from tests.unit.test_body_program_manager import _program_runtime, _until, _register_search

    async def scenario():
        gate = asyncio.Event()
        runtime, _, calls, _ = _program_runtime(tmp_path, gates={2: gate})
        _register_search(runtime)
        channel = runtime.wake_channel = wake_channel.WakeChannel()
        runtime.post_wake = channel.post
        runtime.agent_thinking = True
        runtime.last_known_body_state.update(**_facts(blaze_rod=0), inventory_complete=True)
        project = _need("rods", intent="six rods", measure={"count": "blaze_rod", "target": 6},
                        when="Search for clues, then inspect.", standing=True, why="private idea",
                        program={"code": "step(1)\nstep(2)\nstep(3)"})
        runtime.life_store.update_project("upsert", project, expected_revision=0, reason="test")
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        loop = runtime.body_loop = BodyLoop(runtime)
        loop.attach_life_store(runtime.life_store)
        loop.floor_items = ()
        original = runtime.run_tool

        async def run(tool, *args, **opts):
            if choice == "pickup" and len(calls) == 2:
                runtime.last_known_body_state["inventory"]["blaze_rod"] = 2
            if choice == "duplicate" and len(calls) == 2:
                gate.set()
            if tool.name == "search_for_block":
                if choice == "already_done":
                    runtime.last_known_body_state["inventory"]["blaze_rod"] = 6
                return {"success": True, "reason": "block_found", "summary": {
                    "candidates": [{"type": "nether_bricks", "pos": [-387, 61, 48]}]}}
            return await original(tool, *args, **opts)

        runtime.run_tool = run
        try:
            owner = manager.start_project(project)
            assert await _until(lambda: len(calls) >= 2)
            record = runtime.work_records.current.id
            code = "step(2)" if choice == "duplicate" else "step(4)\nsearch_for_block(['nether_bricks'])"
            if choice == "pickup":
                code = "step(4)"
            result = manager.agent_program(code, "survey tunnel")
            assert result["success"]
            assert await _until(lambda: len(calls) >= 3 and not manager.project_running())
            if choice == "already_done":
                assert await _until(lambda: runtime.work_records.terminal(record))
                assert runtime.work_records.terminal(record).result == "completed"
                assert not manager.resume_offers()
                return
            assert await _until(lambda: manager.resume_offers())
            await manager._resume_stack_decided(None, None)
            if choice == "duplicate":
                facts, frame = read(loop)
                assert [c["x"] for c in calls] == [1, 2, 2]
                assert "same call successfully" in str(frame.request)
                assert "review_rods" == decision(frame, "review_rods").choice
                return
            assert [c["x"] for c in calls] == [1, 2, 4]
            facts, frame = read(loop)
            assert "private idea" not in str(frame.request)
            if choice == "pickup":
                assert "Gained 2 blaze_rod" in str(frame.request)
                assert "Paused at step(" in str(frame.request)
                assert decision(frame, "need_rods").choice == "need_rods"
                assert decision(frame, "review_rods").choice == "review_rods"
                return
            assert "nether_bricks at [-387, 61, 48]" in str(frame.request)
            assert "Paused at step(" in str(frame.request)
            assert decision(frame, "need_rods").choice == "need_rods"
            assert decision(frame, "review_rods").choice == "review_rods"
            if choice in ("rewrite", "cancel"):
                updated = {"program": {"code": "step(9)"}} if choice == "rewrite" else {"status": "paused"}
                runtime.life_store.update_project("upsert", {"id": "rods", **updated},
                                                  expected_revision=runtime.life_store.read()["revision"], reason="change")
                if choice == "cancel":
                    manager.stop_item("rods")
                else:
                    manager.replace_paused_method("rods")
                assert not manager.resume_offers()
                assert not loop._method_current("rods", facts)
                assert not loop._start_project("rods", facts)
                await manager._resume_stack_decided(None, None)
                assert await _until(lambda: runtime.work_records.terminal(record))
                assert not manager.resume_offers()
                if choice == "rewrite":
                    fresh = read(loop)[0]
                    rods = next(p for p in fresh["life_profile"]["projects"] if p["id"] == "rods")
                    assert rods["program"]["code"] == "step(9)"
                    assert loop._start_project("rods", fresh)
                    assert await _until(lambda: calls[-1]["x"] == 9)
                assert [c["x"] for c in calls] == ([1, 2, 4, 9] if choice == "rewrite" else [1, 2, 4])
            elif choice == "newer":
                assert manager.agent_program('step(5)\nreport("lead disproved")', "inspect")["success"]
                assert await _until(lambda: len(calls) >= 4 and not manager.project_running())
                assert not loop._method_current("rods", facts)
                loop._return_method("rods", facts)
                assert "nether_bricks" not in channel.take_events()
                fresh, frame = read(loop)
                assert "lead disproved" in str(frame.request)
                gate.set()
                assert loop._start_project("rods", fresh) == owner
                assert await _until(lambda: len(calls) == 6)
                assert [c["x"] for c in calls] == [1, 2, 4, 5, 2, 3]
            elif choice == "review":
                loop._return_method("rods", facts)
                assert "need_rods" not in loop._idle_options(read(loop)[0])
                assert "nether_bricks" in channel.take_events()
                assert [c["x"] for c in calls] == [1, 2, 4]
            else:
                gate.set()
                assert loop._start_project("rods", facts) == owner
                assert await _until(lambda: len(calls) == 5)
                assert [c["x"] for c in calls] == [1, 2, 4, 2, 3]
                assert not manager.resume_offers()
                assert not loop._method_current("rods", facts)
        finally:
            gate.set()
            await manager.close()

    asyncio.run(scenario())

def test_threat_frame_uses_only_the_current_or_protected_goal_and_its_actual_cost(tmp_path):
    import asyncio
    from minebot.app.body_loop import BodyLoop
    from minebot.app.reflex_tools import ReflexManager
    from minebot.app.work_record import InterruptionCause
    from tests.unit.test_body_program_manager import _program_runtime, _until
    from tests.unit.test_act_frame import _zombie

    async def scenario():
        gate = asyncio.Event()
        runtime, _, calls, _ = _program_runtime(tmp_path, gates={1: gate})
        runtime.last_known_body_state.update(**_facts(blaze_rod=0, arrow=8), inventory_complete=True)
        project = _need("rods", intent="six rods for the expedition", measure={"count": "blaze_rod", "target": 6},
                        when="Until the entrance is mapped. Keep supplies for the return.",
                        standing=True, why="private motive", program={"code": "step(1)"})
        store = runtime.life_store
        store.update_project("upsert", _need("unrelated"), expected_revision=0, reason="farm")
        store.update_project("upsert", project, expected_revision=1, reason="test")
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        loop = runtime.body_loop = BodyLoop(runtime)
        loop.attach_life_store(store)
        loop.floor_items = ()

        def shot(**changes):
            sample = {**_facts(blaze_rod=1, arrow=5), "inventory_complete": True,
                      "hostiles": [_zombie()], **changes}
            facts = loop._frame({"facts": sample})["facts"]
            return facts, act_frame.frame(facts, {}).request["state"].get("agent", "")

        try:
            assert "Current goal" not in shot()[1]
            assert manager.start_project(project)
            assert await _until(lambda: calls)
            facts, words = shot()
            assert "Current goal: six rods for the expedition" in words
            assert "Keep supplies for the return" in words
            assert "unrelated" not in words and "private motive" not in words
            assert "1 blaze_rod of 6" in words and "arrow -3" in words and "blaze_rod +1" in words
            assert "Bag change" not in shot(inventory_complete=False)[1]
            assert "Current goal" not in shot(dimension="minecraft:the_nether")[1]
            assert not act_frame.work_goal_words(dict(facts, held_by_death={"items": ["rods"]}))
            runtime.work_records.control("protection", "move_away")
            assert "Interrupted goal: six rods" in shot()[1]
            runtime.work_records.control("protection", None)
            assert await manager.suspend_life("protect", InterruptionCause.PROTECTION_PREEMPTION)
            held, words = shot()
            assert "Interrupted goal: six rods" in words and "arrow -3" in words
            assert "Current goal" not in words
            loop._suspended = {"return_revoked": True}
            assert "Interrupted goal" not in shot()[1]
            loop._suspended = None
            store.update_project("upsert", {"id": "rods", "program": {"code": "step(2)"}},
                                 expected_revision=store.read()["revision"], reason="another method")
            assert "Interrupted goal" not in shot()[1]
            assert not act_frame.work_goal_words(dict(held, ladder_need_marks={"rods": store.need_marks("rods")}))
        finally:
            gate.set()
            await manager.close()

    asyncio.run(scenario())


def test_breaking_contact_returns_both_methods_to_decision_without_resuming_either(tmp_path):
    loop, store, channel = setup_search(tmp_path)
    store.record_project_result("rods", found())
    store.update_project("upsert", _need("stone"), expected_revision=1, reason="supplies")
    ctrl = loop.encounter_controller
    mob = {"id": "g", "name": "Ghast", "hostile": True, "dist": 4}
    contact, _ = read(loop, entities=[mob])
    encounter = ctrl.start(contact, mode="retreat", target="g")

    def idle(scene):
        tick = ctrl.tick(scene, idle=True)
        owner = None if tick.action == "done" else ctrl
        return loop._idle_frame(scene, loop._idle_options(scene), encounter=owner)

    assert idle(contact).encounter_id == encounter.encounter_id
    gone, _ = read(loop, entities=[dict(mob, dist=29, in_sight=False)])
    assert idle(dict(gone, projectiles=[{"id": "arrow", "in_ticks": 3}])).encounter_id == encounter.encounter_id
    frame = idle(gone)
    assert frame.encounter_id is None and "FOUND nether_bricks" in str(frame.request)
    for choice in ("need_stone", "review_rods", "need_rods"):
        assert decision(frame, choice).choice == choice
    assert not channel.unanswered(wake_channel.DECISION_CALLED)


@pytest.mark.parametrize("where", [
    {"all": [{"dimension": "overworld"}, {"hostiles": {"at_least": 1, "within": 48}}]},
    {"text": "A player has finished testing the first circuit."},
    None,
])
def test_unknown_condition_is_a_real_choice_even_during_an_agent_turn(tmp_path, where):
    loop, store, channel = setup_search(tmp_path)
    condition = "Start only when the test signal has arrived."
    store.update_project("upsert", {"id": "rods", "when": condition, **({"where": where} if where else {})},
                         expected_revision=1, reason="staged test")
    facts, frame = read(loop)
    assert facts["agent_thinking"]
    assert "need_rods" in loop._idle_options(facts)
    assert condition in str(frame.request)
    assert settle_single_options(frame.request)[1]
    assert decision(frame, "stay").choice == "stay"
    assert decision(frame, "need_rods").choice == "need_rods"
    assert not channel.method_reviews()


def test_verified_condition_and_unconditional_work_keep_the_fast_path(tmp_path):
    loop, store, _ = setup_search(tmp_path)
    store.update_project("upsert", {"id": "rods", "when": "In daylight.", "where": {"daylight": "day"}},
                         expected_revision=1, reason="day shift")
    facts, frame = read(loop)
    assert settle_single_options(frame.request) == ({"act": "continue"}, None)
    assert decision(frame, None).choice == "need_rods"
    assert "need_rods" not in loop._idle_options(read(loop, time=17500)[0])
    store.record_project_result("rods", found())
    facts, frame = read(loop, position=[10, 64, 0])
    assert decision(frame, "review_rods").choice == "review_rods"
    assert loop._opportunity_now(facts, loop._idle_options(facts), 1.) is None
    store.update_project("upsert", _need("stone"), expected_revision=2, reason="supplies")
    facts, frame = read(loop, position=[10, 64, 0])
    assert decision(frame, "need_stone").choice == "need_stone"
    assert loop._opportunity_now(facts, loop._idle_options(facts), 2.).fallback == "need_stone"


def test_condition_can_see_a_sampled_hostile_beyond_the_fighting_range(tmp_path):
    loop, store, _ = setup_search(tmp_path)
    store.update_project("upsert", {"id": "rods", "when": "Hostile within 48 blocks.",
                                    "where": {"hostiles": {"at_least": 1, "within": 48}}},
                         expected_revision=1, reason="observation")
    _, frame = read(loop, entities=[dict(id="z", name="Zombie", type="zombie", hostile=True,
                                         dist=26, pos=[26.5, 64, .5], health=20., in_sight=True)])
    assert "26 blocks" in frame.request["state"]["sighting"]
    assert "No hostile mob within 16 blocks" in frame.request["state"]["threats"]
    assert frame.request["state"]["combat_facts"]["threats"][0]["id"] == "z"
    assert "melee" not in frame.request["questions"]["act"]["criteria"]


@pytest.mark.parametrize("ladder", [True, False])
def test_last_physical_attempt_is_history_only_and_expires_with_its_context(tmp_path, ladder):
    import asyncio
    from minebot.app.body_loop import BodyLoop, _frame_words
    from minebot.app.reflex_tools import ReflexManager, AGENT_GAP_MAX_S
    from tests.unit.test_body_program_manager import _program_runtime, _until
    from tests.unit.test_act_frame import _skeleton

    async def scenario():
        first, second = asyncio.Event(), asyncio.Event()
        runtime, _, calls, _ = _program_runtime(tmp_path, gates={1: first, 2: second})
        runtime.last_known_body_state.update(**_facts(cobblestone=12), inventory_complete=True)
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        loop = runtime.body_loop = BodyLoop(runtime)
        loop.attach_life_store(runtime.life_store)
        loop.floor_items = ()
        aim = "the arch has a roof"
        code = "step(1)\nreport('private report')"

        def frame(**changes):
            sample = {**_facts(cobblestone=8), "inventory_complete": True, "hostiles": [_skeleton()],
                      "last_work": {"intent": "discard this stale frame"}, **changes}
            facts = loop._frame({"facts": sample})["facts"]
            return loop._idle_frame(facts, {"stay": "stay"}).request

        try:
            assert "last_work" not in frame()["state"]
            if ladder:
                project = _need("arch", intent=aim, why="private motive", program={"code": code})
                runtime.life_store.update_project("upsert", project, expected_revision=0, reason="test")
                assert manager.start_project(project)
            else:
                manager.agent_program(code, aim)
            assert await _until(lambda: calls)
            runtime.last_known_body_state["inventory"] = {"cobblestone": 8}
            first.set()
            assert await _until(lambda: not manager.body_busy() and not manager.program_status())
            observed = frame()
            last = observed["state"]["last_work"]
            assert aim in last and "cobblestone -4" in last and "ago" in last
            assert "private" not in last and aim not in str(observed["questions"])
            assert "last_work" not in frame(hostiles=[])["state"]
            assert "last_work" not in frame(stale=True)["state"]
            assert "last_work" not in frame(dimension="minecraft:the_nether")["state"]
            loop._death_count += 1
            assert "last_work" not in frame()["state"]
            loop._death_count -= 1
            manager.agent_program("r=look()\nreport('nothing')", "look around")
            assert await _until(lambda: len(calls) >= 2 and not manager.program_status())
            observed = frame()
            assert aim in observed["state"]["last_work"]
            end = manager._last_work["ended_at"]
            manager._last_work["ended_at"] = end - 20
            assert _frame_words(observed) == _frame_words(frame())
            manager._last_work["ended_at"] = end - AGENT_GAP_MAX_S - 1
            assert "last_work" not in frame()["state"]
            manager._last_work["ended_at"] = end
            manager.agent_program("step(2)", "inspect the floor")
            assert await _until(lambda: len(calls) >= 3)
            assert "last_work" not in frame()["state"]
        finally:
            first.set()
            second.set()
            await manager.close()

    asyncio.run(scenario())
