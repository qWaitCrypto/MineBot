"""After a death the plan the Agent wrote before it is said as written then, the frames say
where the Body is, what it wears and when it died, and the Agent's first turn is a short one."""
import time
from types import SimpleNamespace

from minebot.app import ledger, life_profile
from minebot.app import reflex_question as rq
from minebot.app.body_loop import BodyLoop
from minebot.app.effort_routing import DEEP, SHORT, BodyNow, HeldPlan, choose_effort, held_by_death, plan_before_death
from minebot.app.fact_view import WORKING
from minebot.app.life_profile import LifeStore
from minebot.app.runner import AgentRuntime
from minebot.app.runtime_state import RuntimeScope

SCOPE = RuntimeScope("s", "w", "DeathBot")
WALK = {"code": "explore_for(block_targets=['nether_bricks'], direction='east', distance=250)", "timeout_s": 300}
FORT = {"id": "fort-east", "status": "active", "intent": "nether_bricks come within 32 blocks while walking east",
        "when": "the Body walks east in the Nether", "program": WALK}
WRITTEN = "2026-12-09T10:00:00Z"
WRITTEN_S = 1796810400.0  # WRITTEN as epoch seconds


def frame_after_death(tmp_path, monkeypatch, died_ago=12):
    import minebot.app.body_loop as body_loop

    monkeypatch.setattr(body_loop, "FLOOR_DEFAULT", ())
    monkeypatch.setattr(life_profile, "_now", lambda: WRITTEN)
    store = LifeStore(tmp_path, SCOPE)
    store.update_project("upsert", FORT, expected_revision=0, reason="the fortress lies east")
    monkeypatch.undo()
    monkeypatch.setattr(body_loop, "FLOOR_DEFAULT", ())
    runtime = SimpleNamespace(decision_client=SimpleNamespace(), trace=SimpleNamespace(emit=lambda *a, **k: None),
                              notify_reflex_fact=lambda fact: None)
    loop = BodyLoop(runtime)
    loop.current_life_profile = lambda: store.profile()
    loop._life_store = store
    loop._last_death = {"at": time.time() - died_ago, "dimension": "minecraft:the_nether",
                        "position": [1240.3, 27.5, -237.5]}
    facts = {"position": [1.5, 92.0, 5.5], "dimension": "minecraft:overworld", "time": 1000, "health": 20.0,
             "food": 20, "oxygen": 300, "inventory": {}, "armor": {"head": "", "chest": "", "legs": "", "feet": ""}}
    return store, loop, loop._frame({"facts": facts})["facts"]


def test_the_ladder_says_an_item_was_written_before_the_death(tmp_path, monkeypatch):
    _store, loop, facts = frame_after_death(tmp_path, monkeypatch)
    need = facts["needs"][0]
    died_at = loop.last_death()["at"]

    line = ledger.need_line(need, now=died_at + 12)

    assert "Written before the Body's death 12 seconds ago." in line


def test_decisions_plan_does_not_say_the_death(tmp_path, monkeypatch):
    _store, _loop, facts = frame_after_death(tmp_path, monkeypatch)

    plan = rq.agent_plan_sentence(facts, {"need_fort-east": "Work on fort-east."})

    assert "“fort-east”" in plan and "death" not in plan


RULE = {"when": "a zombie is near", "then": "walk home", "call": {"tool": "go_home", "arguments": {}}}
SKILL_RULE = {"when": "the Body is in water", "then": "swim up"}
HUNGRY = {"position": [1.5, 92.0, 5.5], "dimension": "minecraft:overworld", "time": 1000, "health": 20.0,
          "food": 10, "food_item": "bread", "oxygen": 300, "inventory": {"bread": 3}}


def hungry_frame(loop):
    return loop._frame({"facts": dict(HUNGRY)})["facts"]


def with_rules(store, loop):
    store.update({"rules": [RULE]}, expected_revision=store.read()["revision"], reason="go home from zombies")
    loop.adopt_skill_rules("swim", [SKILL_RULE])


