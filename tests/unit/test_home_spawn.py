"""The game's own words on the respawn point reach the world record."""
from minebot.app.home_view import places_section
from minebot.app.life_profile import LifeStore
from minebot.app.runtime_state import RuntimeScope
from tests.unit.test_home_dimension import loop_with

OVERWORLD = "minecraft:overworld"
SET = {"seq": 1, "key": "block.minecraft.set_spawn", "text": "Respawn point set", "at_ms": 1_800_000_000_000,
       "dimension": OVERWORLD, "pos": [6, 64, 5], "block": "white_bed"}
NOT_VALID = {"seq": 2, "key": "block.minecraft.spawn.not_valid", "at_ms": 1_800_000_600_000, "dimension": OVERWORLD,
             "text": "You have no home bed or charged respawn anchor, or it was obstructed"}


def frame(**facts):
    return {"facts": {"dimension": OVERWORLD, "position": [0.5, 64.0, 0.5], "health": 20,
                      "world_spawn": {"dimension": OVERWORLD, "pos": [0, 70, 0]}, **facts}}


def test_the_games_words_on_the_respawn_point_are_kept_with_the_time_it_said_them(tmp_path):
    loop, store, events = loop_with(tmp_path)
    loop._frame(frame(spawn_message=SET))
    respawn = store.world.snapshot()["respawn"]
    assert respawn["pos"] == [6, 64, 5] and respawn["block"] == "white_bed" and respawn["t"] == 1_800_000_000.0
    assert respawn["said"] == "Respawn point set"
    assert store.world.place(OVERWORLD, [6, 64, 5])["used"]["source"] == "respawn point set here"
    assert store.world.snapshot()["world_spawn"]["pos"] == [0, 70, 0]
    assert ("respawn_message", {"key": SET["key"], "pos": [6, 64, 5], "block": "white_bed"}) in events
    # Every later frame still carries the same message and world spawn: nothing more is written.
    revision = store.world.revision
    loop._frame(frame(spawn_message=SET))
    assert store.world.revision == revision


def test_no_home_bed_at_respawn_marks_the_point_lost(tmp_path):
    loop, store, _ = loop_with(tmp_path)
    loop._frame(frame(spawn_message=SET))
    loop._frame(frame(spawn_message=NOT_VALID))
    lost = store.world.snapshot()["respawn"]
    assert lost["lost"] and lost["t"] == 1_800_000_600.0
    assert lost["was"] == {"dimension": OVERWORLD, "pos": [6, 64, 5], "block": "white_bed"}


def test_a_message_written_before_a_restart_is_not_written_again(tmp_path):
    loop, store, _ = loop_with(tmp_path)
    loop._frame(frame(spawn_message=NOT_VALID))
    again, store_again, _ = loop_with(tmp_path)
    revision = store_again.world.revision
    again._frame(frame(spawn_message=NOT_VALID))
    assert store_again.world.revision == revision
    # A newer one after the restart is written.
    again._frame(frame(spawn_message={**SET, "seq": 1, "at_ms": 1_800_000_900_000}))
    assert store_again.world.snapshot()["respawn"]["pos"] == [6, 64, 5]


def test_set_at_a_block_the_body_did_not_see_does_not_keep_the_old_bed(tmp_path):
    loop, store, _ = loop_with(tmp_path)
    loop._frame(frame(spawn_message=SET))
    loop._frame(frame(spawn_message={key: value for key, value in SET.items() if key not in ("pos", "block")}
                      | {"seq": 2, "at_ms": 1_800_000_300_000}))
    unknown = store.world.snapshot()["respawn"]
    assert unknown["unknown"] and "pos" not in unknown
    # It survives a reload, and PLACES says what the Body does not know.
    reloaded = LifeStore(tmp_path, RuntimeScope("s", "w", "Bot")).world.snapshot()
    assert reloaded["respawn"]["unknown"]
    text = places_section(reloaded, here={"dimension": OVERWORLD, "pos": [0, 64, 0]}, now=1_800_000_360.0)
    assert "the game said your respawn point was set, but the Body did not see at which bed or anchor" in text
    loop._frame(frame(spawn_message={**NOT_VALID, "seq": 3, "at_ms": 1_800_000_400_000}))
    assert store.world.snapshot()["respawn"]["was"] is None


def test_delayed_set_spawn_does_not_restore_a_bed_already_back_in_the_bag(tmp_path):
    from minebot.app import reflex_question as rq
    from minebot.app.world_record import observe_tool_result

    loop, store, events = loop_with(tmp_path)
    pos = [656, 63, 988]
    # The command completes before the next world frame carries the earlier server message.
    message = {**SET, "at_ms": 1_000_000, "pos": pos}
    observe_tool_result(store.world, "place_bed_and_sleep", {}, {
        "success": True, "metrics": {"bed_placed": True, "bed_recovered": True, "bed_position": pos},
    }, OVERWORLD)
    loop._frame(frame(spawn_message=message))
    final = loop._frame(frame(spawn_message=message))["facts"]
    point = store.world.snapshot()["respawn"]
    assert point["pos"] == pos and point["gone"]["t"] > point["t"]
    assert final["respawn_point"]["gone"] == point["gone"]
    assert "respawn point is the" not in rq._body_sentence(final)
    assert not any(key == "record_corrected" and item.get("kind") == "place_back" for key, item in events)
    restarted = LifeStore(tmp_path, RuntimeScope("s", "w", "Bot")).world
    assert restarted.respawn() == point
    data = restarted.snapshot()
    data["marks"] = [{"id": "overworld@656,63,988", "pos": pos, "dimension": OVERWORLD, "name": "Camp"}]
    text = places_section(data, here={"dimension": OVERWORLD, "pos": [622, 10, 1286]})
    assert "if respawning, you return to the world spawn" in text
    assert "Respawn is the world spawn" in text
    assert "your respawn point" not in text and "dying wakes you there" not in text
    # A real new setting at the same cell supersedes the removal.
    restarted.respawn_set(OVERWORLD, pos, "red_bed", "Respawn point set", at=point["gone"]["t"] + 20)
    assert "gone" not in restarted.respawn()
    assert "Respawn: the red_bed" in places_section(restarted.snapshot())


def test_receipt_after_set_spawn_updates_both_readers_even_if_sleep_failed(tmp_path):
    from minebot.app.world_record import observe_tool_result

    loop, store, _ = loop_with(tmp_path)
    loop._frame(frame(spawn_message={**SET, "at_ms": 1_000_000}))
    observe_tool_result(store.world, "place_bed_and_sleep", {}, {
        "success": False, "reason": "cannot_sleep_now",
        "metrics": {"bed_placed": True, "bed_recovered": True, "bed_position": SET["pos"]},
    }, OVERWORLD)
    assert store.world.respawn()["gone"] == store.world.snapshot()["respawn"]["gone"]
