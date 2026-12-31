"""Persist a life profile for each bot and world."""
import json
from types import SimpleNamespace

import pytest

from minebot.app.life_profile import (
    MAX_OPEN_NEEDS,
    LifeProfileError,
    LifeProfileUnreadable,
    LifeRevisionConflict,
    LifeStore,
    life_summary,
    register_life_tools,
)
from minebot.app.runtime_state import RuntimeScope
from minebot.brain.registry import RegisteredTool, ToolRegistry, ToolSidecar

SCOPE = RuntimeScope("127.0.0.1:25569", "world-a", "LifeBot")
HOME = {"pos": [147, 70, 164], "dimension": "minecraft:overworld", "note": "the clearing by spawn"}
# HOME written as one of the Agent's places.
HOME_PLACE = {"at": HOME["pos"], "dimension": HOME["dimension"], "note": HOME["note"], "role": "home"}
FIELD = {"name": "wheat field", "from": [150, 69, 160], "to": [156, 69, 166]}


def seed(tmp_path, value):
    path = tmp_path / "life-profile.json"
    path.write_text(json.dumps(value), encoding="utf-8")
    return str(path)


def test_frame_cache_sees_each_accepted_edit_while_disk_is_behind(tmp_path, monkeypatch):
    store = LifeStore(tmp_path, SCOPE)
    queue = []
    monkeypatch.setattr(store._writer, "write", lambda fn, *args: queue.append((fn, args)))
    versions = [store.version()]
    for revision, text in enumerate(("go west", "go east")):
        store.update({"routine": text}, expected_revision=revision, reason="new assignment")
        versions.append(store.version())
        assert store.profile()["routine"] == text
    assert len(set(versions)) == 3
    for fn, args in queue:
        fn(*args)
        assert store.profile()["routine"] == "go east"
    assert store.version() == (store.path.stat().st_mtime_ns, store.path.stat().st_size)


def test_seed_file_is_imported_once_as_revision_one(tmp_path):
    seed_path = seed(tmp_path, {"home": {"pos": [1, 64, 2]}, "routine": "Stay near home.", "world": "old"})
    store = LifeStore(tmp_path / "life", SCOPE, seed_path=seed_path)
    record = store.read()
    assert record["revision"] == 1
    assert record["profile"] == {"home": {"pos": [1, 64, 2]}, "routine": "Stay near home."}
    assert record["changes"][0]["author"] == "user_file"
    store.update({"routine": "Stay at home at night."}, expected_revision=1, reason="nights are dangerous")
    # A restart with the same seed keeps the Agent's own revision.
    again = LifeStore(tmp_path / "life", SCOPE, seed_path=seed_path)
    assert again.read()["revision"] == 2
    assert again.profile()["routine"] == "Stay at home at night."


def test_each_world_and_bot_has_its_own_file(tmp_path):
    first = LifeStore(tmp_path, SCOPE)
    other_world = LifeStore(tmp_path, RuntimeScope("127.0.0.1:25569", "world-b", "LifeBot"))
    first.update({"places": [HOME_PLACE]}, expected_revision=0, reason="I picked a home")
    assert first.path != other_world.path
    assert other_world.profile() == {}
    assert first.path.name.startswith("LifeBot-")


