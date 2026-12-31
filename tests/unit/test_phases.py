"""Phases in the ladder: the Overworld's day, dusk and night from the clock,
the Nether and the End with no day or night; which phases an item belongs
to, read from its where; what the frames say and offer when the phase turns."""
from minebot.app import guards
from minebot.app import ladder_view
from minebot.app import reflex_question as rq
from minebot.app.life_profile import phase_reminder, project_from_template

DAY, DUSK, NIGHT = 6000, 12500, 18000
OVERWORLD, NETHER, END = "minecraft:overworld", "minecraft:the_nether", "minecraft:the_end"


def _item(item_id, where=None, **extra):
    item = {"id": item_id, "intent": f"{item_id} is done", "status": "active",
            "program": {"code": "fake()", "timeout_s": 60}, **extra}
    if where is not None:
        item["where"] = where
    return item


# -- 1. phase as a fact ---------------------------------------------------------

def test_phase_of_reads_the_clock_in_the_overworld_and_the_dimension_elsewhere():
    assert rq.phase_of({"time": DAY, "dimension": OVERWORLD}) == "day"
    assert rq.phase_of({"time": DUSK}) == "dusk"
    assert rq.phase_of({"time": NIGHT, "dimension": "overworld"}) == "night"
    assert rq.phase_of({"time": NIGHT, "dimension": NETHER}) == "nether"
    assert rq.phase_of({"dimension": END}) == "end"
    assert rq.phase_of({}) is None


def test_the_daylight_predicate_does_not_hold_in_the_nether_or_the_end():
    for phases in ("night", ["day", "dusk", "night"]):
        assert guards.evaluate({"daylight": phases}, {"time": NIGHT, "dimension": NETHER}) == guards.DOES_NOT_HOLD
        assert guards.evaluate({"daylight": phases}, {"time": DAY, "dimension": END}) == guards.DOES_NOT_HOLD
    assert guards.evaluate({"daylight": "night"}, {"time": NIGHT, "dimension": OVERWORLD}) == guards.HOLDS
    assert guards.evaluate({"not": {"daylight": "night"}}, {"time": NIGHT, "dimension": NETHER}) == guards.HOLDS


def test_the_dimension_predicate():
    nether = {"dimension": NETHER}
    assert guards.evaluate({"dimension": "nether"}, nether) == guards.HOLDS
    assert guards.evaluate({"dimension": ["overworld", "end"]}, nether) == guards.DOES_NOT_HOLD
    assert guards.evaluate({"dimension": "overworld"}, {"dimension": "overworld"}) == guards.HOLDS
    assert guards.evaluate({"dimension": "nether"}, {"time": DAY}) == guards.UNKNOWN
    assert guards.check({"dimension": "nether"}) == [] and guards.check({"dimension": ["end", "overworld"]}) == []
    assert "dimension must be overworld, nether or end" in guards.check({"dimension": "the_nether"})[0]
    assert guards.evaluate({"dimension": "the_nether"}, nether) == guards.UNKNOWN


def test_open_sky_and_beds_the_body_placed():
    under = {"surface": {"sky": "blocked", "blocked_y": 70, "blocked_by": "stone"}}
    assert guards.evaluate({"open_sky": False}, under) == guards.HOLDS
    assert guards.evaluate({"open_sky": True}, under) == guards.DOES_NOT_HOLD
    assert guards.evaluate({"open_sky": True}, {}) == guards.UNKNOWN
    assert "open_sky must be true or false" in guards.check({"open_sky": "yes"})[0]
    facts = {"position": [0.5, 64, 0.5], "own_beds": [{"pos": [10, 64, 0], "block": "minecraft:red_bed"}]}
    assert guards.evaluate({"near_block": "bed", "within": 16}, facts) == guards.HOLDS
    assert guards.evaluate({"near_block": "bed", "within": 4}, facts) == guards.UNKNOWN
    # "any" is any furnace, as before: a bed is not one.
    assert guards.evaluate({"near_block": "any"}, facts) == guards.UNKNOWN
    assert guards.check({"near_block": "bed", "within": 64}) == []


def test_the_nether_frame_says_there_is_no_day_or_night():
    facts = {"time": NIGHT, "dimension": NETHER, "position": [0, 64, 0], "health": 20, "food": 20}
    said = rq.idle_state(facts, rq.idle_options(facts))["daylight"]
    assert said == ("There is no day or night in the Nether: the clock does not change it, and a bed explodes when "
                    "it is used here.")


# -- 2. which phases an item belongs to ------------------------------------------

