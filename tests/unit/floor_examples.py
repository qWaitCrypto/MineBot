"""Explicit scheduling fixtures for the generic floor and phase tests."""
import json
from pathlib import Path

_ITEMS = json.loads((Path(__file__).parents[1] / "fixtures" / "floor_calls.json").read_text())["items"]


def example(ref, **overrides):
    key = ref.split("/", 1)[1]
    sample = _ITEMS[key]
    return {**{k: sample[k] for k in ("id", "intent", "when", "where", "standing") if k in sample},
            "template": ref, **overrides}


DUSK = example("hostile-survival/cover", id="dusk-cover",
    intent="the Body is in cover for the night: in its own shaft with a block above its head",
    when="it is dusk, or night with open sky above the Body, no bed is known, and the Body is not yet in its home or in cover",
    where={"all": [{"any": [{"daylight": "dusk"}, {"all": [{"daylight": "night"}, {"open_sky": True}]}]},
                   {"not": {"near_block": "bed"}}, {"text": "the Body is not yet in its home or in cover"}]})
NIGHT = example("hostile-survival/tunnel", id="night-mine",
    intent="the Body mines its own tunnel through the night",
    when="it is dusk or night, no bed can be slept in, and a pickaxe, torches and blocks are in the inventory",
    where={"all": [{"daylight": ["dusk", "night"]}, {"text": "no bed can be slept in"}, {"tool": "pickaxe"},
                   {"item": "torch"}, {"text": "blocks are in the inventory"}]})
FOOD = example("food-and-hunting/food", where={"all": [{"dimension": "overworld"}, _ITEMS["food"]["where"]]})
BED = example("first-days/bed", where={"all": [{"dimension": "overworld"}, *_ITEMS["bed"]["where"]["all"]]})
EXPLICIT_FLOOR = (example("first-days/stone-kit"), example("resource-progression/iron-pick"),
                  example("resource-progression/bucket"), FOOD, example("first-days/iron"),
                  example("resource-progression/iron-armour"), BED, DUSK,
                  example("hostile-survival/sleep"), NIGHT, example("nether-expedition/blaze-rods"),
                  example("end-crystals/crystals"))
