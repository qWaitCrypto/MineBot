"""The same world can support different plans. No creature or ore starts a job."""

import pytest

from minebot.app import act_frame, ladder_view, ledger, reflex_question as rq
from minebot.app.life_profile import normalize_project
from tests.unit.test_continuity import make_loop
from tests.unit.test_need_ledger import _facts, _need


def jobs(when, *, item="feather"):
    other = [
        normalize_project(
            _need(
                k,
                intent=f"4 {k} in the bag",
                program={"code": f"collect_resource(item='{k}', count=4)"},
                measure={"count": k, "target": 4},
            ),
            {},
        )
        for k in ("sand", "dirt", "coal", "cobblestone")
    ]
    last = normalize_project(
        _need(
            "supplies",
            intent=f"8 {item} in the bag",
            when=when,
            why="Private plan for the east camp",
            measure={"count": item, "target": 8},
            program={
                "code": "engage_entity(target='chicken', within=12)"
                if item == "feather"
                else f"collect_resource(item='{item}', count=8)"
            },
        ),
        {},
    )
    return {"projects": other + [last]}


def flock(when, **extra):
    facts = {
        **_facts(iron_sword=1),
        "food": 20,
        "life_profile": jobs(when),
        "entities": [dict(id=f"bird{i}", type="chicken", pos=[i, 64, 0], dist=i,
                          health=4, in_sight=True, hostile=False) for i in range(2, 6)],
        **extra,
    }
    facts["needs"] = ledger.needs_view(facts)
    return facts


def work_choices(request):
    questions = request["questions"]
    choices = questions.get("q", questions["act"])["criteria"]
    return {k: v for k, v in choices.items() if k.startswith("need_") or k == "stay"}


def idle(facts):
    loop = make_loop()
    return loop._idle_frame(facts, loop._idle_options(facts))


TRIP = "The expedition needs arrows before leaving and the flock here can be hunted."
FARM = "Only hunt wild flocks away from home. Keep this flock for breeding at the farm."


def test_only_required_lower_bounds_are_item_gaps():
    measure = {"holds": {"all": [
        {"item": "minecraft:bow"},
        {"item": "arrow", "at_least": 5},
        {"all": [{"item": "arrow", "at_least": 16}, {"item": "food", "at_least": 6}]},
        {"item": "dirt", "at_most": 2},
        {"any": [{"item": "flint"}, {"item": "fire_charge"}]},
        {"not": {"item": "gold_ingot"}},
        {"health": {"at_least": 18}},
    ]}}
    facts = _facts(bow=1, arrow=3, bread=2)
    assert ledger.item_gaps(measure, facts) == {"bow": 0, "arrow": 13, "food": 4}
    for flag in ({"stale": True}, {"missing": True}, {"inventory_complete": False},
                 {"inventory_includes_selected": False}):
        assert ledger.item_gaps(measure, {**facts, **flag}) == {}
    for other in (None, {"count": "y", "target": 70},
                  {"count": "stone", "target": 4, "box": [[0, 0, 0], [1, 1, 1]]}):
        assert ledger.item_gaps(other, facts) == {}
    store = [{"kind": "container", "items": {"arrow": 7}}, {"kind": "container", "items": {"arrow": 3}, "gone": True}]
    stock = {"count": "arrow", "target": 16, "include_stored": True}
    assert ledger.item_gaps(stock, {**facts, "remembered": store}) == {"arrow": 6}


def test_measured_supplies_are_visible_only_while_that_part_is_short():
    profile = jobs(TRIP)
    job = profile["projects"][-1]
    job["measure"] = {"holds": {"all": [{"item": "feather", "at_least": 4}, {"item": "bow"}]}}
    facts = flock(TRIP, life_profile=profile, inventory={"feather": 1})
    request = idle(facts).request
    assert "need_supplies" in work_choices(request)
    assert "4 chicken" in request["state"]["resources"]
    assert "feather" in request["state"]["resources"]
    assert "Possible drop: bow" not in request["state"]["resources"]
    assert facts["needs"][-1]["state"]["gap"] == 1
    # With the bow still missing, the project remains available even without a live feather source.
    for change in ({"inventory": {"feather": 4}}, {"inventory_complete": False}):
        assert "need_supplies" in work_choices(idle(flock(TRIP, life_profile=profile, **change)).request)
    for change in ({"scope_blocked": {"supplies": True}}, {"ladder_states": {"supplies": "running"}}):
        other = flock(TRIP, life_profile=profile, **change)
        assert "need_supplies" not in work_choices(idle(other).request)


