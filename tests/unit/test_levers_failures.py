"""failures.py on small synthetic traces: deaths, hurt bursts, stalls, Agent reports and the class table."""
import json

import pytest

from tools.levers import failures

T = 1000.0


def write_run(tmp_path, rows, client_log=None, name="r1"):
    run = tmp_path / name
    (run / "session").mkdir(parents=True)
    lines = [json.dumps({"seq": i, "ts": T + at, "session_id": "Bot", "event": event, **fields})
             for i, (at, event, fields) in enumerate(rows, 1)]
    (run / "session" / "trace.jsonl").write_text("\n".join(lines) + "\n")
    if client_log is not None:
        (run / "session" / "client.log").write_text(client_log)
    return run


def death(at, seq, **data):
    entry = {"name": "death", "seq": seq, "tick": seq * 10, "bot": "Bot",
             "data": {"sampled_at_ms": int((T + at) * 1000), "position": [1, 60, 2],
                      "dimension": "minecraft:overworld", **data}}
    return (at + 1, "body_events", {"events": [entry], "source": "turn_boundary"})


def hurt_line(at, by, via, kind):
    return (f"[12:00:00] [Render thread/INFO] (Minecraft) [STDOUT]: [minebot-hurt] by={by} via={via} dist=3.0 "
            f"type=minecraft:{kind} run=none step= charged=false blocking=false t={int((T + at) * 1000)}\n")


def samples(*pairs):
    return [(at, "body_progress", {"health": health, "pos": [0, 64, 0]}) for at, health in pairs]


@pytest.mark.parametrize("damage, source, via, cloud, expected", [
    ("minecraft:in_wall", None, None, False, "suffocation"),
    ("minecraft:lava", None, None, False, "fire_lava"),
    ("minecraft:on_fire", None, None, False, "fire_lava"),
    ("minecraft:hot_floor", None, None, False, "fire_lava"),
    ("minecraft:drown", None, None, False, "drowning"),
    ("minecraft:fall", None, None, False, "fall"),
    ("minecraft:out_of_world", None, None, False, "void"),
    ("minecraft:player_explosion", "creeper", None, False, "explosion"),
    ("minecraft:dragon_breath", "ender_dragon", None, False, "hurting_place"),
    ("minecraft:cactus", None, None, False, "hurting_place"),
    ("minecraft:indirect_magic", "ender_dragon", "area_effect_cloud", False, "hurting_place"),
    ("minecraft:indirect_magic", "witch", None, False, "creature:witch"),
    ("minecraft:indirect_magic", "ender_dragon", None, True, "hurting_place"),
    ("minecraft:arrow", "skeleton", None, False, "creature:skeleton"),
    ("minecraft:mob_attack", "zombie", None, False, "creature:zombie"),
    ("minecraft:starve", None, None, False, "starvation"),
    ("minecraft:freeze", None, None, False, "other:freeze"),
    (None, None, None, False, "unknown"),
])
def test_damage_types_fall_into_the_agreed_classes(damage, source, via, cloud, expected):
    assert failures.classify(damage, source, via, cloud) == expected


def test_a_death_keeps_the_sentence_the_source_and_the_state(tmp_path):
    rows = samples((0, 20), (5, 20), (9, 3)) + [
        death(10, 1, health=0.0, last_living_state={"health": 3.0},
              hurt_source={"damage_type": "minecraft:player_explosion", "type": "creeper", "name": "Creeper", "id": "u-1"}),
        (30, "body_state", {"dimension": "minecraft:overworld", "health": 20}),
    ]
    records = failures.collect(write_run(tmp_path, rows))
    deaths = [r for r in records if r["kind"] == "death"]
    assert len(deaths) == 1
    record = deaths[0]
    assert record["class"] == "explosion" and record["source_type"] == "creeper"
    assert record["damage_type"] == "player_explosion"
    assert record["cause"] == "The Body died after being hit by Creeper (u-1); damage type was minecraft:player_explosion."
    assert record["health_before"] == 3.0 and record["health_10s_before"] == 20
    assert record["position"] == [1, 60, 2] and record["dimension"] == "minecraft:overworld"
    assert record["t_s"] == pytest.approx(10.0)
    assert {r["kind"] for r in records} == {"death"}, "the fall into the death is the death, not a burst"


