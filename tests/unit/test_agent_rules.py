"""Call-rules offer actions; rules without calls are the Agent's frame context."""
import asyncio
from types import SimpleNamespace

import pytest

from minebot.app import act_frame, reflex_question as rq
from minebot.app.body_loop import BodyLoop
from minebot.app.direct_call_supervision import CallSupervisor
from minebot.app.life_profile import LifeStore, life_summary, register_life_tools
from minebot.app.runtime_state import RuntimeScope
from minebot.brain.registry import RegisteredTool, ToolRegistry, ToolSidecar
from tests.unit.test_body_loop import _runtime

FIGHT = {"when": "a zombie, skeleton, spider or magma cube comes at me and my health is 10 of 20 or more",
         "then": "fight it with my best sword",
         "call": {"tool": "engage_entity", "arguments": {"target": "nearest_hostile"}}}
CREEPER = {"when": "a creeper comes near", "then": "get away from it; never fight a creeper in melee",
           "call": {"tool": "move_away", "arguments": {"danger_pos": "nearest_hostile", "min_distance": 16,
                                                       "from_hostiles": True}}}
EAT = {"when": "my health is under 10 of 20", "then": "eat bread", "call": {"tool": "consume_item",
                                                                           "arguments": {"item": "bread"}}}


def _facts(**extra):
    facts = {"health": 20.0, "inventory": {"iron_sword": 1},
             "hostiles": [{"id": "m1", "name": "Zombie", "type": "zombie", "dist": 3.0, "hostile": True,
                           "pos": [10.5, 64.0, -3.5]}],
             "life_profile": {"rules": [FIGHT, CREEPER, EAT]},
             # The Agent's posture lets the reflex fight: its own fight sits beside the Agent's rules.
             "posture": {"meet_threats": "fight"}}
    facts.update(extra)
    return facts


def test_each_rule_is_offered_in_the_agents_words_after_the_protective_actions():
    options = rq.protecting_options(_facts(), "move_away")
    assert list(options)[-3:] == ["rule_1", "rule_2", "call_agent"]
    assert options["rule_1"] == ("The Agent said: “when a zombie, skeleton, spider or magma cube comes at me "
                                 "and my health is 10 of 20 or more, fight it with my best sword”. Do that now.")
    assert options["rule_2"].startswith("The Agent said: “when a creeper comes near, get away")


def test_a_rule_the_body_cannot_carry_out_now_is_not_offered():
    # No bread: the eating rule is gone. No hostile mob: nothing to bind.
    assert "rule_3" not in rq.protective_options(_facts())
    assert "rule_3" in rq.protective_options(_facts(inventory={"iron_sword": 1, "bread": 2}))
    assert rq.protective_options(_facts(hostiles=[])) == {}
    hungry = rq.protective_options(_facts(hostiles=[], food=12, food_item="bread", inventory={"bread": 2}))
    assert set(hungry) == {"eat", "rule_3"}


def test_a_chosen_rule_runs_the_agents_call_bound_to_the_frame():
    facts = _facts()
    assert CallSupervisor._default_action("rule_1", {"facts": facts}) == (
        "engage_entity", {"target": "nearest_hostile"})
    assert CallSupervisor._default_action("rule_2", {"facts": facts}) == (
        "move_away", {"danger_pos": [10.5, 64.0, -3.5], "min_distance": 16, "from_hostiles": True})
    assert CallSupervisor._default_action("rule_3", {"facts": facts}) is None
    assert CallSupervisor._default_action("rule_9", {"facts": facts}) is None


def test_repeated_rule_actions_are_said_like_any_protective_action():
    sentence = rq._body_sentence({"health": 12.0, "protection_repeat": {
        "choice": "rule_1", "count": 3, "hurt": 3, "age_s": 16.0}})
    assert sentence.endswith("Following the Agent's rule has not helped: the Body has followed the Agent's "
                             "rule 3 times in the last 16 seconds and was hurt again during 3 of them.")


