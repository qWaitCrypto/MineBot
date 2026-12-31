"""Select a verified start in native terrain. Discard absent habitats as fixture failures."""

import re
import time

from .live import checked, command


def locate(r, name):
    (answer,) = checked(r, "locate biome minecraft:" + name)
    match = re.search(r"\[(-?\d+),\s*(-?\d+|~),\s*(-?\d+)\]", answer)
    if not match:
        raise ValueError(answer)
    x, y, z = match.groups()
    return int(x), int(y) if y != "~" else 64, int(z)


def load(r, x, z):
    checked(r, f"forceload add {x - 16} {z - 16} {x + 16} {z + 16}")
    for _ in range(60):
        if "passed" in command(r, f"execute if loaded {x} 64 {z}")[0].lower():
            return
        time.sleep(0.5)
    raise TimeoutError("natural chunks unavailable")


def stand(r, x, z, heights, biome=None):
    load(r, x, z)
    # Deliberately conservative whitelist for the spawn cell only.
    floors = (
        (
            "netherrack",
            "soul_sand",
            "soul_soil",
            "basalt",
            "blackstone",
            "crimson_nylium",
            "warped_nylium",
        )
        if biome
        else (
            "deepslate",
            "stone",
            "tuff",
            "granite",
            "andesite",
            "diorite",
            "grass_block",
            "dirt",
            "sand",
            "gravel",
            "snow_block",
        )
    )
    heights = list(heights)
    for dx, dz in [(0, 0), (3, 1), (-4, 3), (7, -5), (-9, -6), (12, 0)]:
        pos = [(x + dx, y, z + dz) for y in heights]
        for i in range(0, len(pos), 42):
            group = pos[i : i + 42]
            candidates = command(
                r,
                *[
                    f"execute positioned {a} {b} {c} if block ~ ~ ~ #minecraft:air if block ~ ~1 ~ #minecraft:air unless block ~ ~-1 ~ #minecraft:air"
                    for a, b, c in group
                ],
            )
            for p, reply in zip(group, candidates):
                if "passed" not in reply.lower():
                    continue
                test = f"execute positioned {p[0]} {p[1]} {p[2]} "
                if biome:
                    test += f"if biome ~ ~ ~ {biome} "
                if any(
                    "passed" in v.lower()
                    for v in command(
                        r, *(test + "if block ~ ~-1 ~ " + s for s in floors)
                    )
                ):
                    return list(p)
    raise ValueError("No verified spawn in requested habitat")


def place(r):
    c = r["case"]
    family = c["family"]
    x, y, z = 128, 64, 128
    if family == "nether":
        x, y, z = locate(r, c["biome"])
        c["spawn"] = stand(
            r, x, z, sorted(range(32, 117), key=lambda h: abs(h - y)), c["biome"]
        )
    elif family == "water":
        x, y, z = locate(r, "ocean")
        load(r, x, z)
        c["spawn"] = [x, 59, z]
        c["checks"] += [[f"{x} {h} {z}", "water"] for h in (59, 60, 61)]
    elif family == "mine":
        c["spawn"] = stand(r, x, z, range(-52, 25))
    else:
        if family in ("haul", "build"):
            x, _, z = locate(r, "plains")
        c["spawn"] = stand(r, x, z, range(155, 61, -1))
        if family == "haul":
            a, _b, h = c["spawn"]
            dest = stand(r, a + 64, h + 32, range(155, 61, -1))
            c["goal"] = c["goal"].replace("{destination}", str(tuple(dest)))
            start = stand(r, a + 3, h + 3, range(155, 61, -1))
            if start == c["spawn"]:
                raise ValueError("chest overlaps player")
            for point in [start, dest]:
                pos = " ".join(map(str, point))
                c["commands"].append(f"setblock {pos} chest")
                c["checks"].append([pos, "chest"])
                c["probes"].append(f"data get block {pos} Items")
            c["goal"] = c["goal"].replace("出发点箱子", f"{tuple(start)}箱子")
            c["commands"] += [
                f"item replace block {' '.join(map(str, start))} container.{i} with copper_ingot 64"
                for i in range(6)
            ]
