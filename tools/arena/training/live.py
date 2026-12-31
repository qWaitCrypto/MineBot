"""Isolated Fabric lanes. Run from a dedicated checkout, never a player's server."""

from __future__ import annotations

import contextlib
import fcntl
import json
import math
import os
import re
import secrets
import shlex
import shutil
import socket
import subprocess as sp
import sys
import time
from pathlib import Path
from uuid import UUID, uuid4

from tools.eval.common import offline_uuid

MB = Path(os.environ.get("TRAIN_MB") or Path.home() / "mb")
JAVA = Path(os.environ.get("TRAIN_JDK") or os.environ.get("JAVA_HOME") or "/opt/jdk-25")
TEMPLATE = Path(os.environ.get("TRAIN_SERVER") or MB / "server").resolve()
CLIENT = Path(os.environ.get("TRAIN_CLIENT") or MB / "pkg/client")
DECISION = os.environ.get("MINEBOT_DECISION_MODEL", "")
BOT = os.environ.get("TRAIN_BOT", "EasyBot")
if not re.fullmatch(r"[a-zA-Z0-9_]{1,16}", BOT):
    raise ValueError("Expected a Minecraft username in TRAIN_BOT")
PLAYER = offline_uuid(BOT) + ".dat"


def save(path, value):
    tmp = path.with_suffix(".partial")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    tmp.replace(path)


def player(case, world, template):
    import nbtlib as n

    file = world / "players/data" / PLAYER
    file.parent.mkdir(parents=True, exist_ok=True)
    if case["gear"] == "saved":
        if not file.is_file():
            raise ValueError("saved player missing")
        return
    t = n.load(template)
    data = n.File({k: t[k] for k in ("DataVersion", "UUID", "abilities")}, gzipped=True)
    if UUID(bytes=t["UUID"].astype(">i4").tobytes()) != UUID(PLAYER[:-4]):
        raise ValueError("Player template UUID must match the offline TRAIN_BOT")
    x, y, z = case["spawn"]
    data.update(
        Dimension=n.String("minecraft:" + case["dimension"]),
        Health=n.Float(20),
        Air=n.Short(300),
        Pos=n.List[n.Double]([x + 0.5, y, z + 0.5]),
        Rotation=n.List[n.Float]([-90 + 90 * case["rotation"], 0]),
        playerGameType=n.Int(0),
        foodLevel=n.Int(case["food"]),
        foodSaturationLevel=n.Float(2),
        Inventory=n.List[n.Compound]([]),
        equipment=n.Compound(),
    )

    def stack(text):
        name, *qty = text.split()
        item = n.Compound(
            id=n.String("minecraft:" + name), count=n.Int(int(qty[0]) if qty else 1)
        )
        if name in ("water_breathing", "fire_resistance"):
            item["id"] = n.String("minecraft:potion")
            item["components"] = n.Compound(
                {
                    "minecraft:potion_contents": n.Compound(
                        potion=n.String("minecraft:long_" + name)
                    )
                }
            )
        if case["gear"] == 6 and name.startswith("diamond_"):
            ench = (
                "sharpness"
                if name.endswith("sword")
                else "efficiency"
                if name.endswith("pickaxe")
                else "protection"
            )
            item["components"] = n.Compound(
                {"minecraft:enchantments": n.Compound({"minecraft:" + ench: n.Int(3)})}
            )
        return item

    if len(case["kit"]) > 36:
        raise ValueError("inventory overfilled")
    for slot, text in enumerate(case["kit"]):
        item = stack(text)
        item["Slot"] = n.Byte(slot)
        data["Inventory"].append(item)
    for slot, text in case["equipment"].items():
        data["equipment"][slot] = stack(text)
    data.save(file)


def command(r, *commands):
    dim = r["case"]["dimension"]
    args = [
        c[1:] if c.startswith("/") else f"execute in minecraft:{dim} run {c}"
        for c in commands
    ]
    from minebot.game.rcon import RconClient, RconConfig

    config = RconConfig(port=26810 + r["lane"], password=r["rcon_password"], timeout_s=45)
    replies = []
    with RconClient(config) as client, (r["dir"] / "commands.log").open("a") as log:
        for arg in args:
            reply = client.request_once(arg)
            print(f"{arg} -> {reply}", file=log)
            replies.append(reply)
    return replies