def test_a_protection_frame_with_rules_offers_them_and_no_fight_verdict():
    runtime, _, _ = _runtime()
    loop = BodyLoop(runtime)
    context = {"is_reflex_action": True, "reflex_action_choice": "move_away"}
    record = {"tool": "move_away", "params": {}, "supervision_context": context}
    facts = _facts(hostiles=[{"hostile": True, "id": "m1", "name": "Magma Cube", "type": "magma_cube",
                              "dist": 4, "pos": [1, 2, 3]}])
    execution = {"state": "running", "facts": facts}
    tool = SimpleNamespace(name="move_away")
    options = loop._options_for(tool, record, execution=execution)
    request = loop._question("protecting", tool, {}, execution, idle_s=0, purpose="running_frame",
                             supervision_context=context, options=options)
    # The ordinary melee remains a choice alongside the Agent's other methods.
    assert "rule_1" in options
    assert set(request["questions"]) == {"act"} and "melee" in request["questions"]["act"]["criteria"]
    assert "deal with" not in request["state"]["threats"]


def _registry():
    registry = ToolRegistry()
    schemas = {
        "engage_entity": {"type": "object", "properties": {"target": {"type": "string"}},
                          "required": ["target"], "additionalProperties": False},
        "move_away": {"type": "object", "properties": {
            "danger_pos": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3},
            "min_distance": {"type": "number"}, "from_hostiles": {"type": "boolean"}},
            "required": ["danger_pos"], "additionalProperties": False},
        "consume_item": {"type": "object", "properties": {"item": {"type": "string"}}, "required": ["item"]},
    }
    for name, schema in schemas.items():
        registry.register(RegisteredTool(name, name, schema, lambda params: None,
                                         ToolSidecar(name, mutating=True, body_scope=("combat",))))
    return registry


def test_the_agent_writes_rules_with_update_life(tmp_path):
    store = LifeStore(tmp_path, RuntimeScope("127.0.0.1:25569", "world-a", "RuleBot"))
    registry = _registry()
    register_life_tools(registry, store)
    update = registry.get("update_life").callable
    written = update({"changes": {"rules": [FIGHT, CREEPER, EAT]}, "expected_revision": 0,
                      "reason": "The magma cube kept up while I ran and killed me."})
    assert written.success and written.metrics["profile"]["rules"][1] == CREEPER
    assert life_summary(store.read())["rules"][0]["then"] == "fight it with my best sword"
    for bad, message in (
        ({**FIGHT, "call": {"tool": "fly", "arguments": {}}}, "not a Body tool"),
        ({**FIGHT, "call": {"tool": "update_life", "arguments": {}}}, "not a Body tool"),
        ({**FIGHT, "call": {"tool": "engage_entity", "arguments": {}}}, "'target' is a required property"),
        ({**CREEPER, "call": {"tool": "move_away", "arguments": {"danger_pos": "zombie"}}}, "is not of type"),
        ({"when": "a creeper comes near", "call": CREEPER["call"]}, "rules[0].then must be non-empty text"),
    ):
        rejected = update({"changes": {"rules": [bad]}, "expected_revision": 1, "reason": "r"})
        assert rejected.success is False and message in rejected.metrics["error"], (bad, rejected.metrics)


KEEP = {"when": "the nearest hostile mob is more than 12 blocks away", "then": "keep working"}


def _answer(**answers):
    return {"answers": {name: {"choice": choice} for name, choice in answers.items()}}


def test_a_rule_without_a_call_is_written_as_context_and_call_rule_ids_stay_stable(tmp_path):
    store = LifeStore(tmp_path, RuntimeScope("127.0.0.1:25569", "world-a", "RuleBot"))
    registry = _registry()
    register_life_tools(registry, store)
    written = registry.get("update_life").callable(
        {"changes": {"rules": [FIGHT, KEEP, CREEPER]}, "expected_revision": 0,
         "reason": "Fleeing far mobs cost me work."})
    assert written.success and written.metrics["profile"]["rules"][1] == KEEP
    facts = _facts(life_profile=written.metrics["profile"])
    assert set(rq.rule_options(facts)) == {"rule_1", "rule_3"}
    assert rq.agent_rules_sentence(facts) == KEEP_WORDS
    assert CallSupervisor._default_action("rule_2", {"facts": facts}) is None
    assert CallSupervisor._default_action("rule_3", {"facts": facts}) == (
        "move_away", {"danger_pos": [10.5, 64.0, -3.5], "min_distance": 16, "from_hostiles": True})


