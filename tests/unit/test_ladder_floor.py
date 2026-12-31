import pathlib
import json

from minebot.app import ladder_floor
from minebot.app.life_profile import FLOOR_AUTHOR, LifeStore
from minebot.app.runtime_state import RuntimeScope
from tests.unit.floor_examples import EXPLICIT_FLOOR, FOOD


def _store(tmp_path):
    return LifeStore(tmp_path, RuntimeScope("127.0.0.1:25569", "world-a", "FloorBot"))


def _ids(store):
    return [item["id"] for item in store.profile().get("projects") or []]


def test_floor_remount_replaces_archived_method_without_losing_history(tmp_path):
    store = _store(tmp_path)
    store.update_project("upsert", {"id": "iron", "intent": "iron", "program": {"code": "look()"}},
                         expected_revision=0, reason="t")
    store.record_project_result("iron", {"outcome": "completed", "activity_id": "old"})
    store.update_project("upsert", {"id": "other", "intent": "other"}, expected_revision=1, reason="t")
    assert "iron" not in _ids(store)
    out = ladder_floor.mount_floor(store, ("first-days/iron",))
    assert out["put"] == ["iron"] and not out["errors"]
    item = next(p for p in store.profile()["projects"] if p["id"] == "iron")
    assert "work" not in item and item["program"]["code"] != "look()"
    assert store.project_results("iron")[0]["activity_id"] == "old"


def test_full_floor_reports_once_and_retries_when_an_attempt_ends(tmp_path):
    from minebot.app.body_loop import BodyLoop
    from minebot.app.life_profile import MAX_PROJECTS
    from tests.unit.test_body_loop import _runtime

    store = _store(tmp_path)
    for i in range(MAX_PROJECTS):
        store.update_project("upsert", {"id": f"item-{i}", "intent": "ongoing", "owner": "body"},
                             expected_revision=i, reason="t")
        store.record_project_event(f"item-{i}", "started", activity_id=f"a-{i}")
    runtime, trace, _ = _runtime()
    told = []
    runtime.post_wake = told.append
    loop = BodyLoop(runtime)
    loop.floor_items = ("first-days/iron",)
    loop.attach_life_store(store)
    for _ in range(2):
        loop._floor_tried_at = 0
        loop._check_ladder_low({"needs": [], "life_profile": store.profile()})
    assert len(_ids(store)) == MAX_PROJECTS and "iron" not in _ids(store)
    [notice] = told
    assert notice["kind"] == "nothing_workable" and "could not update" in notice["fact"]
    assert "first-days/iron" in notice["fact"] and "32" in notice["fact"]
    [rejection] = [e for e in trace.events if e["event"] == "floor_rejected"]
    assert rejection["revision"] == MAX_PROJECTS and isinstance(rejection["workable"], bool)
    assert len([e for e in trace.events if e["event"] == "ladder_floor" and e["errors"]]) == 1
    store.record_project_result("item-5", {"activity_id": "a-5", "outcome": "put_down"})
    assert store.read()["revision"] == MAX_PROJECTS
    loop._floor_tried_at = 0
    loop._check_ladder_low({"needs": [], "life_profile": store.profile()})
    assert len(_ids(store)) == MAX_PROJECTS and "iron" in _ids(store) and "item-5" not in _ids(store)
    assert store._archive["item-5"]["why"] == "ended_room"


def test_floor_at_capacity_archives_finished_call_and_completed_item(tmp_path):
    from minebot.app.life_profile import MAX_PROJECTS

    store = _store(tmp_path)
    for i in range(MAX_PROJECTS - 1):
        store.update_project("upsert", {"id": f"job-{i}", "intent": "job", "owner": "body"},
                             expected_revision=i, reason="t")
    step = store.put_delegated({"goal": "step", "timeout_s": 30, "call": {"tool": "move_to", "arguments": {}}},
                               {"code": "move_to()", "timeout_s": 30}, one_call=True)["item_id"]
    assert len(_ids(store)) == MAX_PROJECTS
    store.record_project_event(step, "started", activity_id="a")
    store.record_project_result(step, {"activity_id": "a", "outcome": "not_completed"})
    store.record_project_result("job-1", {"outcome": "completed"})
    out = ladder_floor.mount_floor(store, ("first-days/iron", "first-days/bed"))
    assert not out["errors"] and out["put"] == ["iron", "bed"]
    assert len(_ids(store)) == MAX_PROJECTS and store._archive[step]["why"] == "ran_once"
    assert store._archive["job-1"]["why"] == "completed"


