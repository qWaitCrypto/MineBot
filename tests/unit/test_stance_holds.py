"""The stance kept true outside protection: judged again when something it may
speak of has changed, ended by a change of dimension, and said with how far
the Body has gone since it was written; and the experiment's "until" wording
of ladder options."""
import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from minebot.app import reflex_question as rq
from minebot.app.body_loop import BodyLoop
from minebot.app.life_profile import stance_written_at
from minebot.app.wake_channel import DECIDE, FACT, attention

SHAFT = ("The Body stands at the bottom of its own one-wide shaft, inside solid rock with no open sky above. "
         "This ends if a mob gets into the shaft or the Body takes new damage.")
DAY, NIGHT = 1000, 14000


def _now(seconds_ago=5):
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


class _Client:
    def __init__(self, choice="holds"):
        self.choice, self.requests = choice, []

    async def ask(self, request, **kwargs):
        self.requests.append((request, kwargs))
        return SimpleNamespace(raw={"answers": {"k": {"choice": self.choice}}})


def _loop(profile, choice="holds"):
    told = []
    trace = []
    runtime = SimpleNamespace(decision_client=SimpleNamespace(),
                              trace=SimpleNamespace(emit=lambda *a, **k: trace.append((a, k))),
                              post_wake=told.append)
    loop = BodyLoop(runtime)
    # The loop has been running for a minute.
    loop._loop_started_at = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=1)
    loop.current_life_profile = lambda: profile
    loop._client = _Client(choice)
    return loop, told


def _facts(position=(10.5, 40.0, -3.5), *, dimension="minecraft:overworld", time=DAY, health=20.0, **extra):
    return {"position": list(position), "dimension": dimension, "time": time, "health": health,
            "food": 20, "oxygen": 300, **extra}


def _seen(loop, profile, facts):
    """What the frame says after the loop has placed the stance (as _frame does)."""
    stance = loop._stance_fact(profile)
    if stance is not None:
        stance = loop._place_stance(stance, facts)
    return {**facts, **({"agent_stance": stance} if stance is not None else {})}


def _judge(loop, facts, stretch):
    return asyncio.run(loop._judge_stance_change(facts, stretch=stretch, priority=50))


def test_a_stance_written_while_the_loop_runs_is_not_asked_about_until_something_changes():
    profile = {"stance": {"text": SHAFT, "at": _now()}}
    loop, told = _loop(profile)
    here = _seen(loop, profile, _facts())
    assert here["agent_stance"]["written_pos"] == [10.5, 40.0, -3.5]
    # The same block, the same daylight, no hurt: nothing to judge, nothing asked.
    assert _judge(loop, here, "idle:0") is None
    assert _judge(loop, _seen(loop, profile, _facts((10.9, 40.0, -3.1))), "idle:0") is None
    # Another block in the same stretch is not asked again either: once in a call or idle time.
    assert _judge(loop, _seen(loop, profile, _facts((12.5, 40.0, -3.5))), "idle:0") is None
    assert loop._client.requests == []
    # After a call, in another block: asked once, then not while nothing changes.
    moved = _seen(loop, profile, _facts((12.5, 40.0, -3.5)))
    assert _judge(loop, moved, "idle:1") == "holds"
    assert len(loop._client.requests) == 1
    assert _judge(loop, moved, "idle:1") is None
    assert _judge(loop, _seen(loop, profile, _facts((12.5, 40.0, -3.5))), "idle:2") is None
    assert len(loop._client.requests) == 1 and not told


