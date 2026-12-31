"""Every ladder item a Skill writes parses, and the needs counted in eyes, rods and pearls count the stored ones."""
import json
import re

from minebot.app.life_profile import check_measure
from minebot.app.skills import SkillCatalog, skill_ladder_items

CATALOG = SkillCatalog()


def test_every_ladder_item_written_in_a_skill_parses():
    for name in ("nether-portal", "nether-expedition", "dragon-ledger-nether", "dragon-ledger-overworld",
                 "dragon-ledger-end", "hostile-survival", "ender-eyes-stronghold", "end-preparation"):
        body = CATALOG.load(name).body
        for block in re.findall(r"```json\n(.*?)```", body, flags=re.S):
            if block.lstrip().startswith('{"id"'):
                json.loads(block)  # a broken item is silently no template at all


def test_the_needs_counted_in_eyes_rods_and_pearls_count_the_stored_ones():
    counted = {}
    for name in ("dragon-ledger-nether", "dragon-ledger-overworld", "dragon-ledger-end"):
        for item_id, item in skill_ladder_items(CATALOG.load(name).body).items():
            measure = item.get("measure")
            if isinstance(measure, dict) and measure.get("count") in ("ender_eye", "ender_pearl", "blaze_rod"):
                counted[item_id] = check_measure(measure, item_id)

    assert set(counted) == {"rods", "pearls", "eyes"}
    assert all(measure.get("include_stored") is True for measure in counted.values())