def test_floor_puts_skill_items_at_the_bottom(tmp_path):
    store = _store(tmp_path)
    store.update_project("upsert", {"id": "mine", "intent": "my own job"}, expected_revision=0, reason="t")
    out = ladder_floor.mount_floor(store, EXPLICIT_FLOOR)
    assert out["put"] == ["stone-kit", "iron-pick", "bucket", "food", "iron", "iron-armour", "bed", "dusk-cover", "sleep",
        "night-mine",
        "blaze-rods", "crystals"], out
    assert _ids(store) == ["mine", "stone-kit", "iron-pick", "bucket", "food", "iron", "iron-armour", "bed", "dusk-cover", "sleep",
        "night-mine",
        "blaze-rods", "crystals"]
    item = next(p for p in store.profile()["projects"] if p["id"] == "iron")
    assert item["program"]["code"] and "first-days" in item.get("skills", [])
    assert store.read()["changes"][-1]["author"] == FLOOR_AUTHOR
    # Nothing missing: nothing put on, nothing written.
    revision = store.read()["revision"]
    assert ladder_floor.mount_floor(store, EXPLICIT_FLOOR)["put"] == []
    assert store.read()["revision"] == revision


def test_agent_write_read_before_the_floor_is_not_stale(tmp_path):
    store = _store(tmp_path)
    seen = store.read()["revision"]
    ladder_floor.mount_floor(store, EXPLICIT_FLOOR)
    store.update_project("upsert", {"id": "mine", "intent": "my own job"}, expected_revision=seen, reason="t")
    assert "mine" in _ids(store)


def test_removed_item_stays_off(tmp_path):
    store = _store(tmp_path)
    ladder_floor.mount_floor(store, EXPLICIT_FLOOR)
    store.update_project("remove", {"id": "bed"}, expected_revision=store.read()["revision"], reason="no bed now")
    out = ladder_floor.mount_floor(store, EXPLICIT_FLOOR)
    assert out["declined"] == ["bed"] and out["put"] == []
    assert "bed" not in _ids(store)
    state = json.loads(pathlib.Path(str(store.path) + ".floor.json").read_text())
    assert "bed" in state["declined"]


def test_completed_item_comes_back_when_missing(tmp_path):
    store = _store(tmp_path)
    ladder_floor.mount_floor(store, EXPLICIT_FLOOR)
    item = next(p for p in store.profile()["projects"] if p["id"] == "stone-kit")
    store._archived([(item, "completed")])
    store.update_project("remove", {"id": "stone-kit"}, expected_revision=store.read()["revision"], reason="t",
                         author=FLOOR_AUTHOR)
    store._archived([(item, "completed")])
    out = ladder_floor.mount_floor(store, EXPLICIT_FLOOR)
    assert out["put"] == ["stone-kit"] and out["declined"] == []


def test_a_dry_ladder_gets_the_floor_and_the_agent_hears_once(tmp_path):
    from minebot.app.body_loop import BodyLoop
    from tests.unit.test_body_loop import _runtime

    store = _store(tmp_path)
    runtime, _trace, _decision = _runtime()
    woken = []
    runtime.post_wake = woken.append
    runtime.agent_thinking = False
    loop = BodyLoop(runtime)
    loop.floor_items = EXPLICIT_FLOOR
    loop.attach_life_store(store)
    loop._frame({"facts": {"position": [0, 64, 0]}})
    assert [f["kind"] for f in woken] == ["nothing_workable"]
    assert woken[0]["fact"].startswith("The Body put these Skill jobs at the bottom of your plan ladder: stone-kit, "
                                       "iron-pick, bucket, food, iron, iron-armour, bed, dusk-cover, sleep, "
                                       "night-mine, blaze-rods, crystals.")
    assert _ids(store) == ["stone-kit", "iron-pick", "bucket", "food", "iron", "iron-armour", "bed", "dusk-cover", "sleep",
        "night-mine",
        "blaze-rods", "crystals"]
    # The next frame offers them: no low water, no second notice.
    loop._frame({"facts": {"position": [0, 64, 0]}})
    assert len(woken) == 1


def test_floor_goes_on_beside_items_that_could_start(tmp_path):
    from minebot.app.body_loop import BodyLoop
    from tests.unit.test_body_loop import _runtime

    store = _store(tmp_path)
    program = {"code": "collect_resource(item='oak_log', count=4)", "timeout_s": 60}
    store.update_project("upsert", {"id": "night-cell", "intent": "a sealed cell", "when": "it is night",
                                    "program": program},
                         expected_revision=0, reason="r")
    runtime, _trace, _decision = _runtime()
    woken = []
    runtime.post_wake = woken.append
    runtime.agent_thinking = False
    loop = BodyLoop(runtime)
    loop.floor_items = EXPLICIT_FLOOR
    loop.attach_life_store(store)
    loop._frame({"facts": {"position": [0, 64, 0]}})
    assert _ids(store) == ["night-cell", "stone-kit", "iron-pick", "bucket", "food", "iron", "iron-armour", "bed", "dusk-cover", "sleep",
        "night-mine",
        "blaze-rods", "crystals"]
    assert [f["kind"] for f in woken] == ["nothing_workable"] and "Skill jobs" in woken[0]["fact"]



def test_the_default_floor_has_no_skill_jobs(tmp_path):
    store = _store(tmp_path)
    assert ladder_floor.mount_floor(store)["put"] == []
    assert _ids(store) == []
    assert all(not ladder_floor.floor_items(rel) for rel in ladder_floor.RELATIONSHIPS)