KEEP_WORDS = ("The Agent's standing rules, in its words: when the nearest hostile mob is more than "
              "12 blocks away, keep working.")
KEEP_RULE = "Rules: when the nearest hostile mob is more than 12 blocks away, keep working."


def _compiler():
    return CallSupervisor(SimpleNamespace(trace=SimpleNamespace(emit=lambda *a, **k: None)))


@pytest.mark.parametrize("kind", ["idle", "idle_life", "work", "work_without_intent", "work_result", "protection",
                                 "protection_result", "after_protection_work", "after_protection_idle",
                                 "life", "life_result", "project"])
def test_no_call_rules_are_context_in_every_action_frame(kind):
    facts = _facts(life_profile={"rules": [FIGHT, KEEP, CREEPER]})
    if kind in {"idle_life", "life", "life_result", "project"}:
        facts["life_intent"] = "look after the home"
    if kind.startswith("idle"):
        request = act_frame.frame(facts, rq.idle_state(facts, rq.idle_options(facts))).request
    else:
        compiler = _compiler()
        context = {} if kind == "work_without_intent" else {"intent": "4 oak_log in the inventory"}
        if "protection" in kind:
            context.update(is_reflex_action=True, reflex_action_choice="cushion_fall")
        if kind in {"life", "life_result"}:
            context.update(is_reflex_action=True, is_life_action=True, reflex_action_choice="look_player")
        if kind == "project":
            context["is_life_project"] = True
        running = "result" not in kind and not kind.startswith("after_")
        execution = {"state": "running" if running else "succeeded", "facts": facts,
                     "result": {"success": True}}
        tool = SimpleNamespace(name="__reflex_cushion_fall" if "protection" in kind else "collect_resource")
        options = compiler._options_for(tool, {"tool": tool.name, "params": {},
            "supervision_context": context}, execution=execution)
        purpose = "running_frame" if running else "result_frame"
        if kind.startswith("after_"):
            purpose = "default_result_frame"
            options = rq.after_default_options(original_call="collect_resource" if kind.endswith("work") else "",
                intent=context["intent"], default_call=tool.name, result={"success": True}, facts=facts)
        request = compiler._question("rules", tool, {}, execution, idle_s=0, purpose=purpose,
            supervision_context=context, options=options,
            decision_context=None if running else {"tool_result": {"success": True}, "body_state": facts})
    # A rule without a call is context only. A plain melee suggestion shares
    # the built-in tactic. The distinct escape may have its own key.
    agent = request["state"]["agent"]
    assert agent.count("Rules: ") == 1 and KEEP_RULE in agent
    assert {key for q in request["questions"].values() for key in q["criteria"]
            if key.startswith("rule_")} <= {"rule_3"}


def test_multiple_no_call_rules_are_said_once_in_order_without_call_rules_or_consequences():
    facts = _facts(life_profile={"rules": [FIGHT, KEEP, {
        "when": "When a dragon breath cloud covers the Body", "then": "move out of the breath cloud.", "call": None}]})
    assert rq.idle_state(facts, rq.idle_options(facts))["agent_rules"] == (
        "The Agent's standing rules, in its words: when the nearest hostile mob is more than 12 blocks away, "
        "keep working; when a dragon breath cloud covers the Body, move out of the breath cloud.")
    assert set(rq.rule_options(facts)) == {"rule_1"}