def test_a_tracked_flock_behind_a_wall_doesnt_displace_a_job_but_the_agent_still_knows():
    hidden = [dict(type="chicken", nearest_dist=53, dist2=2809, in_sight=False, health=4)]
    facts = flock(TRIP, entities=hidden)
    assert "out of sight" in ledger.need_line(facts["needs"][-1])
    assert "need_supplies" in work_choices(idle(facts).request)
    assert "need_cobblestone" in work_choices(idle(facts).request)
    # A single job and a larger menu describe the same observation.
    profile = jobs(TRIP)
    profile["projects"] = profile["projects"][-1:]
    options = idle(flock(TRIP, entities=hidden, life_profile=profile)).request
    assert "need_supplies" in work_choices(options)
    assert "out of sight" in options["state"]["resources"]
    visible = dict(type="chicken", nearest_dist=5, dist2=25, in_sight=True, health=4)
    mixed = idle(flock(TRIP, entities=[*hidden, visible])).request
    assert "need_supplies" in work_choices(mixed)
    assert "2 chicken" in mixed["state"]["resources"] and "1 out of sight" in mixed["state"]["resources"]


def test_category_shortages_show_the_product_that_counts_and_do_not_claim_a_filled_stomach():
    profile = jobs(TRIP)
    profile["projects"][-1]["measure"] = {
        "holds": {"all": [{"item": "food", "at_least": 6}, {"hunger": {"at_least": 18}}]}}
    seen = [dict(type="pig", in_sight=True, nearest_dist=4, health=10),
            dict(type="item", item="bread", item_count=2, pos=[1, 64, 0]),
            dict(type="item", item="rotten_flesh", pos=[0, 64, 1])]
    short = flock(TRIP, life_profile=profile, food=10, inventory={"bread": 2}, entities=seen)
    line = ledger.need_line(short["needs"][-1])
    assert "1 pig" in line and "2 bread" in line and "food (4 short)" in line
    assert "rotten_flesh" not in line
    ready = flock(TRIP, life_profile=profile, food=10, inventory={"bread": 6}, entities=seen)
    state = ready["needs"][-1]["state"]
    assert state["gap"] == 1 and not state.get("observed_sources") and not state.get("observed_drop")


def test_alternatives_and_restrictions_do_not_become_independent_hunting_requests():
    for guard in ({"any": [{"item": "feather"}, {"item": "arrow"}]},
                  {"item": "feather", "at_most": 2}, {"not": {"item": "feather"}}):
        profile = jobs(FARM)
        profile["projects"][-1]["measure"] = {"holds": guard}
        facts = flock(FARM, life_profile=profile)
        assert "observed_sources" not in facts["needs"][-1]["state"]


def test_flock_is_a_choice_with_the_agents_conditions_not_an_order():
    for condition in [TRIP, FARM]:
        facts = flock(condition)
        frame = idle(facts)
        options = work_choices(frame.request)
        assert list(options) == ["need_sand", "need_dirt", "need_coal", "need_cobblestone", "need_supplies", "stay"]
        state = frame.request["state"]
        assert condition in state["plan"] and "4 chicken" in state["plan"]
        assert condition in state["resources"] and "4 chicken" in state["resources"]
        assert "chicken: 4" in state["animals"]
        assert "condition is met" not in options["need_supplies"]
        assert "Private plan" not in str(frame.request)
        words = ladder_view.ladder_section(
            {"profile": facts["life_profile"]}, lambda item: {}, needs=facts["needs"]
        )
        assert condition in words and "Private plan" in words and "4 chicken" in words
        for chosen in options:
            raw = {"answers": {"act": {"choice": chosen}}}
            assert act_frame.choice(raw, frame).choice == chosen
        raw["answers"]["act"]["choice"] = "need_unwritten"
        assert act_frame.choice(raw, frame) == rq.UNKNOWN


