"""Skills mounted on plan-ladder items."""
from tests.unit.floor_examples import EXPLICIT_FLOOR

from types import SimpleNamespace

from minebot.app.ladder_view import ladder_section
from minebot.app.life_profile import MAX_MOUNTED_SKILL_CHARS, MAX_MOUNTED_SKILLS, LifeStore, register_life_tools
from minebot.app.runtime_state import RuntimeScope
from minebot.app.skill_mounts import SkillMounts, ladder_mounts, skill_mount_check
from minebot.brain.context import HARNESS_FACT_PREFIX, AgentContext
from minebot.brain.registry import ToolRegistry


class FakeSkills:
    def __init__(self, bodies, unloadable=()):
        self.bodies = dict(bodies)
        self.unloadable = set(unloadable)

    def read(self, name, version=None):
        if name not in self.bodies:
            return None
        missing = ("craft_item",) if name in self.unloadable else ()
        return SimpleNamespace(name=name, body=self.bodies[name], status="active",
                               loadable=not missing, missing_tools=missing)


SKILLS = FakeSkills({f"skill-{index}": f"# Skill {index}\n\nbody {index}" for index in range(MAX_MOUNTED_SKILLS + 2)})


def _life(tmp_path, skills=SKILLS):
    store = LifeStore(tmp_path, RuntimeScope("s", "w", "MountBot"))
    registry = ToolRegistry()
    register_life_tools(registry, store, skill_check=skill_mount_check(skills))
    tool = registry.get("update_life_project")

    def write(project, operation="upsert", before=None):
        return tool.callable({"operation": operation, "project": project, "before": before,
                              "expected_revision": store.read()["revision"], "reason": "test"})

    return store, write, tool


def _item(store, item_id):
    return next(item for item in store.profile().get("projects") or [] if item["id"] == item_id)


def test_update_life_project_mounts_replaces_and_removes_skills(tmp_path):
    store, write, _tool = _life(tmp_path)
    result = write({"id": "end-fight", "intent": "Kill the dragon.", "skills": ["skill-0", "skill-1"]})
    assert result.success, result.metrics
    assert _item(store, "end-fight")["skills"] == ["skill-0", "skill-1"]
    assert result.metrics["mounted_skills"] == ["skill-0", "skill-1"]
    assert "SKILL_MOUNTED" in result.metrics["skills_note"]
    # Upsert without skills keeps them, as with every other field.
    assert write({"id": "end-fight", "intent": "Kill the dragon today."}).success
    assert _item(store, "end-fight")["skills"] == ["skill-0", "skill-1"]
    assert write({"id": "end-fight", "skills": ["skill-2"]}).success
    assert _item(store, "end-fight")["skills"] == ["skill-2"]
    assert write({"id": "end-fight", "skills": []}).success
    assert "skills" not in _item(store, "end-fight")


def test_an_unknown_or_unloadable_skill_is_a_typed_rejection(tmp_path):
    skills = FakeSkills({"skill-0": "body"}, unloadable={"skill-0"})
    store, write, _tool = _life(tmp_path, skills)
    missing = write({"id": "a", "intent": "A.", "skills": ["no-such-skill"]})
    assert not missing.success and missing.reason == "skill_not_found"
    assert "no-such-skill" in missing.metrics["error"]
    unloadable = write({"id": "a", "intent": "A.", "skills": ["skill-0"]})
    assert not unloadable.success and unloadable.reason == "skill_dependency_unavailable"
    malformed = write({"id": "a", "intent": "A.", "skills": ["Not A Name"]})
    assert not malformed.success and malformed.reason == "life_project_rejected"
    assert store.profile().get("projects") is None


def test_the_write_that_would_mount_one_skill_too_many_keeps_the_item_and_says_which_was_left_off(tmp_path):
    store, write, _tool = _life(tmp_path)
    over = MAX_MOUNTED_SKILLS
    too_many = write({"id": "a", "intent": "A.", "skills": [f"skill-{index}" for index in range(over + 1)]})
    assert not too_many.success and too_many.reason == "skill_mount_count_exceeded"
    for index in range(MAX_MOUNTED_SKILLS):
        assert write({"id": f"item-{index}", "intent": "I.", "skills": [f"skill-{index}"]}).success
    extra = write({"id": f"item-{over}", "intent": "I.", "skills": [f"skill-{over}"]})
    assert extra.success, extra.metrics
    [left] = extra.metrics["skills_not_mounted"]
    assert left["skill"] == f"skill-{over}" and f"at most {MAX_MOUNTED_SKILLS}" in left["why"]
    assert "skills" not in _item(store, f"item-{over}")
    assert extra.metrics["mounted_skills"] == [f"skill-{index}" for index in range(MAX_MOUNTED_SKILLS)]
    # A Skill another item already holds adds nothing to the mounted set.
    assert write({"id": f"item-{over}", "intent": "I.", "skills": ["skill-0"]}).success


