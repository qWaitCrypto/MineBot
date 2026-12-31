import json
from argparse import Namespace
from pathlib import Path

import pytest

from tools.arena.training.__main__ import plan
from tools.arena.training.cases import BIOMES, FAMILIES, TERRAIN, batch, compile_case
from tools.arena.training.live import save, snapshot
from tools.arena.training.review import observe, record, render


def test_frozen_plan(tmp_path):
    p = tmp_path / "plan.json"
    plan(p, "random", 77, 2, FAMILIES)
    assert json.loads(p.read_text())["cases"] == list(batch("random", 77, 2))
    with pytest.raises(FileExistsError):
        plan(p, "random", 80, 2, FAMILIES)
    with pytest.raises(ValueError):
        plan(p, "incident", 80, 2, ["mine"])


@pytest.mark.parametrize("family", FAMILIES)
def test_variation(family):
    runs = list(batch("random", 22, 56, [family]))
    hidden = list(batch("holdout", 22, 56, [family]))
    assert {r["seed"] for r in runs}.isdisjoint(r["seed"] for r in hidden)
    assert {r["variant"] for r in runs} == set(TERRAIN[family])
    assert {r["gear"] for r in runs[:7]} == set(range(7))
    assert {r["rotation"] for r in runs} == set(range(4))
    for c in runs + hidden:
        assert len(c["kit"]) <= 36
        assert "一条命" in c["goal"]
        assert c["commands"][0].startswith("forceload")
        for cmd in c["commands"]:
            if cmd.startswith("fill "):
                a, b, h, x, y, z = map(int, cmd.split()[1:7])
                assert (abs(x - a) + 1) * (abs(y - b) + 1) * (abs(z - h) + 1) <= 32768


def test_construction_and_cargo():
    c = compile_case("build", 11, "classic")
    assert len(c["blueprint"]) == 170
    assert "130 185 130" not in c["blueprint"]
    assert c["blueprint"]["128 189 128"] == "spruce_planks"
    t = compile_case("haul", 1, "classic")
    assert len(t["probes"]) == 2
    assert sum("copper_ingot 64" in s for s in t["commands"]) == 6
    assert "384" in t["goal"]


def test_native_and_archives():
    assert {c["biome"] for c in batch("natural", 2, 5, ["nether"])} == set(BIOMES)
    pool, fortress = batch("history", 42, 1)
    assert pool["history"] == "portal-repair" and len(pool["checks"]) == 4
    assert fortress["history"] == "fortress" and fortress["gear"] == "saved"
    assert pool["seed"] == fortress["seed"] == 42
    assert pool["history"] not in pool["goal"]


def test_snapshot_coordinates_are_local_to_each_saved_world():
    sources = {"cast": {"spawn": [10, 80, -2], "seed": 7},
               "nether": {"spawn": [-10, 50, 4], "seed": -17}}
    pool, fortress = batch("history", 42, 1, snapshots=sources)
    assert pool["seed"] == 7 and fortress["seed"] == -17
    assert pool["commands"][0] == "fill 9 81 -5 10 83 -5 air replace nether_portal"
    assert pool["checks"][-1] == ["10 84 -5", "obsidian"]
    assert fortress["spawn"] == [-10, 50, 4] and "(7,50,4)" in fortress["goal"]


@pytest.mark.parametrize("key", ["fortress", 7])
def test_archived_plan_accepts_named_and_numeric_world_keys(tmp_path, monkeypatch, key):
    from tools.arena.training import __main__ as cli

    monkeypatch.chdir(tmp_path)
    (tmp_path / "BASE").write_text("revision")
    saved = compile_case("nether", 42, "history")
    saved["history"] = key
    pack = tmp_path / "saved.json"
    save(pack, {"version": 1, "cases": [saved]})
    dispatched = []
    monkeypatch.setattr(cli, "trial", lambda *args, **kwargs: dispatched.append(args))
    monkeypatch.setattr(cli.shutil, "disk_usage", lambda path: Namespace(free=3 * 1024**3))
    cli.run(Namespace(plan=pack, lane=0, seconds=10, output=tmp_path / "out",
                      template=tmp_path / "player.dat", world=[f"{key}=world"], shard="0/1", stage=True))
    assert len(dispatched) == 1 and dispatched[0][5] == tmp_path.resolve() / "world"


