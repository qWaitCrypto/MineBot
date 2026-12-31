"""The same world can hold an earlier loss, two empty returns and a new plan."""
import asyncio
import time

import pytest

from minebot.app import body_events, fact_view, home_view, ladder_floor, reflex_question as rq, wake_channel
from minebot.app.decision_client import settle_single_options
from minebot.app.world_record import WorldRecord, death_account
from minebot.contract import Event
from tests.unit.test_continuity import make_loop
from tests.unit.test_ladder_floor import _store
from tests.unit.test_method_review import read, decision


def loss(*, damage="mob_attack", lava=False, carrying=True):
    return {
        "in_lava": lava, "lava_exit": None, "position": [49.4, 96.0, -62.5], "dimension": "minecraft:overworld",
        "hurt_source": {"name": "Hoglin", "id": "6ac50c-long-uuid", "damage_type": "minecraft:" + damage},
        "last_living_state": {
            "inventory_complete": True, "in_lava": False,
            "inventory": {"diamond_pickaxe": 1, "lava_bucket": 1, "iron_sword": 1} if carrying else {},
            "selected_item": "iron_sword" if carrying else "air",
            "offhand_item": "shield" if carrying else "",
        },
    }


@pytest.mark.parametrize("data,offer", [
    (loss(), True), (loss(lava=True), False), (loss(damage="lava"), False),
    (loss(damage="fell_out_of_world"), False), (loss(carrying=False), False),
    ({**loss(), "last_living_state": {"inventory_complete": False}}, False),
])
def test_a_dry_death_is_not_lava_because_it_has_a_lava_field(tmp_path, data, offer):
    async def run():
        store = _store(tmp_path)
        loop = make_loop()
        loop.attach_life_store(store)
        notices = []
        loop.runtime.notify_body_lifecycle_event = notices.append

        async def settle(*args, **kwargs):
            return {"settled": True}

        loop.runtime.cancel_active_execution_with_facts = settle
        loop.pause_protection(60, "private reason")
        loop._queue_lifecycle_event(Event(seq=1, tick=20, bot="Bot", name="death", data=data))
        assert await loop._process_lifecycle_events()
        assert not loop.protection_paused()
        incident = loop.last_death()["account"]
        assert incident["scope"] == "all work"
        assert incident["source_id"] == "6ac50c-long-uuid"
        assert "private reason" not in str(incident)
        assert "private reason" in str(body_events.agent_event_data(notices[0]))
        assert store.world.snapshot()["deaths"][-1]["account"] == incident
        assert bool(loop._floor_death) is offer
        if offer:
            assert "iron_sword" in rq.life_and_death_facts({"last_death": {**loop.last_death(), "age_s": 2}})["last_death"]

    asyncio.run(run())


def test_each_incident_keeps_its_own_age_and_result_through_compaction(tmp_path):
    path = tmp_path / "world.jsonl"
    world = WorldRecord(path)
    for data in (loss(), loss(carrying=False), loss(lava=True)):
        world.death_seen(data["dimension"], data["position"], account=death_account(data))
    world.flush()
    world._compact()
    records = WorldRecord(path).snapshot()
    assert len(records["deaths"]) == 3
    for i, row in enumerate(records["deaths"]):
        row["t"] = 100 + 100 * i
    view = home_view.places_section(records, now=432)
    assert "332 s ago" in view and "iron_sword" in view
    assert "232 s ago" in view and "last inventory empty" in view
    assert "132 s ago" in view and "lava" in view
    assert "gone by now" not in view
    remembered = [r for r in fact_view.merge_world(records) if r["kind"] == "death_drop"]
    assert len(remembered) == 1 and remembered[0]["t"] == 100
    assert remembered[0]["drops_verified"] is False


def test_recovery_is_a_conditional_proposal_not_an_automatic_walk(tmp_path):
    store = _store(tmp_path)
    loop = make_loop()
    loop.attach_life_store(store)
    channel = loop.runtime.wake_channel = wake_channel.WakeChannel()
    loop.runtime.post_wake = channel.post
    assert ladder_floor.mount_recovery(store, "minecraft:overworld", [49.5, 96, -62.5])
    loop._last_death = {"at": time.time() - 3, "dimension": "minecraft:overworld",
                        "position": [49, 96, -63], "account": death_account(loss())}
    facts, frame = read(loop, time=18000)
    assert "Hoglin #6ac50c" in frame.request["state"]["last_death"]
    assert "need_recover-drops" in loop._idle_options(facts)
    assert settle_single_options(frame.request)[1] is not None
    assert "clear of hostiles" in str(frame.request)
    assert decision(frame, "review_recover-drops").choice == "review_recover-drops"
    assert decision(frame, "need_recover-drops").choice == "need_recover-drops"
    assert "need_recover-drops" not in loop._idle_options(read(loop, dimension="minecraft:the_nether")[0])
    loop._return_method("recover-drops", facts)
    assert "need_recover-drops" not in loop._idle_options(read(loop)[0])
    assert "proposed recover-drops" in channel.take_events()

def test_damage_on_the_way_out_is_visible_even_when_the_death_cell_is_dry():
    data = {**loss(), "game_time": 2100, "in_lava": False, "on_fire": False,
            "hurt_source": {"damage_type": "minecraft:on_fire", "damage": .45},
            "damage_events": [
                {"damage_type": "minecraft:mob_attack", "type": "piglin", "damage": 4.48, "game_time": 500},
                {"damage_type": "minecraft:lava", "damage": 1.92, "game_time": 2060,
                 "dimension": "minecraft:overworld", "body_cell": [48, 96, -65], "position": [11, 10, 10]},
                {"damage_type": "minecraft:on_fire", "damage": 1, "game_time": 2080},
                {"damage_type": "minecraft:on_fire", "damage": .45, "game_time": 2100},
            ]}
    account = death_account(data)
    a = body_events.agent_event_data(Event(seq=1, tick=2100, bot="Bot", name="death", data=data))
    b = body_events.agent_event_data(Event(seq=1, tick=2100, bot="Bot", name="death", data=a))
    assert a == b
    assert a["damage_sequence"] == account["damage_sequence"]
    words = account["damage_sequence"]
    assert words.startswith("lava (-1.92) 2s before death at (48, 96, -65) then on_fire")
    assert "piglin" not in words and "11, 10" not in words
    assert "hazard" not in account and "source" not in account
    assert a["cause_of_death"] == "The final observed damage was minecraft:on_fire."
    death = {"dimension": data["dimension"], "position": data["position"], "account": account, "age_s": 4}
    assert words in rq.life_and_death_facts({"last_death": death})["last_death"]


def test_unknown_time_and_another_dimension_are_not_assigned_to_the_death_site():
    incident = loss()
    incident["damage_events"] = [{"damage_type": "fall", "dimension": "minecraft:the_nether",
                                   "body_cell": [21, 49, 50]}, {"damage_type": "mob_attack", "type": "hoglin"}]
    assert death_account(incident)["damage_sequence"] == "fall then mob_attack from hoglin"