def checked(r, *commands):
    replies = command(r, *commands)
    for cmd, out in zip(commands, replies):
        if re.search(
            "unknown or incomplete|incorrect argument|expected |not loaded|outside of the world|invalid |too many blocks|cannot place|failed to summon|<--",
            out,
            re.IGNORECASE,
        ):
            raise RuntimeError(f"{cmd}: {out}")
    return replies


def snapshot(src, dest):

    if (
        src.resolve() in dest.resolve().parents
        or not (src / "level.dat").is_file()
        or src.is_symlink()
        or any(p.is_symlink() for p in src.rglob("*"))
    ):
        raise ValueError("Expected a standalone world")
    with (
        src / "session.lock" if (src / "session.lock").exists() else src / "level.dat"
    ).open("rb") as lock:
        # Minecraft uses an fcntl FileLock. Keep it out for the whole copy.
        fcntl.lockf(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        shutil.copytree(src, dest, ignore=shutil.ignore_patterns("session.lock"))


def setup(r, history):
    d, c, lane = r["dir"], r["case"], r["lane"]
    server = d / "server"
    server.mkdir()
    world = server / "world"
    if history:
        snapshot(history, world)
    if "spawn" in c and not r["replay"]:
        player(c, world, r["template"])
    for name in ("libraries", "versions", "server.jar", "fabric-server-launch.jar"):
        (server / name).symlink_to(TEMPLATE / name)
    for name in ("eula.txt", "fabric-server-launcher.properties"):
        shutil.copy(TEMPLATE / name, server)
    for name in ("mods", ".fabric"):
        shutil.copytree(
            TEMPLATE / name,
            server / name,
            ignore=shutil.ignore_patterns("ServerReplay*", "minebot-body-*.jar"),
        )
    props = dict(
        row.split("=", 1)
        for row in (TEMPLATE / "server.properties").read_text().splitlines()
        if "=" in row and not row.startswith("#")
    )
    r["rcon_password"] = secrets.token_hex(16)
    props.update(
        {
            "level-name": "world",
            "level-seed": str(c["seed"]),
            "server-ip": "127.0.0.1",
            "server-port": str(26710 + lane),
            "rcon.port": str(26810 + lane),
            "rcon.password": r["rcon_password"],
            "enable-rcon": "true",
            "difficulty": "normal",
            "pause-when-empty-seconds": "-1",
            "spawn-protection": "0",
            "gamemode": "survival",
        }
    )
    (server / "server.properties").write_text(
        "".join(f"{k}={v}\n" for k, v in props.items())
    )
    (server / "server.properties").chmod(0o600)
    r["process"] = sp.Popen(
        [
            str(JAVA / "bin/java"),
            "-Xmx3G",
            f"-Dminebot.bridge.port={26910 + lane}",
            "-jar",
            "fabric-server-launch.jar",
            "nogui",
        ],
        cwd=server,
        stdin=sp.DEVNULL,
        stdout=(d / "server.log").open("w"),
        stderr=sp.STDOUT,
    )
    for _ in range(180):
        if r["process"].poll() is not None:
            raise RuntimeError("server exited")
        if "Done (" in (d / "server.log").read_text(errors="replace"):
            break
        time.sleep(1)
    else:
        raise TimeoutError("server start")
    if not r["replay"]:
        checked(
            r,
            "/difficulty normal",
            "/time set " + ("night" if c["night"] else "noon"),
            "/weather clear",
        )
    if c["source"] == "natural" and not r["replay"]:
        from .natural import place

        place(r)
        player(c, world, r["template"])
    x, y, z = c["spawn"]
    checked(r, f"forceload add {x - 12} {z - 12} {x + 12} {z + 12}")
    if c["commands"] and c["commands"][0].startswith("forceload"):
        checked(r, c["commands"][0])
    for _ in range(60):
        if "passed" in command(r, f"execute if loaded {x} {y} {z}")[0].lower():
            break
        time.sleep(0.2)
    time.sleep(1)
    for i in range(0, 0 if r["replay"] else len(c["commands"]), 32):
        checked(r, *c["commands"][i : i + 32])
    extra = []
    if c["source"] == "incident":
        extra.append(
            f"execute positioned {x - 16} {y} {z} if entity @e[type=magma_cube,distance=..30]"
        )
    init = command(
        r,
        "/seed",
        "/difficulty",
        f"execute if block {x} {y} {z} #minecraft:air",
        f"execute if block {x} {y + 1} {z} "
        + ("water" if c["family"] == "water" else "#minecraft:air"),
        *extra,
        *[f"execute if block {pos} {block}" for pos, block in c["checks"]],
    )
    save(d / "initial.json", init)
    if str(c["seed"]) not in re.findall(r"-?\d+", init[0]) or "normal" not in init[1].lower():
        raise RuntimeError(f"seed/difficulty mismatch {init[:2]}")
    if any("passed" not in a.lower() for a in init[3:]):
        raise RuntimeError(f"fixture check failed {init}")
    if c["family"] != "water" and "passed" not in init[2].lower():
        # Flow around a wading player may drain while the world loads.
        # Accept water as well as air only for such a saved spawn. The
        # head clearance and exact login coordinates are still checked.
        if not r["replay"] or c.get("spawn_feet") != "water":
            raise RuntimeError(f"spawn needs inspection {init}")
        water = command(r, f"execute if block {x} {y} {z} minecraft:water")[0]
        if "passed" not in water.lower():
            raise RuntimeError(f"spawn needs inspection {init} {water}")
        save(d / "wading.json", water)
    save(d / "resolved.json", c)
    (d / "goal.txt").write_text(c["goal"])
    checked(r, "/tick freeze")
    evidence(r, "initial-")
    try:
        checked(r, "/save-all flush")
    except TimeoutError:
        # Flushing fresh region files can exceed the socket timeout.
        checked(r, "/save-all flush")
    shutil.copytree(
        world, d / "initial-world", ignore=shutil.ignore_patterns("session.lock")
    )


def matches_spawn(case, position, dimension, saved=None):
    """Match ordered coordinates, including fractional offsets in replay saves."""
    x, y, z = case["spawn"]
    expected = (x + 0.5, y, z + 0.5) if saved is None else tuple(map(float, saved))
    if tuple(map(math.floor, expected)) != (x, y, z):
        return False
    match = re.search(r"\[([^\[\]]+)\]$", position.strip())
    if not match or not dimension.strip().endswith(f'"minecraft:{case["dimension"]}"'):
        return False
    try:
        actual = [float(v.strip().removesuffix("d")) for v in match[1].split(",")]
    except ValueError:
        return False
    if len(actual) != 3:
        return False
    # The water login pad teleports to the bottom of the target water cell.
    # The client may already be floating when the server samples its position.
    if case.get("family") == "water" and saved is None:
        return abs(actual[0] - expected[0]) < 1e-6 and abs(actual[2] - expected[2]) < 1e-6 and y <= actual[1] < y + 1
    return all(abs(a - b) < 1e-6 for a, b in zip(actual, expected))


def training_timeout(short, deep):
    # The SDK already retries stalled reads. Keep the normal provider budget
    # for reasoning runs and honor explicit experiment overrides.
    if short == deep == "none":
        return os.environ.get("MINEBOT_LLM_REQUEST_TIMEOUT_S") or "30"
    return None


def launch(r):
    d, c, lane = r["dir"], r["case"], r["lane"]
    root = Path.cwd()
    if not (root / "BASE").exists():
        raise RuntimeError("dedicated lane required")
    provider = Path(os.environ.get("TRAIN_PROVIDER") or MB / "provider.env").resolve()
    model = re.findall(r"^MINEBOT_LLM_MODEL=(.+)$", provider.read_text(), re.MULTILINE)
    if len(model) != 1 or not re.fullmatch(r"[A-Za-z0-9_./:-]+", model[0]):
        raise ValueError("Expected one MINEBOT_LLM_MODEL entry in the provider file")
    if os.environ.get("TRAIN_MODEL", model[0]) != model[0]:
        raise ValueError("TRAIN_MODEL does not match the provider file")
    (d / "model.txt").write_text(model[0])
    game = d / "client-run"
    (game / "baritone").mkdir(parents=True)
    shutil.copy(CLIENT / "options.txt", game)
    (game / "baritone/settings.txt").write_text(
        "allowInventory true\nrandomLooking113 2.0\nblockReachDistance 4.5\nrandomLooking 0.01\n"
    )
    link = root / "minecraft/client/body/run"
    if link.is_symlink() and link.resolve().parent.parent == d.parent:
        link.unlink()
    link.symlink_to(game)
    r["link"] = link
    client = d / "client.sh"
    client.write_text(f"""set -eu
export MINEBOT_STRICT_PLACEMENT={str(r["strict"]).lower()}
export DISPLAY={shlex.quote(os.environ.get("TRAIN_DISPLAY", ":99"))} LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=llvmpipe
export JAVA_HOME={shlex.quote(str(JAVA))}
export PATH="$JAVA_HOME/bin:$PATH"
unset WAYLAND_DISPLAY
cd {shlex.quote(str(root / "minecraft"))}
exec bash gradlew --offline :client:body:runClient -x :client:body:buildPatchedBaritone --console=plain
""")
    env = {
        "DECISION_URL": os.environ.get(
            "TRAIN_DECISION", os.environ.get("MINEBOT_DECISION_URL", "http://127.0.0.1:10004/v1/systemone")
        ),
        "AGENT_STATE_DB": d / "state.sqlite3",
        "LIFE_DIR": d / "life",
        "CLIENT_LAUNCH": "bash " + shlex.quote(str(client)),
        "REAL_WORLD_ID": r["name"],
        "CAPTURE_MODEL_INPUT": d / "model-inputs.jsonl",
        "AGENT_EFFORT_ROUTING": 1,
        "AGENT_EFFORT_SHORT": r["short_effort"],
        "AGENT_EFFORT_DEEP": r["deep_effort"],
        "LLM_COMPACT_THRESHOLD": 192000,
        "REAL_NATURAL_REGION": "-10000,-64,-10000,10000,320,10000",
    }
    if DECISION:
        env["DECISION_MODEL"] = DECISION
    if r.get("read_timeout_s"):
        env["LLM_REQUEST_TIMEOUT_S"] = r["read_timeout_s"]
    env = {"MINEBOT_" + k: str(v) for k, v in env.items()}
    env.update(
        XDG_CONFIG_HOME=str(d / "cfg"), TERM="xterm-256color", PYTHONPATH=str(root)
    )
    cli = [
        sys.executable,
        "-m",
        "minebot.shell.app",
        c["goal"],
        "--env-file",
        str(provider),
        "--server",
        f"127.0.0.1:{26710 + lane}",
        "--bot",
        BOT,
        "--port",
        str(8950 + lane),
        "--run-dir",
        str(d / "session"),
    ]
    script = d / "agent.sh"
    script.write_text(
        f"cd {shlex.quote(str(root))}\nexec "
        + shlex.join(["env", *(f"{k}={v}" for k, v in env.items()), *cli])
        + "\n"
    )
    sp.run(
        [
            "tmux",
            "new-session",
            "-d",
            "-s",
            r["name"],
            "-x",
            "200",
            "-y",
            "50",
            "bash",
            str(script),
        ],
        check=True,
    )
    r["started"] = True
    for _ in range(170):
        if f"{BOT} joined" in (d / "server.log").read_text(errors="replace"):
            break
        time.sleep(1)
    else:
        raise TimeoutError("login")
    # Client readiness requires onGround. A dry login pad is removed before the
    # first Agent request. It never changes the saved fixture or the escape route.
    if c["family"] == "water":
        x, y, z = c["spawn"]
        if "passed" not in command(r, f"execute if block {x} 240 {z} air")[0].lower():
            raise RuntimeError("login pad obstructed")
        checked(
            r, f"setblock {x} 240 {z} barrier", f"tp {BOT} {x + 0.5} 241 {z + 0.5}"
        )
    log = d / "session/client.log"
    for _ in range(800):
        if log.exists() and "MINEBOT_PHASE_A ready " in log.read_text(errors="replace"):
            break
        time.sleep(0.05)
    else:
        raise TimeoutError("client readiness")
    if c["family"] == "water":
        checked(
            r,
            f"tp {BOT} {x + 0.5} {y} {z + 0.5} {-90 + 90 * c['rotation']} 0",
            f"setblock {x} 240 {z} air",
        )
    first = command(
        r,
        f"data get entity {BOT} Pos",
        f"data get entity {BOT} Inventory",
        f"data get entity {BOT} equipment",
        f"data get entity {BOT} Dimension",
        f"data get entity {BOT} Health",
        f"data get entity {BOT} foodLevel",
    )
    save(d / "login.json", first)
    saved = None
    if r["replay"] and c["family"] != "water":
        import nbtlib

        saved = nbtlib.load(d / "initial-world/players/data" / PLAYER)["Pos"]
    if not matches_spawn(c, first[0], first[3], saved):
        raise ValueError(
            f"Start position or dimension mismatch: {first[0]}, {first[3]}"
        )
    # The IPC socket precedes the protection loop by several seconds. Do
    # not let hostile mobs attack while the Agent runtime is still loading.
    r["interactive_ready"] = await_runtime(d / "session/trace.jsonl", goal=c["goal"])
    checked(r, "/tick unfreeze")
    checked(r, "forceload remove all")


def await_runtime(trace, timeout=60, *, goal=None):
    ready = None
    admitted = goal is None
    deadline = time.monotonic() + timeout
    offset = 0
    while time.monotonic() < deadline:
        if trace.exists():
            with trace.open("rb") as stream:
                stream.seek(offset)
                for line in stream:
                    if not line.endswith(b"\n"):
                        break
                    offset += len(line)
                    row = json.loads(line)
                    if row.get("event") == "interactive_ready":
                        ready = row["ts"]
                    elif (row.get("event") == "user_message" and row.get("command") in ("start", "replace_goal")
                          and row.get("content") == goal):
                        admitted = True
                    if ready is not None and admitted:
                        return ready
        time.sleep(.05)
    if ready is not None:
        raise TimeoutError("Agent ready but trial goal not admitted before release")
    raise TimeoutError("Agent runtime did not reach interactive_ready before release")


def sample(r):
    c = r["case"]
    out = command(
        r,
        f"data get entity {BOT} Pos",
        f"data get entity {BOT} Dimension",
        f"data get entity {BOT} Health",
        f"data get entity {BOT} foodLevel",
        f"data get entity {BOT} Inventory",
        *c["probes"],
    )
    with (r["dir"] / "samples.jsonl").open("a") as f:
        print(json.dumps({"ts": time.time(), "facts": out}), file=f)
    return out


def evidence(r, prefix=""):
    c = r["case"]
    positions = list(c["blueprint"])
    checks = [f"execute if block {pos} {c['blueprint'][pos]}" for pos in positions]
    # Unknown or unloaded checks remain unknown, never substitute a zero.
    results = []
    for i in range(0, len(checks), 40):
        results.extend(command(r, *checks[i : i + 40]))
    if positions:
        save(r["dir"] / (prefix + "structure.json"), dict(zip(positions, results)))
    if c["probes"]:
        save(r["dir"] / (prefix + "containers.json"), command(r, *c["probes"]))


def end(r):
    d = r["dir"]
    if r.get("started"):
        from minebot.shell.control import ControlClient, ControlError

        control = ControlClient(d / "session")
        try:
            control.connect()
            control.request("stop")
        except (ControlError, OSError):
            sp.run(
                ["tmux", "send-keys", "-t", "=" + r["name"] + ":", "C-c", "C-c"],
                check=False,
            )
        finally:
            control.close()
        for _ in range(75):
            if not (d / "session/control.sock").exists():
                break
            time.sleep(1)
        sp.run(
            ["tmux", "kill-session", "-t", "=" + r["name"]],
            stderr=sp.DEVNULL,
            check=False,
        )
    if (
        r.get("link")
        and r["link"].is_symlink()
        and r["link"].resolve() == d / "client-run"
    ):
        r["link"].unlink()
    proc = r.get("process")
    if proc and proc.poll() is None:
        with contextlib.suppress(Exception):
            command(r, "/tick unfreeze", "/save-all flush")
        # A slow flush can close RCON before stop. Always send it independently.
        with contextlib.suppress(Exception):
            command(r, "/stop")
        try:
            proc.wait(120)
        except sp.TimeoutExpired:
            proc.terminate()
            proc.wait(20)


def trial(
    case, directory, lane, template, seconds, history=None, stage=False, replay=False
):
    from minebot.app.effort_routing import levels_from

    levels = levels_from()
    d = directory.resolve()
    d.mkdir(mode=0o700, parents=True, exist_ok=False)
    r = {
        "replay": replay,
        "short_effort": levels.short,
        "deep_effort": levels.deep,
        "read_timeout_s": training_timeout(levels.short, levels.deep),
        "strict": os.environ.get("MINEBOT_STRICT_PLACEMENT", "true").lower() != "false",
        "dir": d,
        "case": case,
        "lane": lane,
        "template": template,
        "name": "training-" + uuid4().hex[:12],
    }
    save(d / "case.json", case)
    state = {
        "replay": replay,
        "strict": r["strict"],
        "short_effort": r["short_effort"],
        "deep_effort": r["deep_effort"],
        "read_timeout_s": r["read_timeout_s"],
        "name": r["name"],
        "start": time.time(),
        "base": Path("BASE").read_text().strip(),
        "lane": lane,
        "limit": seconds,
        "decision": DECISION,
        "bot": BOT,
    }
    if replay:
        original = history.resolve().parent
        prior = json.loads((original / "state.json").read_text())
        if prior.get("bot", "EasyBot") != BOT:
            raise ValueError("Replay requires the same TRAIN_BOT")
        state["origin"] = prior.get(
            "origin", original.parent.name + "/" + original.name
        )
    save(d / "state.json", state)
    try:
        for port in (26710 + lane, 26810 + lane, 26910 + lane, 8950 + lane):
            with socket.socket() as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind(("127.0.0.1", port))
        setup(r, history)
        state["status"] = "staged"
        save(d / "state.json", state)
        if not stage:
            launch(r)
            state.update(status="observing", login=time.time(), interactive_ready=r["interactive_ready"])
            save(d / "state.json", state)
            offset = 0
            while True:
                facts = sample(r)
                trace = d / "session/trace.jsonl"
                if trace.exists():
                    with trace.open("rb") as stream:
                        stream.seek(offset)
                        for line in stream:
                            if not line.endswith(b"\n"):
                                break
                            offset += len(line)
                            event = json.loads(line).get("event")
                            if event == "reflex_death":
                                state["status"] = "death"
                                break
                    if state["status"] == "death":
                        break
                if time.time() - state["login"] >= seconds:
                    state["status"] = "timebox"
                    break
                if (
                    any(" 0.0f" in a for a in facts[2:3])
                    or f"{BOT} left the game" in (d / "server.log").read_text()
                ):
                    state["status"] = "death_or_disconnect"
                    break
                if (d / "STOP").exists():
                    state["status"] = "manual"
                    break
                time.sleep(5)
            evidence(r)
    except Exception as exc:
        state.update(status="invalid", error=repr(exc))
        raise
    finally:
        try:
            end(r)
        finally:
            state["ended"] = time.time()
            save(d / "state.json", state)