def test_running_cushion_fall_choices_are_never_translated_into_step_done():
    async def check():
        facts = _facts(life_profile={"rules": [KEEP, FIGHT]}, inventory={"water_bucket": 1},
            fall={"fallen": 9, "ground_below": 20, "lands_on": "stone"})
        execution = {"state": "running", "facts": facts}
        context = {"is_reflex_action": True, "reflex_action_choice": "cushion_fall"}
        tool = SimpleNamespace(name="__reflex_cushion_fall")
        compiler = _compiler()
        options = compiler._options_for(tool, {"tool": tool.name, "params": {},
            "supervision_context": context}, execution=execution)
        assert "rule_1" not in options and "rule_2" in options
        assert "step_done" not in options and "next_step" not in options
        asked = []
        for act in act_frame.ACTS:
            async def ask(request, **kwargs):
                asked.append(request["questions"]["act"]["criteria"])
                assert KEEP_RULE in request["state"]["agent"]
                return SimpleNamespace(raw=_answer(act=act))
            compiler._client = SimpleNamespace(ask=ask)
            choice = await compiler.judge("landing", tool, {}, execution, 0,
                supervision_context=context, options=options)
            offered = act in asked[-1]
            # A running frame goes on as its running call; every other act as its own production choice.
            expected = "keep_going" if act == "continue" else act_frame.CHOICE_OF[act]
            assert choice.choice == (expected if offered else "unknown")
            assert choice.choice != "step_done"
            if choice.choice == "engage":
                assert compiler._default_action(choice.choice, execution)[0] == "engage_entity"
    asyncio.run(check())


STRONG_FIGHT = {**FIGHT, "where": {"health": {"at_least": 16}}}


def test_a_rule_is_offered_only_while_its_where_holds():
    for rules in ([STRONG_FIGHT], [{**STRONG_FIGHT, "call": None}]):
        rules = [{key: value for key, value in rule.items() if value is not None} for rule in rules]
        weak, strong = _facts(health=4.0, life_profile={"rules": rules}), _facts(health=17.0, life_profile={"rules": rules})
        if "call" in rules[0]:
            assert "rule_1" not in rq.protective_options(weak)
            assert "rule_1" in rq.protective_options(strong)
        else:
            assert rq.agent_rules_sentence(weak) is None
            assert "fight it with my best sword" in rq.agent_rules_sentence(strong)
    # Without a where, a rule is offered as before; a where the facts cannot read leaves it to the words.
    assert "rule_1" in rq.protective_options(_facts(health=4.0))
    unread = {**FIGHT, "where": {"text": "the zombie is alone"}}
    assert "rule_1" in rq.protective_options(_facts(health=4.0, life_profile={"rules": [unread]}))


def test_a_rule_where_the_program_cannot_read_is_refused_at_write(tmp_path):
    store = LifeStore(tmp_path, RuntimeScope("127.0.0.1:25569", "world-a", "RuleBot"))
    registry = _registry()
    register_life_tools(registry, store)
    update = registry.get("update_life").callable
    written = update({"changes": {"rules": [STRONG_FIGHT]}, "expected_revision": 0, "reason": "heal first"})
    assert written.success and written.metrics["profile"]["rules"][0]["where"] == {"health": {"at_least": 16}}
    for bad in ({"health": 16}, {"hostiles": "blaze", "at_most": "two"}, {"health": {"at_least": 16}, "y": {"at_most": 40}}):
        rejected = update({"changes": {"rules": [{**FIGHT, "where": bad}]}, "expected_revision": 1, "reason": "r"})
        assert rejected.success is False and "rules[0].where" in rejected.metrics["error"], (bad, rejected.metrics)
        assert "reads this part as unknown" not in rejected.metrics["error"]
    item = registry.get("update_life_project").callable(
        {"operation": "upsert", "expected_revision": 1, "reason": "r",
         "project": {"id": "rods", "intent": "6 blaze_rod in the inventory",
                     "rules": [{**FIGHT, "where": {"hostiles": "blaze", "at_most": "two"}}]}})
    assert item.success is False and "rules[0].where" in item.metrics["error"]


SHOOT = {"when": "a blaze is far off", "then": "shoot it",
         "call": {"tool": "ranged_attack", "arguments": {"target": "nearest_hostile"}}}
ARMED = {"iron_sword": 1, "bow": 1, "arrow": 8}


def test_the_built_in_fight_stays_beside_the_agents_fight_rules():
    # An Agent fight rule binds its own call; it no longer takes the Body's melee or shot off the menu.
    for rules, health in (([KEEP], 20.0), ([STRONG_FIGHT, SHOOT], 4.0), ([STRONG_FIGHT], 17.0)):
        facts = _facts(inventory=ARMED, life_profile={"rules": rules}, health=health)
        assert {"engage", "ranged"} <= rq.protective_options(facts).keys()
        assert {"melee", "shoot"} <= act_frame.frame(facts, {}).request["questions"]["act"]["criteria"].keys()


