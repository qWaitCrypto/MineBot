"""The Agent's room for risk: a bounded protection pause and holding its breath under water."""
import time
from types import SimpleNamespace

from minebot.app import body_loop as body_loop_module
from minebot.app.client_body_tools import _set_movement


class _Trace:
    def __init__(self):
        self.events = []

    def emit(self, event, **fields):
        self.events.append((event, fields))


def test_protection_pause_is_bounded_and_ends():
    loop = SimpleNamespace(runtime=SimpleNamespace(trace=_Trace()))
    pause = body_loop_module.BodyLoop.pause_protection.__get__(loop)
    left = body_loop_module.BodyLoop.protection_paused.__get__(loop)
    assert pause(999, "dive for the ruin") == body_loop_module.MAX_PROTECTION_PAUSE_S
    assert 0 < left() <= body_loop_module.MAX_PROTECTION_PAUSE_S
    assert pause(0) == 0 and left() == 0
    assert [event for event, _ in loop.runtime.trace.events] == ["protection_paused", "protection_paused"]


def test_surface_for_air_reaches_the_body():
    calls = []
    body = SimpleNamespace(set_surface_for_air=lambda on, cause: calls.append((on, cause)))
    result = _set_movement(body, {"surface_for_air": False, "reason": "dig the flooded shaft"})
    assert result.success and calls == [(False, "agent")]
    assert "holds its breath" in result.metrics["air"]

def _priced_work(delay, *, hp=2.57, via="walk", **extra):
    return {"state": "running", "facts": {
        "health": hp, "food": 17, "position": [0, 98, 0], "dimension": "minecraft:the_nether",
        "exposure_cost": {"age_ticks": 0}, "exposure_here": {"cell": [0, 98, 0], "horizon_s": 10, "sources": [
            {"id": "same", "way": "shot", "name": "skeleton", "earliest_s": delay, "via": via, "health": 1.92}]},
        "entities": [{"id": "same", "type": "skeleton", "name": "Skeleton", "hostile": True,
                      "dist": 4, "pos": [4, 98, 0]}], **extra}}


def test_same_attacker_can_now_shoot_through_the_former_cover():
    from tests.unit.test_continuity import make_loop
    from minebot.app import act_frame
    from minebot.app.runner import AgentRuntime

    loop = make_loop()
    loop._latest_facts = _priced_work(2.53)["facts"]
    reason = "Work under cover. Reconsider if the wall stops protecting the tunnel."
    loop.pause_protection(90, reason)
    assert reason in AgentRuntime._protection_pause_line(loop.runtime)
    assert loop._pause_frame("dig", _priced_work(1.8)) is None
    for outage in ({"stale": True}, {"missing": True}, {"hp": 0}, {"instinct": {"active": "leave_lava"}}):
        assert loop._pause_frame("dig", _priced_work(0, via="here", **outage)) is None
    assert loop._pause_frame("dig", _priced_work(0, via="line")) is None
    # The earlier call ended before Decision could answer.
    assert loop._pause_frame("dig", _priced_work(0, via="here"))
    frame = loop._pause_frame("dig-next", _priced_work(0, via="here"))
    request = act_frame.frame(frame["facts"], {}, go_on="keep_going").request
    assert reason in request["state"]["risk_review"]
    assert "continue" in request["questions"]["act"]["criteria"]
    assert loop._pause_blocks_answer("dig-next", frame, "unknown")
    assert loop._pause_frame("dig-next", _priced_work(0, via="here"))
    assert not loop._pause_blocks_answer("dig-next", frame, "keep_going")
    assert loop._pause_frame("dig-next", _priced_work(0, via="here")) is None
    harmed = loop._pause_frame("dig-next", _priced_work(0, hp=.65, via="here"))
    assert harmed and "2.57" in harmed["facts"]["risk_review"]


