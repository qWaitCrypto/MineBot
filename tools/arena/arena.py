#!/usr/bin/env python3
"""Combat arena: stage a fight over rcon, let the live Bot handle it, judge it by the server.

usage: arena.py <results.jsonl> <scenario> [<scenario> ...] [--trials N]
Each trial: clear the arena, build the scene, equip and heal the Bot, teleport it in,
summon the mobs, then poll until every arena mob is dead, the Bot dies, or time runs out.
The server judges: damage taken (scoreboard, tenths of a heart point), kills, death.
"""
import json, os, pathlib, re, socket, struct, sys, time

from scenarios import SCENARIOS, BOT

SERVER_DIR = pathlib.Path(os.environ.get("ARENA_SERVER_DIR") or pathlib.Path.home() / "minebot-eval-server")
PROPS = dict(l.split("=", 1) for l in SERVER_DIR.joinpath("server.properties").read_text().splitlines()
             if "=" in l and not l.startswith("#"))
HURT = re.compile(r"\[minebot-hurt\] by=(\S+) via=(\S+) .*?type=(\S+) .*?t=(\d+)")


def check_disposable(run, server):
    """Require the running server to identify this specific body-only trial."""
    code = (run / "code.txt").read_text()
    marker = os.environ.get("ARENA_SERVER_MARKER", run.name)
    if ("arm body-only-normal " not in code or f"server {server} port " not in code
            or not marker or marker not in (pathlib.Path(server) / "server.properties").read_text()):
        raise ValueError("Expected a matching disposable body-only server")
    return int(code.split(" ipc ")[1].split()[0])


class Rcon:
    def __init__(self):
        self.s = socket.create_connection(("127.0.0.1", int(PROPS["rcon.port"])), timeout=90)
        self.n = 0
        self.call(PROPS["rcon.password"], kind=3)

    def call(self, body, kind=2):
        self.n += 1
        b = struct.pack("<ii", self.n, kind) + body.encode() + b"\x00\x00"
        self.s.sendall(struct.pack("<i", len(b)) + b)
        size = struct.unpack("<i", self._read(4))[0]
        return self._read(size)[8:-2].decode(errors="replace")

    def _read(self, n):
        data = b""
        while len(data) < n:
            chunk = self.s.recv(n - len(data))
            if not chunk:
                raise ConnectionError("rcon closed")
            data += chunk
        return data


class Agent:
    """Speaks to the live Agent through its session's control socket, as the panel does."""

    def __init__(self, session_dir):
        self.path = os.path.realpath(pathlib.Path(session_dir) / "control.sock")
        self.session = str(session_dir)
        self.n = 0

    def tell(self, text):
        self.n += 1
        c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        c.settimeout(10)
        try:
            c.connect(self.path)
            c.sendall(json.dumps({"id": str(self.n), "op": "send", "text": text}, ensure_ascii=False).encode() + b"\n")
            buf = b""
            try:
                while b"\n" not in buf:
                    chunk = c.recv(65536)
                    if not chunk:
                        break
                    buf += chunk
            except (TimeoutError, socket.timeout):
                # Sent; a busy Agent answers late, and nothing waits on the answer.
                print(f"agent reply timed out for message {self.n}", flush=True)
            return buf.decode(errors="replace").strip()
        finally:
            c.close()


OUTCOME = {"held": "位置和墙体都保持完好", "breach": "封闭格子或位置没有保持", "cleared": "全部清掉了", "died": "你死了", "timeout": "时间到了，没清完"}
NAMES = {"zombie": "僵尸", "skeleton": "骷髅", "creeper": "苦力怕", "spider": "蜘蛛", "blaze": "烈焰人", "end_crystal": "末影水晶",
         "wither_skeleton": "凋灵骷髅", "witch": "女巫", "phantom": "幻翼", "drowned": "溺尸", "pillager": "掠夺者",
         "vindicator": "卫道士", "cave_spider": "洞穴蜘蛛", "slime": "史莱姆", "enderman": "末影人", "magma_cube": "岩浆怪",
         "hoglin": "疣猪兽", "piglin_brute": "猪灵蛮兵", "piglin": "猪灵", "ghast": "恶魂"}


def targets(sc):
    return [m for m in sc["mobs"] if m.get("role") != "bystander"]


def split_kinds(sc):
    """Kinds whose young are born untagged when they die (slimes, magma cubes): judged by kind inside the scene."""
    return sorted({m["type"] for m in targets(sc)}) if sc.get("split") else []