def test_the_same_death_seen_twice_counts_once_and_a_death_without_a_source_is_inferred(tmp_path):
    first = death(10, 7, health=0.0, in_lava=True)
    rows = [first, (11, "body_events", first[2]), (30, "body_state", {"dimension": "minecraft:overworld"})]
    records = failures.collect(write_run(tmp_path, rows))
    assert len(records) == 1
    assert records[0]["class"] == "fire_lava" and records[0]["inferred"]
    assert records[0]["cause"] == "no damage source recorded"


def test_a_hurt_burst_takes_its_source_from_the_client_log_and_a_small_loss_is_ignored(tmp_path):
    rows = samples((0, 20), (4, 20), (6, 16), (8, 12), (9, 10), (30, 20), (32, 17), (34, 15), (60, 20))
    log = hurt_line(7, "ender_dragon", "area_effect_cloud", "indirect_magic") * 3
    records = failures.collect(write_run(tmp_path, rows, log))
    assert len(records) == 1
    record = records[0]
    assert record["kind"] == "hurt_burst" and record["class"] == "hurting_place"
    assert record["health_before"] == 20 and record["health_low"] == 10
    assert record["source_type"] == "ender_dragon" and record["damage_type"] == "indirect_magic"
    assert record["t_s"] == pytest.approx(4.0)


def test_a_burst_with_no_client_log_is_unknown(tmp_path):
    records = failures.collect(write_run(tmp_path, samples((0, 20), (3, 10), (30, 20))))
    assert [(r["kind"], r["class"]) for r in records] == [("hurt_burst", "unknown")]


def test_stalls_are_work_stalled_events_and_long_idle_nobody_stretches(tmp_path):
    rows = [
        (0, "body_state", {"dimension": "minecraft:overworld"}),
        (50, "work_stalled", {"item": "bed", "case": "identical"}),
        (1000, "body_state", {"dimension": "minecraft:overworld"}),
    ]
    records = failures.collect(write_run(tmp_path, rows))
    assert [(r["kind"], r["class"]) for r in records] == [("stall", "idle_nobody"), ("stall", "work_stalled")]
    assert records[1]["cause"] == "item bed: identical"
    assert "16.7 min" in records[0]["cause"]


def test_cli_prints_one_json_line_per_failure_then_the_table(tmp_path, capsys):
    rows = samples((0, 20), (3, 10), (30, 20)) + [
        death(40, 1, health=0.0, hurt_source={"damage_type": "minecraft:arrow", "type": "skeleton", "name": "Skeleton"}),
        (60, "body_state", {"dimension": "minecraft:overworld"}),
    ]
    run = write_run(tmp_path, rows, name="alpha")
    assert failures.main([str(run)]) == 0
    lines = capsys.readouterr().out.strip().split("\n")
    parsed = [json.loads(line) for line in lines if line.startswith("{")]
    assert [p["kind"] for p in parsed] == ["hurt_burst", "death"] and parsed[0]["run"] == "alpha"
    assert set(parsed[1]) >= {"run", "t_s", "kind", "class", "cause", "source_type", "damage_type",
                              "health_before", "position", "dimension"}
    table = [line for line in lines if not line.startswith("{")]
    assert any(line.startswith("creature:skeleton") for line in table)
    assert table[-1].split()[:4] == ["all", "1", "1", "0"]


def test_agent_reports_of_something_broken_are_listed_per_run(tmp_path, capsys):
    report = {"kind": "body_function", "name": "mine_block", "observed": "says mined but the block is still there",
              "can_go_on": True}
    runs = [write_run(tmp_path, [(0, "body_state", {"dimension": "minecraft:overworld"}),
                                 (20, "agent_reported_broken", report),
                                 (40, "agent_reported_broken", {"kind": "client", "name": "client",
                                                                "observed": "no state for a minute"}),
                                 (60, "body_state", {"dimension": "minecraft:overworld"})], name="alpha"),
            write_run(tmp_path, [(0, "body_state", {}), (60, "body_state", {})], name="beta")]
    records = failures.collect(runs[0])
    assert [(r["kind"], r["class"], r["name"]) for r in records] == [
        ("reported", "reported:body_function", "mine_block"), ("reported", "reported:client", "client")]
    assert records[0]["observed"] == report["observed"] and records[0]["can_go_on"] is True
    assert records[0]["t_s"] == pytest.approx(20.0) and records[0]["dimension"] == "minecraft:overworld"

    assert failures.main([str(run) for run in runs] + ["--table-only"]) == 0
    table = capsys.readouterr().out
    assert "alpha: 2" in table and "beta:" not in table
    assert "body_function mine_block: says mined but the block is still there" in table
    assert "client client: no state for a minute" in table
