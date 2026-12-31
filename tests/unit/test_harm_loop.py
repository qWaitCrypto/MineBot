"""Check the effects of protective actions against actual harm.

Each case is built from the facts of a death: the frame, choice or result as the
trace recorded it, and what the Body should say or do with it now.
"""
import asyncio
import time
from types import SimpleNamespace

from minebot.app import act_frame, claims
from minebot.app import reflex_question as rq
from minebot.app.body_loop import BodyLoop
from minebot.app.decision_client import DecisionAnswer
from minebot.app.direct_call_supervision import CallSupervisor
from tests.unit._exposure_facts import cell, facts as exposure_facts, source
from tests.unit.frame_answers import answering


class _Trace:
    def __init__(self):
        self.events = []

    def emit(self, event, **payload):
        self.events.append({"event": event, **payload})


class _Unanswered:
    """A Decision service that does not answer."""

    unreachable = True

    async def ask(self, request, *, priority=None):
        return DecisionAnswer("unknown", None, 2.0, 1)

    async def close(self):
        return None


def _runtime():
    trace = _Trace()
    return SimpleNamespace(trace=trace, decision_client=_Unanswered(), direct_call_handoffs={},
                           last_known_body_state={"health": 20, "food": 20, "oxygen": 300, "position": [1, 64, 2],
                                                  "inventory": {}, "entities": []},
                           execution_snapshots=SimpleNamespace(current=lambda: None)), trace


# A drowned at two blocks, head under water, bare hands: the frames after each
# "away" run (air 256 -> 224 in a second, health 7.5 steady).
DROWNING = {"health": 7.5, "food": 17, "oxygen": 64, "oxygen_before": 96, "oxygen_age_s": 1.0,
            "head_in_liquid": True, "health_kept_s": 16.0, "position": [46.7, 59.9, 207.0], "inventory": {},
            "instinct": {"active": None, "last": {"kind": "surface", "ago_ticks": 100}}}
# Out of the water at the surface, its air climbing back: not being harmed.
BREATHING = {**DROWNING, "oxygen": 120, "oxygen_before": 64, "head_in_liquid": False}
# The zombie that closed in on the pickup: it hit 2.7 s ago and stands 3 blocks off, out of its blow's reach.
ZOMBIE_HIT = {"health": 10.5, "health_before": 14.5, "health_lost_ago_s": 2.7, "position": [0, 64, 0],
              "hurt_source": {"name": "Zombie", "id": "z1", "seconds_since_hurt": 2.7, "distance": 3.0},
              "nearby_hostiles": [{"id": "z1", "name": "Zombie", "type": "zombie", "hostile": True, "dist": 3.0,
                                   "pos": [3, 64, 0], "approaching": True}]}
# In lava at the obsidian mould: hurt twice here in the last second.
IN_LAVA = {"health": 16.0, "health_before": 20.0, "health_lost_ago_s": 0.0, "in_lava": True, "on_fire": True,
           "hurt_here": {"times": 2, "window_s": 1, "lost": 3.84}, "position": [138.5, -56.0, -230.7]}


# Current harm

def test_air_falling_under_water_is_harm_now():
    # Before: only a place, fire or an active instinct was harm; the Body drowned with "safe" read off it.
    assert rq.harm_now(DROWNING)
    assert not rq.harm_now(BREATHING)


def test_a_head_just_under_on_full_air_is_no_harm():
    # Falling into water along a route: head under, air 297 of 300, the client not needing air.
    dipped = {"health": 20.0, "food": 20, "oxygen": 297, "oxygen_before": 299, "head_in_liquid": True,
              "in_water": True, "instinct": {"active": None, "needs_air": False, "last": None}}
    assert not rq.air_falling(dipped)
    assert not rq.place_harm(dipped)
    assert not rq.harm_now(dipped)
    assert rq.harm_now({**dipped, "oxygen": 80, "oxygen_before": 90, "instinct": {"active": None, "needs_air": True}})


def test_a_landed_hit_and_a_recent_fall_in_health_are_harm_now():
    assert rq.harm_now(ZOMBIE_HIT)
    # A hit and a fall in health older than the few seconds of HARM_RECENT_S are not harm now.
    old = {**ZOMBIE_HIT, "health_lost_ago_s": 9.0, "hurt_source": {**ZOMBIE_HIT["hurt_source"], "seconds_since_hurt": 9.0}}
    assert not rq.harm_now(old)