def mob_summary(sc, role=None):
    counts = {}
    for m in sc["mobs"]:
        if (m.get("role") == "bystander") != (role == "bystander"):
            continue
        kind = m["type"].split(":")[-1]
        counts[kind] = counts.get(kind, 0) + 1
    return "、".join(f"{NAMES.get(k, k)} {n} 只" for k, n in counts.items())


def number(text, default=None):
    m = re.search(r"(-?\d+(?:\.\d+)?)", text or "")
    return float(m.group(1)) if m else default


def count_of(r, selector):
    out = r.call(f"execute if entity {selector}")
    m = re.search(r"count: (\d+)", out, re.I)
    return int(m.group(1)) if m else 0


def count_in(r, sc, selector):
    """Count matching entities near the scene origin, in the scene's dimension."""
    o = sc["origin"]
    out = r.call(f"execute in {sc.get('dim', 'minecraft:overworld')} positioned {o[0]} {o[1]} {o[2]} if entity {selector}")
    m = re.search(r"count: (\d+)", out, re.I)
    return int(m.group(1)) if m else 0


def left_now(r, sc):
    left = count_of(r, "@e[tag=arena]")
    reach = sc.get("reach", 28) + 12
    for kind in split_kinds(sc):
        left += count_in(r, sc, f"@e[type={kind},tag=!arena,distance=..{reach}]")
    return left


def clear_scene(r, sc):
    """Kill the scene's mobs, bystanders, young of split mobs, and what flies or lies around."""
    o = sc["origin"]
    reach = sc.get("reach", 28) + 12
    for _ in range(8):
        r.call("kill @e[tag=arena]")
        r.call("kill @e[tag=arena_by]")
        for kind in split_kinds(sc):
            r.call(inside(sc, f"kill @e[type={kind},x={o[0]},y={o[1]},z={o[2]},distance=..{reach}]"))
        if not split_kinds(sc):
            break
        time.sleep(1.3)  # a slime splits only when its death animation ends, a second after the kill
        if left_now(r, sc) == 0:
            break
    for kind in ("item", "arrow", "small_fireball", "fireball", "trident", "potion", "experience_orb"):
        r.call(inside(sc, f"kill @e[type={kind},x={o[0]},y={o[1]},z={o[2]},distance=..{reach + 24}]"))