@pytest.mark.parametrize(
    "change",
    [
        {"scope_blocked": {"supplies": True}},
        {"inventory": {"feather": 8}},
        {"ladder_states": {"supplies": "running"}},
    ],
)
def test_source_never_reopens_work_or_overrules_admission(change):
    options = work_choices(idle(flock(TRIP, **change)).request)
    assert list(options)[-1] == "need_cobblestone" and "need_supplies" not in options


def test_memory_is_not_a_live_opportunity_and_no_source_is_a_drop():
    for want, what in (("feather", "chicken"), ("flint", "gravel"), ("string", "spider"), ("leather", "cow")):
        facts = flock(
            TRIP,
            entities=[],
            remembered=[dict(kind="sight", what=what, pos=[5, 64, 0])],
            life_profile=jobs(TRIP, item=want),
        )
        state = facts["needs"][-1]["state"]
        assert "source" not in state and state["possible_source"]["what"] == what and state["have"] == 0
        assert "need_supplies" in rq.ladder_options(facts, facts["life_profile"])
    facts = flock(
        TRIP,
        entities=[],
        exposed_ores=[{"block": "deepslate_redstone_ore", "pos": [2, 64, 0]}],
        life_profile=jobs("For the workshop circuit.", item="redstone"),
    )
    frame = idle(facts)
    assert "need_supplies" in work_choices(frame.request)
    assert "redstone_ore" in frame.request["state"]["resources"]


def test_protection_still_owns_the_act_and_a_single_job_is_named():
    facts = flock(TRIP, food=12, inventory={"cooked_beef": 3}, health=10, health_before=14)
    frame = idle(facts)
    raw = {"answers": {"act": {"choice": "eat"}, "q": {"choice": "need_supplies"}}}
    assert act_frame.choice(raw, frame).choice == "eat"
    facts["life_profile"]["projects"] = facts["life_profile"]["projects"][-1:]
    facts["needs"] = ledger.needs_view(facts)
    frame = idle(facts)
    assert TRIP in frame.request["state"]["plan"]
    assert set(work_choices(frame.request)) == {"need_supplies", "stay"}
    assert act_frame.choice(raw, frame).choice == "eat"
    raw["answers"]["act"]["choice"] = "need_supplies"
    assert act_frame.choice(raw, frame).choice == "need_supplies"
    raw["answers"]["act"]["choice"] = "stay"
    assert act_frame.choice(raw, frame).choice == "stay"


def test_one_read_distinguishes_installation_from_output_and_tracks_changes():
    from minebot.app.life_profile import check_measure

    box = [[0, 64, 0], [1, 64, 0]]
    wall = check_measure(dict(count="stone", target=1, box=box))
    lamp = check_measure(dict(count="redstone_lamp", target=1, box=box))
    lit = check_measure(dict(lamp, properties={"lit": True}))
    facts = _facts(redstone_lamp=20, stone=10)
    projects = [_need(str(i), measure=m) for i, m in enumerate([lit, lamp, wall, lit])]
    [request] = ledger.boxes_to_read(facts, {"projects": projects})
    assert len(request["filters"]) == 1
    for value, expected_gap in [("false", 1), ("true", 0), ("false", 1), (None, None)]:
        cells = [dict(type="minecraft:stone"), dict(type="redstone_lamp", properties={"lit": value})]
        facts["measured_boxes"] = [ledger.box_reading(request, cells)]
        assert ledger.measure_reading(lamp, facts)["gap"] == ledger.measure_reading(wall, facts)["gap"] == 0
        reading = ledger.measure_reading(lit, facts)
        if expected_gap is None:
            assert reading is None
        else:
            assert reading["gap"] == expected_gap
            assert "lit=true" in ledger.gap_words(lit, reading)
    facts["measured_boxes"] = [ledger.box_reading(request, cells[:1])]
    assert ledger.measure_reading(lit, facts) is None
    facts["dimension"] = "minecraft:the_nether"
    assert ledger.measure_reading(wall, facts) is None


