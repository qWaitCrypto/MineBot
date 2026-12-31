"""The verified question changes since the historical fixtures were recorded.

Historical requests stay as recorded; tests apply only these named changes
and compare everything else byte for byte.
"""
import copy
import re

from minebot.app import reflex_question as rq


def main_hand_beside_inventory(request, facts):
    """The recorded main hand, said beside the inventory (not in the body sentence)."""
    selected = facts.get("selected_item")
    if not isinstance(selected, str) or facts.get("selected_item_known") is False:
        return request
    request = copy.deepcopy(request)
    state = {}
    for key, value in request["state"].items():
        if key == "body" and "main_hand" not in state:
            state["main_hand"] = selected or "nothing"
        state[key] = value
        if key == "inventory":
            state["main_hand"] = selected or "nothing"
    request["state"] = state
    return request


def health_measured_beside_health(request, facts):
    """The fixtures predate the measured health fact (how long since the Body last
    lost health, from its own samples). It follows the health sentence and nothing else changes."""
    sentence = rq.health_lost_sentence(facts)
    body = request["state"].get("body") or ""
    health = re.match(r"Health is \d+ of 20\.", body)
    if not sentence or not health:
        return request
    request = copy.deepcopy(request)
    request["state"]["body"] = body[:health.end()] + " " + sentence + body[health.end():]
    return request


def intent_question_while_running(request, intent):
    """While work runs for an intent, next_step is no longer beside keep_going;
    whether the intent is shown is its own request (returned second)."""
    request = copy.deepcopy(request)
    request["questions"]["q"]["criteria"].pop("next_step", None)
    return request, rq.done_question(request["state"], intent)


def animals_and_totals(expected, facts):
    """The harmless creatures near the Body are said after the
    threats, and the inventory carries a total for kinds the game treats as
    one. All other fields stay as recorded."""
    import copy

    from minebot.app import reflex_question as rq

    expected = copy.deepcopy(expected)
    state = expected["state"]
    inventory = rq._inventory(facts)
    if "inventory" in state and inventory is not None:
        state["inventory"] = rq.inventory_words(inventory)
    animals = rq.animals_sentence(facts)
    if animals:
        rebuilt = {}
        for key, value in state.items():
            rebuilt[key] = value
            if key == "threats":
                rebuilt["animals"] = animals
        assert "animals" in rebuilt
        expected["state"] = rebuilt
    return expected