REACHING = {"position": [7.5, 64, -3.5], "exposure_cost": {"age_ticks": 0},
            "exposure_here": {"cell": [7, 64, -4], "earliest_s": 0.4, "horizon_s": 10.0,
                              "sources": [{"id": "m1", "name": "zombie", "way": "melee",
                                           "earliest_s": 0.4, "health": 1.1}]}}
BRIDGE = {"id": "exit", "when": "the bridge comes under fire", "then": "take the side passage",
          "where": {"hostiles": "any", "within": 6},
          "call": {"tool": "move_to", "arguments": {"pos": [8, 64, -3]}}}


def test_idle_joins_a_fight_suggestion_and_preserves_a_different_route():
    loop = BodyLoop(_runtime()[0])
    facts = _facts(life_profile={"rules": [STRONG_FIGHT, BRIDGE]}, **REACHING)
    options = rq.idle_options(facts)
    frame = loop._idle_frame(facts, options)
    choices = frame.request["questions"]["act"]["criteria"]
    assert FIGHT["then"] in choices["melee"]
    assert {"melee", "move_away", "continue", "rule_2"} <= choices.keys()
    assert "rule_1" not in choices and "take the side passage" in choices["rule_2"]
    assert "move_to" in choices["rule_2"] and "[8, 64, -3]" in choices["rule_2"]
    picked = act_frame.choice(_answer(act="rule_2"), frame)
    assert picked.choice == "rule_2" and picked.evidence
    assert loop._default_action(picked.choice, {"facts": facts}) == ("move_to", {"pos": [8, 64, -3]})
    assert act_frame.choice(_answer(act="continue"), frame).choice == "stay"
    held = loop._idle_frame(facts, options, withheld=["rule_2"])
    assert act_frame.choice(_answer(act="rule_2"), held) == rq.UNKNOWN


@pytest.mark.parametrize("extra", [
    {"health": 9}, {"health": None}, {"item_rules": []}, {"stale": True}, {"missing": True},
    {"standing_order_rules": [{**STRONG_FIGHT, "valid_for": "session"}], "life_profile": {}},
    {"life_profile": {"rules": [{**STRONG_FIGHT, "for_s": 4}]}},
    {"life_profile": {"rules": [{**STRONG_FIGHT, "call": {
        "tool": "engage_entity", "arguments": {"target": "blaze"}}}]}},
])
def test_unavailable_or_scoped_call_does_not_become_a_tactical_suggestion(extra):
    loop = BodyLoop(_runtime()[0])
    facts = {**_facts(life_profile={"rules": [STRONG_FIGHT]}), **extra}
    frame = loop._idle_frame(facts, rq.idle_options(facts))
    assert FIGHT["then"] not in str(frame.request)
    assert "rule_1" not in frame.request["questions"]["act"]["criteria"]


def test_special_method_only_runs_as_ordinary_work_at_rest_and_never_replaces_a_live_program():
    rule = {"when": "the test lamp is ready", "then": "walk to the gauge",
            "call": {"tool": "move_to", "arguments": {"pos": [9, 70, 3]}}}
    facts = _facts(hostiles=[], life_profile={"rules": [rule]})
    loop = BodyLoop(_runtime()[0])
    frame = loop._idle_frame(facts, rq.idle_options(facts))
    answer = act_frame.choice(_answer(act="rule_1"), frame)
    assert answer.choice == "rule_1" and answer.branch == "q" and answer.evidence is None
    execution = {"state": "running", "facts": facts}
    request = loop._question("wire", SimpleNamespace(name="place_block"), {}, execution,
                             idle_s=0, purpose="running_frame", supervision_context={"intent": "lay out the wire"})
    assert "rule_1" not in request["questions"]["act"]["criteria"]