@pytest.mark.parametrize("change", ["hurt", "daylight"])
def test_hurt_or_day_turning_to_night_asks_the_stance_question_in_an_idle_frame(change):
    profile = {"stance": {"text": SHAFT, "at": _now()}}
    loop, _told = _loop(profile)
    _seen(loop, profile, _facts())
    later = _facts(health=18.0) if change == "hurt" else _facts(time=NIGHT)
    assert loop._stance_change(_seen(loop, profile, later), "idle:0") == change
    assert _judge(loop, _seen(loop, profile, later), "idle:0") == "holds"
    request, kwargs = loop._client.requests[0]
    assert kwargs["priority"] == 50
    assert request["questions"] == {"k": rq.STANCE_CHECK}
    state = request["state"]
    assert list(state) == ["agent_stance", "body", "daylight", "threats", "position", "stance_moved"]
    assert state["stance_moved"] == "Since the Agent wrote its reading, the Body has not moved."
    # Health coming back is no hurt; a new blow below the best since is.
    assert loop._stance_change(_seen(loop, profile, {**later, "health": 20.0}), "idle:0") is None
    if change == "hurt":
        assert loop._stance_change(_seen(loop, profile, {**later, "health": 19.0}), "idle:0") == "hurt"


def test_a_stance_written_before_the_loop_started_is_asked_once_and_has_no_known_place():
    old = (datetime.now(timezone.utc) - timedelta(hours=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
    profile = {"stance": {"text": SHAFT, "at": old}}
    loop, _told = _loop(profile)
    facts = _seen(loop, profile, _facts())
    assert "written_pos" not in facts["agent_stance"]
    assert rq.stance_moved_sentence(facts) is None
    assert loop._stance_change(facts, "idle:0") == "not_judged_since_start"
    assert _judge(loop, facts, "idle:0") == "holds"
    assert "stance_moved" not in loop._client.requests[0][0]["state"]
    assert _judge(loop, _seen(loop, profile, _facts()), "idle:0") is None


def test_a_broken_reading_ends_the_stance_in_frames_and_tells_the_agent():
    profile = {"stance": {"text": SHAFT, "at": _now()}}
    loop, told = _loop(profile, choice="broken")
    _seen(loop, profile, _facts())
    sent = loop.life_for_agent({"revision": 3, "profile": profile})
    assert sent["decision_stance"]["text"] == SHAFT and "handoff" not in sent
    away = _seen(loop, profile, _facts((40.5, 70.0, 12.5)))
    assert away["agent_stance"]["text"] == SHAFT
    assert _judge(loop, away, "idle:3") == "broken"
    assert loop._stance_left == stance_written_at(profile)
    feedback = loop.life_for_agent({"revision": 3, "profile": profile})
    assert "ended" in feedback["decision_stance"] and SHAFT not in str(feedback)
    assert "update_life" in feedback["handoff"]
    # Every frame after it is as without a stance: no stance line, no distance, no staying put in danger.
    assert loop._stance_fact(profile) is None
    after = _seen(loop, profile, _facts((40.5, 70.0, 12.5)))
    assert "agent_stance" not in after
    idle = rq.idle_state(after, rq.idle_options(after))
    assert "agent_stance" not in idle and "stance_moved" not in idle
    assert len(told) == 1 and told[0]["kind"] == "stance_left" and attention("stance_left") == DECIDE
    assert SHAFT in told[0]["fact"] and "the Body has moved since it was last read" in told[0]["fact"]
    # A new stance is read again.
    profile["stance"] = {"text": "Standing on open ground in daylight.", "at": _now(0)}
    assert _seen(loop, profile, _facts((40.5, 70.0, 12.5)))["agent_stance"]["text"].startswith("Standing")


def test_going_into_another_dimension_ends_the_stance_without_a_question():
    profile = {"stance": {"text": SHAFT, "at": _now()}}
    loop, told = _loop(profile)
    assert _seen(loop, profile, _facts())["agent_stance"]["text"] == SHAFT
    nether = _facts((1.5, 70.0, 2.5), dimension="minecraft:the_nether")
    assert "agent_stance" not in _seen(loop, profile, nether)
    assert "agent_stance" not in _seen(loop, profile, _facts())   # ended for good, also back home
    assert "ended" in loop.life_for_agent({"profile": profile})["decision_stance"]
    assert loop._client.requests == []
    assert told[0]["kind"] == "stance_ended" and attention("stance_ended") == FACT
    assert "the Nether" in told[0]["fact"]
    # A death frame says nothing about dimensions; a stance written in the Nether holds there.
    profile["stance"] = {"text": "On the Nether fortress bridge.", "at": _now(0)}
    assert _seen(loop, profile, nether)["agent_stance"]["text"] == "On the Nether fortress bridge."


def test_the_distance_line_says_how_far_the_body_is_from_where_the_stance_was_written():
    stance = {"text": SHAFT, "at": "2026-01-01T00:00:00Z", "age_s": 600.0, "written_pos": [-28.5, -50.0, -8.5]}
    facts = {**_facts((-22.5, -36.0, -7.5)), "agent_stance": stance}
    line = "Since the Agent wrote its reading, the Body has moved 15 blocks: 14 blocks up and 6 blocks across."
    assert rq.stance_moved_sentence(facts) == line
    idle = rq.idle_state(facts, rq.idle_options(facts))
    assert list(idle)[:3] == ["agent_stance", "stance_moved", "body"] and idle["stance_moved"] == line
    work = rq.frame_state(goal="", intent="", tool="dig_up", params={}, facts=facts, running=True)
    assert list(work)[:2] == ["agent_stance", "stance_moved"]
    # The protective stance check keeps its own wording.
    check = rq.stance_check_question(facts, chosen_at=[-22.5, -37.0, -7.5], chosen_s_ago=2)
    assert "stance_moved" not in check["state"] and "movement_since_chosen" in check["state"]
    without = {**facts, "agent_stance": {key: value for key, value in stance.items() if key != "written_pos"}}
    assert rq.stance_moved_sentence(without) is None
    assert "stance_moved" not in rq.idle_state(without, rq.idle_options(without))


class _Task:
    def __init__(self):
        self.callbacks = []

    def add_done_callback(self, callback):
        self.callbacks.append(callback)


def test_work_frames_judge_the_stance_once_in_a_call_and_protective_actions_keep_their_own_check():
    profile = {"stance": {"text": SHAFT, "at": _now()}}
    loop, _told = _loop(profile)
    _seen(loop, profile, _facts())

    async def run():
        loop._stretch = "call:c1"
        record = {"call_id": "c1", "tool": "move_to", "params": {"pos": [40, 70, 12]},
                  "supervision_context": {"intent": "reach the surface"}}
        moved = {"facts": _seen(loop, profile, _facts((14.5, 44.0, -3.5)))}
        loop._check_stance_on_change(record, moved, _Task())
        assert await record["stance_change_task"] == "holds"
        further = {"facts": _seen(loop, profile, _facts((20.5, 60.0, -3.5)))}
        loop._check_stance_on_change(record, further, _Task())
        assert record["stance_change_task"].done()            # no second question in the same call
        protect = {"call_id": "p1", "tool": "move_away", "params": {},
                   "supervision_context": {"is_reflex_action": True, "reflex_action_choice": "move_away"}}
        loop._stretch = "call:p1"
        loop._check_stance_on_change(protect, further, _Task())
        assert "stance_change_task" not in protect

    asyncio.run(run())
    assert len(loop._client.requests) == 1
    assert loop._client.requests[0][1]["priority"] == rq_priority_supervision()


def rq_priority_supervision():
    from minebot.app.decision_client import DecisionPriority
    return DecisionPriority.SUPERVISION


# --- the experiment's ladder option wording ---------------------------------

PROJECTS = [
    {"id": "iron", "status": "active", "program": {"code": "report('x')", "timeout_s": 60},
     "intent": "at least 24 iron_ingot are in the inventory.", "when": "it is daytime and a stone_pickaxe is held"},
    {"id": "bed", "status": "active", "program": {"code": "report('x')", "timeout_s": 60}, "intent": "The Body has slept in its own bed."},
    {"id": "smelt", "status": "active", "program": {"code": "report('x')", "timeout_s": 60},
     "intent": "After the iron batch, smelt the raw iron at the camp furnace.", "when": "raw_iron is in the inventory"},
    {"id": "dawn", "status": "active", "program": {"code": "report('x')", "timeout_s": 60},
     "intent": "At dawn: free one slot, then cut 3 logs."},
    {"id": "mine", "status": "active", "program": {"code": "report('x')", "timeout_s": 60}, "area": "pit",
     "intent": "at least 8 coal are in the inventory"},
]


def _ladder_facts(**extra):
    # Default items of the Body's, so each is worded; the Agent's own are offered one at a time.
    return {**_facts(), "life_profile": {"projects": [{**item, "owner": "body"} for item in PROJECTS]}, **extra}


def test_the_until_form_words_items_as_work_toward_their_end_and_staying_as_doing_nothing():

    facts = _ladder_facts(ladder_option_form="until",
                          nearby_entities=[{"id": "z", "name": "Zombie", "type": "zombie", "hostile": True,
                                            "dist": 30.0, "in_sight": False, "pos": [40, 40, -3]}])
    options = rq.idle_options(facts)
    assert options["need_iron"] == ("Work on my project “iron” until at least 24 iron_ingot are in the "
                                       "inventory. It fits when it is daytime and a stone_pickaxe is held.")
    assert options["need_bed"] == "Work on my project “bed” until the Body has slept in its own bed."
    assert options["need_smelt"] == ("Work on my project “smelt”: After the iron batch, smelt the raw iron at "
                                        "the camp furnace. It fits when raw_iron is in the inventory.")
    assert options["need_dawn"] == "Work on my project “dawn”: At dawn: free one slot, then cut 3 logs."
    assert options["need_mine"] == ("Work on my project “mine” in my area “pit” until at least 8 coal are in "
                                       "the inventory.")
    # The plan sentence is not reworded.
    assert rq.agent_plan_sentence(facts, options) == rq.agent_plan_sentence(_ladder_facts(), rq.idle_options(_ladder_facts()))


def test_intents_written_as_actions_keep_the_colon_form():
    for intent in ("cook the raw meat already in the bag", "At camp, smoke the raw iron into ingots",
                   "With little food in the bag, walk to the bed and sleep in it",
                   "Health 8 and food 7: eat the raw porkchop", "paused: the Body has no tools",
                   "Cut one shaft straight up until the Body stands under open sky"):
        assert rq.intent_is_action(intent), intent
    for intent in ("at least 8 coal are in the inventory", "At least 6 cooked meat (cooked_beef, cooked_mutton) "
                   "are in the inventory", "the Body is sealed inside a closed cell through the night",
                   "the Body's dimension is minecraft:the_nether", "At dusk the Body is inside a closed cell"):
        assert not rq.intent_is_action(intent), intent


@pytest.mark.parametrize("value", [None, "recorded", "something-else"])
def test_the_switch_off_leaves_frames_byte_identical(monkeypatch, value):
    from minebot.app import body_loop as body_loop_module
    if value is None:
        monkeypatch.delenv(body_loop_module.LADDER_OPTION_FORM_ENV, raising=False)
    else:
        monkeypatch.setenv(body_loop_module.LADDER_OPTION_FORM_ENV, value)
    loop, _told = _loop({"projects": PROJECTS})
    facts = loop._frame({"facts": _ladder_facts()})["facts"]
    assert "ladder_option_form" not in facts
    plain = _ladder_facts()
    for given in (plain, {**plain, "ladder_option_form": "recorded"}, {**plain, "ladder_option_form": value}):
        assert json.dumps([rq.idle_state(given, rq.idle_options(given)), rq.idle_options(given)],
                          ensure_ascii=False) == json.dumps(
            [rq.idle_state(plain, rq.idle_options(plain)), rq.idle_options(plain)], ensure_ascii=False)
    options = rq.idle_options(plain)
    assert options["need_iron"].startswith("Leave what I am doing and work on my project “iron”: ")


def test_the_switch_on_reaches_the_idle_frame_through_the_facts(monkeypatch):
    from minebot.app import body_loop as body_loop_module
    monkeypatch.setenv(body_loop_module.LADDER_OPTION_FORM_ENV, "until")
    loop, _told = _loop({"projects": PROJECTS})
    facts = loop._frame({"facts": _ladder_facts()})["facts"]
    assert facts["ladder_option_form"] == "until"


@pytest.mark.parametrize("choice", ["holds", "broken"])
def test_already_displaced_when_stance_arrives_agent_and_decision_see_the_change(tmp_path, choice):
    from minebot.app.life_profile import LifeStore, register_life_tools
    from minebot.app.runtime_trace import TurnTrace
    from minebot.brain.registry import ToolRegistry
    from tests.unit.test_checked_conditions_writes import SCOPE

    store = LifeStore(tmp_path, SCOPE)
    loop, told = _loop({}, choice)
    loop.runtime._turn_trace = TurnTrace(context_at=1, context_body=_facts((182, 101.875, -119), sampled_at_ms=100))
    now = _facts((176.5, 97, -132.6), sampled_at_ms=102, health=17)
    loop._latest_facts = now
    c = loop.encounter_controller
    c.start(now, mode="fight", target="s")
    c.action_result({"success": True, "reason": "killed", "metrics": {"target_id": "s"}}, tool="engage_entity")
    c.finish("escaped", "no_threat_can_reach")
    registry = ToolRegistry()
    register_life_tools(registry, store, stance_arrived=loop.stance_arrived)
    writer = registry.get("update_life")
    result = writer.callable({"changes": {"stance": SHAFT}, "expected_revision": 0, "reason": "strategy"})
    assert result.success
    profile = store.read()["profile"]
    note = writer.projector(result.reason, result.metrics)["while_planning"]
    assert "182.0" in note and "176.5" in note and "1 hostile death" in note and "20 to 17" in note
    assert "while_planning" not in profile["stance"]
    current = _seen(loop, profile, now)
    assert _judge(loop, current, "idle:0") == choice
    assert note in loop._client.requests[0][0]["state"]["agent_stance"]
    again = _seen(loop, profile, now)
    assert ("agent_stance" in again) == (choice == "holds")
    assert bool(told) == (choice == "broken")
    assert _judge(loop, again, "idle:0") is None and len(loop._client.requests) == 1


def test_stance_arrival_uses_only_newer_observations_and_only_the_corresponding_write():
    from minebot.app.runtime_trace import TurnTrace

    profile = {"stance": {"text": SHAFT, "at": _now()}}
    loop, _ = _loop(profile)
    prior = _facts(sampled_at_ms=100)
    loop.runtime._turn_trace = TurnTrace(context_body=prior)
    for frame in (dict(prior, sampled_at_ms=102), dict(prior, health=12, sampled_at_ms=90),
                  dict(prior, sampled_at_ms=101, stale=True, health=12), dict(prior, missing=True, health=0)):
        loop._latest_facts = frame
        assert loop.stance_arrived(profile["stance"]) is None
    loop._latest_facts = dict(prior, sampled_at_ms=101, health=12)
    assert "20 to 12" in loop.stance_arrived(profile["stance"])
    old = _seen(loop, profile, loop._latest_facts)
    assert "while_planning" in old["agent_stance"]
    other = {"stance": {"text": "Continue across the clearing.", "at": _now(1)}}
    loop._latest_facts = dict(prior, sampled_at_ms=105, dimension="minecraft:the_nether")
    assert "Dimension changed" in loop.stance_arrived(other["stance"])
    loop._ack_stance_arrival(old)
    current = _seen(loop, other, loop._latest_facts)
    assert "Dimension changed" in current["agent_stance"]["while_planning"]
    assert "20 to 12" not in str(current)


def test_old_risk_and_exit_are_history_only_for_the_same_unresolved_situation():
    from minebot.app import act_frame
    from minebot.app.reflex_tools import AGENT_GAP_MAX_S

    words = "Cross to inspect the device. If hurt, return by the west tunnel."
    profile = {"stance": {"text": words, "at": _now()}}
    danger = _facts(hostiles=[{"id": "s", "type": "skeleton", "hostile": True, "dist": 2,
                               "in_sight": True, "pos": [11, 40, -3]}])
    danger["inventory_complete"] = True
    danger["inventory"] = {"redstone": 8}
    later = {**danger, "health": 11., "inventory": {"redstone": 4}}

    def changed():
        loop, _ = _loop(profile, "broken")
        loop._frame({"facts": danger})
        frame = loop._frame({"facts": later})
        assert _judge(loop, frame["facts"], "idle:0") == "broken"
        return loop

    loop = changed()
    after = loop._frame({"facts": later})["facts"]
    assert "agent_stance" not in after
    frame = loop._idle_frame(after, rq.idle_options(after))
    old = frame.request["state"]["previous_stance"]
    assert words in old and "ended" in old and "damage" in old
    assert words not in str(frame.request["questions"])
    assert "agent_stance" not in rq.idle_state(after, rq.idle_options(after))
    assert loop._stance_fact(profile) is None
    without = {k: v for k, v in after.items() if k != "previous_stance"}
    assert frame.request["questions"] == loop._idle_frame(without, rq.idle_options(without)).request["questions"]
    # A stale observation cannot manufacture a fresh stance or carry a prior one forward.
    assert "previous_stance" not in loop._frame({"facts": {**after, "stale": True}})["facts"]
    loop._stance_seen["ended_at"] -= AGENT_GAP_MAX_S + 1
    assert "previous_stance" not in loop._frame({"facts": later})["facts"]

    for change in ("clear", "replace", "dimension", "life"):
        loop = changed()
        sample = dict(later)
        if change == "clear":
            loop.current_life_profile = lambda: {}
        if change == "replace":
            loop.current_life_profile = lambda: {"stance": {"text": "Repair the device now.", "at": _now(0)}}
        if change == "dimension":
            sample.update(dimension="minecraft:the_nether")
        if change == "life":
            loop._death_count += 1
        assert "previous_stance" not in loop._frame({"facts": sample})["facts"]

    loop = changed()
    quiet = _facts(health=11., sampled_at_ms=datetime.now().timestamp() * 1000,
                   exposure_here={"sources": []}, exposure_cost={"age_ticks": 0})
    assert rq.calm_known(quiet)
    assert "previous_stance" not in loop._frame({"facts": quiet})["facts"]
    assert "previous_stance" not in loop._frame({"facts": later})["facts"]


def test_an_unrelated_new_danger_does_not_get_the_stance_ended_on_a_quiet_move():
    profile = {"stance": {"text": "Reach the shed, then reassess planting.", "at": _now()}}
    loop, _ = _loop(profile, "broken")
    loop._frame({"facts": _facts()})
    moved = _facts((13, 40, -3))
    assert _judge(loop, loop._frame({"facts": moved})["facts"], "idle:new") == "broken"
    assert "previous_stance" not in loop._frame({"facts": {**moved, "on_fire": True}})["facts"]


def test_a_late_protection_answer_cannot_revive_a_more_recent_ended_stance():
    profile = {"stance": {"text": "Disarm the circuit, leave by the roof if hurt.", "at": _now()}}
    loop, _ = _loop(profile, "broken")
    facts = _facts(on_fire=True)
    earlier = loop._frame({"facts": facts})["facts"]
    profile["stance"] = {"text": "Go underground to cut power. Leave if hurt.", "at": _now(1)}
    current = loop._frame({"facts": facts})["facts"]

    def ask(snapshot):
        record = {"tool": "move_away", "call_id": "reflex-test"}
        wake = asyncio.Event()
        asyncio.run(loop._check_stance(record, snapshot, wake))
        return wake.is_set()

    assert ask(current)
    history = loop._frame({"facts": facts})["facts"]["previous_stance"]
    assert "Go underground" in history and "during protection" in history
    assert not ask(earlier)
    assert loop._stance_fact(profile) is None
    assert loop._frame({"facts": facts})["facts"]["previous_stance"] == history