def test_after_a_death_the_agents_items_wait_its_rules_hold_and_the_body_goes_on(tmp_path, monkeypatch):
    store, loop, _facts = frame_after_death(tmp_path, monkeypatch, died_ago=3)
    with_rules(store, loop)
    loop._last_death["at"] = time.time() + 2  # the death came after every write

    facts = hungry_frame(loop)
    options = rq.idle_options(facts)

    assert "need_fort-east" not in options
    assert [key for key in options if key.startswith(rq.RULE_PREFIX)]
    assert "eat" in options and "stay" in options
    assert rq.agent_rules(facts) == [RULE, SKILL_RULE]
    assert facts["needs"][0]["state"]["not_workable_because"] == (
        "The Body died after the Agent last wrote this item; it waits until the Agent writes it again.")


def test_writing_the_rules_again_lets_no_item_go_on(tmp_path, monkeypatch):
    store, loop, _facts = frame_after_death(tmp_path, monkeypatch, died_ago=3)
    with_rules(store, loop)
    loop._last_death["at"] = time.time() - 5
    store.update({"rules": [RULE]}, expected_revision=store.read()["revision"], reason="unchanged, read again")

    options = rq.idle_options(hungry_frame(loop))

    assert "need_fort-east" not in options and "eat" in options

    store.update_project("upsert", FORT, expected_revision=store.read()["revision"], reason="still east")

    assert "need_fort-east" in rq.idle_options(hungry_frame(loop))


WOOD = {"id": "wood-larder", "status": "active", "intent": "16 logs in the larder chest",
        "when": "the Body is in the overworld", "program": WALK}
AFTER = "2026-12-09T10:01:00Z"


def test_cancelling_one_item_after_the_death_lifts_no_other(tmp_path, monkeypatch):
    store, loop, _facts = frame_after_death(tmp_path, monkeypatch, died_ago=3)
    monkeypatch.setattr(life_profile, "_now", lambda: WRITTEN)
    store.update_project("upsert", WOOD, expected_revision=store.read()["revision"], reason="wood for the larder")
    store.update({"rules": [RULE]}, expected_revision=store.read()["revision"], reason="go home from zombies")
    loop._last_death["at"] = WRITTEN_S + 30
    monkeypatch.setattr(life_profile, "_now", lambda: AFTER)
    # The Agent pauses wood-larder with its own write.
    store.update_project("upsert", {"id": "wood-larder", "status": "paused"},
                         expected_revision=store.read()["revision"], reason="not now")

    facts = hungry_frame(loop)
    options = rq.idle_options(facts)

    assert "need_fort-east" not in options and "need_wood-larder" not in options
    assert [key for key in options if key.startswith(rq.RULE_PREFIX)]
    states = {need["id"]: need["state"]["not_workable_because"] for need in facts["needs"]}
    assert states["wood-larder"] == "It is marked paused."
    assert states["fort-east"].startswith("The Body died after the Agent last wrote this item")

    store.update_project("upsert", FORT, expected_revision=store.read()["revision"], reason="still east")

    options = rq.idle_options(hungry_frame(loop))
    assert "need_fort-east" in options and "need_wood-larder" not in options


def test_a_running_items_rules_wait_with_their_item(tmp_path, monkeypatch):
    store, loop, _facts = frame_after_death(tmp_path, monkeypatch, died_ago=3)
    monkeypatch.setattr(life_profile, "_now", lambda: WRITTEN)
    store.update_project("upsert", {**FORT, "rules": [RULE]}, expected_revision=store.read()["revision"],
                         reason="home from zombies on the way")
    loop.adopt_skill_rules("swim", [SKILL_RULE])
    loop.runtime.reflex_manager = SimpleNamespace(item_running=lambda: "fort-east")
    loop._last_death["at"] = WRITTEN_S + 30

    assert rq.agent_rules(hungry_frame(loop)) == [SKILL_RULE]

    monkeypatch.setattr(life_profile, "_now", lambda: AFTER)
    store.update_project("upsert", FORT | {"rules": [RULE]}, expected_revision=store.read()["revision"],
                         reason="still east")

    assert rq.agent_rules(hungry_frame(loop)) == [RULE, SKILL_RULE]