def test_running_rule_can_suggest_melee_with_keep_away_but_only_against_the_offered_target():
    facts = _facts(posture={"meet_threats": "keep_away"}, life_profile={"rules": [STRONG_FIGHT]}, **REACHING)
    facts["escape"] = {"to": [3, 64, 0], "ticks": 5, "budget_ticks": 80}
    facts["hostiles"][0]["dist"] = 6
    compiler = _compiler()
    execution = {"state": "running", "facts": facts}
    request = compiler._question("cross", SimpleNamespace(name="move_to"), {}, execution, idle_s=0,
                                 purpose="running_frame", supervision_context={"intent": "cross"})
    frame = request["_frame"]
    assert "melee" in frame.request["questions"]["act"]["criteria"]
    reply = act_frame.choice(_answer(act="melee"), frame)
    assert reply.target == "m1" and reply.evidence
    tool, params = compiler._default_action(reply.choice, execution, reply.target)
    assert tool == "engage_entity" and params["target"] == "m1"
    assert compiler._default_action(reply.choice, {"facts": {**facts, "hostiles": []}}, reply.target) is None


def test_new_rule_at_the_same_index_cannot_take_an_old_answer():
    loop = BodyLoop(_runtime()[0])
    facts = _facts(life_profile={"rules": [BRIDGE]})
    frame = loop._idle_frame(facts, rq.idle_options(facts))
    picked = act_frame.choice(_answer(act="rule_1"), frame)
    loop.current_life_profile = lambda: {"rules": [BRIDGE], "revision": 2}
    authorized = loop._live_rule_answer(picked, facts)
    assert authorized.choice == picked.choice and authorized.source_rule == BRIDGE
    loop.current_life_profile = lambda: {"rules": [{**BRIDGE, "call": CREEPER["call"]}]}
    assert loop._live_rule_answer(picked, facts) == rq.UNKNOWN
    assert loop._live_rule_answer(authorized, {**facts, "life_profile": loop.current_life_profile()}) == rq.UNKNOWN
    loop.current_life_profile = lambda: {"rules": []}
    assert loop._live_rule_answer(picked, facts) == rq.UNKNOWN


def test_encounter_receives_the_agent_route_once_without_borrowing_the_previous_target():
    loop = BodyLoop(_runtime()[0])
    facts = _facts(life_profile={"rules": [BRIDGE, STRONG_FIGHT]}, **REACHING)
    control = loop.encounter_controller
    episode = control.start(facts, mode="fight", target="m1")
    frame = loop._idle_frame(facts, rq.idle_options(facts), encounter=control)
    choices = frame.request["questions"]["encounter"]["criteria"]
    assert {"fight", "retreat", "rule_1"} <= choices.keys()
    assert "rule_2" not in choices and FIGHT["then"] in choices["fight"]
    picked = act_frame.choice(_answer(encounter="rule_1", target="H1"), frame)
    assert picked.target is None and picked.encounter_id == episode.encounter_id
    tick = control.request_mode(picked.choice, facts, target=picked.target)
    assert tick.action == "rule_1" and tick.reason == "encounter_rule"
    assert control.current is episode and episode.mode is None
    assert loop._encounter_for_action(picked, ("move_to", BRIDGE["call"]["arguments"]),
                                      facts, "bridge-side", None) is episode
    assert control.request_mode("rule_1", {**facts, "hostiles": []}).action != "rule_1"


def test_bridge_method_reaches_the_body_once_and_a_replaced_method_cannot_start(monkeypatch):
    from dataclasses import replace
    from minebot.app.phase1_runtime import _move_to_tool
    from minebot.app.life_profile import check_rule_calls
    from tests.unit.test_direct_call_supervision import ResetGenericCallIpc, make_runtime

    async def check():
        runtime, _ = make_runtime(ResetGenericCallIpc())
        runtime.registry.register(_move_to_tool(SimpleNamespace()))
        check_rule_calls([BRIDGE], runtime.registry)
        loop = runtime.body_loop
        facts = _facts(life_profile={"rules": [BRIDGE]}, **REACHING)
        loop._latest_facts = facts
        loop.current_life_profile = lambda: facts["life_profile"]
        writes = []

        async def send(tool, execute, active, arguments, weld_context, **kwargs):
            writes.append((active.name, arguments, kwargs["supervision_context"]["intent"], kwargs["claim_holder"]))
            return {"success": True, "reason": "arrived"}

        monkeypatch.setattr(runtime, "run_tool", send)
        try:
            frame = loop._idle_frame(facts, rq.idle_options(facts))
            decision = loop._live_rule_answer(act_frame.choice(_answer(act="rule_1"), frame), facts)
            seen = replace(decision, bound_act=loop._default_action(decision.choice, {"facts": facts}))
            await loop._execute_protection(seen)
            assert writes == [("move_to", {"pos": [8, 64, -3]}, BRIDGE["then"], "threat")]
            loop.current_life_profile = lambda: {"rules": [CREEPER]}
            _, result, _ = await loop._execute_protection(seen)
            assert len(writes) == 1 and result["reason"] == "rule_changed"
        finally:
            await runtime.aclose()

    asyncio.run(check())