def test_the_write_that_would_pass_the_character_cap_mounts_the_skills_that_fit_in_order(tmp_path):
    big = FakeSkills({**{name: "x" * 25_000 for name in ("big-a", "big-b", "big-c")}, "small": "x" * 100})
    store, write, _tool = _life(tmp_path, big)
    assert write({"id": "a", "intent": "A.", "skills": ["big-a", "big-b"]}).success
    over = write({"id": "b", "intent": "B.", "skills": ["big-c", "small"]})
    assert over.success, over.metrics
    assert _item(store, "b")["skills"] == ["small"]
    [left] = over.metrics["skills_not_mounted"]
    assert left["skill"] == "big-c" and str(MAX_MOUNTED_SKILL_CHARS) in left["why"]
    assert "75000 characters" in left["why"] and "Remove one" not in left["why"]
    assert "name it before the others" in over.metrics["skills_not_mounted_note"]
    # Freeing room by replacing a Skill is allowed.
    assert write({"id": "a", "skills": ["big-a"]}).success
    fits = write({"id": "b", "intent": "B.", "skills": ["big-c"]})
    assert fits.success and "skills_not_mounted" not in fits.metrics
    assert _item(store, "b")["skills"] == ["big-c"]


def test_tool_schema_and_description_say_what_mounting_does(tmp_path):
    _store, _write, tool = _life(tmp_path)
    schema = tool.input_schema["properties"]["project"]["properties"]["skills"]
    assert schema["maxItems"] == MAX_MOUNTED_SKILLS
    assert "full text is added to your conversation" in schema["description"]


def test_mount_and_unmount_append_messages_and_traces_in_first_mount_order(tmp_path):
    store, write, _tool = _life(tmp_path)
    delivered, events = [], []
    mounts = SkillMounts(SKILLS, deliver=delivered.append, emit=lambda event, **fields: events.append((event, fields)))

    def sync():
        mounts.sync(ladder_mounts(store.profile().get("projects") or [], store.project_state))

    write({"id": "later", "intent": "Later.", "skills": ["skill-1"]})
    sync()
    # "first" goes ahead of "later" on the ladder; the mounted order stays
    # first-mount order, and skill-1 keeps the item it was first mounted for.
    assert write({"id": "first", "intent": "First.", "skills": ["skill-0", "skill-1"]}, before="later").success
    assert [item["id"] for item in store.profile()["projects"]] == ["first", "later"]
    sync()
    assert delivered == [
        "SKILL_MOUNTED name=skill-1 for=later\n# Skill 1\n\nbody 1",
        "SKILL_MOUNTED name=skill-0 for=first\n# Skill 0\n\nbody 0",
    ]
    assert [mount.name for mount in mounts.mounted()] == ["skill-1", "skill-0"]
    assert events[0] == ("skill_mounted", {"name": "skill-1", "item_id": "later",
                                           "chars": len("# Skill 1\n\nbody 1"), "announced": True})
    assert mounts.budget() == {"mounted_skill_count": 2,
                               "mounted_skill_chars": 2 * len("# Skill 0\n\nbody 0")}
    # "later" leaves: skill-1 is still held by "first", nothing changes.
    write({"id": "later"}, operation="remove")
    sync()
    assert len(delivered) == 2
    # Marking "first" done takes it off the ladder: both unmount.
    write({"id": "first", "status": "done"})
    sync()
    assert delivered[2:] == ["SKILL_UNMOUNTED name=skill-1: no longer in effect",
                             "SKILL_UNMOUNTED name=skill-0: no longer in effect"]
    assert [name for name, _fields in events].count("skill_unmounted") == 2
    assert mounts.mounted() == []


def test_a_finished_item_still_in_projects_no_longer_mounts():
    projects = [{"id": "done-one", "intent": "D.", "status": "done", "skills": ["skill-0"]},
                {"id": "live", "intent": "L.", "status": "paused", "skills": ["skill-1"]}]
    assert ladder_mounts(projects, lambda _item: {}) == [("skill-1", "live")]


