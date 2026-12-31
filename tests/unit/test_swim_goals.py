"""The swim tool's water goals and protection's water options."""

from minebot.app import reflex_question as rq
from minebot.app.body_tool_catalog import canonical_body_tool_names
from minebot.app.client_body_tools import client_body_tools, swim_goal_holds
from minebot.app.direct_call_supervision import CallSupervisor
from minebot.contract import Result
from minebot.contract.messages import Event


def facts(*, pos=(4.5, 64.0, 2.5), in_water=True, head_under=False, on_ground=False, **extra):
    return {"position": list(pos), "in_water": in_water, "submerged": head_under, "on_ground": on_ground,
            "snapshot_id": "s", "sampled_at_ms": 2, **extra}


class SwimBody:
    """Executes one swim action, answers its terminal, then the Body read after it."""

    def __init__(self, terminal, after):
        self.terminal, self.after, self.actions = terminal, after, []

    def execute(self, action):
        self.actions.append(action)
        return Result(id=action.id, bot="b", type="result", ok=True, accepted=True, complete=False)

    def await_action_terminal(self, action_id, timeout_s=None):
        return Event(seq=1, tick=1, bot="b", name="swimDone", data=dict(self.terminal))

    def get_reflex_facts(self):
        return dict(self.after)


def swim(body, record_effect=None, **params):
    tool = next(tool for tool in client_body_tools(body, record_effect=record_effect) if tool.name == "swim")
    return tool.callable(params)


def test_the_work_record_settles_a_swim_on_the_read_after_the_move():
    import time

    from minebot.app.runtime_trace import RuntimeTrace
    from minebot.app.work_record import WorkRecordStore

    trace = RuntimeTrace()
    records = WorkRecordStore(trace.emit)
    done = {"stopped_reason": "completed", "completed": True, "target": None}
    after = facts(head_under=False, snapshot_id="after", sampled_at_ms=time.time() * 1000 + 50)
    result = swim(SwimBody(done, after), lambda check: records.record_effect("call-1", "agent_program", check),
                  goal="surface_and_hold")
    assert result.success
    events = [event for event in trace.events if event.get("event") == "work_record"]
    assert events, "the swim wrote no work record"
    last = events[-1]["record"]
    assert last["goal"]["domain"] == "water_goal" and last["goal"]["inputs"]["goal"] == "surface_and_hold"
    assert last["result"] == "completed" and last["effect_check"]["verdict"] == "proven"
    assert last["deciding_facts"]["head_under_water"] is False


def test_a_read_older_than_the_move_does_not_complete_a_swim():
    from minebot.app.runtime_trace import RuntimeTrace
    from minebot.app.work_record import WorkRecordStore

    records = WorkRecordStore(RuntimeTrace().emit)
    done = {"stopped_reason": "completed", "completed": True, "target": None}
    stale = facts(head_under=False, snapshot_id="old", sampled_at_ms=1000)
    result = swim(SwimBody(done, stale), lambda check: records.record_effect("call-2", "agent_program", check),
                  goal="surface_and_hold")
    assert not result.success
    assert result.reason == "goal_unobserved"
    assert result.metrics["goal_check"]["verdict"] == "unprovable"


def test_swim_is_one_client_tool_with_four_goals():
    assert "swim" in canonical_body_tool_names(stage="client")
    tool = next(tool for tool in client_body_tools(SwimBody({}, {})) if tool.name == "swim")
    assert tool.input_schema["properties"]["goal"]["enum"] == ["surface_and_hold", "swim_to", "dive", "go_ashore"]
    assert tool.sidecar.can_mutate_body


def test_surfacing_holds_with_the_head_out_and_never_needs_land():
    assert swim_goal_holds("surface_and_hold", {}, facts(head_under=False)) is True
    assert swim_goal_holds("surface_and_hold", {}, facts(head_under=True)) is False


def test_swim_to_holds_near_the_cell_at_the_depth_asked():
    surface = {"pos": [4, 64, 2], "depth": "surface"}
    assert swim_goal_holds("swim_to", surface, facts()) is True
    assert swim_goal_holds("swim_to", surface, facts(head_under=True)) is False
    assert swim_goal_holds("swim_to", surface, facts(pos=(9.5, 64, 2.5))) is False
    assert swim_goal_holds("swim_to", surface, facts(in_water=False, on_ground=True)) is False
    assert swim_goal_holds("swim_to", {**surface, "depth": "submerged"}, facts(head_under=True)) is True


def test_dive_holds_submerged_at_the_cell_the_body_named():
    assert swim_goal_holds("dive", {"dive_depth": 4}, facts(head_under=True, pos=(3.5, 61, 5.5), target=[3, 61, 5])) is True
    assert swim_goal_holds("dive", {"dive_depth": 4}, facts(head_under=False, pos=(3.5, 61, 5.5), target=[3, 61, 5])) is False
    assert swim_goal_holds("dive", {"pos": [3, 58, 5], "radius": 0}, facts(head_under=True, pos=(3.5, 61, 5.5))) is False


def test_go_ashore_holds_only_standing_dry():
    assert swim_goal_holds("go_ashore", {}, facts(in_water=False, on_ground=True)) is True
    assert swim_goal_holds("go_ashore", {}, facts(in_water=True, on_ground=True)) is False
    assert swim_goal_holds("go_ashore", {}, facts(in_water=False, on_ground=False)) is False


def test_unreadable_facts_do_not_settle_a_goal():
    assert swim_goal_holds("go_ashore", {}, {"position": [0, 0, 0]}) is None


