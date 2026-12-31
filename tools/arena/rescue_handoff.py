"""Disposable kit world only. Cancel commands while survival owns movement or the shield."""
import os
import sys
import time
from pathlib import Path

from arena import Rcon, check_disposable
from minebot.game.real_client_ipc import RealClientIpc

run = Path(sys.argv[1])
ipc = RealClientIpc(port=check_disposable(run, os.environ["ARENA_SERVER_DIR"]))
ipc.connect()
r = Rcon()


def cmd(command):
    reply = r.call(command)
    if "Incorrect" in reply or "Unknown" in reply:
        raise RuntimeError((command, reply))
    return reply


def until(test, timeout=16):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        s = ipc.state()
        if test(s):
            return s
        time.sleep(.08)
    raise AssertionError((s["position"], s.get("health"), s.get("oxygen"), s.get("instinct")))


def interrupt(kind, rescue, timeout=False):
    aid = str(time.time_ns())
    params = {"target_y": 96} if kind == "digDown" else {"blocks": 4, "scaffold_blocks": ["cobblestone"]}
    start = time.monotonic()

    sent = False
    def tick(frame):
        nonlocal sent
        if not sent and not timeout and time.monotonic() - start > .32:
            sent = True
            ipc.cancel(aid)

    result = ipc.action(kind, params, action_id=aid, timeout_ms=1100 if timeout else 4000, on_progress=tick)
    a = result.payload
    b = ipc.state()
    print(kind, result.reason, a["position"], b["position"], a.get("instinct"), a.get("shield_effective"),
          b.get("shield_effective"), flush=True)
    assert result.reason == ("deadline_exceeded" if timeout else "cancel_requested")
    assert a["instinct"]["active"] == rescue
    if rescue == "avert_blow":
        for state in (a, b):
            if state["instinct"].get("act") == "shield":
                assert state["shield_effective"] or state.get("shield_raised")
        until(lambda s: s.get("shield_effective"), 1.5)


def reset():
    cmd("kill @e[tag=handoff_test]")
    cmd("clear EasyBot")
    cmd("effect give EasyBot instant_health 1 10 true")
    cmd("effect give EasyBot saturation 1 10 true")
    cmd("give EasyBot cobblestone 32")
    cmd("tp EasyBot 0.5 100 0.5 90 0")
    time.sleep(1.3)


def shield():
    cmd("gamerule natural_health_regeneration false")
    reset()
    cmd("item replace entity EasyBot weapon.offhand with shield")
    cmd("damage EasyBot 18 minecraft:generic")
    time.sleep(.7)
    cmd('summon zombie -1.4 100 0.5 {Tags:["handoff_test"],PersistenceRequired:1b}')
    until(lambda s: s.get("shield_effective") and s["instinct"].get("active") == "avert_blow", 5)
    for timeout in (False, True):
        for kind in ("digDown", "pillarUp"):
            interrupt(kind, "avert_blow", timeout)
    print("shield health", ipc.state()["health"], flush=True)
    assert ipc.state()["health"] == 2


def surface():
    reset()
    cmd("fill 5 98 -2 9 117 2 stone")
    cmd("fill 6 100 -1 8 116 1 water")
    cmd("fill 6 117 -1 8 120 1 air")
    cmd("fill 6 102 -1 8 102 1 glass")
    cmd("tp EasyBot 7.5 100 0.5")
    until(lambda s: s["oxygen"] <= 125)
    cmd("fill 6 102 -1 8 102 1 water")
    s = until(lambda s: s["instinct"].get("active") == "surface")
    interrupt("pillarUp", "surface")
    done = until(lambda s: s["position"][1] >= 115 and not s.get("head_in_liquid"), 10)
    print("surfaced", s["position"], done["position"], done["health"], flush=True)
    assert done["health"] == 20


try:
    cmd("gamerule spawn_mobs false")
    cmd("fill -5 98 -2 4 105 2 stone")
    cmd("fill -4 100 -1 3 103 1 air")
    cmd("fill -4 104 -1 3 104 1 sea_lantern")
    for case in sys.argv[2:]:
        {"surface": surface, "shield": shield}[case]()
finally:
    cmd("kill @e[tag=handoff_test]")
    cmd("tp EasyBot 0.5 100 0.5")
    ipc.close()