def test_no_phase_restriction_means_any_hour():
    assert guards.item_phases(_item("a")) == guards.DEFAULT_PHASES == set(guards.PHASE_KEYS)
    assert guards.item_phases(_item("b", {"item": "torch"})) == guards.DEFAULT_PHASES


def test_an_items_phases_are_read_from_its_where():
    assert guards.item_phases(_item("night", {"daylight": ["dusk", "night"]})) == {"dusk", "night"}
    assert guards.item_phases(_item("n", {"dimension": "nether"})) == {"nether"}
    assert guards.item_phases(_item("o", {"dimension": "overworld"})) == {"day", "dusk", "night"}
    assert guards.item_phases(_item("a", {"any": [{"item": "cooked_beef"}, {"daylight": "night"}]})) == set(
        guards.PHASE_KEYS)


def _night_menu(items, phase_facts):
    # Default items of the Body's: each is offered in its phases.
    profile = {"projects": [{**item, "owner": "body"} for item in items]}
    return [key.removeprefix("need_") for key in rq.ladder_options(phase_facts, profile)]


def test_at_dusk_and_night_only_items_of_that_phase_are_offered():
    items = [_item("wood"), _item("cell", {"daylight": ["dusk", "night"]}), _item("rods", {"dimension": "nether"}),
             _item("rest", {"daylight": "night"})]
    assert _night_menu(items, {"time": DAY, "dimension": OVERWORLD}) == ["wood"]
    assert _night_menu(items, {"time": DUSK, "dimension": OVERWORLD}) == ["wood", "cell"]
    assert _night_menu(items, {"time": NIGHT, "dimension": OVERWORLD}) == ["wood", "cell", "rest"]
    assert _night_menu(items, {"time": NIGHT, "dimension": NETHER}) == ["wood", "rods"]
    assert _night_menu(items, {"dimension": END}) == ["wood"]
    # Unknown phase: nothing is left out for it; counted without wheres, every phase.
    assert _night_menu(items, {}) == ["wood", "cell", "rods", "rest"]
    assert len(rq.ladder_options({"time": NIGHT}, {"projects": [{**item, "owner": "body"} for item in items]},
                                 checked=False)) == 4


def test_the_receipt_reminds_when_the_words_say_night_and_the_where_does_not():
    said = phase_reminder({"id": "cell", "intent": "seal in before dark", "when": "at nightfall", "where": {"daylight": "day"}})
    assert said and "is not offered at dusk or at night" in said[0] and '{"daylight": ["dusk", "night"]}' in said[0]
    assert phase_reminder({"id": "cell", "intent": "天黑前封住自己"}) == []
    assert phase_reminder({"id": "c", "intent": "seal in at night", "where": {"daylight": "night"}}) == []
    assert phase_reminder({"id": "w", "intent": "cut wood", "when": "it is day"}) == []


# -- 3. the default items fit by the facts --------------------------------------

def _calls(item, facts):
    from tests.unit.test_floor_programs import run_item
    return [name for name, args in run_item(item, facts).calls]


def test_cover_digs_in_and_closes_the_shaft_above_the_head():
    item = project_from_template({"id": "cover", "template": "hostile-survival/cover"})
    assert "where" not in item and "standing" not in item
    facts = {"time": DUSK, "inventory": {"cobblestone": 10}, "position": [0.5, 64, 0.5]}
    assert _calls(item, facts) == ["dig_down", "place_block"]


def test_sleep_and_night_rest_fit_by_the_facts():
    sleep = project_from_template({"id": "sleep", "template": "hostile-survival/sleep", "where": {"daylight": "night"}})
    carried = {"time": NIGHT, "inventory": {"white_bed": 1}, "inventory_complete": True,
               "inventory_includes_selected": True, "position": [0, 64, 0]}
    assert guards.evaluate(sleep["where"], carried) == guards.HOLDS
    assert guards.evaluate(sleep["where"], {**carried, "dimension": NETHER}) == guards.DOES_NOT_HOLD
    assert guards.evaluate(sleep["where"], {**carried, "time": DAY}) == guards.DOES_NOT_HOLD
    assert _calls(sleep, carried) == ["place_bed_and_sleep"]
    own = {**carried, "inventory": {}, "own_beds": [{"pos": [3, 64, 0], "block": "white_bed"}]}
    assert guards.evaluate(sleep["where"], own) == guards.HOLDS and _calls(sleep, own) == ["go_to_bed"]
    rest = project_from_template({"id": "rest", "template": "hostile-survival/rest", "where": {"open_sky": False}})
    from tests.unit.test_floor_programs import run_item
    assert run_item(rest, {"health": 12}).waits[0]["deadline"] == 600
    sealed = {"time": NIGHT, "surface": {"sky": "blocked", "blocked_y": 70, "blocked_by": "stone"}}
    assert guards.evaluate(rest["where"], sealed) == guards.HOLDS
    assert guards.evaluate(rest["where"], {**sealed, "surface": {"sky": "open"}}) == guards.DOES_NOT_HOLD