def test_same_sample_reports_the_same_range_in_programs_and_active_entity_reads():
    import copy
    from minebot.app.body_capability_tools import nearby_entities_observation_projector
    from minebot.app.body_program import program_facts

    raw = [
        {"type": "chicken", "nearest_dist": 11.59, "dist2": 138.51},
        {"type": "skeleton", "dist2": 25},
        {"type": "item", "dist": 0},
        {"type": "end_crystal", "pos": [2, 70, 6]},
    ]
    before = copy.deepcopy(raw)
    explicit = nearby_entities_observation_projector("", {"data": {"entities": raw}})["entities"]
    program = program_facts({"entities": raw})["entities"]
    assert [e.get("distance") for e in program] == [e.get("distance") for e in explicit] == [11.59, 5, 0, None]
    assert program[0]["dist2"] == 138.51
    assert program_facts({})["entities"] is None
    assert program_facts({"nearby_entities": [], "entities": raw})["entities"] == []
    program[-1]["pos"][1] = 0
    assert raw == before


def test_flock_round_with_client_ranges_at_the_edge_of_the_reserve():
    from minebot.app.skills import SkillCatalog
    from tests.unit.test_template_rounds import World, mob, run_round

    class ClientWorld(World):
        async def facts(self):
            sample = self.frame()
            for e in sample["entities"]:
                e["dist2"] = e.pop("dist") ** 2
            return sample

    code = SkillCatalog().load("food-and-hunting").body.split("```python\n")[1].split("```")[0]
    birds = [mob("chicken", i, nearest_dist=d) for i, d in enumerate((11.59, 9.62, 10.5), start=9)]
    world = ClientWorld(dict(iron_sword=1), mobs=birds, drops={"chicken": {"feather": 2}})
    job = dict(id="supplies", intent=TRIP, program={"code": code})
    run = run_round(job, world)
    assert run.status.value == "completed", run.summary()
    assert len(world.entities) == 2 and world.bag["feather"] == 2
    run = run_round(job, world)
    assert run.status.value == "completed" and len(world.entities) == 2


def test_block_properties_are_not_an_inventory_test():
    from minebot.app.life_profile import LifeProfileError, check_measure

    with pytest.raises(LifeProfileError):
        check_measure(dict(count="redstone_lamp", target=1, properties={"lit": "true"}))


@pytest.mark.parametrize(
    "stock,birds,yield_each,expected_taken", [(4, 6, 2, 2), (0, 4, 1, 2), (0, 7, 0, 3), (0, 2, 1, 0)]
)
def test_agent_authored_round_stops_at_actual_pickups_reserve_or_effort(
    stock, birds, yield_each, expected_taken
):
    from minebot.app.skills import SkillCatalog
    from tests.unit.test_template_rounds import World, mob, run_round

    code = SkillCatalog().load("food-and-hunting").body.split("```python\n")[1].split("```")[0]
    world = World(
        dict(feather=stock, iron_sword=1),
        mobs=[mob("chicken", i + 1) for i in range(birds)],
        drops={"chicken": {"feather": yield_each}},
    )
    facts = flock(TRIP, **world.frame())
    job = facts["life_profile"]["projects"][-1]
    job["program"] = {"code": code}
    frame = idle(facts)
    picked = act_frame.choice(
        {"answers": {"act": {"choice": "need_supplies"}}}, frame
    )
    assert ledger.chosen_need(picked.choice) == job["id"]
    run = run_round(job, world)
    assert run.status.value == "completed", run.summary()
    assert len(world.entities) == birds - expected_taken
    assert ledger.measure_reading(job["measure"], world.frame())["have"] == stock + expected_taken * yield_each


def test_a_paused_hunt_cannot_start_by_fallback_even_when_first():
    facts = flock(FARM)
    projects = facts["life_profile"]["projects"]
    projects.reverse()
    projects[0]["status"] = "paused"
    facts["needs"] = ledger.needs_view(facts)
    frame = idle(facts)
    assert frame.go_on == "need_cobblestone"
    assert "need_supplies" not in work_choices(frame.request)
    assert "resources" not in frame.request["state"]