def test_unextinguishable_burn_ticks_do_not_reask_every_second_during_fight():
    record = {"tool": "engage_entity", "params": {"target": "b1"}, "protection_health": 18.0}
    burn = {"dimension": "minecraft:the_nether", "on_fire": True,
            "hurt_source": {"damage_type": "minecraft:on_fire", "seconds_since_hurt": 0.1}}
    # 1 HP/s burn ticks hold the baseline until 4 HP cumulative drop or low health.
    assert not BodyLoop._protection_changed(record, {**burn, "health": 17.0})
    assert not BodyLoop._protection_changed(record, {**burn, "health": 16.0})
    assert not BodyLoop._protection_changed(record, {**burn, "health": 15.0})
    assert BodyLoop._protection_changed(record, {**burn, "health": 14.0})
    assert record["protection_health"] == 14.0
    # A direct non-fire hit triggers immediately.
    direct = {**burn, "health": 12.0, "hurt_source": {"damage_type": "minecraft:fireball", "seconds_since_hurt": 0.1}}
    assert BodyLoop._protection_changed(record, direct)
    # In low health (<= 8), even a 1 HP burn tick triggers immediately.
    record["protection_health"] = 9.0
    assert BodyLoop._protection_changed(record, {**burn, "health": 8.0})
    # Outside the Nether with a water bucket, burn IS extinguishable (place_harm=True), so it asks immediately.
    overworld = {"dimension": "minecraft:overworld", "on_fire": True, "health": 17.0,
                 "inventory": {"water_bucket": 1}, "standing_on": [0, 63, 0],
                 "hurt_source": {"damage_type": "minecraft:on_fire", "seconds_since_hurt": 0.1}}
    record["protection_health"] = 18.0
    assert BodyLoop._protection_changed(record, overworld)


# Health after taking shelter

def test_the_frame_after_a_shelter_reports_continuing_health_loss():
    # Burning among blazes at 5.8 health, shelter_in_place ran; three seconds on the Body had 0.16.
    vitals = rq.VitalWindow()
    start = 100.0
    burning = {"health": 5.8, "on_fire": True}
    burning.update(vitals.add(start, burning))
    vitals.note_choice(start, "shelter_in_place", burning)
    later = {"health": 0.16, "on_fire": True}
    later.update(vitals.add(start + 3.0, later))
    body = rq._body_sentence(later)
    assert "Since shelter_in_place started, health 5.8→0.2 in 3 s." in body


def test_the_frame_after_a_run_reports_recovery_without_assigning_credit():
    vitals = rq.VitalWindow()
    vitals.add(10.0, {"health": 7.5, "oxygen": 259})
    drowning = {**DROWNING}
    drowning.update(vitals.add(11.0, DROWNING))
    vitals.note_choice(11.0, "move_away", drowning)
    after = {**BREATHING}
    after.update(vitals.add(13.0, BREATHING))
    assert "Since move_away started, health 7.5→7.5, air 64→120 in 2 s." in rq._body_sentence(after)


def test_a_choice_made_unharmed_ends_the_one_said_before():
    vitals = rq.VitalWindow()
    vitals.note_choice(1.0, "shelter_in_place", {"health": 5.8, "on_fire": True})
    vitals.note_choice(2.0, "keep_going with move_to", {"health": 20.0})
    assert "choice_effect" not in vitals.add(4.0, {"health": 20.0})


# Available escape actions

def test_a_running_frame_under_water_offers_leaving_the_water_as_protection():
    # Work running while the air runs down, no creature near: before, only "keep going with the work" was asked.
    runtime, _ = _runtime()
    loop = BodyLoop(runtime)
    context = {"intent": "a stone_pickaxe is in the inventory"}
    record = {"tool": "collect_resource", "params": {}, "supervision_context": context}
    execution = {"state": "running", "facts": dict(DROWNING)}
    tool = SimpleNamespace(name="collect_resource")
    options = loop._options_for(tool, record, execution=execution)
    request = loop._question("work", tool, {}, execution, idle_s=0, purpose="running_frame",
                             supervision_context=context, options=options)
    assert "move_away" in request["questions"]["act"]["criteria"]
    answer = act_frame.choice({"answers": {"act": {"choice": "move_away"}}}, request["_frame"])
    assert answer.branch == "p" and answer.evidence["place"]


# Unanswered danger

def test_running_work_with_no_answer_in_lava_stops_for_the_bodys_reflexes():
    # use_on_block went on while the Body burned in the lava at the mould.
    runtime, _ = _runtime()
    loop = BodyLoop(runtime)
    record = {"supervision_context": {"intent": "a lava source sits in the mould cell"}}
    assert loop._running_without_decision(record, {"facts": dict(IN_LAVA)}).choice == "stay_put"
    assert loop._running_without_decision(record, {"facts": {"health": 20.0}}).choice == "keep_going"
    protecting = {"supervision_context": {"is_reflex_action": True}}
    assert loop._running_without_decision(protecting, {"facts": dict(IN_LAVA)}).choice == "keep_going"