def test_between_actions_the_pause_explains_the_risk_without_reviving_the_old_work():
    from tests.unit.test_continuity import make_loop
    from minebot.app import body_program

    loop = make_loop()
    facts = _priced_work(1.5)["facts"]
    loop._latest_facts = facts
    reason = "Finish closing the roof. Crossing the open field cost health."
    loop.pause_protection(60, reason)
    idle = loop._idle_risk(facts)
    request = loop._idle_frame(idle, {"stay": "wait"}).request
    assert reason in request["state"]["risk_review"]
    assert "No work running" in request["state"]["work"]
    assert "risk_review" not in facts
    assert loop._idle_risk(dict(facts, stale=True)).get("risk_review") is None
    loop.pause_protection(0)
    assert loop._idle_risk(facts) is facts
    program = SimpleNamespace(program_id="test", status=body_program.ProgramStatus.RUNNING)
    loop.pause_protection(60, reason, program=program)
    assert loop._idle_risk(facts) is facts


def test_pause_can_explicitly_hold_even_when_the_cost_changes():
    from tests.unit.test_continuity import make_loop
    from minebot.app.reflex_tools import ReflexManager, register_reflex_tools
    from minebot.app.runner import AgentRuntime

    loop = make_loop()
    register_reflex_tools(loop.runtime.registry, ReflexManager(loop.runtime))
    pause = loop.runtime.registry.get("pause_protection").callable
    loop._latest_facts = _priced_work(2.53)["facts"]
    receipt = pause({"seconds": 12, "reason": "finish this seal", "even_if_changed": True})
    assert "even if" in receipt["said"] and "even if" in AgentRuntime._protection_pause_line(loop.runtime)
    assert loop._pause_frame("seal", _priced_work(0, hp=.65, via="here")) is None
    assert loop.protection_paused()
    pause({"seconds": 0})
    assert not loop.protection_paused()

def test_pause_review_on_a_program_read_stays_bound_to_its_program():
    import asyncio
    from tests.unit.test_continuity import make_loop
    from tests.unit.frame_answers import answer
    from minebot.app import body_program

    loop = make_loop()
    observed = _priced_work(2.53)["facts"]
    loop.runtime.body = SimpleNamespace(cached_reflex_facts=lambda: observed)
    loop._latest_facts = observed
    program = SimpleNamespace(program_id="program-1", status=body_program.ProgramStatus.RUNNING)
    loop.pause_protection(35, "finish this survey", program=program)
    requests = []

    async def judge(*args, **kwargs):
        requests.append(args[3]["facts"])
        return answer("keep_going")

    loop._judge_terminal_frame = judge
    watch = {}
    def read(number, key="1"):
        return asyncio.run(loop.supervise_program_read(
            watch, SimpleNamespace(name="read_area"), {}, f"program-{key}-read-{number}", "inspect supports"))

    assert read(1) is None and not requests
    observed = _priced_work(0, via="here")["facts"]
    assert read(2) is None and len(requests) == 1
    assert "finish this survey" in requests[0]["risk_review"]
    assert read(3) is None and len(requests) == 1
    observed = _priced_work(0, via="here", hp=.65)["facts"]
    assert read(1, "2") is None and "risk_review" not in requests[-1]
    assert read(4) is None and len(requests) == 3 and "risk_review" in requests[-1]


def test_tactical_continuation_preserves_the_agent_risk_baseline_across_steps():
    from tests.unit.test_continuity import make_loop

    loop = make_loop()
    loop._latest_facts = _priced_work(2.53, hp=11, position=[15.92, 63, 0.48])["facts"]
    loop.pause_protection(30, "Finish a wall while under attack.")
    first = loop._pause_frame("dig", _priced_work(0, via="here", hp=3.5, position=[17.3, 63, .5]))
    assert first
    assert not loop._pause_blocks_answer("dig", first, "keep_going")
    second = loop._pause_frame("build", _priced_work(0, via="here", hp=2.5, position=[17.4, 63, .5]))
    review = second["facts"]["risk_review"]
    assert "Health at acceptance 11" in review and "Previous comparison 3.5" in review
    assert "Feet moved from [15, 63, 0] to [17, 63, 0]" in review
    loop._latest_facts = second["facts"]
    loop.pause_protection(10, "Another try from here.")
    current = loop._pause_frame("next", _priced_work(0, via="here", hp=1.5, position=[17.2, 63, .5]))
    assert "Health at acceptance 2.5" in current["facts"]["risk_review"]
    assert "15, 63" not in current["facts"]["risk_review"]


