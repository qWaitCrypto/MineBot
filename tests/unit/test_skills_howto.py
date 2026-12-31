"""Skills say how a thing is done; the order, the pace and the judgement are the Agent's.

A need a Skill writes out is what update_life_project puts on: it carries no pace and no
clock gate, and the Skill's words set no minute marks. HOWTO_SKILLS lists the Skills held
to this; the rest join it as they are rewritten."""
import ast
import re

import pytest

from minebot.app.life_profile import project_from_template
from minebot.app.skills import SkillCatalog, skill_ladder_items

HOWTO_SKILLS = ["dragon-ledger-overworld", "nether-portal", "resource-progression", "food-and-hunting", "mob-fights",
                "first-days", "hostile-survival"]
# The game lets a bed be slept in only at night: an item that does nothing but sleep may say so.
SLEEP_TOOLS = {"go_to_bed", "place_bed_and_sleep"}
MINUTE_MARK = re.compile(r"\bby minute\b|\bwithin the minute\b|\binside an hour\b|\bminute \d+", re.IGNORECASE)


def _paced_or_clocked(value, path="item"):
    """Where an installed item carries a pace or a daylight gate, at any depth."""
    found = []
    if isinstance(value, dict):
        for key, child in value.items():
            if key in ("pace", "within_s", "daylight"):
                found.append(f"{path}.{key}")
            found += _paced_or_clocked(child, f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            found += _paced_or_clocked(child, f"{path}[{index}]")
    return found


def _tools(program):
    """Body calls only: checking a bed with a read doesn't change the sleep exception."""
    from tests.unit.test_floor_programs import functions
    return {node.func.id for node in ast.walk(ast.parse(program['code']))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id in functions() and functions()[node.func.id].body}


@pytest.mark.parametrize("name", HOWTO_SKILLS)
def test_a_need_put_on_from_the_skill_carries_no_pace_and_no_clock(name):
    items = skill_ladder_items(SkillCatalog().load(name).body)
    for item_id in items:
        installed = project_from_template({"id": item_id, "template": f"{name}/{item_id}"})
        found = _paced_or_clocked(installed)
        if _tools(installed["program"]) == SLEEP_TOOLS:
            found = [path for path in found if not path.endswith(".daylight")]
        assert found == [], f"{name}/{item_id}"


@pytest.mark.parametrize("name", HOWTO_SKILLS)
def test_the_skill_sets_no_minute_marks(name):
    document = SkillCatalog().load(name)
    text = f"{document.description}\n{document.body}"
    assert MINUTE_MARK.findall(text) == [], name


@pytest.mark.parametrize("name", HOWTO_SKILLS)
def test_the_description_fits_the_catalog_line(name):
    description = SkillCatalog().load(name).description
    assert len(description) <= 320 and ": " not in description, name


def test_the_checks_catch_a_pace_a_clock_and_a_minute_mark():
    item = {"id": "x", "pace": {"gap_down_by": 1, "within_s": 60},
            "work": {"kind": "choice", "options": [{"when": {"where": {"daylight": "day"}}}]}}
    assert _paced_or_clocked(item) == ["item.pace", "item.pace.within_s",
                                       "item.work.options[0].when.where.daylight"]
    assert MINUTE_MARK.findall("in the Nether by minute 50, through inside an hour") == ["by minute", "inside an hour"]


def test_all_catalog_program_templates_leave_scheduling_to_the_caller():
    catalog = SkillCatalog()
    # standing describes whether a satisfied need can reopen, independently of scheduling.
    recurring = set()
    for name in catalog.names:
        for item_id, template in skill_ladder_items(catalog.load(name).body).items():
            assert not {"when", "where", "pace"} & template.keys(), (name, item_id)
            if "standing" in template:
                assert isinstance(template["standing"], bool)
                if template["standing"]:
                    assert "holds" in template["measure"]
                    recurring.add((name, item_id))
    assert recurring == {("food-and-hunting", "food"), ("end-crystals", "crystals")}


def test_a_pace_the_agent_writes_beside_the_template_is_kept():
    item = project_from_template({"id": "buckets", "template": "dragon-ledger-overworld/buckets",
                                  "pace": {"gap_down_by": 1, "within_s": 600}})
    assert item["pace"] == {"gap_down_by": 1, "within_s": 600}