def test_relationship_chooses_the_set(tmp_path):
    store = _store(tmp_path)
    assert ladder_floor.relationship_of({"relationship": "follow:alice"}) == "follow"
    assert ladder_floor.relationship_of({}) == "autonomous"
    assert ladder_floor.relationship_of({"relationship": "nonsense"}) == "autonomous"


def test_default_items_carry_a_note(tmp_path):
    store = _store(tmp_path)
    ladder_floor.mount_floor(store, EXPLICIT_FLOOR)
    item = next(p for p in store.profile()["projects"] if p["id"] == "night-mine")
    assert "default job" in item["note"] and "hostile-survival" in item["note"]


def test_the_food_job_is_a_default_item_with_its_note(tmp_path):
    store = _store(tmp_path)
    ladder_floor.mount_floor(store, EXPLICIT_FLOOR)
    item = next(p for p in store.profile()["projects"] if p["id"] == "food")
    assert item["note"] == ladder_floor._note("food-and-hunting", "autonomous")
    assert item["program"]["code"] and "food-and-hunting" in item.get("skills", [])


def test_recovery_goes_on_after_a_death_and_off_when_the_drops_are_gone(tmp_path):
    store = _store(tmp_path)
    assert ladder_floor.mount_recovery(store, "minecraft:overworld", [10.4, 64.0, -3.6], now=1000.0) == "recover-drops"
    item = next(p for p in store.profile()["projects"] if p["id"] == "recover-drops")
    from tests.unit.test_floor_programs import run_item
    assert run_item(item, {}).calls[0][1]["pos"] == [10, 64, -4]
    out = ladder_floor.mount_floor(store, (), now=1200.0)
    assert out["removed"] == [] and "recover-drops" in _ids(store)
    out = ladder_floor.mount_floor(store, (), now=1301.0)
    assert out["removed"] == ["recover-drops"] and "recover-drops" not in _ids(store)


def test_respawn_after_a_death_puts_on_the_recovery_item(tmp_path):
    from minebot.app.body_loop import BodyLoop
    from tests.unit.test_body_loop import _runtime

    store = _store(tmp_path)
    runtime, _trace, _decision = _runtime()
    loop = BodyLoop(runtime)
    loop.attach_life_store(store)
    loop._floor_death = ("minecraft:overworld", [5.2, 70.0, 9.9])
    assert loop._mount_recovery({"dimension": "minecraft:the_nether"}) is None  # another dimension
    loop._floor_death = ("minecraft:overworld", [5.2, 70.0, 9.9])
    words = loop._mount_recovery({"dimension": "minecraft:overworld"})
    assert "recover-drops" in words and "recover-drops" in _ids(store)
    assert loop._mount_recovery({"dimension": "minecraft:overworld"}) is None  # told once per death


def test_the_bodys_paused_items_come_back_and_the_agents_stay_paused(tmp_path):
    store = _store(tmp_path)
    ladder_floor.mount_floor(store, EXPLICIT_FLOOR)
    store.update_project("upsert", {"id": "mine", "intent": "my own job", "status": "paused"},
                         expected_revision=store.read()["revision"], reason="t")
    for item_id in ("food", "bed", "sleep"):
        store.update_project("upsert", {"id": item_id, "status": "paused"},
                             expected_revision=store.read()["revision"], reason="Agent: later")
    assert ladder_floor.resume_body_items(store, "dawn") == ["food", "bed", "sleep"]
    status = {item["id"]: item.get("status") for item in store.profile()["projects"]}
    assert status["mine"] == "paused"
    assert all(status[item_id] != "paused" for item_id in ("food", "bed", "sleep"))
    assert ladder_floor.resume_body_items(store, "dusk") == []


def test_dawn_seen_by_the_body_loop_brings_back_the_bodys_paused_items(tmp_path):
    from types import SimpleNamespace
    from minebot.app.body_loop import BodyLoop

    store = _store(tmp_path)
    ladder_floor.mount_floor(store, EXPLICIT_FLOOR)
    store.update_project("upsert", {"id": "bed", "status": "paused"},
                         expected_revision=store.read()["revision"], reason="Agent: not now")
    events = []
    loop = object.__new__(BodyLoop)
    loop.runtime = SimpleNamespace(trace=SimpleNamespace(emit=lambda name, **kw: events.append((name, kw))),
                                   notify_body_lifecycle_event=lambda event: None)
    loop._life_store = store
    loop._daylight = None
    loop._evening_told = False
    loop._evening_count = loop._dawn_count = loop._dusk_count = 0
    loop._note_daylight({"dimension": "minecraft:overworld", "time": 18000})
    assert next(p for p in store.profile()["projects"] if p["id"] == "bed")["status"] == "paused"
    loop._note_daylight({"dimension": "minecraft:overworld", "time": 1000})
    assert next(p for p in store.profile()["projects"] if p["id"] == "bed")["status"] != "paused"
    assert ("ladder_body_items_resumed", {"at": "dawn", "items": ["bed"]}) in events