def test_offline_player_template_matches_bot(tmp_path):
    import nbtlib as n
    from uuid import UUID
    from tools.arena.training import live

    template = tmp_path / "player.dat"
    uuid = UUID(live.PLAYER[:-4])
    tag = n.IntArray([int.from_bytes(uuid.bytes[i:i+4], signed=True) for i in range(0, 16, 4)])
    data = n.File(dict(DataVersion=n.Int(1), UUID=tag, abilities=n.Compound()))
    data.save(template)
    case = compile_case("water", 42, "classic")
    live.player(case, tmp_path / "world", template)
    player = n.load(tmp_path / "world/players/data" / live.PLAYER)
    assert list(player["UUID"]) == list(tag)
    data["UUID"] = n.IntArray([0, 0, 0, 0])
    data.save(template)
    with pytest.raises(ValueError, match="TRAIN_BOT"):
        live.player(case, tmp_path / "other", template)


def test_incident_reference_is_blind():
    trials = list(batch("incident", 42, 8))
    c = trials[0]
    assert c["reference"] == "tunnel-contact" and c["spawn"] == [16, 64, 0]
    assert {case["seed"] for case in trials} == {42}
    assert "history" not in c
    assert any("summon magma_cube" in v for v in c["commands"])
    assert "X=-25" in c["goal"]
    assert all(x not in c["goal"] for x in ("岩浆怪", "tunnel-contact", "撤退", "近战"))
    assert len({tuple(r["commands"]) for r in trials}) == 8
    assert len({r["gear"] for r in trials}) == 7


def test_snapshot_is_not_a_live_link(tmp_path):
    src = tmp_path / "source"
    src.mkdir()
    (src / "level.dat").write_text("old")
    (src / "session.lock").touch()
    copy = tmp_path / "copy"
    snapshot(src, copy)
    (copy / "level.dat").write_text("changed")
    assert (src / "level.dat").read_text() == "old"
    assert not (copy / "session.lock").exists()
    with pytest.raises(ValueError):
        snapshot(src, src / "bad")
    (src / "link").symlink_to(copy)
    with pytest.raises(ValueError):
        snapshot(src, tmp_path / "unsafe")


def test_evidence_includes_opportunity_and_excludes_respawn(tmp_path: Path):
    save(tmp_path / "case.json", compile_case("water", 4, "classic"))
    save(tmp_path / "state.json", {"login": 10})
    events = [
        {
            "event": "decision_request",
            "request_id": 3,
            "payload": {
                "questions": {"act": {"criteria": {"continue": "", "fight": ""}}}
            },
        },
        {"event": "decision_response", "request_id": 3, "choice": "continue"},
        {"event": "reflex_death"},
        {"event": "model_tool_call", "tool": "wait"},
    ]
    (tmp_path / "session").mkdir()
    (tmp_path / "session/trace.jsonl").write_text(
        "".join(json.dumps({**r, "ts": 10 + i}) + "\n" for i, r in enumerate(events))
    )
    (tmp_path / "samples.jsonl").write_text('{"ts":14,"facts":["respawn"]}\n')
    record(
        Namespace(
            trial=tmp_path,
            reviewer="a",
            judgment="<script>",
            evidence="1",
            action="无需修改",
        )
    )
    t = observe(tmp_path)
    assert len(t["events"]) == 2 and not t["samples"]
    assert "fight" in t["events"][0][-1] and "wait" not in t["metrics"]
    html = render([t])
    assert "<script>" not in html and "无需修改" in html


def test_stop_even_if_final_flush_times_out(monkeypatch, tmp_path):
    from tools.arena.training import live

    calls = []

    def send(_r, *commands):
        calls.append(commands)
        if "/save-all flush" in commands:
            raise TimeoutError

    monkeypatch.setattr(live, "command", send)
    process = Namespace(poll=lambda: None, wait=lambda _seconds: 0)
    live.end({"dir": tmp_path, "process": process})
    assert calls[-1] == ("/stop",)