def test_only_authorized_feasible_cover_reaches_an_encounter(tmp_path):
    from minebot.app.body_capability_tools import _shelter_tool

    # Register the real tool so its open-cell premise is present in isolation.
    registry = ToolRegistry()
    registry.register(_shelter_tool(SimpleNamespace()))
    store = LifeStore(tmp_path, RuntimeScope("s", "w", "bot"))
    register_life_tools(registry, store)
    loop = BodyLoop(_runtime()[0])
    seal = {"when": "archers pin us", "then": "seal a cell", "call": {
        "tool": "shelter_in_place", "arguments": {"action": "seal"}}}
    written = registry.get("update_life").callable({"changes": {"rules": [seal]}, "expected_revision": 0,
                                                    "reason": "Allow cover under fire."})
    assert written.success
    facts = _facts(life_profile=store.profile(), shelter={"blocks_held": 111, "blocks_needed": 7, "depth": 0},
                   **REACHING)
    control = loop.encounter_controller
    control.start(facts, mode="fight", target="m1")

    def options(**changes):
        current = {**facts, **changes}
        frame = loop._idle_frame(current, rq.idle_options(current), encounter=control)
        return frame.request["questions"]["encounter"]["criteria"]

    assert {"fight", "retreat", "rule_1"} <= options().keys()
    for invalid in ("rule_0", "rule_-1", "1", "rule_01", "rule_²"):
        assert rq.rule_action(invalid, facts) is None
        assert rq.ordinary_rule(invalid, facts) is None
    guarded = dict(seal, where={"health": {"at_least": 16}})
    guarded_facts = dict(facts, life_profile={"rules": [guarded]}, health=18)
    assert CallSupervisor._default_action("rule_1", {"facts": guarded_facts}) is not None
    for change in ({"health": 10}, {"stale": True}, {"missing": True}):
        assert CallSupervisor._default_action("rule_1", {"facts": {**guarded_facts, **change}}) is None
    assert "111 of 7" in options()["rule_1"]
    assert "rule_1" not in options(life_profile={"rules": []})
    assert "rule_1" not in options(shelter={"reason": "not_enough_blocks"})
    sealed = {"blocks_needed": 0, "blocks_held": 111, "depth": 0}
    assert "rule_1" not in options(shelter=sealed)
    assert CallSupervisor._default_action("rule_1", {"facts": dict(facts, shelter=sealed)}) is None
    assert "rule_1" in options(shelter={"blocks_needed": 7, "blocks_held": 3, "depth": 2})
    assert control.request_mode("rule_1", facts).action == "rule_1"
    assert CallSupervisor._default_action("rule_1", {"facts": facts}) == ("shelter_in_place", {"action": "seal"})


def test_rule_cannot_eat_at_full_hunger_but_special_items_keep_their_effect():
    for item, allowed in [('cooked_porkchop', False), ('golden_apple', True), ('potion', True)]:
        rule = {**EAT, "call": {"tool": "consume_item", "arguments": {"item": item}}}
        facts = _facts(health=11, food=20, inventory={item: 2}, life_profile={'rules': [rule]})
        assert ('rule_1' in rq.rule_options(facts)) == allowed
        assert (rq.cannot_carry_out(('consume_item', {'item': item}), facts) is None) == allowed
        assert 'rule_1' in rq.rule_options(dict(facts, food=17))