def test_running_work_with_no_answer_moves_away_from_the_zombie_that_hit_it():
    runtime, _ = _runtime()
    loop = BodyLoop(runtime)
    record = {"supervision_context": {"intent": "the dropped items are in the inventory"}}
    assert loop._running_without_decision(record, {"facts": dict(ZOMBIE_HIT)}).choice == "move_away"
    graze = dict(ZOMBIE_HIT, health=19, health_before=20)
    assert loop._running_without_decision(record, {"facts": graze}).choice == "keep_going"


def test_an_idle_body_hit_by_a_zombie_with_no_answer_moves_away(monkeypatch):
    # The fallback said "instincts" and started nothing; the zombie killed the Body 0.2 s later.
    async def run():
        runtime, trace = _runtime()
        runtime.registry = SimpleNamespace(get=lambda name: SimpleNamespace(name=name))
        calls = []

        async def run_tool(tool, _execute, _again, arguments, *_args, **_kwargs):
            calls.append(tool.name)
            return {"success": True}

        runtime.run_tool = run_tool
        monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", 0.001)
        loop = BodyLoop(runtime)

        async def read():
            return dict(ZOMBIE_HIT)

        loop._read_idle_facts = read
        await loop.start()
        await asyncio.sleep(0.05)
        await loop.stop()
        return [event["action"] for event in trace.events if event["event"] == "decision_unavailable_fallback"], calls

    fallbacks, calls = asyncio.run(run())
    # The read never ages: once the move's E has ended calm, that same hit is from before its act, not a new one.
    assert fallbacks and fallbacks[0] == "move_away"
    assert calls and set(calls) == {"move_away"}


# Handing control to the Agent

def test_protection_hands_the_body_to_the_agent_at_once_when_decision_calls_it_while_harmed(monkeypatch):
    # Protection that yields without acting ends the episode even under continued harm. the Agent's program
    # (paused or new) claims at once, and a danger that goes on opens a new E. Held until calm, nobody acted.
    async def run():
        runtime, trace = _runtime()
        runtime.registry = SimpleNamespace(get=lambda name: SimpleNamespace(name=name))
        told = []
        runtime.notify_reflex_fact = told.append
        monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", 0.001)
        loop = BodyLoop(runtime)
        # After the run the zombie has followed and stands within its blow's reach, and stays there.
        close = {**ZOMBIE_HIT, "nearby_hostiles": [{**ZOMBIE_HIT["nearby_hostiles"][0], "dist": 1.2, "pos": [1.2, 64, 0]}]}
        asked = []

        async def read():
            return dict(close)

        async def judge(*args, **kwargs):
            asked.append(kwargs.get("purpose"))
            return "call_agent"

        loop._read_idle_facts = read
        loop._judge_terminal_frame = answering(judge)
        record = {"call_id": "pickup", "tool": "pickup_items", "params": {}, "history": [], "questions": 0,
                  "supervision_context": {"intent": "the dropped items are in the inventory"}}
        after = await asyncio.wait_for(loop._after_default_action(
            record, ("move_away", {}), {"success": True, "reason": "away"}, "reflex-1",
            protective_choice="move_away", episode=True), 2.0)
        return after, asked, told

    after, asked, told = asyncio.run(run())
    assert after == "call_agent"
    assert asked == ["default_result_frame"]
    assert not [fact for fact in told if fact.get("status") == "handoff_requested"]