def test_placement_log_uses_pre_click_position_and_first_life(tmp_path):
    from tools.arena.training.review import placement_log

    p = tmp_path / "client.log"
    event = {
        "sampled_at_ms": 10500,
        "position": [2, 0, 0],
        "action_kind": "placeBlock",
        "reason": "placed_server_confirmed",
        "block_contact": {
            "body_position": [1.1, 0, 0],
            "clicked": [0, -1, 0],
            "face": "east",
            "after": {"pos": [1, -1, 0]},
        },
    }
    p.write_text(
        "MINEBOT_BODY strictPlacement=true\n"
        + "MINEBOT_PHASE_A terminal "
        + json.dumps(event)
        + "\n"
    )
    assert placement_log(p, 10, 11) == (
        "true",
        [[0.5, [1.1, 0, 0], [0, -1, 0], "east", [1, -1, 0], "placed_server_confirmed"]],
    )
    assert placement_log(p, 10, 10.2) == ("true", [])


def test_release_requires_runtime_and_ignores_partial_trace(tmp_path, monkeypatch):
    from tools.arena.training import live
    trace = tmp_path / "trace.jsonl"
    trace.write_text('{"event":"provider_manifest"}\n{"event":"interactive_')
    def finish(_):
        with trace.open("a") as stream:
            stream.write('ready","ts":11}\n')
    monkeypatch.setattr(live.time, "sleep", finish)
    assert live.await_runtime(trace, timeout=1) == 11
    with pytest.raises(TimeoutError):
        live.await_runtime(tmp_path / "absent", timeout=0)


def test_arena_release_waits_for_its_goal_to_be_admitted(tmp_path, monkeypatch):
    from tools.arena.training import live
    trace = tmp_path / "trace.jsonl"
    trace.write_text('{"event":"interactive_ready","ts":11}\n'
                     '{"event":"user_message","command":"start","content":"old"}\n')
    def admit(_):
        with trace.open("a") as stream:
            stream.write('{"event":"user_message","command":"start","content":"west"}\n')
    monkeypatch.setattr(live.time, "sleep", admit)
    assert live.await_runtime(trace, timeout=1, goal="west") == 11
    assert '"west"' in trace.read_text()


def test_replay_retains_saved_subcell_position_and_validates_all_axes():
    from tools.arena.training.live import matches_spawn

    case = dict(spawn=[10, 74, 20], dimension="overworld")
    dim = 'EasyBot has the following entity data: "minecraft:overworld"'
    pos = "EasyBot has the following entity data: [10.625d, 74.0d, 20.75d]"
    saved = [10.625, 74, 20.75]
    assert matches_spawn(case, pos, dim, saved)
    assert not matches_spawn(case, pos, dim)
    assert not matches_spawn(case, pos, dim.replace("overworld", "the_nether"), saved)
    assert not matches_spawn(case, pos.replace("74.0", "73.0"), dim, saved)
    assert not matches_spawn(case, pos, dim, [10.6, 74, 20.59])
    assert not matches_spawn(dict(case, spawn=[11, 74, 20]), pos, dim, saved)
    assert matches_spawn(case, "[10.5d, 74.0d, 20.5d]", dim)
    assert not matches_spawn(case, "[20.5d, 74.0d, 10.5d]", dim)


def test_water_login_can_rise_inside_the_teleported_cell_only():
    from tools.arena.training.live import matches_spawn

    case = dict(family="water", spawn=[36, 59, 36], dimension="overworld")
    dim = '"minecraft:overworld"'
    pos = "[36.5d, 59.035d, 36.5d]"
    assert matches_spawn(case, pos, dim)
    assert not matches_spawn(case, pos, dim, [36.5, 59, 36.5])
    assert not matches_spawn(dict(case, family="build"), pos, dim)
    assert not matches_spawn(case, "[36.5d, 60.0d, 36.5d]", dim)
    assert not matches_spawn(case, "[36.5d, 58.95d, 36.5d]", dim)
    assert not matches_spawn(case, "[36.8d, 59.035d, 36.5d]", dim)


def test_nonreasoning_lanes_bound_silent_reads_without_changing_reasoning_runs(monkeypatch):
    from tools.arena.training.live import training_timeout

    monkeypatch.delenv("MINEBOT_LLM_REQUEST_TIMEOUT_S", raising=False)
    assert training_timeout("none", "none") == "30"
    assert training_timeout("none", "medium") is None
    assert training_timeout("low", "none") is None
    monkeypatch.setenv("MINEBOT_LLM_REQUEST_TIMEOUT_S", "55")
    assert training_timeout("none", "none") == "55"