def test_each_item_is_held_by_its_own_last_write_and_the_rules_are_not():
    record = {"profile": {"rules": [RULE], "projects": [FORT, {**WOOD, "status": "paused"},
                                                        {"id": "eat", "owner": "body", "status": "active"}]},
              "changes": [{"revision": 1, "author": "agent", "at": WRITTEN, "project": "fort-east"},
                          {"revision": 2, "author": "agent", "at": WRITTEN, "fields": ["rules"]},
                          {"revision": 3, "author": "agent", "at": AFTER, "project": "wood-larder"},
                          {"revision": 4, "author": "skill_floor", "at": AFTER, "project": "fort-east"}]}

    assert held_by_death(record, WRITTEN_S + 30) == HeldPlan(frozenset({"fort-east"}))
    assert held_by_death(record, WRITTEN_S) == HeldPlan()
    assert not held_by_death(record, None)


def test_a_death_before_each_entrys_last_write_changes_nothing(tmp_path, monkeypatch):
    store, loop, _facts = frame_after_death(tmp_path, monkeypatch, died_ago=3)
    with_rules(store, loop)
    loop._last_death = None
    alive = rq.idle_options(hungry_frame(loop))
    loop._last_death = {"at": WRITTEN_S - 60, "dimension": "minecraft:overworld", "position": [0, 64, 0]}

    facts = hungry_frame(loop)

    assert "held_by_death" not in facts
    assert rq.idle_options(facts).keys() == alive.keys()


def test_the_agent_hears_on_waking_that_its_plan_waits(tmp_path, monkeypatch):
    store, loop, _facts = frame_after_death(tmp_path, monkeypatch, died_ago=3)
    loop._last_death["at"] = time.time() + 2

    assert loop._plan_after_death() == {
        "plan": "Your ladder items written before this death wait until you write each again "
                "(update_life_project, even unchanged)."}
    store.update_project("upsert", FORT, expected_revision=store.read()["revision"], reason="still east")
    loop._last_death["at"] = time.time() - 5
    assert loop._plan_after_death() == {}


def test_an_item_the_agent_wrote_again_after_the_death_is_not_marked(tmp_path, monkeypatch):
    store, loop, _facts = frame_after_death(tmp_path, monkeypatch, died_ago=3)
    store.update_project("upsert", FORT, expected_revision=store.read()["revision"], reason="still east")

    facts = loop._frame({"facts": {"position": [1.5, 92.0, 5.5], "dimension": "minecraft:overworld",
                                    "inventory": {}}})["facts"]

    assert "written_before_death" not in facts["needs"][0]["state"]
    assert "written before" not in (rq.agent_plan_sentence(facts, {"need_fort-east": "x"}) or "")


def test_the_idle_frame_says_the_dimension_the_armour_and_the_last_death(tmp_path, monkeypatch):
    _store, _loop, facts = frame_after_death(tmp_path, monkeypatch)

    state = rq.idle_state(facts, {"need_fort-east": "Work on fort-east."})

    assert state["dimension"] == "The Body is in the overworld."
    assert state["worn"].startswith("nothing")
    assert state["last_death"].startswith("The Body last died 12 seconds ago at ")
    assert state["last_death"].endswith(" in the Nether.") and "1240" in state["last_death"]


def test_a_plan_written_before_the_death_gets_a_short_turn():
    assert choose_effort(BodyNow(protecting=False, work=WORKING, plan_before_death=True)).kind == SHORT
    assert choose_effort(BodyNow(protecting=False, work=WORKING)).kind == DEEP


def test_the_plan_is_before_the_death_until_the_agent_writes_after_it():
    record = {"changes": [{"revision": 1, "author": "agent", "at": WRITTEN},
                          {"revision": 2, "author": "skill_floor", "at": "2026-12-09T10:05:00Z"}]}

    assert plan_before_death(record, WRITTEN_S + 60) is True
    assert plan_before_death(record, WRITTEN_S) is False
    assert plan_before_death(record, None) is False


def test_the_runtime_reads_the_death_and_the_ledger_for_the_effort():
    runtime = object.__new__(AgentRuntime)
    runtime.fact_records = SimpleNamespace(latest_view={"body_working": True})
    runtime.life_store = SimpleNamespace(read=lambda: {"changes": [{"revision": 1, "author": "agent", "at": WRITTEN}]})
    runtime.body_loop = SimpleNamespace(running_protection=lambda: None,
                                        last_death=lambda: {"at": WRITTEN_S + 60})

    assert runtime._body_now() == BodyNow(protecting=False, work=WORKING, plan_before_death=True)