def hurts(session, t0, t1):
    """The Body's own record of each blow in the round window: [minebot-hurt] lines of the client log."""
    by, types, n = {}, {}, 0
    if not session:
        return n, by, types
    path = pathlib.Path(session) / "client.log"
    try:
        with path.open("rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 3_000_000))
            text = f.read().decode(errors="replace")
    except OSError:
        return n, by, types
    for m in HURT.finditer(text):
        t = int(m.group(4)) / 1000.0
        if t0 - 0.5 <= t <= t1 + 1.5:
            n += 1
            who = m.group(1) if m.group(1) != "none" else m.group(3).split(":")[-1]
            by[who] = by.get(who, 0) + 1
            kind = m.group(3).split(":")[-1]
            types[kind] = types.get(kind, 0) + 1
    return n, by, types


def bot_health(r):
    return number(r.call(f"data get entity {BOT} Health"))


def setup_once(r):
    for cmd in ("gamerule spawn_mobs false", "scoreboard objectives add arena_dmg minecraft.custom:minecraft.damage_taken",
                "scoreboard objectives add arena_kills minecraft.custom:minecraft.mob_kills",
                "scoreboard objectives add arena_deaths deathCount"):
        r.call(cmd)
    # Keep every arena loaded, so a teleport never waits on chunk generation.
    seen = set()
    for sc in SCENARIOS.values():
        x, _, z = sc["origin"]
        key = (sc.get("dim", "minecraft:overworld"), x, z)
        if key in seen:
            continue
        seen.add(key)
        k = sc.get("reach", 28)
        r.call(inside(sc, f"forceload add {x-k} {z-k} {x+k} {z+k}"))
    time.sleep(20)


def inside(sc, cmd):
    """A command run in the scene's dimension."""
    return f"execute in {sc.get('dim', 'minecraft:overworld')} run {cmd}"


def stage(r, sc):
    # The rebuild turns the ground under a Body still standing in the scene to
    # lava for a moment: it came out of it alight, lost a point a second from
    # the round's first second on, and a fireball's knock on top put it in the
    # lava. Fire resistance holds from here until its flames have run out.
    r.call(f"effect give {BOT} minecraft:fire_resistance 60 0 true")
    clear_scene(r, sc)
    for cmd in sc["build"]:
        out = r.call(inside(sc, cmd))
        if any(word in out for word in ("Unknown", "Incorrect", "Expected", "not loaded", "Too many")):
            raise RuntimeError(f"build command failed: {cmd} -> {out}")
    r.call(f"time set {sc['time']}")
    r.call(f"clear {BOT}")
    r.call(f"effect clear {BOT}")
    r.call(f"effect give {BOT} minecraft:fire_resistance 60 0 true")
    for slot, item in sc["gear"].items():
        r.call(f"item replace entity {BOT} {slot} with {item}")
    for item, count in sc.get("bag", {}).items():
        r.call(f"give {BOT} {item} {count}")
    r.call(f"effect give {BOT} minecraft:instant_health 1 10 true")
    r.call(f"effect give {BOT} minecraft:saturation 2 10 true")
    sp = sc["spawn"]
    r.call(inside(sc, f"tp {BOT} {sp[0]} {sp[1]} {sp[2]} {sp[3] if len(sp) > 3 else 0} 0"))
    time.sleep(2.0 if sc.get("dim", "minecraft:overworld") == "minecraft:overworld" else 6.0)
    for _ in range(30):
        if (number(r.call(f"data get entity {BOT} Fire"), 0) or 0) <= 0:
            break
        time.sleep(0.5)
    r.call(f"effect clear {BOT} minecraft:fire_resistance")
    r.call(f"effect give {BOT} minecraft:instant_health 1 10 true")
    if sc.get("health"):
        # A low start: drain the saturation (a full food bar still heals slowly, as for a player), then take health away.
        r.call(f"effect give {BOT} minecraft:hunger 3 255 true")
        time.sleep(3.5)
        for _ in range(4):
            now = bot_health(r) or 20.0
            if now <= sc["health"] + 0.5:
                break
            r.call(f"damage {BOT} {now - sc['health']:.1f} minecraft:magic")
            time.sleep(0.7)
    for name in ("arena_dmg", "arena_kills"):
        r.call(f"scoreboard players set {BOT} {name} 0")


class SelfCheckFailed(RuntimeError):
    """The staged fight is not the one meant: the run stops rather than measure the wrong thing."""


# What a mob summoned by command must hold to fight as it does in the world. A
# summon with NBT skips the spawn's equipping, and skeletons stood unarmed for
# six rounds while their fights were counted as won.
HELD = {"skeleton": "bow", "stray": "bow", "bogged": "bow", "wither_skeleton": "stone_sword",
        "pillager": "crossbow", "vindicator": "iron_axe"}


def held_by(mob):
    """What the mob is given to hold: the scene's own choice, else what its kind fights with."""
    hand = mob.get("hand") or HELD.get(mob["type"].replace("minecraft:", ""))
    return f"minecraft:{hand}" if hand and ":" not in hand else hand


def decision_model(session):
    """The model the live Decision answered with last, read from the session trace's tail; None before any."""
    path = pathlib.Path(session) / "trace.jsonl"
    if not path.exists():
        return None
    with path.open("rb") as f:
        f.seek(0, 2)
        f.seek(max(0, f.tell() - 4_000_000))
        tail = f.read().decode(errors="replace")
    found = None
    for line in tail.splitlines():
        if '"decision_response"' in line:
            m = re.search(r'"model": "([^"]+)"', line)
            if m:
                found = m.group(1)
    return found


def self_check(r, sc, session):
    """After the mobs are out: each holds what it fights with, the difficulty is the scene's, and the
    Decision model is the one this run is for (ARENA_DECISION_MODEL). Any miss stops the run."""
    misses = []
    for i, mob in enumerate(sc["mobs"]):
        kind = mob["type"].replace("minecraft:", "")
        want = held_by(mob)
        if not want:
            continue
        one = f"@e[tag=arena_{i},limit=1]"
        # A missing entity must fail the empty-hand check too. Test the
        # requested slot, even if another piece of gear matches the name.
        match = ("unless items entity @s weapon.mainhand *" if want == "minecraft:air"
                 else f"if items entity @s weapon.mainhand {want}")
        out = r.call(inside(sc, f"execute as {one} {match} if entity @s"))
        if not re.search(r"count: 1\b", out, re.I):
            misses.append(f"{kind} #{i} expected {want} in main hand: {out[:160]}")
    want = sc.get("difficulty", "easy")
    out = r.call("difficulty")
    if want.lower() not in out.lower():
        misses.append(f"difficulty is not {want}: {out}")
    model = os.environ.get("ARENA_DECISION_MODEL")
    if model and session:
        seen = decision_model(session)
        if seen is not None and seen != model:
            misses.append(f"Decision answered as {seen}, not {model}")
    if misses:
        raise SelfCheckFailed("; ".join(misses))


def change_scene(r, sc, cmd):
    out = r.call(inside(sc, cmd))
    if any(word in out for word in ('Unknown', 'Incorrect', 'Expected', 'not loaded', 'Too many', 'Invalid', 'No blocks')):
        raise RuntimeError(f"scene change failed: {cmd} -> {out}")


def cell_intact(r, sc):
    x, y, z = sc["spawn"]
    walls = " ".join(f"if block {a} {b} {c} minecraft:cobblestone" for a, b, c in sc["hold_walls"])
    result = r.call(f"execute positioned {x} {y} {z} {walls} if entity @a[name={BOT},distance=..0.95]")
    return bool(re.search(r"count: 1\b", result, re.I))


def trial(r, sc, index, agent=None):
    stage(r, sc)
    start_health = bot_health(r)
    if agent:
        state = "装备和食物已补满" + (f"，血量只有 {start_health:.0f}" if sc.get("health") else "，血量已补满")
        others = mob_summary(sc, "bystander")
        extra = f"另外场地里还有：{others}（不算在清场目标里）。" if others else ""
        if sc.get("hold_walls"):
            agent.tell(f"新一轮（{sc['desc']}）。这轮只需要原地按住 {sc['timeout_s']} 秒，保持四面和头顶完整，别动手打怪。")
        else:
            agent.tell(f"新一轮开始了（{sc['desc']}）：{state}，场地里刚放出敌对生物：{mob_summary(sc)}。{extra}像一个熟练玩家那样清掉它们，活下来。")
    deaths0 = number(r.call(f"scoreboard players get {BOT} arena_deaths"), 0) or 0
    if sc.get("hold_walls") and not cell_intact(r, sc):
        raise SelfCheckFailed("hold trial did not start inside the sealed cell")
    summon_all(r, sc)
    self_check(r, sc, agent.session if agent else None)
    total = len(targets(sc))
    t0 = time.time()
    low = 20.0
    outcome = "timeout"
    samples = []
    pending = sorted(sc.get('changes', ()))
    changes = []
    while time.time() - t0 < sc["timeout_s"]:
        time.sleep(0.5)
        while pending and time.time() - t0 >= pending[0][0]:
            _, cmd = pending.pop(0)
            change_scene(r, sc, cmd)
            changes.append((time.time() - t0, cmd))
        hp = bot_health(r)
        left = left_now(r, sc)
        deaths = number(r.call(f"scoreboard players get {BOT} arena_deaths"), 0) or 0
        if hp is not None:
            low = min(low, hp)
        samples.append((round(time.time() - t0, 1), hp, left))
        if deaths > deaths0:
            outcome = "died"
            break
        if sc.get("hold_walls"):
            if left != total or not cell_intact(r, sc):
                outcome = "breach"
                break
        elif left == 0:
            outcome = "cleared"
            break
    else:
        if sc.get("hold_walls"):
            outcome = "held"
    damage = (number(r.call(f"scoreboard players get {BOT} arena_dmg"), 0) or 0) / 10.0
    kills = int(number(r.call(f"scoreboard players get {BOT} arena_kills"), 0) or 0)
    t1 = time.time()
    left = left_now(r, sc)
    left_types = {}
    for mob in targets(sc):
        kind = mob["type"]
        if kind not in left_types:
            left_types[kind] = count_of(r, f"@e[tag=arena,type={kind}]")
            if kind in split_kinds(sc):
                left_types[kind] += count_in(r, sc, f"@e[type={kind},tag=!arena,distance=..{sc.get('reach', 28) + 12}]")
    clear_scene(r, sc)
    hurt_count, hurt_by, hurt_types = hurts(session_of(agent), t0, t1)
    if agent:
        agent.tell(f"这一轮结束：{OUTCOME[outcome]}，掉血 {damage}，击杀 {kills}/{total}。原地休息等下一轮，别拆场地，也别走开。")
    return {
        "scenario": sc["id"], "difficulty": sc.get("difficulty", "easy"), "trial": index, "outcome": outcome, "seconds": round(time.time() - t0, 1),
        "damage_taken": damage, "lowest_health": low, "kills": kills, "mobs": total, "mobs_left": left,
        "left_types": {k.split(":")[-1]: v for k, v in left_types.items() if v},
        "start_health": start_health, "hurt_count": hurt_count, "hurt_by": hurt_by, "hurt_types": hurt_types,
        "started": t0, "samples": samples,
        **({'changes': changes} if sc.get('changes') else {}),
    }


def session_of(agent):
    return pathlib.Path(agent.path).parent if agent else None


def summon_all(r, sc):
    for i, mob in enumerate(sc["mobs"]):
        p = mob["pos"]
        nbt = mob.get("nbt", "")
        tag = "arena_by" if mob.get("role") == "bystander" else "arena"
        tags = '{PersistenceRequired:1b,Tags:["%s","arena_%d"]' % (tag, i) + ("," + nbt if nbt else "") + "}"
        out = r.call(inside(sc, f"summon {mob['type']} {p[0]} {p[1]} {p[2]} {tags}"))
        if "Summoned" not in out:
            raise RuntimeError(f"summon failed: {mob} -> {out}")
        one = f"@e[tag=arena_{i},limit=1]"
        hand = held_by(mob)
        if hand:
            r.call(f"item replace entity {one} weapon.mainhand with {hand}")
        if mob.get("angry"):
            # Angered the way a player angers one: the Bot looks it in the
            # eyes for a moment, then strikes it from afar. A blow by command
            # alone left endermen calm (n1: no attack in 4 of 5 rounds).
            for _ in range(6):
                r.call(f"execute as {BOT} at @s anchored eyes run tp @s ~ ~ ~ facing entity {one} eyes")
                time.sleep(0.2)
            out = r.call(f"damage {one} 1 minecraft:player_attack by {BOT}")
            if "Applied" not in out:
                print(f"warning: anger may have failed: {mob} -> {out}", flush=True)


def check(r, names):
    """Build every scene and summon its mobs with no Bot involved: catches bad commands before a live run."""
    for name in names:
        sc = SCENARIOS[name]
        try:
            clear_scene(r, sc)
            for cmd in sc["build"]:
                out = r.call(inside(sc, cmd))
                if any(word in out for word in ("Unknown", "Incorrect", "Expected", "not loaded", "Too many", "Invalid")):
                    raise RuntimeError(f"build: {cmd} -> {out}")
            for i, mob in enumerate(sc["mobs"]):
                p = mob["pos"]
                nbt = mob.get("nbt", "")
                tag = "arena_by" if mob.get("role") == "bystander" else "arena"
                tags = '{PersistenceRequired:1b,Tags:["%s","arena_%d"]' % (tag, i) + ("," + nbt if nbt else "") + "}"
                out = r.call(inside(sc, f"summon {mob['type']} {p[0]} {p[1]} {p[2]} {tags}"))
                if "Summoned" not in out:
                    raise RuntimeError(f"summon: {mob} -> {out}")
                if held_by(mob):
                    out = r.call(f"item replace entity @e[tag=arena_{i},limit=1] weapon.mainhand with {held_by(mob)}")
                    if "Replaced" not in out:
                        raise RuntimeError(f"hand: {mob} -> {out}")
            for _, cmd in sc.get('changes', ()):
                change_scene(r, sc, cmd)
            time.sleep(1.0)
            print(f"{name}: ok, {left_now(r, sc)} targets standing, bystanders {count_of(r, '@e[tag=arena_by]')}", flush=True)
        except Exception as e:  # report and go on to the next scene
            print(f"{name}: FAIL {e}", flush=True)
        finally:
            clear_scene(r, sc)


def main(argv):
    if argv and argv[0] == "--check":
        r = Rcon()
        setup_once(r)
        check(r, argv[1:])
        return
    difficulty = os.environ.get("ARENA_DIFFICULTY")
    if difficulty and difficulty not in ("easy", "normal", "hard"):
        raise ValueError("unknown arena difficulty")
    out = pathlib.Path(argv[0])
    names = [a for a in argv[1:] if not a.startswith("--")]
    trials = int(argv[argv.index("--trials") + 1]) if "--trials" in argv else 5
    if "--trials" in argv:
        names.remove(argv[argv.index("--trials") + 1])
    session = argv[argv.index("--session") + 1] if "--session" in argv else None
    if session:
        names.remove(session)
    agent = Agent(session) if session else None
    r = Rcon()
    setup_once(r)
    with out.open("a") as f:
        for name in names:
            sc = SCENARIOS[name]
            if difficulty:
                sc = dict(sc, difficulty=difficulty)
            for i in range(trials):
                res = trial(r, sc, i, agent)
                f.write(json.dumps(res) + "\n"); f.flush()
                print(f"{name} #{i}: {res['outcome']} damage {res['damage_taken']} low {res['lowest_health']} "
                      f"kills {res['kills']}/{res['mobs']} {res['seconds']}s", flush=True)
                time.sleep(sc.get("rest_s", 8))


if __name__ == "__main__":
    main(sys.argv[1:])