def test_gravel_batch_only_counts_new_flint_and_retries_the_actual_deficit():
    from minebot.body.cluster_collection import collect_native_cluster
    from minebot.body.resource_collection import ResourceCollectionConfig
    from minebot.brain.composition import resource_plan_for
    from minebot.contract import Event
    from tests.unit.test_resource_collection_runtime import NativeResourceBody

    class Gravel(NativeResourceBody):
        def await_action_terminal(self, action_id, timeout_s):
            self.counts["gravel"] = self.counts.get("gravel", 0) + 5
            self.counts["flint"] += next(self.yields)
            return Event(
                seq=1,
                tick=1,
                bot=self.bot_name,
                name="collectCompleted",
                data={"success": True, "stopped_reason": "completed"},
            )

    body = Gravel([])
    body.counts.update(flint=3, stone_shovel=1)
    body.yields = iter([0, 2, 3])
    plan = resource_plan_for("flint")
    result = collect_native_cluster(
        body,
        block_types=plan.block_types,
        expected_drops=plan.expected_drops,
        remaining_count=8 - body.counts["flint"],
        dry=False,
        config=ResourceCollectionConfig(max_wall_s=60),
    )
    assert result.success and result.metrics["collected"] == 5
    assert [a.params["quantity"] for a in body.actions] == [5, 5, 3]
    assert all(a.params["item"] == "flint" and a.params["blocks"] == ["gravel"] for a in body.actions)


def test_a_goal_and_an_immediate_call_do_not_give_decision_a_repeatable_method():
    facts = flock(TRIP)
    goal = facts["life_profile"]["projects"][-1]
    method = goal.pop("program")
    once = dict(goal, id="once", one_call=True, program=method)
    profile = {"projects": [goal, once]}
    facts["life_profile"] = profile
    facts["needs"] = ledger.needs_view(facts)
    text = ladder_view.ladder_section({"profile": profile}, lambda item: {}, needs=facts["needs"])
    assert "Programs attached to 0 of 1 listed active needs" in text and "4 chicken" in text
    assert not rq.ladder_options(facts, profile)
    goal["program"] = method
    facts["needs"] = ledger.needs_view(facts)
    text = ladder_view.ladder_section({"profile": profile}, lambda item: {}, needs=facts["needs"])
    assert "Programs attached to 1 of 1 listed active needs" in text
    assert list(rq.ladder_options(facts, profile)) == ["need_supplies"]


def test_no_ledger_is_the_normal_case_when_only_immediate_calls_exist():
    from minebot.app import fact_view

    once = dict(jobs(TRIP)["projects"][-1], one_call=True)
    for projects in ([], [once]):
        profile = {"projects": projects}
        view = fact_view.with_needs(_facts(), profile)
        assert fact_view.need_rows(view) is None
        text = ladder_view.ladder_section(
            {"profile": profile}, lambda item: {}, needs=fact_view.need_rows(view)
        )
        assert "Programs attached to 0 of 0 listed active needs" in text and "update_life_project" in text


def test_workshop_stock_closes_the_same_need_despite_ore_in_view():
    profile = jobs("For the workshop circuit", item="redstone")
    project = profile["projects"][-1]
    project["measure"]["include_stored"] = True
    chest = dict(kind="container", block="chest", pos=[1, 64, 1], items={"redstone": 8})
    facts = flock(
        TRIP,
        life_profile=profile,
        entities=[],
        remembered=[chest],
        exposed_ores=[{"block": "redstone_ore", "pos": [2, 64, 0]}],
    )
    assert facts["needs"][-1]["state"]["gap"] == 0
    assert "need_supplies" not in work_choices(idle(facts).request)
    chest["items"]["redstone"] = 7
    facts["needs"] = ledger.needs_view(facts)
    assert facts["needs"][-1]["state"]["gap"] == 1
    assert "need_supplies" in work_choices(idle(facts).request)


