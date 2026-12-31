"""A need whose done test is a state of the world: a placed bed counts as much as a carried one."""
import pytest

from minebot.app import ledger, life_profile

BED = {"holds": {"any": [{"item": "bed"}, {"near_block": "bed"}]}}


def test_holds_measure_is_checked_and_kept():
    assert life_profile.check_measure(BED, "bed") == BED
    with pytest.raises(life_profile.LifeProfileError):
        life_profile.check_measure({"holds": BED["holds"], "target": 1}, "bed")
    with pytest.raises(life_profile.LifeProfileError):
        life_profile.check_measure({"holds": {"no_such_predicate": 1}}, "bed")


def test_a_placed_bed_closes_the_need_and_a_carried_one_too():
    placed = {"inventory": {"dirt": 3}, "inventory_complete": True, "position": [0, 64, 0],
              "own_beds": [{"pos": [2, 64, 0], "dimension": "minecraft:overworld"}],
              "dimension": "minecraft:overworld"}
    carried = {"inventory": {"white_bed": 1}, "inventory_complete": True}
    none = {"inventory": {"dirt": 3}, "inventory_complete": True, "own_beds": []}
    assert ledger.measure_reading(BED, carried)["gap"] == 0
    assert ledger.measure_reading(BED, placed)["gap"] == 0
    # No bed carried and none the record knows: the world may still hold one, so the need stays open unread.
    assert ledger.measure_reading(BED, none) is None
    assert "Done test" in ledger.gap_words(BED, ledger.measure_reading(BED, carried))


def test_a_compound_done_test_keeps_the_actual_quantities_distinct_for_agent_and_decision():
    food = {"id": "supplies", "status": "active", "intent": "Provision the trip",
            "measure": {"holds": {"all": [{"hunger": {"at_least": 18}},
                                          {"item": "cooked_meat", "at_least": 6}]}}}
    bag = {"porkchop": 1}
    facts = {"food": 20, "inventory": bag, "inventory_complete": True}

    def need(**changes):
        return ledger.needs_view({**facts, **changes}, {"projects": [food]})[0]

    current = need()
    assert current["state"]["gap"] == 1
    for words in (ledger.need_line(current), ledger.need_words(current)):
        assert "hunger 20 (at least 18)" in words and "carried cooked_meat 0 (at least 6)" in words
    assert "cooked_meat 0" not in ledger.need_line(need(stale=True))
    assert "cooked_meat 0" not in ledger.need_line(need(inventory_complete=False))
    bag.update(cooked_beef=3, cooked_mutton=3)
    enough = need()
    assert enough["state"]["gap"] == 0 and not enough["state"]["workable"]
    assert "None counted" not in ledger.need_line(enough)
    assert "carried cooked_meat 6" in ledger.need_words(need(food=11))
    assert "hunger 11" in ledger.need_words(need(food=11))


def test_reading_amounts_does_not_turn_alternatives_or_negations_into_requirements():
    plant = {"id": "circuit", "intent": "Power and test either device", "status": "active",
             "measure": {"holds": {"all": [
                 {"item": "redstone", "at_least": 12},
                 {"any": [{"item": "lever"}, {"item": "stone_button"}]},
                 {"not": {"item": "tnt"}}, {"slots_used": {"at_most": 30}}]}}}
    facts = {"inventory": {"minecraft:redstone": 5, "lever": 1, "tnt": 1}, "inventory_slots_used": 32}
    item = ledger.needs_view(facts, {"projects": [plant]})[0]
    words = ledger.need_words(item)
    assert "carried redstone 5 (at least 12)" in words and "32 of 36 inventory slots used (at most 30)" in words
    assert all(name not in words for name in ["lever", "stone_button", "tnt"])
    assert item["state"]["gap"] == 1
    again = ledger.needs_view({**facts, "inventory_slots_used": [32, 36]}, {"projects": [plant]})[0]
    assert ledger.need_words(again) == words