def test_completion_is_the_read_after_the_move_not_the_movers_word():
    done = {"stopped_reason": "completed", "completed": True, "target": None}
    body = SwimBody(done, facts(head_under=False))
    result = swim(body, goal="surface_and_hold", hold_s=2)
    assert result.success
    assert result.metrics["goal_check"]["holds"] is True
    assert result.metrics["goal_check"]["snapshot_id"] == "s"
    assert body.actions[0].name == "swim" and body.actions[0].params["goal"] == "surface_and_hold"

    slid_back = swim(SwimBody(done, facts(head_under=True)), goal="surface_and_hold")
    assert not slid_back.success
    assert slid_back.reason == "goal_not_held_after_move"


def test_a_failed_move_stays_failed_with_its_facts():
    failed = {"stopped_reason": "swim_route_not_found", "shore": [9, 65, 2], "shore_blocks": 5.0, "air_s": 11.0}
    result = swim(SwimBody(failed, facts(head_under=True)), goal="swim_to", pos=[20, 64, 2])
    assert not result.success
    assert result.reason == "swim_route_not_found"
    assert result.metrics["shore"] == [9, 65, 2]


def test_dive_budget_survives_the_actual_program_receipt_and_keeps_ascent_distinct_from_end_air():
    import asyncio

    from minebot.app import body_program
    from minebot.app.runner import _model_tool_payload
    from tests.unit.test_body_program import FakeHost, Registry

    for reason, arrived in [("completed", True), ("air_reserve_reached", False)]:
        budget = {"extra_reserve_s": 1, "least_air_s": 10.55,
                  "lowest_feet_y": 38.2 if arrived else 53., "end_air_s": 10.55 if arrived else 15.}
        if arrived:
            budget["planned_ascent_s"] = 7.85
        terminal = {"stopped_reason": reason, "completed": arrived, "dive_budget": budget, "target": [595, 38, 1314]}
        after = facts(head_under=arrived, pos=(595.5, 38.2 if arrived else 62.8, 1314.5))
        tool = next(t for t in client_body_tools(SwimBody(terminal, after)) if t.name == "swim")
        raw = tool.callable({"goal": "dive", "pos": terminal["target"], "keep_air_s": 1})
        shown = _model_tool_payload("swim", raw.to_payload(), trace_ref="dive", projector=tool.projector)
        step = body_program.Result.from_payload("swim", shown)
        assert step.ok is arrived and step.get("dive_budget") == budget
        code = "swim(goal='dive', pos=[595,38,1314], keep_air_s=1)"
        functions = body_program.program_functions(Registry(tool))
        record = body_program.ProgramRun("dive", code, "reach the sea floor")
        host = FakeHost(script={"swim": [step]})
        program = body_program.parse_program(code, functions)
        asyncio.run(body_program.Interpreter(program, record, host, functions).run())
        assert record.summary()["steps"][0]["dive_budget"] == budget


def test_goals_that_need_a_place_say_so_before_the_body_moves():
    body = SwimBody({}, {})
    assert swim(body, goal="swim_to").reason == "swim_to_needs_pos"
    assert swim(body, goal="dive").reason == "dive_needs_pos_or_dive_depth"
    assert body.actions == []


def water(**mobility):
    return {"oxygen": 80, "head_in_liquid": True, "water_mobility": {"eyes_underwater": True, **mobility}}


def test_protection_offers_the_ways_out_of_water_with_their_cost():
    options = rq.protective_options(water(air_way_blocks=3, exit=[10, 65, 2], exit_blocks=6.5))
    assert "3 blocks of water to air" in options["swim_up"]
    assert "staying in the water" in options["swim_up"]
    assert "air runs out in about 4 seconds" in options["swim_up"]
    assert "the shore at [10, 65, 2], 6.5 blocks away" in options["go_ashore"]
    assert "air runs out in about 4 seconds" in options["go_ashore"]


def test_protection_offers_no_swim_up_without_air_in_reach_and_none_out_of_water():
    options = rq.protective_options(water(exit=[10, 65, 2], exit_blocks=6.5))
    assert "swim_up" not in options and "go_ashore" in options
    dry = rq.protective_options({"oxygen": 300, "water_mobility": None})
    assert "swim_up" not in dry and "go_ashore" not in dry


def test_protection_water_choices_call_the_swim_tool():
    execution = {"facts": water(air_way_blocks=3, exit=[10, 65, 2], exit_blocks=6.5)}
    assert CallSupervisor._default_action("swim_up", execution) == ("swim", {"goal": "surface_and_hold", "hold_s": 1})
    assert CallSupervisor._default_action("go_ashore", execution) == ("swim", {"goal": "go_ashore", "pos": [10, 65, 2]})
    assert "swim_up" in rq.PROTECTIVE and "go_ashore" in rq.PROTECTIVE


def test_sealed_water_offers_digging_to_air_with_its_cost():
    sealed = water(dig_to_air={"air": [3, 70, 9], "blocks": 2, "dig_s": 1.5})
    options = rq.protective_options(sealed)
    assert "swim_up" not in options
    assert "Dig up through 2 blocks to the air at [3, 70, 9]" in options["dig_to_air"]
    assert "about 1.5 seconds of breaking" in options["dig_to_air"]
    assert "air runs out in about 4 seconds" in options["dig_to_air"]
    assert CallSupervisor._default_action("dig_to_air", {"facts": sealed}) == ("go_to_surface", {})
    assert "dig_to_air" in rq.PROTECTIVE