def test_failed_retreat_dispatches_encounter_fight_for_decisions_target(monkeypatch):
    async def run():
        runtime, _ = _runtime()
        runtime.registry = SimpleNamespace(get=lambda name: SimpleNamespace(name=name))
        loop = BodyLoop(runtime)
        scene = {
            "health": 18, "position": [385.6, -60, 200.1],
            "posture": {"meet_threats": "fight"},
            **exposure_facts(cell([source("closer", "Skeleton", "arrow", 0.0),
                                   source("archer", "Skeleton", "arrow", 0.0)], at=(385, -60, 200))),
            "entities": [
                {"id": ident, "name": "Skeleton", "type": "skeleton", "hostile": True,
                 "dist": distance, "pos": [385.6 + distance, -60, 200.1], "in_sight": True}
                for ident, distance in (("closer", 6), ("archer", 12))
            ],
        }
        encounter = loop.encounter_controller.start(scene, mode="retreat", target="closer")
        failed = {"success": False, "reason": "deadline_exceeded"}
        loop.encounter_controller.action_result(failed)
        replies = iter(("fight", "agent"))
        dispatched = []

        async def ask(request, **kwargs):
            picked = next(replies)
            if picked == "fight":
                assert "retreat" not in request["questions"]["encounter"]["criteria"]
                # Attacks and their target are now one choice. H2 is the farther archer.
                picked = "fight_H2"
                assert picked in request["questions"]["encounter"]["criteria"]
            return DecisionAnswer(picked, {"answers": {"encounter": {"choice": picked}}}, 0.001, 1)

        async def execute(answer, record, *, call_id):
            assert answer.encounter_id == encounter.encounter_id
            assert encounter.mode == "fight" and encounter.current_target == "archer"
            assert answer.evidence is not None
            dispatched.append(answer.bound_act)
            return answer, {"success": False, "reason": "target_still_alive"}, call_id

        loop._read_idle_facts = lambda: asyncio.sleep(0, result=scene)
        loop._client = SimpleNamespace(ask=ask)
        loop._judge_terminal_frame = loop.judge
        loop._execute_protection = execute
        monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", 0.001)
        # The same failed retreat is still withheld at the unchanged cell.
        monkeypatch.setattr(loop, "_without_failed_repeat",
                            lambda facts, options, **kwargs: {k: v for k, v in options.items() if k != "move_away"})
        record = {"call_id": "original", "tool": "engage_entity", "params": {"target": "archer"}, "questions": 0,
                  "supervision_context": {"intent": "defeat the archer", "encounter_id": encounter.encounter_id}}
        after = await asyncio.wait_for(loop._after_default_action(
            record, ("move_away", {}), failed, "retreat", protective_choice="move_away", episode=True), 1.0)
        assert dispatched == [("engage_entity", {"target": "archer", "disengage_health": 0, "pick_up_drops": True})]
        assert after == "call_agent"
        assert encounter.outcome == "handed_to_agent"

    asyncio.run(run())


def test_the_harm_state_handed_on_is_plain_fact():
    assert rq.harm_state_sentence(IN_LAVA).startswith("The Body is being harmed now: it is in lava;")
    calm = rq.harm_state_sentence({"health": 20.0, "health_kept_s": 12.0})
    assert calm == "The Body is not being harmed now: it has lost no health in the last 12 seconds."


# Verifying the result

def test_a_run_that_ended_away_while_drowning_says_so():
    # move_away reported "away" three times while the air fell 259 -> 201 and the Body sank.
    result = {"success": True, "reason": "away", "metrics": {"moved_blocks": 0.2}}
    result["metrics"][rq.BODY_DURING] = rq.body_during({"health": 7.5, "oxygen": 259}, DROWNING)
    sentence = rq.result_sentence("move_away()", result)
    assert sentence == ("move_away() has ended normally. The Body moved 0.2 blocks. While it ran: health 7.5→7.5,"
                        " air 259→64. It ended with its head under water.")


def test_each_call_result_carries_what_happened_to_the_body():
    async def run():
        runtime, _ = _runtime()
        loop = BodyLoop(runtime)
        loop._latest_facts = {"health": 7.5, "oxygen": 259}

        async def now():
            return {"health": 5.0, "oxygen": 201, "head_in_liquid": True}

        loop._body_now = now
        record = {"tool": "move_away", "params": {}, "run_started_at": time.monotonic(),
                  "body_at_start": dict(loop._latest_facts)}
        result = {"success": True, "reason": "away"}
        await CallSupervisor._tell_body_during(loop, record, result)
        return result, loop._latest_finished_call

    result, said = asyncio.run(run())
    assert result["metrics"][rq.BODY_DURING]["health"] == [7.5, 5.0]
    assert said.endswith("While it ran: health 7.5→5, air 259→201. It ended with its head under water.")


def test_a_sealed_shelter_with_harm_going_on_states_the_contradiction():
    during = rq.body_during({"health": 5.8}, {"health": 0.16, "on_fire": True})
    sealed = {"success": True, "reason": "shelter_sealed", "metrics": {rq.BODY_DURING: during}}
    events = claims.harm_events("shelter_in_place", {"action": "seal"}, sealed)
    assert len(events) == 1
    assert events[0]["words"] == ("The shelter_in_place result said sealed, yet the Body was still being harmed as it"
                                  " ended. While it ran: health 5.8→0.2. It ended on fire.")
    calm = {**sealed, "metrics": {rq.BODY_DURING: rq.body_during({"health": 5.8}, {"health": 6.0})}}
    assert claims.harm_events("shelter_in_place", {"action": "seal"}, calm) == []