def test_a_restart_seeds_the_mounted_set_without_messages():
    delivered = []
    mounts = SkillMounts(SKILLS, deliver=delivered.append)
    mounts.sync([("skill-0", "a")], announce=False)
    assert delivered == [] and mounts.mounted_texts() == ["SKILL_MOUNTED name=skill-0 for=a\n# Skill 0\n\nbody 0"]
    mounts.sync([("skill-0", "a")])
    assert delivered == []


def test_a_mount_message_is_its_own_conversation_item_in_queue_order():
    ctx = AgentContext(system_prompt="sys", goal_text="live")
    ctx.queue_harness_fact("REFLEX_RESULT: done")
    ctx.queue_conversation_item("SKILL_MOUNTED name=skill-0 for=a\n# Skill 0\n\nline one\n  line two")
    ctx.observe_user_message("hello")
    items, count = ctx.pending_turn_items(fallback="continue")
    assert count == 3
    assert items == [
        {"role": "user", "content": f"{HARNESS_FACT_PREFIX}REFLEX_RESULT: done"},
        {"role": "user", "content": "SKILL_MOUNTED name=skill-0 for=a\n# Skill 0\n\nline one\n  line two"},
        {"role": "user", "content": "hello"},
    ]
    assert ctx.pending_item_texts() == [items[1]["content"]]
    ctx.acknowledge_turn_input(count)
    assert ctx.pending_turn_items(fallback="continue") == ("continue", 0)
    assert ctx.pending_item_texts() == []
    # Without a queued item the input is the same single text as before.
    ctx.queue_harness_fact("a fact")
    assert ctx.pending_turn_items(fallback="x") == ctx.pending_turn_input(fallback="x")


def test_ladder_line_shows_the_items_skills():
    record = {"profile": {"projects": [{"id": "end-fight", "intent": "Kill the dragon.", "status": "active",
                                        "skills": ["end-crystals", "end-dragon-beds"]}]}}
    text = ladder_section(record, lambda _item: {})
    assert "end-fight [think] Kill the dragon. skills: end-crystals, end-dragon-beds" in text


def test_a_ladder_already_over_the_cap_still_lets_an_item_come_off(tmp_path):
    names = ("a", "b", "c", "d")
    grown = FakeSkills({"big-" + name: "x" * 100 for name in names})
    store, write, _tool = _life(tmp_path, grown)
    for name in names:
        assert write({"id": name, "intent": name.upper() + ".", "skills": ["big-" + name]}).success
    # The Skills grew since they were mounted: the ladder is over the cap now,
    # and still is with one item off.
    grown.bodies.update({"big-" + name: "x" * 25_000 for name in names})
    off = write({"id": "d"}, operation="remove")
    assert off.success, off.metrics
    assert [item["id"] for item in store.profile()["projects"]] == ["a", "b", "c"]


def test_the_default_items_leave_room_for_the_portal_skill(tmp_path):
    from minebot.app import ladder_floor
    from minebot.app.life_profile import mounted_skill_names
    from minebot.app.skills import SkillCatalog

    store = LifeStore(tmp_path, RuntimeScope("s", "w", "FloorBot"))
    assert ladder_floor.mount_floor(store, EXPLICIT_FLOOR)["errors"] == []
    floor = [name for name, _item in mounted_skill_names(store.profile()["projects"])]
    catalog = SkillCatalog()
    check = skill_mount_check(SimpleNamespace(read=lambda name, version=None: catalog.load(name)))
    check(["nether-portal"], [*floor, "nether-portal"])


def test_an_item_of_another_dimension_mounts_its_skills_only_there():
    from minebot.app.life_profile import mounted_skill_names

    projects = [
        {"id": "home", "intent": "i", "skills": ["first-days"]},
        {"id": "crystals", "intent": "i", "skills": ["end-crystals"], "where": {"dimension": "end"}},
        {"id": "rods", "intent": "i", "skills": ["nether-expedition"], "where": {"dimension": "nether"}},
        {"id": "night", "intent": "i", "skills": ["hostile-survival"], "where": {"daylight": "night"}},
    ]
    names = lambda dimension: [name for name, _item in mounted_skill_names(projects, dimension)]
    assert names("overworld") == ["first-days", "hostile-survival"]
    assert names("end") == ["first-days", "end-crystals"]
    assert names("nether") == ["first-days", "nether-expedition"]
    assert names(None) == ["first-days", "end-crystals", "nether-expedition", "hostile-survival"]
    assert ladder_mounts(projects, lambda _item: {}, "end") == [("first-days", "home"), ("end-crystals", "crystals")]
