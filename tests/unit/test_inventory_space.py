"""How full the inventory is, said in idle, running and result frames."""
import asyncio

from minebot.app import reflex_question as rq
from tests.unit.test_home_dimension import loop_with


def slots(used_main, armour=0):
    rows = []
    for slot in range(46):
        kind = "hotbar" if slot < 9 else "inventory" if slot < 36 else "armor" if slot < 40 else (
            "offhand" if slot == 40 else "aux")
        full = slot < used_main if slot < 36 else 36 <= slot < 36 + armour
        rows.append({"slot": slot, "slotType": kind, "empty": not full, "count": 1 if full else 0,
                     **({"item": "minecraft:cobblestone"} if full else {})})
    return rows


def test_transfer_capacity_reports_stack_space_empty_slots_and_unknown_destination():
    slots = [{"slot": 0, "item": "minecraft:iron", "count": 60, "empty": False},
             {"slot": 1, "item": "minecraft:dirt", "count": 12, "empty": False},
             {"slot": 2, "empty": True}]
    facts = {"inventory_slots": slots, "transfer_destination_in_reach": True}
    capacity = rq.transfer_capacity(facts, "iron", 8)
    assert capacity["compatible_stack_space"] == 4
    assert capacity["empty_slots"] == 1
    assert capacity["destination_observed"] is False
    assert capacity["destination_in_reach"] is True
    assert capacity["would_displace"]


def test_program_facts_exposes_transfer_capacity():
    from minebot.app.body_program import program_facts
    facts = program_facts({"inventory_slots": [{"slot": 0, "item": "stone", "count": 1, "empty": False}]})
    assert facts["transfer_capacity"]["empty_slots"] == 0



    assert rq.inventory_slots_used({"inventory_slots": slots(30, armour=4)}) == [30, 36]
    assert rq.inventory_slots_used({"inventory_slots": []}) is None
    assert rq.inventory_slots_used({}) is None
    assert rq.inventory_space({"inventory_slots_used": [30, 36]}) == "30 of 36 inventory slots are used."
    assert rq.inventory_space({"inventory_slots": slots(30)}) is None


def test_idle_running_and_result_frames_say_it_after_the_inventory():
    facts = {"health": 20, "food": 20, "inventory": {"cobblestone": 64}, "inventory_slots_used": [36, 36],
             "position": [0, 64, 0]}
    idle = rq.idle_state(facts, {"stay": "Stay where the Body is and wait for the next step."})
    keys = list(idle)
    assert idle["inventory_space"] == "36 of 36 inventory slots are used."
    assert keys.index("inventory_space") == keys.index("inventory") + 1
    for running in (True, False):
        state = rq.frame_state(goal="", intent="", tool="move_to", params={}, facts=facts, running=running,
                               result={"success": True, "reason": "completed"})
        keys = list(state)
        assert state["inventory_space"] == "36 of 36 inventory slots are used."
        assert keys.index("inventory_space") == keys.index("inventory") + 1
    without = {key: value for key, value in facts.items() if key != "inventory_slots_used"}
    assert "inventory_space" not in rq.idle_state(without, {"stay": "Stay."})
    assert "inventory_space" not in rq.frame_state(goal="", intent="", tool="move_to", params={}, facts=without,
                                                   running=True)


def test_a_body_read_carries_the_count_and_running_frames_keep_it_with_the_inventory(tmp_path):
    loop, _, _ = loop_with(tmp_path)

    class Lane:
        async def run(self, function, *args):
            return function(*args)

    raw = {"health": 20, "dimension": "minecraft:overworld", "position": [0, 64, 0],
           "inventory": {"cobblestone": 12}, "inventory_slots": slots(12)}
    loop.runtime.body = type("Body", (), {"get_reflex_facts": staticmethod(lambda: dict(raw))})()
    loop.runtime._read_lane = Lane()
    read = asyncio.run(loop._read_body_facts())
    assert read["inventory_slots_used"] == [12, 36]
    assert "inventory_slots_used" in loop._AMBIENT_KEYS
    assert loop._frame({"facts": read})["facts"]["inventory_slots_used"] == [12, 36]
    # A later frame without a fresh read keeps it ...
    assert loop._frame({"facts": {"health": 20}})["facts"]["inventory_slots_used"] == [12, 36]
    # ... but an inventory reported without it drops it rather than pair it with the old count.
    assert "inventory_slots_used" not in loop._frame({"facts": {"inventory": {"cobblestone": 40}}})["facts"]


