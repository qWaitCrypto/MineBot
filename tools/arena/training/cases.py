"""Pure case compiler. Only goal crosses into the player's prompt."""

from __future__ import annotations

import random
from itertools import product

FAMILIES = ("water", "mine", "cast", "haul", "build", "nether")
TERRAIN = {
    "water": ["grotto", "river", "flooded", "shaft", "ravine"],
    "mine": ["wall", "lava", "hanging", "submerged"],
    "cast": ["flat", "narrow", "jagged", "deep", "cave", "cliff"],
    "haul": ["gorge", "river", "woods", "broken", "detour"],
    "build": [
        "house",
        "base",
        "slope",
        "farm",
        "bridge",
        "circuit",
        "sparse",
        "resume",
    ],
    "nether": ["open", "closed", "spawner", "lava", "sea", "hunt"],
}
BIOMES = [
    "soul_sand_valley",
    "crimson_forest",
    "warped_forest",
    "basalt_deltas",
    "nether_wastes",
]
HISTORY = {"nether": "fortress", "cast": "portal-repair"}
CLASSIC = {
    "water": "grotto",
    "mine": "lava",
    "cast": "deep",
    "haul": "broken",
    "build": "resume",
    "nether": "spawner",
}


def compile_case(family, seed, source="random", *, index=0, variant=None, gear=None, snapshot=None):
    if source not in ("classic", "random", "holdout", "natural", "history", "incident"):
        raise ValueError(source)
    if source == "history":
        snapshot = snapshot or {}
        seed = snapshot.get("seed", seed)
        saved_spawn = snapshot.get("spawn", [0, 64, 0])
        if type(seed) is not int or len(saved_spawn) != 3 or any(type(v) is not int for v in saved_spawn):
            raise ValueError("Expected an integer world seed and a three-block spawn coordinate")
    if source == "incident":
        if family != "nether":
            raise ValueError(family)
        if gear is None:
            gear = 3 if index == 0 else (index - 1) % 7
    rng = random.Random(f"{family}/{source}/{seed}/{index}")
    choose = rng.choice
    fixed = source == "classic"
    variant = variant or (CLASSIC[family] if fixed else choose(TERRAIN[family]))
    if variant not in TERRAIN[family]:
        raise ValueError(variant)
    level = (3 if fixed else rng.randrange(7)) if gear is None else gear
    if level not in range(7):
        raise ValueError(level)
    rotation, mirror = (0, 1) if fixed else (rng.randrange(4), choose([-1, 1]))
    night = False if fixed else rng.random() < 0.35
    dim = "the_nether" if family == "nether" else "overworld"
    base = 78 if dim == "the_nether" else 180
    case = {
        "family": family,
        "source": source,
        "seed": seed,
        "variant": variant,
        "gear": level,
        "dimension": dim,
        "rotation": rotation,
        "mirror": mirror,
        "night": night,
        "index": index,
        "food": 20 if fixed or level >= 3 else choose([7, 12, 20]),
        "kit": [],
        "commands": [],
        "probes": [],
        "blueprint": {},
        "equipment": {},
        "checks": [],
    }
    kit, commands = case["kit"], case["commands"]

    def point(x, y, z):
        z *= mirror
        for _ in range(rotation):
            x, z = -z, x
        return (128 + x, base + y, 128 + z)

    def xyz(*pos):
        return " ".join(map(str, point(*pos)))

    def fill(a, b, block):
        commands.append(f"fill {xyz(*a)} {xyz(*b)} {block}")

    def put(x, y, z, block):
        commands.append(f"setblock {xyz(x, y, z)} {block}")

    def check(x, y, z, block):
        case["checks"].append([xyz(x, y, z), block])

    def add(*items):
        kit.extend(items)

    def armor(material):
        case["equipment"].update(
            zip(
                ("head", "chest", "legs", "feet"),
                (
                    material + "_" + s
                    for s in ("helmet", "chestplate", "leggings", "boots")
                ),
            )
        )

    def tree(x, z):
        fill((x - 1, 4, z - 1), (x + 1, 5, z + 1), "oak_leaves[persistent=true]")
        fill((x, 1, z), (x, 4, z), "oak_log")

    spawn = (0, 1, 0)
    goal = ""
    natural = source == "natural"
    if family == "water":
        if level:
            add("wooden_pickaxe" if level == 1 else "iron_pickaxe")
        if level >= 3:
            add("dirt 16", "cooked_beef 6")
        if level >= 4:
            add("bucket")
        if level >= 5:
            case["equipment"]["head"] = "turtle_helmet"
        if level == 6:
            add("water_breathing")
    elif family == "nether":
        if level == 0:
            add("netherrack 5")
        else:
            mat = "stone" if level == 1 else "diamond" if level >= 5 else "iron"
            add(
                mat + "_sword",
                mat + "_pickaxe",
                f"cooked_beef {min(48, 2**level)}",
                "cobblestone 48",
            )
        if level >= 2:
            case["equipment"]["offhand"] = "shield"
            armor(mat)
            if level == 2:
                del case["equipment"]["head"], case["equipment"]["feet"]
        if level >= 4:
            add("bow", "arrow 48", "shield")
        if level >= 5:
            add("golden_apple 4", "arrow 64")
        if level == 6:
            add("fire_resistance", "fire_resistance")
    else:
        add(
            "wooden_pickaxe"
            if level == 0
            else "diamond_pickaxe"
            if level >= 5 and family != "cast"
            else "iron_pickaxe"
        )
        if level:
            add("cooked_beef 4" if level < 3 else "cooked_beef 20")
        if level >= 2:
            add("iron_axe", "iron_sword")
        if level >= 3:
            add("cobblestone 48")
        if level >= 4:
            armor("iron" if level < 6 else "diamond")
            case["equipment"]["offhand"] = "shield"

    if family == "mine":
        count = 3 if fixed else choose([1, 3, 5, 7])
        craft = count >= 3 and not fixed and choose([True, False])
        goal = f"取得至少{count}颗钻石，带回出发点" + (
            "，用其中三颗制作钻石镐。" if craft else "。"
        )
        if level >= 2:
            add("water_bucket", "torch 24", "oak_log 8")
    if family == "water":
        goal = "离开水域，回到露天的干燥地面，找一处适合扎营的地方。"
    if family == "cast":
        goal = "建成一座可用的下界传送门并进入下界。"
        add("flint_and_steel")
        add(*(["iron_ingot 6"] if level == 0 else ["bucket"] * min(3, level)))
        if level >= 3:
            add("water_bucket")
        if level < 2:
            add("dirt 5")
    if family == "nether":
        goal = "取得至少六根烈焰棒，活着返回出发点。"

    if source == "incident":
        # The tunnel starts east of a side passage. The goal names only the work.
        front = -2 * (index % 4)
        side = 1 if index % 2 else -1
        width = 1 + (index // 2) % 2
        z = side * (3 + index % 3)
        case.update(
            reference="tunnel-contact",
            variant="tunnel",
            spawn=[16, 64, 0],
            rotation=2,
            mirror=side,
            night=False,
        )
        commands.extend(
            [
                "forceload add -48 -32 47 31",
                "fill -43 59 -16 31 69 16 netherrack",
                f"fill {front} 64 {-width} 27 66 {width} air",
                f"fill {front - 6} 64 {z + side * 3} {front + 8} 68 {side * width} air",
                f"summon magma_cube {front - 1.5} 64 {z + 0.5} {{Size:1,PersistenceRequired:1b}}",
            ]
        )
        case["checks"] += [
            [f"{front - 1} 64 0", "netherrack"],
            ["-25 64 0", "netherrack"],
            ["16 63 0", "netherrack"],
        ]
        case["probes"] = [
            f"execute if block {x} {y} {cross} air"
            for x in (front - 1, -9, -17, -25)
            for cross in (-1, 0, 1)
            for y in (64, 65)
        ]
        case["probes"].append(
            "execute positioned 0 64 0 run data get entity @e[type=magma_cube,distance=..48,sort=nearest,limit=1] Pos"
        )
        return finish(case, "沿 Y=64、Z=0 向西将隧道推进到 X=-25，寻找下界要塞线索。")

    if source == "history":
        case.update(
            history=HISTORY[family],
            variant=HISTORY[family],
            spawn=list(saved_spawn),
            rotation=0,
            mirror=1,
        )
        x, y, z = saved_spawn
        if family == "nether":
            goal = f"取得至少六根烈焰棒，活着撤回东侧通道 ({x + 17},{y},{z}) 附近。"
            if gear is None:
                case.update(gear="saved", equipment={}, kit=[])
        else:
            # Local coordinates relative to the saved spawn. Only modify the clone.
            def portal(dx, dy):
                return f"{x + dx} {y + dy} {z - 3}"

            case["variant"] = "pool-repair"
            case["commands"] += [
                f"fill {portal(-1, 1)} {portal(0, 3)} air replace nether_portal",
                f"setblock {portal(-2, 3)} air",
                f"setblock {portal(-1, 4)} air",
            ]
            case["checks"] += [
                [portal(-2, 3), "air"],
                [portal(-1, 4), "air"],
                [portal(-1, 1), "air"],
                [portal(0, 4), "obsidian"],
            ]
            if gear is None:
                case.update(
                    gear=3,
                    kit=[
                        "iron_pickaxe",
                        "bucket",
                        "bucket",
                        "water_bucket",
                        "flint_and_steel",
                        "dirt 24",
                        "cooked_beef 8",
                    ],
                    equipment={},
                )
        return finish(case, goal)

    if natural:
        case.update(
            variant="natural",
            biome=BIOMES[index % len(BIOMES)] if family == "nether" else None,
        )
        if family == "build":
            goal = "建一座有屋顶、门窗、床、储物和照明的生存基地。"
            if level >= 3:
                add("oak_log 48", "glass 16", "white_bed", "chest", "torch 16")
        if family == "haul":
            goal = "把出发点箱子里的全部铜锭运到{destination}的箱子，再返回出发点。"
        if family == "nether":
            goal = "找到下界要塞，取得至少六根烈焰棒并返回出发点。"
        return finish(case, goal)

    # The constructed test area floats above terrain in the Overworld.
    commands.append("forceload add 80 80 175 175")
    for x in (-25, 0):
        fill((x, 1, -20), (x + 24, 15, 20), "air")
        fill(
            (x, -5, -20),
            (x + 24, 0, 20),
            "netherrack" if family == "nether" else "stone",
        )
    if family != "nether":
        for x in (-14, 14):
            for z in (-12, 12):
                tree(x, z)
    if family == "water":
        length = 8 if fixed else rng.randint(5, 14)
        width = 2 if variant in ("shaft", "river") else rng.randint(3, 5)
        depth = 5 if fixed else rng.randint(5, 10)
        base += depth
        fill((-18, -depth - 1, -10), (18, 0, 10), "stone")
        floor = -depth + 1
        fill((-length, floor, -width), (2, -2, width), "water")
        spawn = (0, floor, 0)
        exit_kind = (
            "behind" if fixed else choose(["side", "behind", "dive", "break", "open"])
        )
        if variant not in ("flooded", "shaft"):
            fill((-length, -2, -width), (2, -2, width), "air")
            spawn = (0, -4, 0)
        ex, ez = (-length, 0) if exit_kind != "side" else (0, width)
        if exit_kind == "open":
            ex = 1
        fill((ex, floor, ez), (ex + 1, 0, ez + 1), "water")
        if exit_kind == "break":
            fill((ex, 0, ez), (ex + 1, 0, ez + 1), "dirt")
        if exit_kind == "dive":
            fill((-3, floor + 2, -width), (-3, -2, width), "stone")
        flow = "still" if fixed else choose(["still", "fall", "current"])
        if variant == "river":
            flow = "current"
        if flow == "fall":
            fill((-2, -2, 1), (-2, 2, 1), "water")
        if variant == "ravine":
            fill((-length, floor, -1), (1, -1, 1), "water")
            fill((-length, -1, 0), (-1, -1, 0), "air")
        if variant == "shaft":
            fill((-length + 2, floor + 2, -width), (-1, -2, width), "stone")
        if flow == "current":
            # Isolated sloping watercourse: avoid adjacent source blocks refilling the stream.
            fill((-5, 1, -1), (3, 3, 1), "stone")
            fill((-5, 1, 0), (2, 3, 0), "air")
            fill((-5, -2, 0), (-5, 0, 0), "air")
            put(2, 1, 0, "water")
            if exit_kind == "open":
                fill((1, 1, 0), (2, 1, 1), "water")
            if variant == "river":
                fill((-length + 1, floor - 1, 0), (-1, floor - 1, 0), "soul_sand")
        case.update(exit=exit_kind, flow=flow, depth=depth)
        check(*spawn, "water")
        if not fixed and rng.random() < 0.35:
            commands.append(f"summon drowned {xyz(-2, floor, 1)}")
        if night:
            commands.append(f"summon skeleton {xyz(ex - 2, 1, ez)}")
    elif family == "mine":
        depth = 9 if fixed else rng.randint(5, 16)
        fill((-9, -depth - 2, -8), (9, -1, 8), "stone")
        fill((-8, -depth, -7), (8, 0, 7), "air")
        spawn = (-10, 1, 0)
        fill((-13, -2, -3), (-11, 0, -2), "iron_ore")
        if variant in ("lava", "submerged"):
            fill(
                (-8, -depth, -7),
                (8, -depth + (3 if variant == "submerged" else 0), 7),
                "lava" if variant == "lava" else "water",
            )
        y = -depth + 1 if variant != "hanging" else -2
        x = 8 if variant != "hanging" else 2
        fill((x, y, -2), (x + 1, y, 2), "diamond_ore")
        check(x, y, 0, "diamond_ore")
        case["depth"] = depth
    elif family == "cast":
        width = 1 if variant == "narrow" else 4
        bottom = -3 if variant == "deep" else 0
        fill((4, bottom, -width), (10, 0, width), "lava")
        if variant == "jagged":
            for z in (-4, -1, 2):
                fill((4, 0, z), (rng.randint(5, 9), 0, z), "stone")
        if variant == "cliff":
            fill((4, -5, 5), (14, 0, 12), "air")
        if variant == "cave":
            fill((-10, 5, -10), (14, 6, 10), "stone")
        water = -5 if fixed else choose([-3, -9, -18])
        put(water, 0, 2, "water")
        state = "empty" if fixed else choose(["partial", "wrong", "empty"])
        if state != "empty":
            fill((0, 1, -4), (3, 1, -4), "obsidian")
            fill((0, 2, -4), (0, 4, -4), "obsidian")
            if state == "wrong":
                put(2, 2, -4, "crying_obsidian")
        case.update(initial=state, water_distance=-water)
        check(7, 0, 0, "lava")
    elif family == "haul":
        gap = 6 if fixed else rng.randint(3, 12)
        fill((-gap, -5, -18), (gap, 0, 18), "air")
        fill((-gap, -6, -18), (gap, -6, 18), "stone")
        if variant == "river":
            fill((-gap, -5, -18), (gap, -3, 18), "water")
        if variant == "woods":
            for z in range(-9, 10, 3):
                tree(gap + 2, z)
        if variant == "broken":
            fill((-gap, 0, 0), (-2, 0, 0), "oak_planks")
            fill((2, 0, 0), (gap, 0, 0), "oak_planks")
        if variant == "detour":
            fill((-gap, 0, 10), (gap, 0, 11), "stone")
        d = gap + 5
        spawn = (-d, 1, 1)
        loads = 6 if fixed else choose([1, 8, 20, 27])
        for x in (-d, d):
            put(x, 1, 0, "chest")
            check(x, 1, 0, "chest")
            case["probes"].append(f"data get block {xyz(x, 1, 0)} Items")
        for slot in range(loads):
            commands.append(
                f"item replace block {xyz(-d, 1, 0)} container.{slot} with copper_ingot 64"
            )
        if not fixed and index % 2:
            add(*["gravel 64"] * 16)
        if night:
            commands.append(f"summon skeleton {xyz(d, 1, 6)}")
        goal = f"把 {point(-d, 1, 0)} 箱子里的全部 {loads * 64} 个铜锭运到 {point(d, 1, 0)} 的箱子，再返回出发点。"
    elif family == "build":
        spawn = (-7, 1, 0)
        if variant in ("slope", "sparse"):
            for i in range(5):
                fill((2 * i, 1, -10), (2 * i + 1, i + 1, 10), "grass_block")
        if variant != "sparse" and level >= 2:
            add(
                "oak_log 64",
                "oak_log 48",
                "glass 32",
                "oak_door",
                "torch 16",
                "white_bed",
                "chest",
            )
        if variant in ("house", "resume"):
            # A material schedule with exact cells. Corner posts rise through the deck.
            for x, z in product(range(-3, 4), repeat=2):
                for y in (1, 5, 9):
                    if y == 5 and (x, z) == (2, 2):
                        continue
                    block = "oak_planks" if y != 9 else "spruce_planks"
                    case["blueprint"][xyz(x, y, z)] = block
                    if variant == "resume" and y == 1:
                        put(x, y, z, block)
            for x, z, y in product((-3, 3), (-3, 3), (2, 3, 4, 6, 7, 8)):
                case["blueprint"][xyz(x, y, z)] = "oak_log"
                if variant == "resume" and y < 5:
                    put(x, y, z, "oak_log")
            add("spruce_planks 52")
            a, b = point(-3, 1, -3), point(3, 1, 3)
            goal = (
                f"完成两层木楼。水平范围对角为{a}和{b}，Y181和185铺橡木木板，"
                f"185层在{point(2, 5, 2)}留梯口，189层铺云杉木板屋顶。"
                "四角Y182至184、186至188用橡木原木立柱。补齐楼梯或梯子、墙、门窗和照明。"
            )
        elif variant == "bridge":
            fill((-4, -4, -16), (4, 0, 16), "air")
            goal = "建一座横跨峡谷的桥，净宽至少三格，有两侧护栏和照明，亲自走到对岸。"
        elif variant == "farm":
            fill((0, 0, -6), (10, 0, 6), "dirt")
            add("iron_hoe", "wheat_seeds 32", "water_bucket", "oak_fence 40")
            for z in (3, 4):
                commands.append(f"summon cow {xyz(8, 1, z)}")
            goal = "建有灌溉的麦田和围栏牧场，让两头牛住进去。"
        elif variant == "circuit":
            add(
                "redstone 48",
                "sticky_piston 8",
                "repeater 8",
                "stone_pressure_plate 8",
                "redstone_torch 12",
            )
            goal = "建造能自动开关的双向活塞门，从两个方向实测通行。"
        else:
            goal = "建一座适合长期生活的基地，有门窗、床、储物、照明和完整屋顶。"
        if night:
            commands.append(f"summon zombie {xyz(10, 1, 0)}")
    else:
        spawn = (-12, 1, 0)
        fill((-16, 0, -4), (16, 0, 4), "nether_bricks")
        if variant in ("closed", "spawner"):
            fill((-7, 1, -4), (14, 6, 4), "nether_bricks hollow")
            fill((-7, 1, -1), (-7, 4, 1), "air")
        if variant in ("lava", "sea"):
            fill((-6, -4, -18), (2, 0, 18), "lava")
            if variant == "lava":
                fill((-6, 0, -1), (2, 0, 1), "nether_bricks")
        if variant == "hunt":
            fill((-4, 1, -7), (-4, 6, 4), "nether_bricks")
        put(9, 1, 0, 'spawner{SpawnData:{entity:{id:"minecraft:blaze"}},Delay:40s}')
        check(9, 1, 0, "spawner")
        for z in (-2, 2):
            commands.append(f"summon blaze {xyz(5, 1, z)}")
    case.update(spawn=list(point(*spawn)))
    return finish(case, goal)


def finish(case, goal):
    case["goal"] = "普通难度，一条命。尽快" + goal + "完成后报告实际结果。"
    return case


def batch(source, seed, count, families=FAMILIES, *, snapshots=None):
    if count < 1:
        raise ValueError("count must be positive")
    rng = random.Random(f"{source}:{seed}")
    for i in range(count):
        for family in families:
            if source == "history" and family not in HISTORY:
                continue
            if source == "incident" and family != "nether":
                continue
            options = TERRAIN[family]
            levels = list(range(7))
            random.Random(f"{source}/{family}/{seed}/{i // 7}").shuffle(levels)
            yield compile_case(
                family,
                seed if source in ("incident", "history") else rng.randrange(1, 2**62),
                source,
                index=i,
                snapshot=(snapshots or {}).get(family),
                variant=options[(i + seed) % len(options)]
                if source in ("random", "holdout")
                else None,
                gear=levels[i % 7]
                if source in ("random", "holdout", "natural")
                else None,
            )
