"""Exercise Decision and native combat on a disposable server with a console FIFO.

Run with python -m tools.arena.combat_handoff FIFO PORT --disposable.
Requires a flat stone platform at y=200 and EasyBot in the overworld near 0 201 0.
Replaces inventory, health, terrain and mobs. Never use on a survival save.
"""
import argparse
import asyncio
import math
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from minebot.app.body_capability_tools import _move_away_tool
from minebot.app.body_loop import BodyLoop
from minebot.app.body_encounter import EncounterController
from minebot.app.decision_client import DecisionClient
from minebot.app import reflex_question as rq
from minebot.body.navigation import NavigationTransactions
from minebot.game.real_client_body import RealClientBody
from minebot.game.real_client_ipc import RealClientIpc


async def exercise(console, port):
    def command(*lines):
        with console.open("w") as stream:
            print(*lines, sep="\n", file=stream)

    ipc = RealClientIpc(port=port)
    body = RealClientBody("EasyBot", ipc)
    decision = DecisionClient()
    events = []

    def emit(event, **info):
        events.append(event)
        if event in {"retreat_recheck_failed", "retreat_resampled", "reflex_idle_read_unknown"}:
            print(event, info, flush=True)

    def loop_for_trial():
        return BodyLoop(SimpleNamespace(trace=SimpleNamespace(emit=emit), body=body,
            _read_lane=SimpleNamespace(run=asyncio.to_thread), decision_client=decision, direct_call_handoffs={}))

    async def until(predicate, timeout=5):
        end = asyncio.get_running_loop().time() + timeout
        while True:
            s = await asyncio.to_thread(body.get_reflex_facts)
            if predicate(s):
                return s
            if asyncio.get_running_loop().time() > end:
                raise AssertionError((s.get("position"), s.get("health"), s.get("instinct"), s.get("offhand_item")))
            await asyncio.sleep(.05)

    async def reset(*items):
        command("difficulty peaceful", "kill @e[tag=trial]", "kill @e[type=item]", "clear EasyBot",
                "effect clear EasyBot", "effect give EasyBot instant_health 1 5",
                "tp EasyBot 0.5 201 0.5 -90 0", *items)
        await asyncio.sleep(1.25)
        await until(lambda s: s["on_ground"] and s["health"] == 20 and not s.get("active_action_id"))
        command("difficulty normal", "time set midnight")

    async def choose(loop, scene, tool, action_id=None):
        e = loop.encounter_controller.current
        answer = await loop.judge("trial", SimpleNamespace(name=tool), {},
            dict(operation_id="trial", tool=tool, state="running", facts=scene, action_id=action_id), 0,
            supervision_context={"encounter_id": e.encounter_id, "is_reflex_action": True})
        print("Decision", tool, answer.choice, flush=True)
        assert answer.choice != "unknown" and not decision.unreachable
        return answer

    async def retreat(loop, start, answer, latest):
        # The live scorer may choose a different tactic. Reproduce the recorded
        # choice separately, without calling a scripted choice a model win.
        if answer.choice not in {"move_away", "retreat"}:
            print("replaying the recorded withdrawal for dispatch verification", flush=True)
            answer = rq.FrameChoice("retreat", "e", encounter_id=loop.encounter_controller.current.encounter_id)
        else:
            print("live withdrawal", flush=True)
        read = await loop._refresh_escape(answer, start, latest)
        print("exit", start.get("position"), latest.get("position"), None if read is None else read.get("position"), flush=True)
        assert read != {}, "no measured first step"
        facts = loop._revalidate(answer, start, read or latest, {"call_id": "trial"}, repriced=bool(read))
        assert facts and rq.escape_leg(facts["escape"], rq._block(facts["position"]))
        _, args = loop._default_action("move_away", {"facts": facts})
        assert args["escape_from"] == list(rq._block(facts["position"]))
        nav = _move_away_tool(NavigationTransactions(body),
            lambda: {"safe_within_s": 3., "safe_max_damage": 0., "better_by_s": 1.})
        result = await asyncio.to_thread(nav.callable, args)
        end = body.get_reflex_facts()
        print("walk", args["escape_from"], result.reason, end["position"], end["health"], flush=True)
        assert end["health"] > 0 and end["on_ground"] and end["position"][1] == 201
        assert math.dist(end["position"], facts["position"]) > 1
        assert math.dist(end["position"], args["danger_pos"]) > math.dist(facts["position"], args["danger_pos"])

    async def mixed():
        await reset("give EasyBot diamond_sword", "item replace entity EasyBot weapon.offhand with shield",
                    "item replace entity EasyBot armor.chest with diamond_chestplate")
        command('summon wither_skeleton 5.5 201 0.5 {Tags:["trial"]}',
                'summon blaze 9.5 201 2.5 {Tags:["trial"]}')
        scene = await until(lambda s: {"wither_skeleton","blaze"} <= {m["type"] for m in s["entities"]})
        loop = loop_for_trial()
        target = next(m["id"] for m in scene["entities"] if m["type"] == "wither_skeleton")
        loop.encounter_controller.start(scene, mode="fight", target=target)
        # A directed melee order while Decision observes both kinds of threat.
        owner = str(uuid4())
        act = asyncio.create_task(asyncio.to_thread(ipc.action, "engageEntity",
            dict(target_id=target, focus_target=True, sweep=False, style="fight"), action_id=owner, timeout_ms=8500))
        live = await until(lambda s: s.get("active_action_id") == owner)
        await choose(loop, live, "engage_entity", owner)
        end = await act
        print("mixed", end.reason, end.payload.get("step_ticks"), end.payload.get("health"), flush=True)
        assert end.payload.get("attacks", 0) and end.payload.get("kills", 0) and end.payload["health"] > 0

    async def shield():
        await reset()
        command("damage EasyBot 18 minecraft:generic")
        await until(lambda s: s["health"] == 2)
        await asyncio.sleep(.7)
        command("item replace entity EasyBot weapon.offhand with shield[minecraft:damage=335]")
        await until(lambda s: s.get("offhand_item") == "shield" and s["health"] == 2)
        command('summon wither_skeleton 7.5 201 0.5 {Tags:["trial"],NoAI:1b}')
        scene = await until(lambda s: (s.get("escape") or {}).get("first_step") and EncounterController._threats(s))
        target = next(m["id"] for m in scene["entities"] if m["type"] == "wither_skeleton")
        loop = loop_for_trial()
        controller = loop.encounter_controller
        controller.start(scene, mode="retreat")
        controller.request_mode("retreat", scene)
        assert controller.current.active
        owner = str(uuid4())
        act = asyncio.create_task(asyncio.to_thread(ipc.action, "raiseShield",
            dict(target_uuid=target, duration_ticks=100), action_id=owner, timeout_ms=7000))
        await until(lambda s: s.get("shield_effective"))
        command('execute at EasyBot run summon arrow ~4 ~1.2 ~ {Tags:["trial"],Motion:[-1.6d,0d,0d],damage:3.0d}')
        lost = await until(lambda s: s["offhand_item"] == "")
        assert "shield_lost" in controller.tick(lost).critical_events
        assert lost["health"] == 2
        answer = await choose(loop, lost, "raise_shield", owner)
        end = await asyncio.wait_for(act, 2)
        print("shield", end.reason, end.payload.get("hits_blocked"), flush=True)
        assert end.reason == "shield_lost"
        await retreat(loop, lost, answer, body.get_reflex_facts())

    async def displaced():
        await reset()
        command('summon wither_skeleton 6.5 201 0.5 {Tags:["trial"],NoAI:1b}',
                'summon blaze 10.5 201 0.5 {Tags:["trial"],NoAI:1b}')
        scene = await until(lambda s: (s.get("escape") or {}).get("first_step") and EncounterController._threats(s))
        loop = loop_for_trial()
        loop.encounter_controller.start(scene, mode="retreat")
        reply = asyncio.create_task(choose(loop, scene, "raise_shield"))
        await asyncio.sleep(.05)
        command("damage EasyBot 1 minecraft:mob_attack by @e[type=wither_skeleton,tag=trial,limit=1]")
        answer = await reply
        live = await until(lambda s: s["on_ground"] and rq._block(s["position"]) != rq._block(scene["position"]))
        # A movement-only sample carries the old exit.
        await retreat(loop, scene, answer, {**scene, "position":live["position"]})
        assert "retreat_resampled" in events

    try:
        initial = body.get_reflex_facts()
        x, y, z = initial["position"]
        assert abs(x) < 25 and abs(z) < 25 and y == 201 and not initial.get("active_action_id")
        assert initial["dimension"] == "minecraft:overworld" and ipc.state()["player"] == "EasyBot"
        command("gamerule minecraft:spawn_mobs false", "gamerule minecraft:natural_health_regeneration false")
        for case in (displaced, shield, mixed):
            await case()
            print("PASS", case.__name__, flush=True)
    finally:
        await decision.close()
        ipc.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fifo", type=Path)
    parser.add_argument("port", type=int)
    parser.add_argument("--disposable", action="store_true", required=True)
    args = parser.parse_args()
    assert args.fifo.is_fifo()
    asyncio.run(exercise(args.fifo, args.port))
