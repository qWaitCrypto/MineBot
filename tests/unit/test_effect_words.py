"""The Body's active effects, said with what they do by the game's rules, in
Decision's frames and in the Agent's context."""
import asyncio
import dataclasses
from types import SimpleNamespace

from minebot.app import reflex_question as rq
from minebot.app.body_loop import BodyLoop
from minebot.app.execution_snapshot import ExecutionSnapshots
from minebot.brain.context_compiler import _render_body_state
from minebot.contract import BodyState

POISONED = [{"id": "minecraft:poison", "amplifier": 0, "duration": 370},
            {"id": "minecraft:slowness", "amplifier": 0, "duration": 870}]
POISON_WORDS = "poison, 18 seconds left: it loses 1 health every 1.25 seconds, down to 1 health; moving does not end the effect, and other harm can still kill it"


def _facts(**extra):
    return {"position": [0.0, 64.0, 0.0], "health": 6.0, "food": 19, "oxygen": 300, "inventory": {}, **extra}


def _body(facts, running):
    return rq.frame_state(goal="", intent="", tool="engage_entity", params={}, facts=facts, running=running,
                          result={"success": True})["body"]


def test_running_and_result_frames_say_each_effect_with_what_it_does():
    for running in (True, False):
        assert (f"Effects on the Body: {POISON_WORDS}; slowness, 43 seconds left: it walks 15% slower."
                in _body(_facts(effects=POISONED), running))


def test_levels_and_lasting_effects_change_the_numbers():
    body = _body(_facts(effects=[{"id": "minecraft:wither", "amplifier": 1, "duration": 200},
                                 {"id": "minecraft:weakness", "amplifier": 0, "duration": -1}]), True)
    assert "wither 2, 10 seconds left: it loses 1 health every 1 second, and this can kill; moving does not end the effect" in body
    assert "weakness, with no end: its melee blows deal 4 less" in body


def test_no_effect_says_nothing():
    assert "Effects" not in _body(_facts(effects=[]), True)
    assert "Effects" not in _body(_facts(), True)


def test_the_poison_is_named_as_what_took_the_health():
    body = _body(_facts(effects=POISONED, health_before=10.0,
                        hurt_source={"damage_type": "minecraft:magic", "seconds_since_hurt": 0.2}), False)
    assert "The poison took health from the Body 0 seconds ago." in body
    assert "Something the Body did not see" not in body


def test_burning_is_said_with_its_cost_unless_fire_resistance_holds():
    assert "The Body is on fire: it loses 1 health every second while it burns (remaining duration unknown)." in _body(_facts(on_fire=True), True)
    resisted = _body(_facts(on_fire=True, effects=[{"id": "minecraft:fire_resistance", "amplifier": 0,
                                                    "duration": 600}]), True)
    assert "loses 1 health every second" not in resisted and "fire and lava do not hurt it" in resisted


def test_the_agent_context_says_the_effects():
    state = BodyState(bot="Bot1", pos=(0.0, 64.0, 0.0), yaw=None, pitch=None, health=6.0, food=19, oxygen=300,
                      inventory_raw="", inventory_hash="h", effects=None, time=0, weather=None, dimension=None,
                      complete=True)
    poisoned = _render_body_state(SimpleNamespace(body_state=dataclasses.replace(state, effects=POISONED)))
    assert f"\nEffects: {POISON_WORDS}; slowness, 43 seconds left: it walks 15% slower" in poisoned
    assert "Effects" not in _render_body_state(SimpleNamespace(body_state=state))
    burning = _render_body_state(SimpleNamespace(body_state=dataclasses.replace(state, on_fire=True, fire_ticks=80)))
    assert "on fire about 4 seconds" in burning and "loses 1 health every second" in burning
    resistant = dataclasses.replace(state, on_fire=True, fire_ticks=80, fire_resistant=True)
    assert "fire resistance stops the damage" in _render_body_state(SimpleNamespace(body_state=resistant))


def test_a_fresh_read_brings_the_effects_and_the_difficulty_into_the_running_frame():
    async def read(callback, *args):
        return callback(*args)

    snapshots = ExecutionSnapshots()
    snapshots.begin("walk", "move_to", {"pos": [30, 64, 0]})
    snapshots.observe("walk", {"position": [0, 64, 0], "entities": [], "inventory": {}, "health": 20})
    owner = SimpleNamespace(
        trace=SimpleNamespace(emit=lambda *a, **k: None), execution_snapshots=snapshots, _read_lane=SimpleNamespace(run=read),
        body=SimpleNamespace(get_reflex_facts=lambda: {"health": 6, "inventory": {}, "effects": list(POISONED),
                                                       "difficulty": "easy", "on_fire": True, "fire_ticks": 80,
                                                       "fire_resistant": False, "water_to_step_into": [1, 64, 0]},
                             perceive=lambda *args: {"ok": True, "data": {"entities": []}}),
        decision_client=SimpleNamespace(), direct_call_handoffs={})
    asyncio.run(BodyLoop(owner)._refresh_running_facts("walk"))
    facts = snapshots.current()["facts"]
    assert POISON_WORDS in _body(facts, True)
    assert facts["difficulty"] == "easy"
    assert facts["on_fire"] is True and facts["fire_ticks"] == 80
    assert facts["water_to_step_into"] == [1, 64, 0]
    assert "on fire about 4 seconds" in _body(facts, True)