def test_update_needs_the_current_revision_and_a_reason(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    store.update({"places": [HOME_PLACE]}, expected_revision=0, reason="I picked a home")
    with pytest.raises(LifeRevisionConflict):
        store.update({"routine": "x"}, expected_revision=0, reason="stale")
    with pytest.raises(LifeProfileError, match="why"):
        store.update({"routine": "x"}, expected_revision=1, reason=" ")
    record = store.update({"places": [{"at": HOME["pos"], "role": None}], "personality": "Quiet."},
                          expected_revision=1, reason="moved out")
    assert record["revision"] == 2 and "home" not in record["profile"]
    assert [change["reason"] for change in record["changes"]] == ["I picked a home", "moved out"]


@pytest.mark.parametrize("changes,message", [
    ({"places": [{"at": [1, 2], "role": "home"}]}, r"places\[0\].at"),
    ({"home": {"pos": [1, 2, 3]}}, "unknown profile fields"),
    ({"relationships": [{"note": "no name"}]}, "player"),
    ({"mine": {"areas": [{"name": "a", "from": [0, 0, 0]}]}}, "to"),
    ({"projects": []}, "unknown profile fields"),
])
def test_shape_is_checked_but_content_is_not(tmp_path, changes, message):
    store = LifeStore(tmp_path, SCOPE)
    with pytest.raises(LifeProfileError, match=message):
        store.update(changes, expected_revision=0, reason="r")
    assert store.read()["revision"] == 0


def test_body_loop_reads_the_new_revision_on_the_next_frame(tmp_path):
    from minebot.app.body_loop import BodyLoop

    store = LifeStore(tmp_path, SCOPE)
    loop = BodyLoop.__new__(BodyLoop)
    loop._life_profile = {}
    loop.attach_life_store(store)
    assert loop.current_life_profile() == {}
    store.update({"routine": "Follow qwait when he is nearby."}, expected_revision=0, reason="he asked")
    assert loop.current_life_profile()["routine"] == "Follow qwait when he is nearby."


def registry_with(*tools):
    registry = ToolRegistry()
    for name, scope in tools:
        registry.register(RegisteredTool(name, name, {"type": "object"}, lambda params: None,
                                         ToolSidecar(name, mutating=True, body_scope=scope)))
    return registry


def call(registry, name, **params):
    return registry.get(name).callable(params)


def test_life_tools_read_and_write_without_touching_the_body(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    registry = registry_with()
    register_life_tools(registry, store)
    for name in ("read_life", "update_life", "update_life_project"):
        assert registry.get(name).sidecar.can_mutate_body is False
    assert call(registry, "read_life").metrics["revision"] == 0
    stale = call(registry, "update_life", changes={"places": [HOME_PLACE]}, expected_revision=3, reason="r")
    assert stale.success is False and stale.reason == "life_update_rejected" and stale.metrics["revision"] == 0
    written = call(registry, "update_life", changes={"places": [HOME_PLACE]}, expected_revision=0, reason="r")
    assert written.success and written.metrics["profile"]["home"] == HOME


@pytest.mark.parametrize("field", ["routine", "personality"])
def test_life_text_rejection_reports_submitted_length_and_schema_limit(tmp_path, field):
    from minebot.app.runner import _model_tool_payload

    registry = registry_with()
    register_life_tools(registry, LifeStore(tmp_path, SCOPE))
    tool = registry.get("update_life")
    result = call(registry, tool.name, changes={field: "木" * 1180}, expected_revision=0, reason="r")
    shown = _model_tool_payload(tool.name, result.to_payload(), trace_ref="length", projector=tool.projector)
    assert shown["summary"]["error"] == f"{field} is 1180 characters; the limit is 1000"
    assert tool.input_schema["properties"]["changes"]["properties"][field]["maxLength"] == 1000


def test_long_notes_do_not_reject_valid_work_or_truncate_authorization(tmp_path):
    registry = registry_with()
    store = LifeStore(tmp_path, SCOPE)
    register_life_tools(registry, store)
    result = call(registry, "update_life_project", operation="upsert",
                  project={"id": "build", "intent": "build a barn", "note": "x" * 1180}, expected_revision=0)
    assert result.success and result.metrics["note_limits"] == ["build.note kept 1000 of 1180 characters."]
    assert len(store.profile()["projects"][0]["note"]) == 1000
    notes = ["s" * 257, "w" * 1180]
    changes = {"stance": "a" * 521, "places": [{"at": [i, 60, 3], "note": n} for i, n in enumerate(notes)]}
    result = call(registry, "update_life", changes=changes, expected_revision=1)
    assert result.success and result.metrics["note_limits"] == ["places[1].note kept 1000 of 1180 characters."]
    assert store.profile()["stance"]["text"] == changes["stance"]
    assert {p["use"] for p in store.world.marks()} == {notes[0], notes[1][:1000]}
    assert len(changes["places"][1]["note"]) == 1180


@pytest.mark.parametrize("field,length,limit,where", [
    ("id", 49, 48, None), ("intent", 301, 300, "write_memory"), ("when", 301, 300, "write_memory"),
    ("why", 1001, 1000, "account")])
def test_other_project_text_limits_are_declared_and_reported(tmp_path, field, length, limit, where):
    # Intents grew to hundreds of characters of evidence, and notes
    # overflowed 1000 again and again.
    store = LifeStore(tmp_path, SCOPE)
    store.update({"mine": {"areas": [FIELD]}}, expected_revision=0, reason="mine")
    registry = registry_with(("farm_area", ("navigation", "blocks")))
    register_life_tools(registry, store)
    tool = registry.get("update_life_project")
    result = call(registry, tool.name, operation="upsert", project=project(**{field: "x" * length}),
                  expected_revision=1, reason="r")
    name = "project.id" if field == "id" else f"wheat-field.{field}"
    assert result.metrics["error"].startswith(f"{name} is {length} characters; the limit is {limit}")
    schema = tool.input_schema["properties"]["project"]["properties"][field]
    assert schema["maxLength"] == limit
    if where:
        # The refusal and the schema both say where longer writing goes.
        assert where in result.metrics["error"] and where in schema["description"]


def test_an_item_written_before_the_sentence_limit_keeps_its_intent_until_rewritten(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    store.update_project("upsert", {"id": "old", "intent": "x" * 299}, expected_revision=0, reason="r")
    record = store.read()
    record["profile"]["projects"][0]["intent"] = "x" * 900  # as an older store left it
    store._write(record)
    # Other writes go through; rewriting the old item's intent must be one sentence.
    store.update({"routine": "Home before dark."}, expected_revision=1, reason="r")
    store.update_project("upsert", {"id": "old", "note": "still long"}, expected_revision=2, reason="r")
    with pytest.raises(LifeProfileError, match="old.intent is 400 characters; the limit is 300"):
        store.update_project("upsert", {"id": "old", "intent": "y" * 400}, expected_revision=3, reason="r")
    with pytest.raises(LifeProfileError, match="goal is 301 characters"):
        store.put_delegated({"goal": "g" * 301, "timeout_s": 60}, WALK)


@pytest.mark.parametrize("changes,field,schema_path", [
    ({"places": [{"at": [0, 64, 0], "dimension": "x" * 1001, "role": "home"}]}, "places[0].dimension",
     ("places", "items", "properties", "dimension")),
    ({"mine": {"areas": [{"name": "x" * 1001}]}}, "mine.areas[0].name",
     ("mine", "properties", "areas", "items", "properties", "name")),
    ({"mine": {"areas": [{**FIELD, "dimension": "x" * 1001}]}}, "mine.areas[0].dimension",
     ("mine", "properties", "areas", "items", "properties", "dimension")),
    ({"relationships": [{"player": "x" * 1001}]}, "relationships[0].player",
     ("relationships", "items", "properties", "player")),
    ({"relationships": [{"player": "qwait", "note": "x" * 1001}]}, "relationships[0].note",
     ("relationships", "items", "properties", "note")),
])
def test_nested_life_text_fields_declare_their_existing_limits(tmp_path, changes, field, schema_path):
    registry = registry_with()
    register_life_tools(registry, LifeStore(tmp_path, SCOPE))
    tool = registry.get("update_life")
    schema = tool.input_schema["properties"]["changes"]["properties"]
    for key in schema_path:
        schema = schema[key]
    assert schema["maxLength"] == 1000
    result = call(registry, tool.name, changes=changes, expected_revision=0, reason="r")
    assert result.metrics["error"] == f"{field} is 1001 characters; the limit is 1000"


def test_a_life_write_shows_the_agent_what_changed_not_the_whole_profile(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    registry = registry_with(("farm_area", ("navigation", "blocks")))
    register_life_tools(registry, store)
    written = call(registry, "update_life",
                   changes={"places": [HOME_PLACE], "routine": "Home before dark.", "mine": {"areas": [FIELD]}},
                   expected_revision=0, reason="r")
    shown = registry.get("update_life").projector(written.reason, written.metrics)
    assert set(shown) == {"revision", "changed"} and shown["revision"] == 1
    assert shown["changed"]["routine"] == "Home before dark." and set(shown["changed"]) == {"places", "routine", "mine"}
    assert [place["role"] for place in shown["changed"]["places"]] == ["home"]
    accepted = call(registry, "update_life_project", operation="upsert", project=project(),
                    expected_revision=1, reason="start a field")
    shown = registry.get("update_life_project").projector(accepted.reason, accepted.metrics)
    assert "projects" not in shown and shown["ladder"] == ["wheat-field"]
    # The written item as it is held, its program with it.
    assert shown["project"]["id"] == "wheat-field" and shown["project"]["program"] == project()["program"]
    # read_life is the tool that answers with the whole profile.
    read = call(registry, "read_life")
    assert "profile" in registry.get("read_life").projector(read.reason, read.metrics)


def project(**extra):
    return {"id": "wheat-field", "intent": "wheat_seeds sown on every farmland block in the wheat field",
            "area": "wheat field",
            "program": {"code": "farm_area(area='wheat field')", "timeout_s": 600}, **extra}


def test_project_writes_must_stay_inside_its_own_area(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    registry = registry_with(("farm_area", ("navigation", "blocks")), ("move_to", ("navigation",)))
    register_life_tools(registry, store)
    no_area = call(registry, "update_life_project", operation="upsert", project=project(),
                   expected_revision=0, reason="start a field")
    assert no_area.success is False and "mine.areas" in no_area.metrics["error"]
    call(registry, "update_life", changes={"places": [HOME_PLACE], "mine": {"areas": [FIELD]}},
         expected_revision=0, reason="this field is mine")
    accepted = call(registry, "update_life_project", operation="upsert", project=project(),
                    expected_revision=1, reason="start a field")
    assert accepted.success and accepted.metrics["projects"][0]["status"] == "active"
    paused = call(registry, "update_life_project", operation="upsert",
                  project={"id": "wheat-field", "status": "paused", "note": "North row done."},
                  expected_revision=2, reason="winter")
    assert paused.metrics["projects"][0]["status"] == "paused"
    assert paused.metrics["projects"][0]["program"]["code"] == "farm_area(area='wheat field')"
    removed = call(registry, "update_life_project", operation="remove", project={"id": "wheat-field"},
                   expected_revision=3, reason="done with it")
    assert removed.success and removed.metrics["projects"] == []


def test_unregistered_tools_cannot_enter_a_project(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    registry = registry_with()
    register_life_tools(registry, store)
    call(registry, "update_life", changes={"mine": {"areas": [FIELD]}}, expected_revision=0, reason="mine")
    result = call(registry, "update_life_project", operation="upsert", project=project(),
                  expected_revision=1, reason="start")
    assert result.success is False and "wheat-field.program line 1: unknown function farm_area" in result.metrics["error"]


def test_summary_tells_the_agent_where_it_lives_and_leaves_the_ladder_to_ladder(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    assert "no life profile" in life_summary(store.read())["note"]
    store.update({"places": [HOME_PLACE], "mine": {"areas": [FIELD]}}, expected_revision=0, reason="home")
    store.update_project("upsert", project(), expected_revision=1, reason="start")
    store.record_project_result("wheat-field", {"outcome": "blocked", "reason": "no seeds"})
    summary = life_summary(store.read())
    # The home is in PLACES, with the other places; LIFE does not say it again.
    assert "home" not in summary and summary["mine_areas"] == ["wheat field"]
    # One list of the items, in LADDER.
    assert "projects" not in summary


def test_agent_context_carries_the_life_summary():
    from minebot.brain.context import AgentContext

    context = AgentContext(system_prompt="", goal_text="")
    context.observe_life({"revision": 2, "routine": "Home before dark."})
    text = context.compile("social").text
    assert 'LIFE: {"revision": 2, "routine": "Home before dark."}' in text


def test_idle_does_not_offer_calling_an_agent_that_is_already_thinking():
    from minebot.app import reflex_question as rq

    facts = {"position": [0, 64, 0], "life_profile": {"routine": "Stay home."}}
    assert "call_agent" in rq.idle_options(facts)
    assert "call_agent" not in rq.idle_options({**facts, "agent_thinking": True})


def test_a_life_hand_off_without_any_goal_wakes_the_agent():
    import asyncio
    from minebot.app.session import AgentSession, SessionCommand
    from tests.unit.test_agent_session import build_parts

    calls, bodies = [], []
    session = AgentSession(lambda goal: build_parts(goal, calls, bodies))
    session.submit(SessionCommand.message("hello"))
    asyncio.run(session.step())
    session.parts.runtime.notify_reflex_fact({
        "call_id": "idle-loop", "activity_id": "idle-1", "kind": "life",
        "status": "handoff_requested", "reason": "decision_call_agent",
    })
    assert session.has_pending_work
    asyncio.run(session.step())
    session.close()
    assert "REFLEX_RESULT" in calls[-1] and "decision_call_agent" in calls[-1]


def test_every_direct_call_hand_off_wakes_the_agent_not_only_the_first():
    import asyncio
    from minebot.app.session import AgentSession, SessionCommand
    from tests.unit.test_agent_session import build_parts

    calls, bodies = [], []
    session = AgentSession(lambda goal: build_parts(goal, calls, bodies))
    session.submit(SessionCommand.start("mine some stone"))
    asyncio.run(session.step())
    for call_id in ("call-a", "call-b"):
        # Direct-call hand-offs carry a call id and no activity id.
        session.parts.runtime.notify_reflex_fact({"call_id": call_id, "status": "handoff_requested"})
        assert session.has_pending_work
        asyncio.run(session.step())
        assert call_id in calls[-1]
    session.close()


# Plan ladder


@pytest.mark.parametrize("text", ["{not json", "[]", '{"revision": 3}', '{"revision": {"n": 1}, "profile": {}}',
                                  '{"revision": 1, "profile": {}, "changes": 5}'])
def test_an_unreadable_profile_raises_and_is_never_overwritten(tmp_path, text):
    store = LifeStore(tmp_path, SCOPE)
    store.path.write_text(text, encoding="utf-8")
    with pytest.raises(LifeProfileUnreadable):
        store.read()
    with pytest.raises(LifeProfileUnreadable):
        store.update({"routine": "x"}, expected_revision=0, reason="r")
    assert store.path.read_text(encoding="utf-8") == text


def test_a_seed_is_not_imported_over_an_unreadable_profile(tmp_path):
    first = LifeStore(tmp_path / "life", SCOPE)
    first.path.parent.mkdir(parents=True)
    first.path.write_text("{broken", encoding="utf-8")
    LifeStore(tmp_path / "life", SCOPE, seed_path=seed(tmp_path, {"routine": "Seed."}))
    assert first.path.read_text(encoding="utf-8") == "{broken"


def test_body_loop_keeps_the_last_profile_when_the_file_breaks(tmp_path):
    from minebot.app.body_loop import BodyLoop

    store = LifeStore(tmp_path, SCOPE)
    store.update({"routine": "Stay near home."}, expected_revision=0, reason="r")
    events = []
    loop = BodyLoop.__new__(BodyLoop)
    loop._life_profile = {}
    loop.runtime = SimpleNamespace(trace=SimpleNamespace(emit=lambda name, **fields: events.append(name)))
    loop.attach_life_store(store)
    store.path.write_text("{broken!", encoding="utf-8")
    assert loop.current_life_profile()["routine"] == "Stay near home."
    assert events == ["life_profile_unreadable"]


def test_ladder_items_think_look_walk_need_only_id_and_intent(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    store.update({"mine": {"areas": [FIELD]}}, expected_revision=0, reason="mine")
    store.update_project("upsert", {"id": "stronghold", "intent": "Find the stronghold.",
                                    "why": "需要末地门"}, expected_revision=1, reason="think")
    store.update_project("upsert", {"id": "nether-portal", "intent": "Build a nether portal.",
                                    "when": "it is daytime"}, expected_revision=2, reason="look")
    walk = project(area=None, standing=True, when="it is daytime and wheat_seeds are in the inventory")
    record = store.update_project("upsert", walk, expected_revision=3, reason="walk")
    items = {item["id"]: item for item in record["profile"]["projects"]}
    assert items["stronghold"] == {"id": "stronghold", "intent": "Find the stronghold.",
                                   "why": "需要末地门", "status": "active"}
    assert "program" not in items["nether-portal"] and items["nether-portal"]["when"] == "it is daytime"
    assert "area" not in items["wheat-field"] and items["wheat-field"]["standing"] is True
    with pytest.raises(LifeProfileError, match="standing"):
        store.update_project("upsert", {"id": "x", "intent": "y", "standing": "yes"},
                             expected_revision=4, reason="r")
    with pytest.raises(LifeProfileError, match="area"):
        store.update_project("upsert", {"id": "x", "intent": "y", "area": "nowhere"},
                             expected_revision=4, reason="r")


def test_before_orders_the_ladder(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    revision = 0
    for name in ("a", "b", "c"):
        revision = store.update_project("upsert", {"id": name, "intent": name}, expected_revision=revision,
                                        reason="add")["revision"]
    ids = lambda record: [item["id"] for item in record["profile"]["projects"]]  # noqa: E731
    record = store.update_project("upsert", {"id": "d", "intent": "d"}, expected_revision=revision,
                                  reason="first", before="a")
    assert ids(record) == ["d", "a", "b", "c"]
    record = store.update_project("upsert", {"id": "c", "note": "now"}, expected_revision=record["revision"],
                                  reason="move", before="a")
    assert ids(record) == ["d", "c", "a", "b"]
    record = store.update_project("upsert", {"id": "a", "note": "stays"}, expected_revision=record["revision"],
                                  reason="keep")
    assert ids(record) == ["d", "c", "a", "b"]
    for before, message in (("zz", "no project"), ("b", "another project")):
        with pytest.raises(LifeProfileError, match=message):
            store.update_project("upsert", {"id": "b", "intent": "b"}, expected_revision=record["revision"],
                                 reason="r", before=before)


def test_the_ladder_holds_32_live_items(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    # Past the open needs' cap the items are written paused: the ladder still holds them.
    for index in range(32):
        store.update_project("upsert", {"id": f"item-{index}", "intent": "x" * 300,
                                        "status": "active" if index < MAX_OPEN_NEEDS else "paused"},
                             expected_revision=index, reason="add")
    with pytest.raises(LifeProfileError, match="leave by themselves"):
        store.update_project("upsert", {"id": "one-more", "intent": "x", "status": "paused"},
                             expected_revision=32, reason="add")
    # An item marked done leaves at once and makes room.
    record = store.update_project("upsert", {"id": "item-0", "status": "done"}, expected_revision=32, reason="done")
    assert len(record["profile"]["projects"]) == 31
    record = store.update_project("upsert", {"id": "one-more", "intent": "x", "status": "paused"},
                                  expected_revision=33, reason="add")
    assert len(record["profile"]["projects"]) == 32


WALK = {"code": "fake()", "timeout_s": 60}


def test_finished_items_leave_the_ladder_with_the_agents_next_write(tmp_path):
    # At the hand-back most items were done and the ladder was full.
    store = LifeStore(tmp_path, SCOPE)
    revision = 0
    for item in ({"id": "camp-kit", "intent": "Sleep in the bed.", "program": WALK},
                 {"id": "arrows", "intent": "Make arrows.", "program": WALK},
                 {"id": "farm", "intent": "Harvest.", "program": WALK, "standing": True},
                 {"id": "idea", "intent": "Find the stronghold."}):
        revision = store.update_project("upsert", item, expected_revision=revision, reason="add")["revision"]
    for name in ("camp-kit", "arrows", "farm"):
        store.record_project_event(name, "started", who="decision")
    store.record_project_result("camp-kit", {"outcome": "completed"})
    store.record_project_result("arrows", {"outcome": "completed", "reported_steps": [
        {"node": "n1", "tool": "craft_item", "result": "missing_ingredients"}]})
    store.record_project_result("farm", {"outcome": "completed"})
    items = {item["id"]: item for item in store.profile()["projects"]}
    # Off the ladder at once; one that completed past a reported step stays, and so does a standing one.
    assert store.project_state(items["camp-kit"])["off_ladder"] == "completed"
    assert "off_ladder" not in store.project_state(items["arrows"])
    assert "off_ladder" not in store.project_state(items["farm"])
    assert store.read()["revision"] == revision  # nothing moves the revision but the Agent
    record = store.update_project("upsert", {"id": "idea", "status": "done"}, expected_revision=revision,
                                  reason="found it by hand")
    assert [item["id"] for item in record["profile"]["projects"]] == ["arrows", "farm"]
    assert {row["id"]: row["why"] for row in store.finished_items()} == {
        "camp-kit": "completed", "idea": "done_by_you"}
    # Written again, a finished item comes back as it was, with its history.
    record = store.update_project("upsert", {"id": "camp-kit", "note": "the bed moved"},
                                  expected_revision=record["revision"], reason="sleep there again")
    item = next(item for item in record["profile"]["projects"] if item["id"] == "camp-kit")
    assert item["intent"] == "Sleep in the bed." and item["program"] == WALK and item["status"] == "active"
    assert store.project_state(item)["state"] == "offerable"
    assert store.project_results("camp-kit")[-1]["outcome"] == "completed"
    assert {row["id"] for row in store.finished_items()} == {"idea"}
    # The log keeps the finished items across a restart.
    again = LifeStore(tmp_path, SCOPE)
    assert [row["id"] for row in again.finished_items()] == ["idea"]
    record = again.update_project("upsert", {"id": "idea"}, expected_revision=record["revision"], reason="back")
    assert next(item for item in record["profile"]["projects"] if item["id"] == "idea")["status"] == "active"


def test_each_item_keeps_an_account_of_all_its_runs(tmp_path):
    # diamond-tier ran and was handed back again and again, and the Agent
    # kept that account in its intents.
    store = LifeStore(tmp_path, SCOPE)
    item = {"id": "diamond-tier", "intent": "Get diamonds.", "program": WALK}
    revision = store.update_project("upsert", item, expected_revision=0, reason="r")["revision"]
    stop = {"node": "work.steps[1]", "tool": "equip_item", "result": "item_not_available",
            "why": "decision_call_agent"}
    for duration in (150.0, 210.5):
        store.record_project_event("diamond-tier", "started", who="decision")
        store.record_project_result("diamond-tier", {"outcome": "needs_agent", "duration_s": duration,
                                                     "stopped_at": stop, "inventory_change": {}})
        revision = store.update_project("upsert", {**item, "note": "again"}, expected_revision=revision,
                                        reason="again")["revision"]
    account = store.project_account("diamond-tier")
    assert account["runs"] == 2 and account["seconds"] == 360.5 and account["rewrites"] == 2
    assert account["outcomes"] == {"needs_agent": 2} and account["same_end_twice"] == stop
    assert account["ends"][-1]["inventory_change"] == {}
    # Decision's frames never carry it: the run state has no account.
    assert "account" not in store.project_state(item)
    # A different end breaks the pair; the account outlives a restart.
    store.record_project_event("diamond-tier", "started", who="decision")
    store.record_project_result("diamond-tier", {"outcome": "blocked", "reason": "node_timeout", "duration_s": 30})
    account = LifeStore(tmp_path, SCOPE).project_account("diamond-tier")
    assert account["runs"] == 3 and account["outcomes"] == {"needs_agent": 2, "blocked": 1}
    assert "same_end_twice" not in account and account["rewrites"] == 2
    assert store.project_account("nothing") == {"runs": 0, "seconds": 0.0, "outcomes": {}, "ends": [], "rewrites": 0}


def test_read_life_shows_finished_items_apart_from_the_ladder(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    registry = registry_with()
    register_life_tools(registry, store)
    store.update_project("upsert", {"id": "a", "intent": "a", "program": WALK}, expected_revision=0, reason="r")
    store.update_project("upsert", {"id": "b", "intent": "b"}, expected_revision=1, reason="r")
    store.record_project_event("a", "started", who="decision")
    store.record_project_result("a", {"outcome": "completed", "position": [1.0, 64.0, 2.0]})
    read = call(registry, "read_life")
    assert [item["id"] for item in read.metrics["profile"]["projects"]] == ["b"]
    assert read.metrics["project_states"] == {"b": "offerable"} and list(read.metrics["project_results"]) == ["b"]
    finished = read.metrics["finished_items"]
    assert [(row["id"], row["why"]) for row in finished] == [("a", "completed")]
    assert finished[0]["last_result"]["position"] == [1.0, 64.0, 2.0]
    assert finished[0]["account"]["runs"] == 1 and read.metrics["project_accounts"]["b"]["runs"] == 0
    tool = registry.get("update_life_project")
    # The Agent is told once, in the system prompt, how a finished item leaves and comes back.
    from minebot.brain.persona import MINEBOT_SYSTEM_PROMPT
    assert "leaves the ladder by itself" in MINEBOT_SYSTEM_PROMPT and "brings it back" in MINEBOT_SYSTEM_PROMPT


def test_read_life_schema_explains_event_cursor_and_view_precedence(tmp_path):
    registry = registry_with()
    register_life_tools(registry, LifeStore(tmp_path, SCOPE))
    fields = registry.get("read_life").input_schema["properties"]
    assert "takes precedence" in fields["view"]["description"]
    assert "exclusive" in fields["since_seq"]["description"]
    assert "event" in fields["limit"]["description"]
    assert "all needs" in fields["need_id"]["description"]


def test_update_life_project_tool_takes_before_and_the_new_fields(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    registry = registry_with()
    register_life_tools(registry, store)
    call(registry, "update_life_project", operation="upsert", project={"id": "a", "intent": "a"},
         expected_revision=0, reason="r")
    result = call(registry, "update_life_project", operation="upsert",
                  project={"id": "b", "intent": "b", "why": "w", "when": "it is day", "standing": True},
                  before="a", expected_revision=1, reason="r")
    assert result.success, result.metrics
    assert [item["id"] for item in result.metrics["projects"]] == ["b", "a"]
    schema = registry.get("update_life_project").input_schema
    assert {"why", "when", "standing"} <= set(schema["properties"]["project"]["properties"])
    assert "before" in schema["properties"]
    store.path.write_text("{broken", encoding="utf-8")
    result = call(registry, "update_life_project", operation="upsert", project={"id": "a", "intent": "a"},
                  expected_revision=2, reason="r")
    assert result.success is False and result.reason == "life_profile_unreadable"


def test_run_state_is_read_from_the_project_log(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    item = {"id": "mine-iron", "intent": "x"}
    state = lambda: store.project_state(item)["state"]  # noqa: E731
    assert state() == "offerable"
    store.record_project_event("mine-iron", "started", who="decision")
    assert state() == "running"
    # An Agent change does not stop a running item.
    store.update_project("upsert", item, expected_revision=0, reason="reword")
    assert state() == "running"
    store.record_project_result("mine-iron", {"outcome": "blocked", "reason": "target_not_found"})
    # The Agent's own item ends as a default item of the Body's does: a fact, not a lock.
    assert state() == "failed"
    assert store.project_state({**item, "owner": "body"})["state"] == "failed"
    assert store.project_state(item)["last_result"]["reason"] == "target_not_found"
    store.update_project("upsert", item, expected_revision=1, reason="fixed the search")
    assert state() == "offerable"
    store.record_project_event("mine-iron", "started", who="decision")
    store.record_project_result("mine-iron", {"outcome": "yielded"})
    assert state() == "offerable"
    store.record_project_event("mine-iron", "started", who="agent")
    store.record_project_result("mine-iron", {"outcome": "completed"})
    assert state() == "completed"
    assert store.project_state({**item, "standing": True})["state"] == "offerable"
    assert store.project_state(item)["ended_last"] is True
    store.update_project("upsert", item, expected_revision=2, reason="reword")
    assert store.project_state(item)["ended_last"] is False
    # Results shown to the Agent are outcomes only, not run events.
    assert [row["outcome"] for row in store.project_results("mine-iron")] == ["blocked", "yielded", "completed"]


def test_a_restart_returns_a_cut_off_item_to_waiting(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    store.record_project_event("mine-iron", "started", who="decision")
    store.record_project_event("farm", "started", who="decision")
    store.record_project_result("farm", {"outcome": "completed"})
    again = LifeStore(tmp_path, SCOPE)
    assert again.project_state({"id": "mine-iron"})["state"] == "offerable"
    assert again.project_state({"id": "farm"})["state"] == "completed"
    rows = [json.loads(line) for line in again.log_path.read_text(encoding="utf-8").splitlines()]
    assert [row.get("event") for row in rows if row["project"] == "mine-iron"] == ["started", "restart"]
    # A second open finds nothing cut off.
    LifeStore(tmp_path, SCOPE)
    assert len(again.log_path.read_text(encoding="utf-8").splitlines()) == len(rows)


def test_frames_carry_the_ladder_run_states(tmp_path):
    from minebot.app.body_loop import BodyLoop

    store = LifeStore(tmp_path, SCOPE)
    store.update_project("upsert", {"id": "a", "intent": "a"}, expected_revision=0, reason="r")
    store.record_project_event("a", "started", who="decision")
    from tests.unit.test_body_loop import _runtime

    runtime, _trace, _decision = _runtime()
    loop = BodyLoop(runtime)
    loop.attach_life_store(store)
    facts = loop._frame({"facts": {"position": [0, 64, 0]}})["facts"]
    assert facts["ladder_states"] == {"a": "running"}


def test_a_log_that_cannot_be_written_does_not_fail_a_committed_change(tmp_path, monkeypatch):
    store = LifeStore(tmp_path, SCOPE)
    store.update_project("upsert", {"id": "farm", "intent": "Harvest the field.",
                                    "program": {"code": "farm_area()", "timeout_s": 600}},
                         expected_revision=0, reason="start")
    store.record_project_event("farm", "started", who="decision")
    assert store.project_state(store.profile()["projects"][0])["state"] == "running"

    def broken(row):
        raise OSError("disk full")

    monkeypatch.setattr(store, "_append", broken)
    record = store.update_project("upsert", {"id": "farm", "intent": "Harvest the whole field."},
                                 expected_revision=1, reason="change")
    assert record["revision"] == 2
    item = store.profile()["projects"][0]
    assert item["intent"] == "Harvest the whole field."
    assert store.project_state(item)["state"] == "running"  # a change during a run does not stop it


def test_a_result_cannot_rename_its_project(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    store.record_project_result("farm", {"outcome": "completed", "project": "other"})
    assert [row["project"] for row in store.project_results("farm")] == ["farm"]


def test_an_item_cancelled_by_the_session_going_away_waits_again(tmp_path):
    # A quit before a restart ended the running
    # item as cancelled, and it stayed set aside after the restart.
    store = LifeStore(tmp_path, SCOPE)
    item = {"id": "shelter"}
    store.record_project_event("shelter", "started", who="decision")
    store.record_project_result("shelter", {"outcome": "cancelled",
                                            "reason": "generation_invalidated:session_command:quit"})
    assert store.project_state(item)["state"] == "offerable"
    store.record_project_event("shelter", "started", who="decision")
    store.record_project_result("shelter", {"outcome": "cancelled", "reason": "reflex_cancel"})
    assert store.project_state(item)["state"] == "stopped_by_agent"


@pytest.mark.parametrize("end", [
    {"outcome": "paused", "reason": "taken_over_by_agent_call"},
])
def test_the_bodys_own_item_stays_on_the_menu_when_the_agent_takes_the_body(tmp_path, end):
    # The Agent took the Body in the middle of the Body's own item, and the item
    # waited for an Agent's word that never came: the ledger stayed dry to the end.
    store = LifeStore(tmp_path, SCOPE)
    body, agents = {"id": "crystals", "owner": "body", "standing": True}, {"id": "towers", "standing": True}
    for item in (body, agents):
        store.record_project_event(item["id"], "started", who="decision")
        store.record_project_result(item["id"], dict(end))
    assert store.project_state(body)["state"] == "offerable"
    assert store.project_state(agents)["state"] == "stopped_by_agent"


@pytest.mark.parametrize("end", [
    {"outcome": "cancelled", "reason": "generation_invalidated:reflex_cancel"},
    {"outcome": "paused", "reason": "reflex_pause"},
])
def test_a_run_of_the_bodys_item_the_agent_stopped_waits_for_its_word(tmp_path, end):
    store = LifeStore(tmp_path, SCOPE)
    item = {"id": "crystals", "owner": "body", "standing": True}
    store.record_project_event("crystals", "started", who="decision")
    store.record_project_result("crystals", dict(end))
    assert store.project_state(item)["state"] == "stopped_by_agent"



# -- home, outposts and belongings ----------

STORAGE = [{"pos": [148, 70, 160], "holds": ["minecraft:cobblestone", "*_log"], "note": "by the door"},
           {"pos": [149, 70, 160], "holds": ["iron_ingot"]}]


def test_home_takes_a_name_an_area_and_containers_that_keep_things(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    record = store.update({"places": [
        {**HOME_PLACE, "name": "the clearing house", "dimension": "overworld",
         "area": {"from": [140, 60, 155], "to": [155, 80, 170]}},
        {"at": STORAGE[0]["pos"], "holds": STORAGE[0]["holds"], "note": STORAGE[0]["note"]},
        {"at": STORAGE[1]["pos"], "holds": STORAGE[1]["holds"]},
    ]}, expected_revision=0, reason="I sorted my chests")
    home = record["profile"]["home"]
    assert home["name"] == "the clearing house" and home["dimension"] == "minecraft:overworld"
    assert home["area"] == {"from": [140, 60, 155], "to": [155, 80, 170]}
    assert home["storage"][0] == {"pos": [148, 70, 160], "holds": ["cobblestone", "*_log"], "note": "by the door"}


@pytest.mark.parametrize("places,message", [
    ([{"at": [1, 2, 3], "holds": ["iron ingots"]}], r"places\[0\].holds\[0\]"),
    ([{**HOME_PLACE, "area": {"from": [1, 2, 3]}}], r"places\[0\].area.to"),
    ([{**HOME_PLACE, "dimension": "the nether"}], r"places\[0\].dimension must be overworld, the_nether or the_end"),
    ([{"at": [1, 2, 3]}], "writes nothing on the place"),
    ([{"at": [1, 2, 3], "note": "x" * 1001}], "the limit is 1000"),
    ([{"at": [1, 2, 3], "role": "castle"}], "home, camp or null"),
    ([HOME_PLACE, {"at": [1, 2, 3], "role": "home"}], "two homes"),
    ([{"at": [1, 2, 3], "name": "a"}, {"at": [4, 5, 6], "name": "A"}], "a name is one place's"),
])
def test_place_shapes_are_checked(tmp_path, places, message):
    store = LifeStore(tmp_path, SCOPE)
    with pytest.raises(LifeProfileError, match=message):
        store.update({"places": places}, expected_revision=0, reason="r")
    assert store.world.marks() == []


def test_a_place_is_found_again_by_its_name_or_id_and_an_unknown_name_says_the_closest(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    store.update({"places": [{"at": [20, 70, 20], "dimension": "nether", "name": "nether base", "role": "camp"}]},
                 expected_revision=0, reason="a base by the portal")
    store.update({"places": [{"at": "Nether Base", "note": "by the portal"},
                             {"at": "overworld@5,64,5", "name": "lookout"}]}, expected_revision=1, reason="notes")
    camp = store.read()["profile"]["outposts"][0]
    assert (camp["name"], camp["dimension"], camp["note"]) == ("nether base", "minecraft:the_nether", "by the portal")
    assert {mark["name"]: mark["pos"] for mark in store.world.marks()}["lookout"] == [5, 64, 5]
    with pytest.raises(LifeProfileError, match="the closest names are 'nether base'"):
        store.update({"places": [{"at": "nether bse", "note": "x"}]}, expected_revision=2, reason="r")


def test_naming_a_new_home_ends_the_old_ones_role_and_keeps_its_name(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    store.update({"places": [{**HOME_PLACE, "name": "the hut"}]}, expected_revision=0, reason="a home")
    store.update({"places": [{"at": [400, 70, 400], "name": "the tower", "role": "home"}]}, expected_revision=1,
                 reason="moved house")
    assert store.read()["profile"]["home"]["name"] == "the tower"
    hut = next(mark for mark in store.world.marks() if mark.get("name") == "the hut")
    assert "role" not in hut


def test_a_place_marked_gone_leaves_places_until_the_body_sees_it_again(tmp_path):
    from minebot.app.home_view import place_index, places_section

    store = LifeStore(tmp_path, SCOPE)
    store.update({"places": [{"at": [148, 70, 160], "name": "ore chest", "holds": ["*_ore"]}]},
                 expected_revision=0, reason="a chest")
    store.update({"places": [{"at": "ore chest", "gone": True}]}, expected_revision=1, reason="it burned")
    here = {"dimension": "minecraft:overworld", "pos": [148, 70, 150]}
    assert "ore chest" not in places_section(store.world.snapshot(), here=here)
    assert place_index(store.world.snapshot())[0]["gone"]["by"] == "agent"
    store.world.container_seen("overworld", [148, 70, 160], {"coal": 3}, complete=True, source="read_container")
    assert "“ore chest”" in places_section(store.world.snapshot(), here=here)


def test_a_place_the_agent_wrote_on_is_not_dropped_for_room(tmp_path, monkeypatch):
    from minebot.app import world_record

    monkeypatch.setattr(world_record, "KEPT_PLACES", 2)
    store = LifeStore(tmp_path, SCOPE)
    store.world.container_seen("overworld", [0, 64, 0], {"coal": 1}, complete=True, source="read_container")
    store.update({"places": [{"at": [0, 64, 0], "name": "first chest"}]}, expected_revision=0, reason="r")
    for x in range(1, 5):
        store.world.container_seen("overworld", [x, 64, 0], {"coal": 1}, complete=True, source="read_container")
    assert store.world.place("overworld", [0, 64, 0])["items"] == {"coal": 1}


def test_belongings_name_owner_place_and_who_said_so(tmp_path, monkeypatch):
    store = LifeStore(tmp_path, SCOPE)
    chest = {"owner": "qwait", "pos": [150, 70, 160], "dimension": "overworld", "said_by": "qwait"}
    shared = {"owner": "shared", "area": {"from": [0, 60, 0], "to": [9, 70, 9]}, "dimension": "overworld",
              "said_by": "qwait", "said_at": "day 3, at dusk", "note": "the farm we share"}
    monkeypatch.setattr("minebot.app.life_profile._now", lambda: "2026-10-28T20:00:00Z")
    record = store.update({"belongings": [chest, shared]}, expected_revision=0, reason="qwait told me")
    first, second = record["profile"]["belongings"]
    assert first == {**chest, "dimension": "minecraft:overworld", "said_at": "2026-10-28T20:00:00Z"}
    assert second["said_at"] == "day 3, at dusk" and second["area"] == shared["area"]

    # Rewriting the list later keeps when each was first said.
    monkeypatch.setattr("minebot.app.life_profile._now", lambda: "2026-10-29T08:00:00Z")
    record = store.update({"belongings": [chest]}, expected_revision=1, reason="the farm is gone")
    assert record["profile"]["belongings"][0]["said_at"] == "2026-10-28T20:00:00Z"


@pytest.mark.parametrize("item,message", [
    ({"owner": "qwait", "dimension": "overworld", "said_by": "qwait"}, "either pos or area"),
    ({"owner": "qwait", "pos": [1, 2, 3], "area": {"from": [1, 2, 3], "to": [1, 2, 3]}, "dimension": "overworld",
      "said_by": "qwait"}, "either pos or area"),
    ({"owner": "qwait", "pos": [1, 2, 3], "said_by": "qwait"}, r"belongings\[0\].dimension is needed"),
    ({"owner": "qwait", "pos": [1, 2, 3], "dimension": "overworld"}, r"belongings\[0\].said_by"),
    ({"pos": [1, 2, 3], "dimension": "overworld", "said_by": "qwait"}, r"belongings\[0\].owner"),
])
def test_belonging_shapes_are_checked(tmp_path, item, message):
    store = LifeStore(tmp_path, SCOPE)
    with pytest.raises(LifeProfileError, match=message):
        store.update({"belongings": [item]}, expected_revision=0, reason="r")


def test_update_life_declares_places_and_belongings(tmp_path):
    registry = registry_with()
    register_life_tools(registry, LifeStore(tmp_path, SCOPE))
    tool = registry.get("update_life")
    fields = tool.input_schema["properties"]["changes"]["properties"]
    assert {"at", "name", "note", "role", "area", "arrivals", "holds", "gone"} == \
        set(fields["places"]["items"]["properties"]) - {"dimension"}
    assert "home" not in fields and "outposts" not in fields and fields["belongings"]["maxItems"] == 32
    assert {"owner", "said_by", "said_at"} <= set(fields["belongings"]["items"]["properties"])
    for words in ("places", "belongings", "world in your STATE"):
        assert words in tool.description
    result = call(registry, tool.name, changes={"places": [{"at": [0, 64, 0], "dimension": "end", "name": "n",
                                                            "role": "camp"}]},
                  expected_revision=0, reason="r")
    assert result.success and result.metrics["profile"]["outposts"][0]["dimension"] == "minecraft:the_end"


def test_own_work_items_do_not_make_a_write_stale(tmp_path):
    """A body call queued in the same response bumps the revision; the
    Agent's write read before it still lands."""
    store = LifeStore(tmp_path, SCOPE)
    first = store.update({"personality": "calm"}, expected_revision=0, reason="start")
    store.put_delegated({"goal": "at least 16 logs in the inventory", "timeout_s": 300},
                        {"code": "collect_resource(item='logs', count=16)", "timeout_s": 300})
    later = store.update({"routine": "wood first"}, expected_revision=first["revision"], reason="routine")
    assert later["profile"]["routine"] == "wood first"
    assert [row["id"] for row in later["profile"]["projects"]] == ["work-1"]
    store.update_project("upsert", {"id": "food", "intent": "six cooked meat in the inventory"},
                         expected_revision=later["revision"], reason="food")
    # A change the Agent made itself still makes an older read stale.
    with pytest.raises(LifeRevisionConflict):
        store.update({"routine": "x"}, expected_revision=first["revision"], reason="stale")


def test_a_ladder_item_names_one_of_your_places_and_an_unknown_name_says_the_closest(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    store.update({"places": [{"at": [300, 64, 0], "name": "Iron Cave"}]}, expected_revision=0, reason="found")
    store.update_project("upsert", {"id": "iron", "intent": "mine iron", "place": "iron cave"},
                         expected_revision=1, reason="r")
    assert store.read()["profile"]["projects"][0]["place"] == "iron cave"
    with pytest.raises(LifeProfileError, match="iron.place: no place of yours is named 'Iron Cove'; "
                                               "the closest names are 'Iron Cave'"):
        store.update_project("upsert", {"id": "iron", "place": "Iron Cove"}, expected_revision=2, reason="r")
    store.update_project("upsert", {"id": "iron", "place": ""}, expected_revision=2, reason="r")
    assert "place" not in store.read()["profile"]["projects"][0]


def test_the_ladder_line_says_where_the_items_place_is_and_the_last_walk_there():
    from minebot.app import home_view
    from minebot.app.ladder_view import ladder_section
    world = {"marks": [{"id": "overworld@0,64,0", "name": "Base", "role": "home", "dimension": "minecraft:overworld",
                        "pos": [0, 64, 0]},
                       {"id": "overworld@300,60,0", "name": "Iron Cave", "dimension": "minecraft:overworld",
                        "pos": [300, 60, 0]}],
             "routes": [{"from": {"id": "overworld@0,64,0"}, "to": {"id": "overworld@300,60,0"}, "seconds": 130,
                         "via_portal": False, "died_on_way": False, "last_at": 5.0}]}
    here = {"dimension": "minecraft:overworld", "pos": [0.5, 64.0, 0.5]}
    record = {"profile": {"projects": [{"id": "iron", "intent": "mine iron", "status": "active",
                                        "place": "Iron Cave"}]}}
    text = ladder_section(record, lambda item: {}, now=10.0,
                          place_words=lambda name: home_view.place_words(name, world, here))
    assert "Place: “Iron Cave” 300 blocks east, 4 down; about 2 min from home." in text


def test_back_to_back_commits_on_the_event_loop_read_their_own_writes(tmp_path):
    import asyncio

    store = LifeStore(tmp_path, SCOPE)

    async def commit_three_times():
        for revision in range(3):
            store.update({"routine": f"step {revision}"}, expected_revision=revision, reason="I move on")
        return store.read()

    read = asyncio.run(commit_three_times())
    assert read["revision"] == 3 and read["profile"]["routine"] == "step 2"
    store.flush()
    assert json.loads(store.path.read_text(encoding="utf-8"))["revision"] == 3


def test_a_write_on_the_event_loop_does_not_wait_for_the_disk(tmp_path, monkeypatch):
    import asyncio
    import os
    import time

    from minebot.app import life_profile

    store = LifeStore(tmp_path, SCOPE)
    replace = os.replace

    def slow_replace(source, target):
        time.sleep(0.5)  # a loaded disk
        replace(source, target)

    monkeypatch.setattr(life_profile.os, "replace", slow_replace)

    async def write_on_loop():
        started = time.monotonic()
        store.update({"routine": "Mine at dawn"}, expected_revision=0, reason="I mine")
        store.record_project_event("mine", "started", by="agent")
        return time.monotonic() - started, store.read()

    elapsed, read = asyncio.run(write_on_loop())
    assert elapsed < 0.2
    assert read["profile"]["routine"] == "Mine at dawn" and read["revision"] == 1
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not (store.path.exists() and store.log_path.exists()):
        time.sleep(0.05)
    assert json.loads(store.path.read_text(encoding="utf-8"))["profile"]["routine"] == "Mine at dawn"
    assert '"started"' in store.log_path.read_text(encoding="utf-8")


def test_a_full_project_with_a_method_can_be_written_without_the_operation_label(tmp_path):
    from jsonschema import Draft202012Validator
    store = LifeStore(tmp_path, SCOPE)
    store.update({"mine": {"areas": [FIELD]}}, expected_revision=0, reason="mine")
    registry = registry_with(("farm_area", ("navigation", "blocks")))
    emitted = []
    register_life_tools(registry, store, emit=lambda name, **fields: emitted.append((name, fields)))
    tool = registry.get("update_life_project")
    schema = Draft202012Validator(tool.input_schema)
    args = dict(expected_revision=1, project=project())
    schema.validate(args)
    assert not schema.is_valid(dict(project=project()))
    assert not schema.is_valid(dict(args, operation=""))
    wrote = tool.callable(args)
    assert wrote.success and wrote.metrics["revision"] == 2 and "operation" not in args
    assert not tool.callable(args).success  # stale revision
    # An id alone may mean retire, remove, edit or revive. Never guess.
    for partial in ({"id": "wheat-field"}, {"id": "unknown", "status": "paused"}):
        result = tool.callable(dict(expected_revision=2, project=partial))
        assert not result.success and "operation" in result.metrics["error"]
    result = tool.callable(dict(expected_revision=2, project={"id": "wheat-field", "status": "paused"}))
    assert result.success and store.profile()["projects"][0]["status"] == "paused"
    assert len(emitted) == 2 and emitted[-1][1]["operation"] == "upsert"


def test_a_project_write_that_takes_emits_life_project_written_and_a_rejected_one_does_not(tmp_path):
    # The review trigger counts rewrites of one item from these events, not from tool calls.
    store = LifeStore(tmp_path, SCOPE)
    store.update({"mine": {"areas": [FIELD]}}, expected_revision=0, reason="mine")
    registry = registry_with(("farm_area", ("navigation", "blocks")))
    emitted = []
    register_life_tools(registry, store, emit=lambda name, **fields: emitted.append((name, fields)))
    tool = registry.get("update_life_project")
    ok = call(registry, tool.name, operation="upsert", project=project(), expected_revision=1, reason="r")
    assert ok.metrics.get("revision") == 2
    rejected = call(registry, tool.name, operation="upsert", project=project(why="x" * 1180),
                    expected_revision=2, reason="r")
    assert "error" in rejected.metrics
    assert [name for name, _ in emitted] == ["life_project_written"]
    assert emitted[0][1]["project"] == "wheat-field" and emitted[0][1]["operation"] == "upsert"
    assert emitted[0][1]["revision"] == 2


def test_places_without_a_dimension_belong_to_the_world_seen_when_writing_them(tmp_path):
    # The same portal coordinates identify different places across worlds.
    registry = registry_with()
    store = LifeStore(tmp_path, SCOPE)
    seen = ["minecraft:the_nether"]
    register_life_tools(registry, store, dimension_now=lambda: "overworld", dimension_seen=lambda: seen[0])

    sites = [{"at": [0, 117, 0], "name": "camp", "role": "camp"},
             {"at": [0, 117, 0], "dimension": "overworld", "name": "house"}]
    result = call(registry, "update_life", changes={"places": sites}, expected_revision=0, reason="entry")
    assert result.success and "dimension" not in sites[0]
    recorded = {m["name"]: m["id"] for m in result.metrics["changed"]["places"]}
    assert recorded == {"camp": "the_nether@0,117,0", "house": "overworld@0,117,0"}
    seen[0] = "minecraft:the_end"
    result = call(registry, "update_life", changes={"places": [
        {"at": "camp", "note": "keep"}, {"at": "overworld@0,117,0", "note": "repair"},
        {"at": [2, 63, -4], "name": "outpost"}]}, expected_revision=1, reason="new world")
    assert result.success
    assert {m["id"] for m in result.metrics["changed"]["places"]} == {*recorded.values(), "the_end@2,63,-4"}
    assert next(m["use"] for m in store.world.marks() if m["name"] == "camp") == "keep"

def test_explicitly_relocating_a_name_is_one_revision_and_does_not_overwrite_old_facts(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    store.update({"places": [{"at": [0, 117, 0], "name": "Gate", "note": "local ground"}]},
                 expected_revision=0, reason="wrote in the wrong world")
    gate = {"at": [0, 117, 0], "dimension": "nether", "name": "Gate"}
    with pytest.raises(LifeProfileError, match="name.*null"):
        store.update({"places": [gate]}, expected_revision=1, reason="duplicate without consent")
    result = store.update({"places": [{"at": "Gate", "name": None, "gone": True}, gate,
                                       {"at": "gate", "note": "portal"}]},
                          expected_revision=1, reason="same coordinates in the other dimension")
    assert result["revision"] == 2
    by_id = {m["id"]: m for m in store.world.marks()}
    old = by_id["overworld@0,117,0"]
    assert "name" not in old and old["gone"] and old["use"] == "local ground"
    new = by_id["the_nether@0,117,0"]
    assert new["name"] == "Gate" and new["use"] == "portal"


def test_project_conflict_shows_only_current_target_and_order_without_applying_or_echoing_code(tmp_path):
    from minebot.app.runner import _model_tool_payload

    store = LifeStore(tmp_path, SCOPE)
    registry = registry_with(("farm_area", ("navigation", "blocks")))
    register_life_tools(registry, store)
    store.update({"mine": {"areas": [FIELD]}}, expected_revision=0, reason="claim field")
    store.update_project("upsert", project(), expected_revision=1, reason="plant")
    store.update_project("upsert", {"id": "barn", "intent": "Build a barn."}, expected_revision=2, reason="build")
    tool = registry.get("update_life_project")
    for target in ("wheat-field", "new-field"):
        result = call(registry, tool.name, operation="upsert", project={"id": target, "intent": "later"},
                      expected_revision=1 if target == "wheat-field" else 0, reason="stale edit")
        assert not result.success
        shown = _model_tool_payload(tool.name, result.to_payload(), trace_ref="stale", projector=tool.projector)
        summary = shown["summary"]
        assert summary["revision"] == 3 and set(summary["ladder"]) == {"wheat-field", "barn"}
        assert summary["unchanged_project"] == target and "expected_revision=3" in summary["error"]
        if target == "wheat-field":
            assert summary["current_project"]["has_program"] and summary["current_project"]["intent"] == project()["intent"]
        else:
            assert summary["current_project"] is None
        assert "farm_area" not in str(shown) and "Build a barn" not in str(shown)
        assert store.read()["revision"] == 3

def test_distinct_upserts_can_share_a_snapshot_but_order_and_same_key_conflict(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    for key in ("wood", "stone-kit"):
        store.update_project("upsert", {"id": key, "intent": key}, expected_revision=0, reason="supplies")
    assert len(store.profile()["projects"]) == 2
    for key, before in [("wood", None), ("building", "wood")]:
        with pytest.raises(LifeRevisionConflict):
            store.update_project("upsert", {"id": key, "intent": "edit"}, expected_revision=0,
                                 before=before, reason="stale")


def test_new_goal_default_is_one_verified_batch_but_reserve_and_legacy_items_survive(tmp_path):
    from minebot.app.life_profile import batch_item, standing_item, project_from_template
    store = LifeStore(tmp_path, SCOPE)
    check = {"holds": {"item": "furnace"}}
    assert standing_item({"measure": check})  # persisted item without an explicit mode
    for index, (measurement, mode, once) in enumerate([
        (check, {}, True), (check, {"standing": True}, False),
        ({"count": "iron_ingot", "target": 16}, {}, False),
        ({"count": "iron_ingot", "target": 16}, {"standing": False}, True),
        ({"count": "stone", "target": 2, "box": [[0,64,0],[1,64,0]]}, {}, True),
    ]):
        key = f"build-{index}"
        store.update_project("upsert", {"id": key, "intent": "build", "measure": measurement,
                                        "program": {"code": "report(1)"}, **mode},
                             expected_revision=index, reason="new")
        item = next(p for p in store.profile()["projects"] if p["id"] == key)
        assert batch_item(item) is once
    template = {"template": "first-days/stone-kit"}
    assert batch_item(project_from_template(template))
    assert standing_item(project_from_template(dict(template, standing=True)))


def test_pause_an_unchanged_method_across_posture_edit_but_not_a_replacement(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    item = {"id": "survey", "intent": "survey the river"}
    store.update_project("upsert", item, expected_revision=0, reason="survey")
    store.update({"stance": "Rest in cover."}, expected_revision=1, reason="recover")
    pause = {"id": "survey", "status": "paused"}
    changed = store.update_project("upsert", pause, expected_revision=1, reason="recover")
    assert changed["profile"]["projects"][0]["status"] == "paused"
    store.update_project("upsert", dict(item, status="active", intent="survey the hill"),
                         expected_revision=3, reason="change method")
    with pytest.raises(LifeRevisionConflict):
        store.update_project("upsert", pause, expected_revision=3, reason="stale")


def test_pause_from_agent_tool_survives_independent_updates_with_reason_in_project(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    registry = registry_with()
    register_life_tools(registry, store)
    item = {"id": "survey", "intent": "survey the river"}
    store.update_project("upsert", item, expected_revision=0, reason="survey")
    for revision, text in enumerate(("near the river", "current rising", "return now"), 1):
        store.update({"stance": text}, expected_revision=revision, reason="new facts")
    result = call(registry, "update_life_project", operation="upsert", expected_revision=1,
                  project={"id": "survey", "status": "paused", "reason": "withdraw"})
    assert result.success and store.profile()["projects"][0]["status"] == "paused"
    assert store.profile()["stance"]["text"] == "return now"


def test_replacing_stock_with_engineering_check_respects_explicit_intent(tmp_path):
    from minebot.app.life_profile import batch_item
    store = LifeStore(tmp_path, SCOPE)
    for i, mode in enumerate(({}, {"standing": True})):
        key = f"wall-{i}"
        store.update_project("upsert", {"id": key, "intent": "wall", "program": WALK,
                             "measure": {"count": "stone", "target": 2}, **mode},
                             expected_revision=2*i, reason="materials")
        store.update_project("upsert", {"id": key, "measure": {"count": "stone", "target": 2,
                             "box": [[0,64,0],[1,64,0]]}}, expected_revision=2*i+1, reason="inspect wall")
        assert batch_item(next(row for row in store.profile()["projects"] if row["id"] == key)) == (i == 0)


def test_retire_rebases_across_stance_only_not_a_changed_target(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    store.update_project("upsert", {"id": "iron", "intent": "get iron"}, expected_revision=0, reason="tools")
    store.update_project("upsert", {"id": "iron", "intent": "repair"}, expected_revision=1, reason="repair")
    store.update({"stance": "Rest in cover."}, expected_revision=2, reason="recover")
    with pytest.raises(LifeRevisionConflict):
        store.update_project("retire", {"id": "iron"}, expected_revision=1, reason="done")
    result = store.update_project("retire", {"id": "iron"}, expected_revision=2, reason="done")
    assert result["profile"]["stance"]["text"] == "Rest in cover."


def test_live_scalar_edits_keep_the_method_and_the_count_scope(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    item = {"id": "iron", "intent": "get iron", "measure": {"count": "iron_ingot", "target": 8,
             "include_stored": True}, "program": {"code": "report(1)", "timeout_s": 30}}
    store.update_project("upsert", item, expected_revision=0, reason="tools")
    patch = {"id": "iron", "measure": {"target": 16}, "program": {"timeout_s": 90}}
    updated = store.update_project("upsert", patch, expected_revision=1, reason="more tools")
    [live] = updated["profile"]["projects"]
    assert live["measure"] == dict(item["measure"], target=16)
    assert live["program"] == dict(item["program"], timeout_s=90)
    with pytest.raises(LifeProfileError):
        store.update_project("upsert", dict(patch, id="new", intent="another"), expected_revision=2, reason="new")


def test_fresh_intent_needs_no_operation_and_cannot_revive_an_old_method(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    registry = registry_with(("farm_area", ("navigation", "blocks")))
    register_life_tools(registry, store)
    tool = registry.get("update_life_project")
    item = {"id": "diamond", "intent": "take one diamond back",
            "measure": {"count": "diamond", "target": 1}}
    wrote = tool.callable(dict(expected_revision=0, project=item))
    assert wrote.success, wrote.metrics
    saved = store.profile()["projects"][0]
    assert saved["measure"]["target"] == 1 and "program" not in saved
    assert not tool.callable(dict(expected_revision=0, project=item)).success
    retired = tool.callable(dict(operation="retire", expected_revision=1,
                                 project={"id": "diamond"}, reason="trip over"))
    assert retired.success, retired.metrics
    revived = tool.callable(dict(expected_revision=2, project=item))
    assert not revived.success and "operation" in revived.metrics["error"]
