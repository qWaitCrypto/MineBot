"""Craft and storage guidance as delivered by the default Overworld ladder."""
from tests.unit.floor_examples import EXPLICIT_FLOOR
from types import SimpleNamespace

import pytest

from minebot.app import ladder_floor
from minebot.app.life_profile import LifeStore
from minebot.app.runtime_state import RuntimeScope
from minebot.app.skill_mounts import SkillMounts, ladder_mounts
from minebot.app.skills import SkillCatalog
from minebot.brain.persona import MINEBOT_SYSTEM_PROMPT


@pytest.fixture
def mounted(tmp_path):
    store = LifeStore(tmp_path, RuntimeScope("s", "w", "CraftBot"))
    assert ladder_floor.mount_floor(store, EXPLICIT_FLOOR)["errors"] == []
    wanted = ladder_mounts(store.profile()["projects"], store.project_state, "overworld")
    delivered = []
    mounts = SkillMounts(SimpleNamespace(read=SkillCatalog().load), deliver=delivered.append)
    mounts.sync(wanted)
    assert delivered == mounts.mounted_texts()
    return {mount.name: mount for mount in mounts.mounted()}


def _has(text, *phrases):
    text = " ".join(text.split())
    for phrase in phrases:
        assert phrase in text


def test_smelting_guidance_delivers_site_reach_estimate_and_wait_cost(mounted):
    _has(mounted["first-days"].text, "`facts.known_furnaces`", "`pos`", "`distance`", "walk to within reach",
         "`ready_in_s`", "`seconds_to_finish`", "while its area stays loaded", "`take='output'`")
    _has(MINEBOT_SYSTEM_PROMPT, "'free', the default", "return trip to the furnace", "beyond reach")


@pytest.mark.parametrize('skill', ['first-days', 'food-and-hunting'])
def test_furnace_guidance_distinguishes_ready_zero_from_missing(mounted, skill):
    for text in (mounted[skill].text, MINEBOT_SYSTEM_PROMPT):
        _has(text, '`facts.furnace_ready(p)` returns a boolean', 'True means the batch is estimated ready')
    _has(mounted[skill].text, '`done_by_now > 0`', '`ready_in_s == 0`', '`is None`', '`0` is false in Python')
    _has(MINEBOT_SYSTEM_PROMPT, 'if until(lambda: facts.furnace_ready(p),')
    assert 'ready_in_s == 0' not in MINEBOT_SYSTEM_PROMPT


@pytest.mark.parametrize('skill', ['recovery-and-continuation', 'resource-progression'])
def test_failure_guidance_explains_retry_and_alternatives(skill):
    for text in (SkillCatalog().load(skill).body, MINEBOT_SYSTEM_PROMPT):
        _has(text, '`canRetry=false`', '`r.can_retry`', 'failure', 'unchanged',
             '`same_as_before` without dispatch', 'another method', 'target', 'end the program')


@pytest.mark.parametrize("skill", ["first-days", "resource-progression"])
def test_crafting_guidance_delivers_recipes_and_allocation_costs(mounted, skill):
    _has(mounted[skill].text, "3 iron ingots and 2 sticks", "2 planks make 4 sticks",
         "what you can mine", "how fast", "armour reduces damage", "room for the result")


def test_bag_guidance_delivers_storage_and_discard_tradeoffs(mounted):
    _has(mounted["first-days"].text, "`store_items`", "`keep`", "`free_slots`", "return trip",
         "off the route", "pick them up again", "net free slots")
    _has(MINEBOT_SYSTEM_PROMPT, "nearly full", "`store_items`", "off the route", "pick them up again")


def test_craft_guidance_fits_its_prompt_budget(mounted):
    # Cap the two mounted bodies locally as well as guarding the always-loaded text.
    assert mounted["first-days"].chars <= 12_500
    assert mounted["resource-progression"].chars <= 5_300
    assert len(MINEBOT_SYSTEM_PROMPT) <= 7_000