def test_blaze_rods_belongs_to_the_nether():
    rods = project_from_template({"id": "blaze-rods", "template": "nether-expedition/blaze-rods", "where": {"dimension": "nether"}})
    assert guards.evaluate(rods["where"], {"time": DAY, "dimension": OVERWORLD}) == guards.DOES_NOT_HOLD
    assert guards.item_phases(rods) == {"nether"}


# -- 4. the phase turns while an item runs ---------------------------------------

def test_a_running_day_item_hears_that_dusk_has_begun():
    day_item = _item("wood", {"daylight": "day"})
    assert rq.phase_change_sentence(day_item, {"time": DUSK}) == "Dusk has begun; this work belongs to the day."
    assert rq.phase_change_sentence(day_item, {"time": NIGHT}) == "Night has fallen; this work belongs to the day."
    assert rq.phase_change_sentence(day_item, {"time": DAY}) is None
    assert rq.phase_change_sentence(_item("wood"), {"time": NIGHT, "dimension": NETHER}) is None
    night_item = _item("cell", {"daylight": ["dusk", "night"]})
    assert rq.phase_change_sentence(night_item, {"time": DAY}) == "Day has come; this work belongs to dusk and the night."
    assert rq.phase_change_sentence(night_item, {"dimension": NETHER}) == (
        "The Body is in the Nether, where there is no day or night; this work belongs to the Overworld.")
    assert rq.phase_change_sentence(_item("rods", {"dimension": "nether"}), {"time": DAY}) == (
        "Day has come; this work belongs to the Nether.")


def test_the_running_frame_offers_this_phases_items_and_decision_chooses():
    profile = {"projects": [_item("wood", {"daylight": "day"}), _item("cell", {"daylight": ["dusk", "night"]}),
                            _item("rest", {"daylight": "night"})]}
    facts = {"time": DUSK, "life_profile": profile, "ladder_states": {"wood": "running"}}
    state, options = rq.project_frame({"current_work": "x"}, {"keep_going": "Keep going.", "call_agent": "Hand back."},
                                      facts, running="wood")
    assert state["phase_change"] == "Dusk has begun; this work belongs to the day."
    assert list(options) == ["keep_going", "need_cell", "put_down", "call_agent"]
    assert options["need_cell"].startswith("Leave what I am doing and work on my project “cell”")
    # In its own phase nothing is added.
    state, options = rq.project_frame({}, {"keep_going": "k"}, {**facts, "time": DAY}, running="wood")
    assert "phase_change" not in state and list(options) == ["keep_going", "put_down"]


def test_across_owners_the_running_frame_offers_only_what_may_take_the_body():
    """The Agent's item claims the Body as agent_work, the Body's floor item as body_work. At
    dusk the floor's shelter is not offered in place of the Agent's running day item (body_work waits for
    agent_work); the Agent's own dusk item is offered in place of the floor's day item (agent_work takes body_work)."""
    agent_day, agent_dusk = _item("wood", {"daylight": "day"}), _item("cell", {"daylight": ["dusk", "night"]})
    floor_day = _item("floor-wood", {"daylight": "day"}, owner="body")
    floor_dusk = _item("floor-cell", {"daylight": ["dusk", "night"]}, owner="body")

    def offered(running, *others):
        profile = {"projects": [running, *others]}
        facts = {"time": DUSK, "life_profile": profile, "ladder_states": {running["id"]: "running"}}
        return [key for key in rq.project_frame({}, {"keep_going": "k"}, facts, running=running["id"])[1]
                if key.startswith("need_")]

    assert offered(agent_day, floor_dusk) == []
    assert offered(floor_day, agent_dusk) == ["need_cell"]
    # Within one owner the phase still picks.
    assert offered(agent_day, agent_dusk) == ["need_cell"]
    assert offered(floor_day, floor_dusk) == ["need_floor-cell"]


# -- the ladder section ---------------------------------------------------------------

def test_the_ladder_section_says_the_phase():
    text = ladder_view.ladder_section({"profile": {"projects": []}}, lambda item: {}, now=200.0, phase="night")
    assert "PHASE: night in the Overworld; day comes at about 23460." in text
    assert "PHASE" not in ladder_view.ladder_section({"profile": {"projects": []}}, lambda item: {}, now=200.0)
