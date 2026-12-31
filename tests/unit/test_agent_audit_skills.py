from pathlib import Path
import re

import pytest

from minebot.app.life_profile import WHERE_HINT
from minebot.brain.persona import MINEBOT_SYSTEM_PROMPT


def test_ladder_where_description_uses_current_condition_shape():
    assert 'a condition object in work' not in WHERE_HINT.lower()
    assert 'a wait condition or a repeat' not in WHERE_HINT
    assert '{"text": words}' in WHERE_HINT
    assert 'Writing when without where drops the old where' in WHERE_HINT


def test_persona_uses_current_ladder_contract():
    prompt = MINEBOT_SYSTEM_PROMPT
    assert '`work`' not in prompt
    assert 'work tree' not in prompt
    assert '`repeat`' not in prompt
    assert 'measured gap' in prompt
    assert 'ran_unproven' in prompt


def test_persona_distinguishes_body_wait_from_agent_wait():
    prompt = MINEBOT_SYSTEM_PROMPT
    assert 'Inside a program, `wait` and `until`' in prompt
    assert 'Agent tool `wait`' in prompt
    assert 'call it only when' not in prompt
    assert 'use it only when' not in prompt
    assert 'queued' in prompt and '`replace=true`' in prompt


@pytest.mark.parametrize("skill", [
    "food-and-hunting", "end-preparation", "nether-expedition", "ender-eyes-stronghold",
    "resource-progression", "recovery-and-continuation", "skill-authoring",
])
def test_judgment_guidance_is_not_a_numbered_sequence(skill):
    text = (Path("minebot/skills/catalog") / skill / "SKILL.md").read_text(encoding="utf-8")
    assert not any(re.match(r'\s*\d+[.)]\s', line) for line in text.splitlines())


@pytest.mark.parametrize('skill, recipe_facts', [
    ('end-dragon-beds', ('4.5 blocks', 'between', 'perch', 'use_on_block')),
    ('dragon-ledger-end', ('caged', 'heals', 'set_walk_gaze')),
    ('dragon-ledger-nether', ('adult piglin', 'eyes', 'gaps grow')),
    ('dragon-ledger-overworld', ('Water below it does not count', 'stand_points', 'required_watched_item_deltas')),
])
def test_dragon_skill_describes_dependencies_without_setting_global_order(skill, recipe_facts):
    text = (Path('minebot/skills/catalog') / skill / 'SKILL.md').read_text(encoding='utf-8')
    prose = re.sub(r'```.*?```', '', text, flags=re.S)
    assert not re.search(r'^\s*\d+\.\s|\*\*Order\.\*\*|The needs, in order|One stage at a time|\*\*No waiting\.\*\*', prose, re.M)
    assert all(fact in prose for fact in recipe_facts)
