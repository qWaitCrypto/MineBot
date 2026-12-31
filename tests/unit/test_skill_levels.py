"""The Agent's catalog and its one-turn read follow the selected experiment."""
import json

import pytest

from minebot.app import posture
from minebot.app.life_profile import LifeProfileError, project_from_template
from minebot.app.runner import _model_tool_payload
from minebot.app.runtime_state import RuntimeScope, RuntimeStateStore
from minebot.app.skill_mounts import SkillMounts
from minebot.app.skills import SkillCatalog, SkillCatalogError, SkillWorkspace, skill_ladder_items
from tests.unit.test_agent_skills import bind_workspace

GENERAL = {"first-days", "food-and-hunting", "hostile-survival", "mob-fights", "resource-progression",
           "evidence-led-exploration", "recovery-and-continuation", "skill-authoring"}


def _load(registry, name):
    tool = registry.get("load_skill")
    result = tool.callable({"name": name})
    message = _model_tool_payload(tool.name, result.to_payload(), trace_ref="read", projector=tool.projector)
    return result, json.dumps(message)


@pytest.mark.parametrize("level", ["all", "general", "none"])
@pytest.mark.parametrize("templates", [False, True])
def test_skills_reach_the_agent_without_changing_posture(monkeypatch, level, templates):
    monkeypatch.setenv("MINEBOT_SKILLS", level)
    monkeypatch.setenv("MINEBOT_SKILL_TEMPLATES", "on" if templates else "off")
    store = RuntimeStateStore(":memory:")
    catalog = SkillCatalog()
    workspace = SkillWorkspace(store, RuntimeScope("s", "w", "bot"), catalog)
    try:
        registry = bind_workspace(workspace)
        expected = set(catalog.names) if level == "all" else GENERAL if level == "general" else set()
        snap = workspace.catalog_snapshot()
        assert {item["name"] for item in snap.descriptors} == expected
        assert {item["name"] for item in workspace.list(limit=50)["skills"]} == expected
        for name in catalog.names:
            assert (f"- {name}:" in snap.rendered) == (name in expected)
            result, _ = _load(registry, name)
            assert result.success == (name in expected)
            if name not in expected:
                assert result.reason == "skill_not_found"
        if expected:
            result, message = _load(registry, "resource-progression")
            assert "live inventory and recipe dependencies" in message
            assert ("Ladder items:" in snap.rendered) == templates
            assert ("iron-armour" in skill_ladder_items(result.metrics["instructions"])) == templates
            assert ("for slot, piece" in message) == templates
        else:
            assert snap.rendered == ""
        # A level alone does not erase existing work or change an internal read.
        assert workspace.read("nether-portal") is not None
        mounts = []
        SkillMounts(workspace, deliver=mounts.append).sync([("first-days", "food")])
        assert len(mounts) == 1 and not skill_ladder_items(mounts[0])
        assert ("Ladder templates for update_life_project: first-days/stone-kit" in mounts[0]) == templates
        if not templates:
            assert not any(skill_ladder_items(workspace.read(name).body) for name in catalog.names)
        posture.skill_defaults.cache_clear()
        assert posture.skill_defaults() == posture.defaults_from(catalog.load("hostile-survival").body)
        assert posture.skill_defaults()["safe_within_s"] > 0
        assert catalog.settings.manifest() == {"skills_level": level, "skill_templates": templates}
        ref = {"id": "stock", "template": "dragon-ledger-overworld/buckets"}
        if templates:
            assert project_from_template(ref)["measure"]["target"] == 3
        else:
            with pytest.raises(LifeProfileError, match="templates are disabled"):
                project_from_template(ref)
            assert project_from_template({"id": "my-program"}) == {"id": "my-program"}
    finally:
        store.close()


@pytest.mark.parametrize("variable", ["MINEBOT_SKILLS", "MINEBOT_SKILL_TEMPLATES"])
def test_mistyped_skill_setting_is_not_recorded_as_a_valid_batch(monkeypatch, variable):
    monkeypatch.setenv(variable, "typo")
    with pytest.raises(SkillCatalogError, match=variable):
        SkillCatalog()


@pytest.mark.parametrize("alias,source,target", [("iron-pickaxe", "iron-pick", 1), ("buckets", "bucket", 3)])
def test_legacy_ledger_names_are_aliases_with_their_own_measure(alias, source, target):
    entry = project_from_template({"template": f"dragon-ledger-overworld/{alias}"})
    canonical = project_from_template({"template": f"resource-progression/{source}"})
    assert entry["id"] == alias and canonical["id"] == source
    assert entry["program"] == canonical["program"]
    assert entry["measure"]["target"] == target
    assert entry["skills"] == ["resource-progression", "dragon-ledger-overworld"]