def test_a_where_reads_how_many_bag_slots_are_used():
    from minebot.app import guards

    full = {"inventory_slots_used": [34, 36]}
    assert guards.evaluate({"slots_used": {"at_least": 33}}, full) == guards.HOLDS
    assert guards.evaluate({"slots_used": {"at_most": 30}}, full) == guards.DOES_NOT_HOLD
    assert guards.evaluate({"slots_used": {"at_least": 33}}, {}) == guards.UNKNOWN
    assert guards.check({"slots_used": {"at_least": 33}}) == []
    assert guards.check({"slots_used": 33}) != []


def test_the_agents_state_line_says_how_many_slots_are_used():
    import dataclasses
    from types import SimpleNamespace

    from minebot.brain.context_compiler import _render_body_state
    from minebot.game.real_client_body import _body_state
    from tests.unit.test_context_compiler import _state

    payload = {"position": [0, 64, 0], "health": 20, "food": 20, "inventory": {"cobblestone": 12},
               "inventory_slots": slots(34, armour=2)}
    assert _body_state("Bot1", payload, pending=False).inventory_slots_used == 34
    carrying = dataclasses.replace(_state(), inventory_counts={"cobblestone": 12}, inventory_slots_used=34)
    assert "inventory=[cobblestone 12] (34 of 36 inventory slots used)" in _render_body_state(
        SimpleNamespace(body_state=carrying))


def test_cursor_only_item_and_usable_weapon_are_distinguished_across_state_compiler_and_reflex():
    import dataclasses
    from types import SimpleNamespace

    from minebot.app.body_encounter import EncounterController
    from minebot.brain.context_compiler import _render_body_state
    from minebot.game.real_client_body import _body_state
    from tests.unit.test_context_compiler import _state

    payload = {
        "position": [0, 64, 0],
        "health": 12,
        "food": 10,
        "inventory": {"apple": 1, "stone_sword": 1, "stone_pickaxe": 1},
        "inventory_usable": {"stone_sword": 1, "stone_pickaxe": 1},
        "inventory_cursor": {"empty": False, "item": "minecraft:apple", "count": 1},
        "menu_cursor": {"empty": False, "item": "minecraft:apple", "count": 1},
        "usable_melee_weapon": "stone_pickaxe",
        "inventory_slots": slots(36),
    }
    state = _body_state("Bot1", payload, pending=False)
    assert state.inventory_counts == {"apple": 1, "stone_sword": 1, "stone_pickaxe": 1}
    assert state.inventory_usable == {"stone_sword": 1, "stone_pickaxe": 1}
    assert state.inventory_cursor == {"empty": False, "item": "minecraft:apple", "count": 1}
    assert state.usable_melee_weapon == "stone_pickaxe"

    rendered = _render_body_state(SimpleNamespace(body_state=dataclasses.replace(
        _state(),
        inventory_counts=state.inventory_counts,
        inventory_usable=state.inventory_usable,
        inventory_cursor=state.inventory_cursor,
        inventory_slots_used=36,
    )))
    assert "cursor=[apple 1" in rendered
    assert "usable=[stone_pickaxe 1, stone_sword 1]" in rendered

    assert rq.fight_weapon(payload) == "stone_pickaxe"
    assert EncounterController._food_available(payload) is False
    payload_with_usable_food = {**payload, "inventory_usable": {"apple": 1, "stone_pickaxe": 1}}
    assert EncounterController._food_available(payload_with_usable_food) is True
    # When usable_melee_weapon is explicitly None (no hotbar melee weapon), do not pretend a bag sword is usable.
    assert rq.fight_weapon({**payload, "usable_melee_weapon": None, "selected_item": "dirt"}) == "dirt"
