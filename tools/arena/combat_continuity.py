"""Real-client regression on a disposable server with a dedicated console FIFO.

Run with python -m tools.arena.combat_continuity FIFO PORT --disposable.
The server must have EasyBot in the overworld near 0 201 0 with the arena loaded.
Replaces the test inventory and platform. Use a fresh copy for each test session.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import time
from uuid import uuid4

from minebot.game.real_client_ipc import RealClientIpc


def exercise(ipc, console):
    def command(*lines):
        with console.open("w") as stream:
            print(*lines, sep="\n", file=stream)

    def until(condition, timeout=5):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            sample = ipc.state()
            if condition(sample):
                return sample
            time.sleep(.05)
        raise AssertionError((condition, sample.get("position"), sample.get("active_action_id")))

    def reset():
        command("kill @e[tag=continuity]", "fill -7 201 -7 7 214 7 air",
                "tp EasyBot 0.5 201 0.5 0 0", "clear EasyBot",
                "item replace entity EasyBot weapon.offhand with shield",
                "give EasyBot bow", "give EasyBot arrow 64", "give EasyBot cobblestone 64")
        time.sleep(1.3)
        until(lambda s: s["on_ground"] and s.get("offhand_item") == "shield"
              and not (s.get("instinct") or {}).get("active") and s["position"][1] == 201)

    def execute(name, params, *, step=None, during=None):
        owner = str(uuid4())
        with ThreadPoolExecutor(1) as worker:
            if name == "escape":
                task = worker.submit(ipc.command, "near:9:201:-7:0", action_id=owner,
                                     navigation=params, timeout_ms=7500)
            else:
                task = worker.submit(ipc.action, name, params, action_id=owner, timeout_ms=12000)
            if step or during:
                until(lambda s: s.get("active_action_id") == owner)
            if step:
                reply = ipc.control("sidestep", action_id=owner, target=step)
                assert reply["ok"], reply
            if during:
                during(owner)
            result = task.result()
        data = result.payload
        keys = ("position", "elapsed_ms", "walk_attached", "walk_end", "shots", "hits_blocked", "hits_taken",
                "shots_sent_back", "shots_redirected", "center", "displaced_from", "blocks_placed", "open_cells", "step_end", "step_sample_submit_ms",
                "step_sample_walk_ms", "step_sample_ticks", "exposure_cost", "placement_error", "cancelled_draw_ticks",
                "bites_interrupted", "health")
        print(json.dumps(dict(action=name, reason=result.reason, **{k: data[k] for k in keys if k in data})), flush=True)
        return result

    initial = ipc.state()
    assert initial.get("player") == "EasyBot" and initial.get("ready") and not initial.get("active_action_id")
    assert max(abs(initial["position"][i]) for i in (0, 2)) < 12
    command("gamerule minecraft:spawn_mobs false", "time set midnight", "fill -12 200 -12 12 200 12 stone",
            "effect give EasyBot resistance infinite 4 true", "effect give EasyBot saturation infinite 1 true")
    reset()
    command("fill 1 201 -2 5 201 2 stone",
            'summon skeleton 0.5 201 10.5 {NoAI:1b,Invulnerable:1b,Tags:["continuity"]}')
    dummy = next(m["id"] for m in until(lambda s: any(m["type"] == "skeleton" for m in s["entities"]))["entities"]
                 if m["type"] == "skeleton" and m.get("health", 0) > 0)
    result = execute("raiseShield", dict(target_uuid=dummy, duration_ticks=65), step=[2,202,0])
    assert result.completed and result.payload.get("walk_end") == "segment_finished"
    assert result.payload["position"][1] == 202

    # Off-centre diagonal approach while facing a different axis.
    command("tp EasyBot 0.2 201 0.2 0 0")
    time.sleep(.7)
    diagonal = execute("raiseShield", dict(target_uuid=dummy, duration_ticks=110), step=[2, 202, 2])
    assert diagonal.payload.get("walk_end") == "segment_finished" and diagonal.payload["position"][1] == 202

    def arrow(_):
        sample = until(lambda s: (s.get("bow_draw_ticks") or 0) >= 5)
        x, y, z = sample["position"]
        command(f'summon arrow {x} {y+1.2} {z+9} {{Motion:[0.0d,0.18d,-1.0d],Tags:["continuity"]}}')

    command("tp EasyBot 0.5 201 0.5 0 0")
    time.sleep(.7)
    dodge = execute("rangedAttack", dict(target_uuid=dummy, weapon="bow", expected_shots=1,
                                         max_range=64, timeout_ticks=100), during=arrow)
    assert 3 <= dodge.payload["cancelled_draw_ticks"] < 20
    assert dodge.reason == "arrow_released" and dodge.payload["shots"] == 1

    def incoming(_):
        time.sleep(.25)
        command('summon small_fireball 0.0 202.3 7 {Motion:[0.0d,0.0d,-0.65d],Tags:["continuity"]}')

    for hand in ("raiseShield", "rangedAttack"):
        command("tp EasyBot -0.5 201 0.5 0 0")
        time.sleep(.8)
        previous = execute("stepTo", dict(target=[3,202,0], sampled_ground=True), during=ipc.cancel)
        assert previous.reason == "cancel_requested"
        result = execute(hand, dict(target_uuid=dummy, walk_from=previous.action_id, weapon="bow",
                                    expected_shots=1, max_range=64, timeout_ticks=100, duration_ticks=90),
                         during=incoming if hand == "rangedAttack" else None)
        assert result.payload["walk_attached"]
        if hand == "raiseShield":
            assert result.payload["position"][1] == 202
        else:
            assert result.reason == "arrow_released" and result.payload["walk_end"] == "evasion"
            assert result.payload["shots"] == 1 and result.payload["elapsed_ms"] < 1000

    # Pin horizontal speed without changing the route or the action owner.
    command("tp EasyBot -0.5 201 0.5 0 0", "effect give EasyBot slowness 6 10 true")
    time.sleep(.8)
    try:
        previous = execute("stepTo", dict(target=[3, 202, 0], sampled_ground=True), during=ipc.cancel)
        stalled = execute("raiseShield", dict(target_uuid=dummy, walk_from=previous.action_id, duration_ticks=45))
        assert stalled.payload["walk_attached"] and stalled.payload["walk_end"] == "step_blocked"
        assert stalled.reason == "shield_duration_elapsed"
    finally:
        command("effect clear EasyBot slowness")

    reset()
    for x in (-4, -2, 0, 2):
        command(f'summon zombie {x} 201 9 {{NoAI:1b,Tags:["continuity"]}}')
    for _ in range(6):
        command("tp EasyBot 0.5 201 0.5")
        time.sleep(.8)
        flight = execute("escape", dict(escape=True, escape_until=dict(within_s=5, max_damage=100)), step=[-2,201,0])
        assert flight.completed and flight.payload["walk_end"] == "segment_finished"
        assert flight.payload["step_sample_ticks"] <= 3

    reset()
    # Isolate the projectile from random fires lit by the explosion.
    command("effect give EasyBot fire_resistance 10 0 true")
    command('summon ghast 0 228 44 {UUID:[I;101,102,103,104],NoAI:1b,Tags:["continuity"],Rotation:[180f,0f]}')
    def ghast(s):
        return next((m for m in s["entities"] if m["type"] == "ghast"), {})
    until(lambda s: ghast(s).get("facing_body"))
    def volley(_):
        time.sleep(.5)
        command('summon fireball 0.5 202.5 12 {Owner:[I;101,102,103,104],Motion:[0.0d,0.0d,-0.7d],Tags:["continuity"]}')
        until(lambda s: s.get("projectiles") and ghast(s).get("recent_attacker"))
    defended = execute("raiseShield", dict(duration_ticks=55), during=volley)
    assert defended.payload["hits_blocked"] and not defended.payload["hits_taken"]
    command("tp EasyBot 0.5 201 0.5", "tp @e[type=ghast,tag=continuity] 0 226 61")
    tracked = ghast(until(lambda s: ghast(s).get("dist2",0) > 65**2 and ghast(s).get("recent_attacker")))
    print(json.dumps(dict(distance=tracked["dist2"]**.5, shots=tracked["shoots"])), flush=True)
    assert tracked["shoots"]["range"] == 64 and tracked["shoots"]["tracking_range"] == 72

    reset()
    # A near pass is shooter evidence only. No direct hit or damage is forecast.
    command('summon ghast 0 226 61 {UUID:[I;101,102,103,105],NoAI:1b,Tags:["continuity"],Rotation:[180f,0f]}')
    until(lambda s: ghast(s).get("dist2", 0) > 65**2 and not ghast(s).get("recent_attacker"))
    command('summon fireball 2.3 202.5 10 {Owner:[I;101,102,103,105],Motion:[0.0d,0.0d,-0.8d],Tags:["continuity"]}')
    passed = until(lambda s: ghast(s).get("recent_attacker"))
    assert not passed.get("projectiles")
    print(json.dumps(dict(near_pass=ghast(passed)["dist2"]**.5, direct_hits=passed.get("projectiles", []))), flush=True)

    reset()
    for x in (.5, 1.5):
        command(f'summon skeleton {x} 201 10 {{equipment:{{mainhand:{{id:"minecraft:bow",count:1}}}},Tags:["continuity"]}}')
    time.sleep(.6)
    guard = execute("raiseShield", dict(duration_ticks=100))
    assert guard.payload["hits_blocked"] > 0
    assert execute("shelterInPlace", dict(action="seal")).reason == "shelter_sealed"

    def displace(_):
        time.sleep(.3)
        command("tp EasyBot -0.5 201 0.5")
    def twice(owner):
        displace(owner)
        until(lambda s: s["position"][0] < 0)
        until(lambda s: s["position"][0] > 0.3)
        time.sleep(.65)
        command("tp EasyBot -0.5 201 0.5")
        until(lambda s: s["position"][0] < 0)

    for shove in (displace, displace, twice):
        reset()
        command('summon skeleton 10.5 201 0.5 {NoAI:1b,Tags:["continuity"]}')
        time.sleep(.25)
        built = execute("shelterInPlace", dict(action="seal"), during=shove)
        assert built.reason == "shelter_sealed" and built.payload["displaced_from"]
        assert built.payload["open_cells"] == []

    def pushed_away(owner):
        displace(owner)
        until(lambda s: s["position"][0] < 0)
        command("tp EasyBot -4.5 201 0.5")

    reset()
    moved = execute("shelterInPlace", dict(action="seal"), during=pushed_away)
    assert moved.reason == "displaced" and moved.payload["open_cells"]

    # The Python tool supplies the floored raw position.
    reset()
    command("fill -5 200 -5 5 200 5 soul_sand", "tp EasyBot 0.5 201 0.5")
    until(lambda s: s["on_ground"] and s["position"][1] == 200.875)
    built = execute("shelterInPlace", dict(action="seal", center=[0, 200, 0]))
    assert built.reason == "shelter_sealed" and not built.payload["open_cells"]
    assert built.payload["center"] == [0, 201, 0] and built.payload["position"][1] == 200.875
    assert "displaced_from" not in built.payload

    command("fill -5 200 -5 5 200 5 stone")
    reset()
    command("item replace entity EasyBot weapon.offhand with air",
            'summon ghast 0.5 201 19.5 {UUID:[I;101,102,103,104],NoAI:1b,Tags:["continuity"]}')
    target = ghast(until(lambda s: ghast(s).get("id")))["id"]

    def deflect(owner):
        time.sleep(.23)
        command('summon fireball 0.5 202.5 6 {Owner:[I;101,102,103,104],Motion:[0.0d,0.0d,-0.48d],Tags:["continuity"]}')
        live = until(lambda s: (s.get("combat_progress") or {}).get("shots_redirected"))
        assert live["combat_progress"]["owner"] == owner

    returned = execute("rangedAttack", dict(target_uuid=target, weapon="bow", max_range=64,
                                            expected_shots=3, timeout_ticks=120), during=deflect)
    assert returned.payload["shots_sent_back"] == returned.payload["shots_redirected"] == 1
    assert returned.reason == "killed"

    reset()
    command('summon ghast 0.5 204 50.5 {NoAI:1b,Tags:["continuity"]}')
    target = ghast(until(lambda s: ghast(s).get("dist2", 0) >= 50**2))["id"]
    draw = dict(target_uuid=target, weapon="bow", expected_shots=1, timeout_ticks=100)
    assert execute("rangedAttack", dict(draw, max_range=24)).reason == "out_of_range"
    assert execute("rangedAttack", draw).reason == "arrow_released"

    # All four wall foundations initially require edging out.
    reset()
    command("fill -7 201 -7 7 214 7 air", "fill 0 201 0 0 205 0 cobblestone",
            "tp EasyBot 0.5 206 0.5 0 0")
    until(lambda s: s["on_ground"] and s["position"][1] == 206)
    tower = execute("shelterInPlace", dict(action="seal", center=[0, 206, 0]))
    assert tower.reason == "shelter_sealed" and tower.payload["blocks_placed"] == 14
    assert tower.payload["open_cells"] == [] and tower.payload["position"][1] == 206

    # The same lethal threat interrupts two real bites. On a separate
    # attempt exercise changing the client claim during that local dodge.
    def threat():
        until(lambda s: (s.get("eat_remaining_ticks") or 0) > 5)
        command('execute at EasyBot run summon wither_skeleton ~ ~ ~3.5 {NoAI:1b,Tags:["continuity"]}')
        return until(lambda s: (s.get("instinct") or {}).get("act") in ("leave", "back"))

    def interrupt_twice(_):
        for _ in range(2):
            threat()
            command("kill @e[tag=continuity]")
            until(lambda s: not s["instinct"].get("active"))

    def redirect(owner):
        threat()
        ipc.cancel(owner)

    reset()
    try:
        command("clear EasyBot", "give EasyBot golden_apple 3", "effect clear EasyBot",
                "attribute EasyBot minecraft:max_health base set 2")
        until(lambda s: s["health"] == 2)
        bite = dict(mode="continuous", ticks=80, item="golden_apple")
        stopped = execute("useItem", bite, during=interrupt_twice)
        assert stopped.reason == "interrupted_by_threat" and stopped.payload["bites_interrupted"] == 2
        command("tp EasyBot 0.5 201 0.5 0 0")
        time.sleep(.7)
        assert execute("useItem", bite, during=redirect).reason == "cancel_requested"
        escaped = execute("escape", dict(escape=True, escape_until=dict(within_s=5, max_damage=0)))
        assert escaped.completed and escaped.payload["health"] == 2
        x, _, z = escaped.payload["position"]
        assert (x - .5)**2 + (z - 4)**2 > 3.5**2
    finally:
        command("kill @e[tag=continuity]", "attribute EasyBot minecraft:max_health base set 20",
                "effect give EasyBot instant_health 1 5 true")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("console", type=Path)
    parser.add_argument("port", type=int)
    parser.add_argument("--disposable", action="store_true", required=True)
    args = parser.parse_args()
    if not args.console.is_fifo():
        parser.error("expected the disposable server's stdin FIFO")
    client = RealClientIpc(port=args.port)
    client.connect()
    try:
        exercise(client, args.console)
    finally:
        client.close()
