"""A need's tries say what its own run took out of the inventory as well as what it brought."""

from minebot.app import ledger


def test_a_crafting_run_says_what_it_spent_and_what_it_made():
    fact = ledger.try_fact({"outcome": "completed",
                            "inventory_change": {"blaze_rod": -7, "ender_eye": 14, "ender_pearl": -14}})

    assert "spent or lost 7 blaze_rod and 14 ender_pearl" in fact
    assert "brought 14 ender_eye" in fact


def test_the_tried_line_carries_the_spending():
    entry = ledger.try_entry({"outcome": "completed", "way": "craft_item",
                              "inventory_change": {"blaze_rod": -7, "ender_eye": 14, "ender_pearl": -14}})

    line = ledger.tries_words([entry])

    assert line.startswith("Tried: craft_item: ")
    assert "7 blaze_rod" in line and "14 ender_pearl" in line and "14 ender_eye" in line


def test_a_run_that_changed_nothing_says_no_items():
    fact = ledger.try_fact({"outcome": "completed", "inventory_change": {}})

    assert "spent" not in fact and "brought" not in fact