def test_rule_target_uses_the_calls_window_before_offer_and_before_dispatch():
    # The rule's trigger can be wider than its allowed attack radius.
    fight = {**STRONG_FIGHT, "call": {"tool": "engage_entity", "arguments": {"target": "zombie", "within": 4}}}
    scene = _facts(life_profile={"rules": [fight]}, **REACHING)
    mob = scene["hostiles"][0]
    mob.update(dist2=25, nearest_dist=3.95)
    assert rq.rule_action("rule_1", scene) is None
    mob.update(dist2=16)
    assert rq.rule_action("rule_1", scene)
    frame = _compiler()
    execution = {"state": "running", "facts": scene}
    assert frame._default_action("rule_1", execution, "m1") == ("engage_entity", {"target": "m1", "within": 4})
    scene["hostiles"].append({**mob, "id": "m2", "dist2": 9})
    mob.update(dist2=25)
    assert frame._default_action("rule_1", execution, "m1") is None
    assert rq.engaged_mob(rq.rule_action("rule_1", scene), scene)["id"] == "m2"
    fight["call"]["arguments"] = {"target": "zombie", "near": [40, 64, 0]}
    assert rq.rule_action("rule_1", scene) is None


def test_reaffirming_an_agent_attack_keeps_one_running_fight_and_its_progress():
    # The rule has its own radius so the plain fight
    # and the proposal are distinct answers but can describe the same swing.
    fight = {**STRONG_FIGHT, "call": {"tool": "engage_entity", "arguments": {"target": "zombie", "within": 4}}}
    facts = _facts(life_profile={"rules": [fight]}, **REACHING)
    facts["hostiles"][0].update(dist2=9, health=20, max_health=20)
    loop = BodyLoop(_runtime()[0])
    control = loop.encounter_controller
    episode = control.start(facts, mode="fight", target="m1")
    control.action_started(facts, "fight", "m1")
    started = episode.action_started_at
    frame = loop._idle_frame(facts, rq.idle_options(facts), encounter=control)
    picked = act_frame.choice(_answer(encounter="rule_1"), frame)
    assert picked.target == "m1"
    for _ in range(2):
        tick = control.request_mode(picked.choice, facts, target=picked.target)
        assert tick.action == "rule_1"
        assert not control.tick(facts).ask_decision
    assert episode.mode == "fight" and episode.action_started_at == started
    assert episode.choices.count == 2 and episode.choices.target == "m1"
    facts["hostiles"][0]["health"] = 14
    assert not control.tick(facts, now=started+8).ask_decision
    assert control.tick(dict(facts, health=12), now=started+9).ask_decision


def test_reaffirming_a_kind_does_not_spread_hits_across_the_group():
    # Own hit moves one target behind a healthy neighbour in the sort.
    args = {"target": "zombie", "within": 4}
    fight = {**STRONG_FIGHT, "call": {"tool": "engage_entity", "arguments": args}}
    facts = _facts(life_profile={"rules": [fight]}, melee_target_id="m1", **REACHING)
    hurt = facts["hostiles"][0]
    hurt.update(dist2=9, health=8, max_health=20, in_sight=True)
    facts["hostiles"].append(dict(hurt, id="m2", dist2=6.25, dist=2.5, health=20, pos=[10, 64, -3.5]))
    loop = BodyLoop(_runtime()[0])
    def proposal():
        return act_frame.frame(facts, {}, offered=rq.rule_options(facts)).rule_targets["rule_1"]

    assert proposal() == "m1"
    record = {"tool": "engage_entity", "params": args}
    execution = {"facts": facts}
    assert loop._continues_running(record, "rule_1", execution, "m1")
    assert not loop._continues_running(record, "engage", execution, "m2")
    hurt["in_sight"] = False
    assert proposal() == "m2"
    hurt.update(in_sight=True, dist2=25)
    assert proposal() == "m2"
    hurt.update(dist2=9)
    args["target"] = "nearest_hostile"
    assert proposal() == "m2"
    args.update(target="zombie", near=[10, 64, -3.5])
    assert proposal() == "m2"
    args.pop("near")
    hurt["health"] = 0
    assert proposal() == "m2"