def test_changed_price_can_free_the_hands_only_while_harm_lasts():
    from minebot.app import act_frame

    facts = dict(_priced_work(0, via="here", hp=3.5)["facts"], on_fire=True,
                 risk_review="Can I afford to go on?", agent_thinking=True)
    words = {"current_work": "Set the next repeater."}
    pick = {"answers": {"act": {"choice": "stay_put"}}}
    frame = act_frame.frame(facts, words, go_on="keep_going")
    options = frame.request["questions"]["act"]["criteria"]
    assert "continue" in options and "until the harm ends" in options["stay_put"]
    answer = act_frame.choice(pick, frame, purpose="running_frame")
    assert body_loop_module.holder_of(answer) == "threat"
    action = body_loop_module.BodyLoop._default_action(answer.choice, {"facts": facts})
    assert action == ("__reflex_hold", {})
    for changes in (dict(stale=True), dict(missing=True), dict(on_fire=False), dict(risk_review=None),
                    dict(fall={"fallen": 5, "ground_below": 3, "lands_on": "stone"})):
        absent = act_frame.frame({**facts, **changes}, words, go_on="keep_going")
        assert act_frame.choice(pick, absent).choice == "unknown"
    withheld = act_frame.frame(facts, words, go_on="keep_going", withheld=("stay_put",))
    assert act_frame.choice(pick, withheld).choice == "unknown"


def test_whose_enclosure_and_which_unavailable_method_are_clear_in_a_review():
    from minebot.app import act_frame

    rule = {"when": "the passage opens", "then": "withdraw under cover",
            "where": {"health": {"at_most": 8}},
            "call": {"tool": "move_away", "arguments": {"from_hostiles": True, "danger_pos": "nearest_hostile"}}}
    facts = dict(_priced_work(0, via="here", hp=3.5)["facts"],
                 life_profile={"rules": [rule]}, escape={"reason": "no_escape"},
                 shelter={"blocks_needed": 0, "dry_cell": [4, 63, 8]})
    frame = act_frame.frame(facts, {}, go_on="keep_going", offered={"rule_1"})
    state = frame.request["state"]
    assert "withdraw under cover" in state["unavailable_method"]
    assert "rule_1" not in frame.request["questions"]["act"]["criteria"]
    assert not act_frame.closed_in(facts)
    assert "[4, 63, 8]" in state["way_out"] and "closed in on every side" not in state["way_out"]
    for changes in (dict(health=18), dict(missing=True), dict(stale=True)):
        other = act_frame.frame({**facts, **changes}, {}, go_on="keep_going", offered={"rule_1"})
        assert "unavailable_method" not in other.request["state"]
    assert act_frame.closed_in({"shelter": {"blocks_needed": 0}})
    assert not act_frame.closed_in({"shelter": {"blocks_needed": 0, "depth": 1}})


def test_read_between_protective_actions_does_not_join_the_rescue():
    import asyncio
    from tests.unit.test_continuity import make_loop
    from tests.unit.frame_answers import answer

    loop = make_loop()
    observed = _priced_work(0, via="here", hp=.65)["facts"]
    loop.runtime.body = SimpleNamespace(cached_reflex_facts=lambda: observed)
    loop._latest_facts = observed
    loop._between_actions = True
    loop._episode = SimpleNamespace(outcome=None)
    questions = []

    async def judge(*args, **kwargs):
        questions.append(args[0])
        return answer("keep_going")

    loop._judge_terminal_frame = judge
    watch = {}

    def read():
        return asyncio.run(loop.supervise_program_read(
            watch, SimpleNamespace(name="read_state"), {}, "program-1-read-1", "inspect position"))

    assert not loop.running_protection() and loop.protection_episode()
    assert read() is None and not questions
    loop._episode = None
    loop._between_actions = False
    assert read() is None and len(questions) == 1