def test_same_wall_stock_is_not_the_built_wall_and_always_on_does_not_pass_both_inputs():
    from minebot.app.life_profile import check_measure

    wall = check_measure(dict(count="cobblestone", target=4, box=[[1, 64, 0], [4, 64, 0]]))
    facts = _facts(cobblestone=4)
    for kind, gap in (("air", 4), ("cobblestone", 0)):
        facts["measured_boxes"] = [ledger.box_reading(dict(wall, dimension="overworld"), [dict(type=kind)] * 4)]
        assert ledger.measure_reading(wall, facts)["gap"] == gap

    for outputs, expected in [((False, True, False), True), ((True, True, True), False)]:
        gaps = []
        for switch, lit in zip((False, True, False), outputs):
            measure = check_measure(
                dict(count="redstone_lamp", target=1, box=[[0, 64, 0], [0, 64, 0]], properties={"lit": switch})
            )
            [request] = ledger.boxes_to_read(facts, {"projects": [_need("lamp", measure=measure)]})
            facts["measured_boxes"] = [
                ledger.box_reading(request, [dict(type="redstone_lamp", properties={"lit": lit})])
            ]
            gaps.append(ledger.measure_reading(measure, facts)["gap"])
        assert (gaps == [0, 0, 0]) is expected


def test_encounter_sees_public_conditions_but_cannot_dispatch_a_job():
    loop = make_loop()
    for condition in (FARM, TRIP):
        facts = flock(condition)
        controller = loop.encounter_controller
        controller.start(facts)
        options = loop._idle_options(facts)
        frame = loop._idle_frame(facts, options, encounter=controller)
        assert condition.rstrip(".") in frame.request["state"]["plan"]
        assert "Private plan" not in str(frame.request)
        assert "need_supplies" not in str(frame.request["questions"])
        assert "cobblestone" in frame.request["state"]["plan"]
        controller.finish("cancelled","test")


def test_opportunity_and_condition_read_the_same_living_animals():
    sample = [
        dict(type="chicken", pos=[2, 64, 0], dist=2, health=0),
        dict(type="chicken", pos=[3, 64, 0], dist=3, health=4, alive=False),
        dict(type="chicken", pos=[5, 64, 0], dist=5, health=4),
    ]
    facts = flock(TRIP, nearby_entities=sample)
    assert facts["needs"][-1]["state"]["observed_sources"] == {"chicken": 1}
    assert "chicken: 1" in rq.animals_sentence(facts)
    for other in (flock(TRIP, nearby_entities=[]), flock(TRIP, entities=sample[:2])):
        assert "observed_sources" not in other["needs"][-1]["state"]
        assert "need_supplies" in rq.ladder_options(other, facts["life_profile"])


def test_a_partial_entity_sample_does_not_assert_the_opposite_of_a_sighting():
    facts = flock(TRIP, entities=[dict(type="chicken", pos=[3, 64, 0], dist=3)])
    state = idle(facts).request["state"]
    assert "1 chicken" in state["resources"]
    assert "No animal" not in str(state.get("animals"))


def test_a_drop_beside_the_flock_is_evidence_and_never_an_extra_order_or_an_owned_item():
    feather = {"id": "f", "type": "item", "item": "feather", "item_count": 3,
               "pos": [4.2, 64.0, -1.5], "tracked_s": 208}
    chickens = flock(FARM)["entities"]
    facts = flock(FARM, entities=[*chickens, feather])
    frame = idle(facts)
    state = frame.request["state"]
    assert "3 feather at [4, 64, -2]" in state["resources"] and "tracked for at least 3 min" in state["resources"]
    assert FARM in state["resources"] and "4 chicken" in state["resources"]
    assert facts["needs"][-1]["state"]["gap"] == 8
    assert "3 feather" in ledger.need_line(facts["needs"][-1])
    assert list(work_choices(frame.request)) == list(work_choices(idle(flock(FARM)).request))
    assert "3 feather" not in ledger.current_supplies(facts, {"stay": "Wait."})
    later = flock(FARM, entities=[*chickens, {**feather, "tracked_s": 209}])
    assert idle(later).request == frame.request
    for changes in ({"nearby_entities": []}, {"stale": True}, {"entities": [{**feather, "left_behind": True}]}):
        next_facts = {**facts, **changes}
        item = ledger.needs_view(next_facts)[-1]
        assert "3 feather at" not in ledger.need_line(item)
