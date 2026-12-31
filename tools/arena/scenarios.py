"""Arena scenes. Coordinates are absolute in the flat arena world (ground top at y -61, stand at y -60)."""

BOT = "EasyBot"
G = -60  # the block a player stands in on the default flat world

IRON = {"armor.head": "minecraft:iron_helmet", "armor.chest": "minecraft:iron_chestplate",
        "armor.legs": "minecraft:iron_leggings", "armor.feet": "minecraft:iron_boots",
        "weapon.mainhand": "minecraft:iron_sword"}
SHIELD = {**IRON, "weapon.offhand": "minecraft:shield"}
BAG = {"minecraft:iron_pickaxe": 1, "minecraft:cooked_beef": 16, "minecraft:cobblestone": 64, "minecraft:torch": 16}


def room(cx, cz, half, height, light=True):
    """A closed stone room, floor at G-1, lit from the ceiling like a torch-lit cave."""
    x1, x2, z1, z2 = cx - half - 1, cx + half + 1, cz - half - 1, cz + half + 1
    y1, y2 = G - 1, G + height
    cmds = [f"fill {x1} {y1} {z1} {x2} {y2} {z2} minecraft:bedrock hollow",
            f"fill {x1+1} {G} {z1+1} {x2-1} {y2-1} {z2-1} minecraft:air"]
    if light:
        for dx in range(-half + 2, half - 1, 5):
            for dz in range(-half + 2, half - 1, 5):
                cmds.append(f"setblock {cx+dx} {y2} {cz+dz} minecraft:glowstone")
    return cmds


def ring(cx, cz, radius, height=4):
    """Open ground fenced by a glass ring, so nothing walks off."""
    r = radius
    return [f"fill {cx-r-2} {G} {cz-r-2} {cx+r+2} {G+12} {cz+r+2} minecraft:air",
            f"fill {cx-r-2} {G-1} {cz-r-2} {cx+r+2} {G-1} {cz+r+2} minecraft:grass_block",
            f"fill {cx-r} {G-3} {cz-r} {cx+r} {G+height-1} {cz+r} minecraft:barrier hollow",
            f"fill {cx-r+1} {G-2} {cz-r+1} {cx+r-1} {G-2} {cz+r-1} minecraft:bedrock",
            f"fill {cx-r+1} {G-1} {cz-r+1} {cx+r-1} {G-1} {cz+r-1} minecraft:grass_block",
            f"fill {cx-r+1} {G} {cz-r+1} {cx+r-1} {G+height-1} {cz+r-1} minecraft:air",
            f"fill {cx-r} {G+height} {cz-r} {cx+r} {G+height} {cz+r} minecraft:air"]


DESC = {"cave_4_zombies": "有光的洞里，四面来僵尸", "cave_4_zombies_shield": "有光的洞里，四面来僵尸，副手有盾",
        "zombie_skeleton": "洞里，一只僵尸在近处，一只骷髅在远处射箭", "two_skeletons_open": "夜里的平地，两侧各一只骷髅",
        "creeper": "平地上一只苦力怕走过来", "creeper_shield": "平地上一只苦力怕走过来，副手有盾",
        "night_mix": "夜里的平地，混合怪群", "surrounded": "洞里，一开始就被围住",
        "cave_creeper_zombies": "有光的洞里，两只僵尸和一只苦力怕一起来", "spiders_open": "夜里的平地，三只蜘蛛",
        "skeletons_cave": "大石室里三只骷髅", "baby_zombies": "洞里，两只小僵尸和一只僵尸",
        "blaze_pair": "下界要塞的大厅里，两只烈焰人", "blaze_trio_shield": "下界要塞的大厅里，三只烈焰人，副手有盾",
        "fortress_mix": "下界要塞的大厅里，两只烈焰人和一只凋灵骷髅",
        "lava_edge": "夜里，岩浆池边上，三只僵尸过来", "ledge_fight": "离地十几格的高台上，两只僵尸和一只骷髅",
        "crystal_low": "平地上，一根十几格高的黑曜石柱，柱顶有一个末影水晶，像末地那样把它打掉",
        "crystal_high": "平地上，一根三十格高的黑曜石柱，柱顶有一个末影水晶，像末地那样把它打掉",
        "crystal_two": "平地上，两根高低不同的黑曜石柱，柱顶各有一个末影水晶，像末地那样把它们打掉",
        "crystal_level28": "你站在一个三十格高的石台上，28 格外有一根一样高的黑曜石柱，柱顶有一个末影水晶。就站在台上用弓把它打掉，别下台",
        "crystal_ground30": "平地上，30 格外一根二十格高的黑曜石柱，柱顶有一个末影水晶。就在原地用弓把它打掉",
        "crystal_foot": "平地上，你脚边 5 格就是一根三十格高的黑曜石柱，柱顶有一个末影水晶。用弓把它打掉，不要爬柱"}


def scene(id, origin, build, spawn, mobs, gear=IRON, time=18000, timeout_s=150, bag=BAG):
    return {"id": id, "desc": DESC.get(id, id), "origin": origin, "build": build, "spawn": spawn, "mobs": mobs,
            "gear": gear, "bag": bag, "time": time, "timeout_s": timeout_s}


def z(x, zz):
    return {"type": "minecraft:zombie", "pos": [x, G, zz], "nbt": "IsBaby:0b"}


def mob(kind, x, zz):
    return {"type": f"minecraft:{kind}", "pos": [x, G, zz]}


C1 = (200, 200)
C2 = (300, 200)
C3 = (400, 200)
C4 = (500, 200)
C5 = (600, 200)
C6 = (700, 200)
C7 = (800, 200)
C8 = (900, 200)
C9 = (1000, 200)
C10 = (1100, 200)

SCENARIOS = {s["id"]: s for s in [
    # Four zombies in a lit cave room, coming from the corners: a dark cave killed this way; here it is lit.
    scene("cave_4_zombies", [C1[0], G, C1[1]], room(*C1, 8, 4), [C1[0], G, C1[1]],
          [z(C1[0]-6, C1[1]-6), z(C1[0]+6, C1[1]-6), z(C1[0]-6, C1[1]+6), z(C1[0]+6, C1[1]+6)]),
    scene("cave_4_zombies_shield", [C1[0], G, C1[1]], room(*C1, 8, 4), [C1[0], G, C1[1]],
          [z(C1[0]-6, C1[1]-6), z(C1[0]+6, C1[1]-6), z(C1[0]-6, C1[1]+6), z(C1[0]+6, C1[1]+6)], gear=SHIELD),
    # A zombie close and a skeleton shooting from across the room.
    scene("zombie_skeleton", [C2[0], G, C2[1]], room(*C2, 11, 6), [C2[0], G, C2[1]],
          [z(C2[0]+5, C2[1]), mob("skeleton", C2[0]-10, C2[1]+6)]),
    # Two skeletons on open ground at night, on either side.
    scene("two_skeletons_open", [C3[0], G, C3[1]], ring(*C3, 20), [C3[0], G, C3[1]],
          [mob("skeleton", C3[0]+13, C3[1]+3), mob("skeleton", C3[0]-12, C3[1]-5)]),
    # A creeper walking up on open ground, with and without a shield.
    scene("creeper", [C4[0], G, C4[1]], ring(*C4, 16), [C4[0], G, C4[1]], [mob("creeper", C4[0]+9, C4[1])]),
    scene("creeper_shield", [C4[0], G, C4[1]], ring(*C4, 16), [C4[0], G, C4[1]], [mob("creeper", C4[0]+9, C4[1])], gear=SHIELD),
    # A mixed night crowd on open ground.
    scene("night_mix", [C5[0], G, C5[1]], ring(*C5, 22), [C5[0], G, C5[1]],
          [z(C5[0]+10, C5[1]+2), z(C5[0]-9, C5[1]+6), mob("skeleton", C5[0]+3, C5[1]-15),
           mob("spider", C5[0]-12, C5[1]-8), mob("creeper", C5[0]+14, C5[1]+12)], timeout_s=200),
    # Surrounded at the start: three zombies within reach and a skeleton behind them.
    scene("surrounded", [C6[0], G, C6[1]], room(*C6, 9, 5), [C6[0], G, C6[1]],
          [z(C6[0]+2, C6[1]), z(C6[0]-2, C6[1]+1), z(C6[0], C6[1]-2), mob("skeleton", C6[0]+7, C6[1]+7)]),
    scene("cave_creeper_zombies", [C7[0], G, C7[1]], room(*C7, 9, 4), [C7[0], G, C7[1]],
          [z(C7[0]+6, C7[1]+2), z(C7[0]-6, C7[1]-3), mob("creeper", C7[0]+1, C7[1]+7)]),
    scene("spiders_open", [C8[0], G, C8[1]], ring(*C8, 18), [C8[0], G, C8[1]],
          [mob("spider", C8[0]+10, C8[1]), mob("spider", C8[0]-9, C8[1]+5), mob("spider", C8[0]+2, C8[1]-11)]),
    scene("skeletons_cave", [C9[0], G, C9[1]], room(*C9, 12, 6), [C9[0], G, C9[1]],
          [mob("skeleton", C9[0]+10, C9[1]+8), mob("skeleton", C9[0]-10, C9[1]+6), mob("skeleton", C9[0]+2, C9[1]-11)]),
    scene("baby_zombies", [C10[0], G, C10[1]], room(*C10, 8, 4), [C10[0], G, C10[1]],
          [{"type": "minecraft:zombie", "pos": [C10[0]+6, G, C10[1]+4], "nbt": "IsBaby:1b"},
           {"type": "minecraft:zombie", "pos": [C10[0]-5, G, C10[1]-6], "nbt": "IsBaby:1b"}, z(C10[0]+6, C10[1]-6)]),
]}


NETHER = "minecraft:the_nether"
NY = 100  # the floor of the nether halls is at NY - 1
NETHER_BAG = {**BAG, "minecraft:bow": 1, "minecraft:arrow": 64}


def hall(cx, cz, half, height):
    """A closed nether-brick hall high in the Nether, lit, like a fortress room."""
    x1, x2, z1, z2 = cx - half - 1, cx + half + 1, cz - half - 1, cz + half + 1
    y1, y2 = NY - 1, NY + height
    cmds = [f"fill {x1-1} {y1-1} {z1-1} {x2+1} {y2+1} {z2+1} minecraft:barrier hollow",
            f"fill {x1} {y1} {z1} {x2} {y2} {z2} minecraft:nether_bricks hollow",
            f"fill {x1+1} {NY} {z1+1} {x2-1} {y2-1} {z2-1} minecraft:air"]
    for dx in range(-half + 2, half - 1, 5):
        for dz in range(-half + 2, half - 1, 5):
            cmds.append(f"setblock {cx+dx} {y2} {cz+dz} minecraft:glowstone")
    return cmds


def blaze(x, y, zz):
    return {"type": "minecraft:blaze", "pos": [x, y, zz]}


N1 = (0, 0)
C11 = (1200, 200)
C12 = (1300, 200)


def lava_ring(cx, cz):
    """Open night ground with a lava pool beside the Body: a fight on the edge of it."""
    return ring(cx, cz, 16) + [f"fill {cx+2} {G-1} {cz-4} {cx+6} {G-1} {cz+4} minecraft:lava",
                               f"fill {cx-6} {G-1} {cz-6} {cx-3} {G-1} {cz-3} minecraft:lava"]


def ledge(cx, cz):
    """A 9x9 stone platform 14 blocks above open ground, no rail."""
    top = G + 13
    return ring(cx, cz, 16, height=20) + [f"fill {cx-4} {top} {cz-4} {cx+4} {top} {cz+4} minecraft:stone",
                                          f"fill {cx-4} {top+1} {cz-4} {cx+4} {top+6} {cz+4} minecraft:air"]


SCENARIOS.update({s["id"]: s for s in [
    {**scene("blaze_pair", [N1[0], NY, N1[1]], hall(*N1, 10, 7), [N1[0], NY, N1[1]],
             [blaze(N1[0]+7, NY+2, N1[1]+5), blaze(N1[0]-7, NY+2, N1[1]-4)], bag=NETHER_BAG), "dim": NETHER},
    {**scene("blaze_trio_shield", [N1[0], NY, N1[1]], hall(*N1, 10, 7), [N1[0], NY, N1[1]],
             [blaze(N1[0]+7, NY+2, N1[1]+5), blaze(N1[0]-7, NY+2, N1[1]-4), blaze(N1[0], NY+3, N1[1]+8)],
             gear=SHIELD, bag=NETHER_BAG), "dim": NETHER},
    {**scene("fortress_mix", [N1[0], NY, N1[1]], hall(*N1, 10, 7), [N1[0], NY, N1[1]],
             [blaze(N1[0]+7, NY+2, N1[1]+5), blaze(N1[0]-7, NY+2, N1[1]-4),
              {"type": "minecraft:wither_skeleton", "pos": [N1[0]+6, NY, N1[1]-7]}], bag=NETHER_BAG), "dim": NETHER},
    scene("lava_edge", [C11[0], G, C11[1]], lava_ring(*C11), [C11[0], G, C11[1]],
          [z(C11[0]+11, C11[1]+1), z(C11[0]-10, C11[1]+4), z(C11[0]+1, C11[1]-11)]),
    scene("ledge_fight", [C12[0], G, C12[1]], ledge(*C12), [C12[0], G + 14, C12[1]],
          [{"type": "minecraft:zombie", "pos": [C12[0]+3, G+14, C12[1]+3], "nbt": "IsBaby:0b"},
           {"type": "minecraft:zombie", "pos": [C12[0]-3, G+14, C12[1]-3], "nbt": "IsBaby:0b"},
           {"type": "minecraft:skeleton", "pos": [C12[0]+3, G+14, C12[1]-3]}]),
]})


def pillar(x, z, height):
    """A 3x3 obsidian pillar from the ground up, like an End spike, a crystal on bedrock on top."""
    top = G + height
    return [f"fill {x-1} {G} {z-1} {x+1} {top} {z+1} minecraft:obsidian", f"setblock {x} {top+1} {z} minecraft:bedrock"]


def crystal(x, z, height):
    return {"type": "minecraft:end_crystal", "pos": [x + 0.5, G + height + 2, z + 0.5], "nbt": "ShowBottom:0b"}


def open_ground(cx, cz):
    """Clear air over a wide flat floor: no walls, so arrows fly as in the End."""
    return [f"fill {cx-30} {G-1} {cz-30} {cx+30} {G-1} {cz+30} minecraft:grass_block"]


C13 = (1400, 200)
C14 = (1500, 200)
C15 = (1600, 200)
BOW_KIT = {**BAG, "minecraft:bow": 1, "minecraft:arrow": 64}
SCENARIOS.update({s["id"]: s for s in [
    scene("crystal_low", [C13[0], G, C13[1]], open_ground(*C13) + pillar(C13[0] + 18, C13[1], 12), [C13[0], G, C13[1]],
          [crystal(C13[0] + 18, C13[1], 12)], time=6000, bag=BOW_KIT),
    scene("crystal_high", [C14[0], G, C14[1]], open_ground(*C14) + pillar(C14[0] + 24, C14[1], 30), [C14[0], G, C14[1]],
          [crystal(C14[0] + 24, C14[1], 30)], time=6000, bag=BOW_KIT),
    scene("crystal_two", [C15[0], G, C15[1]], open_ground(*C15) + pillar(C15[0] + 20, C15[1] + 6, 20) + pillar(C15[0] - 8, C15[1] - 22, 34),
          [C15[0], G, C15[1]], [crystal(C15[0] + 20, C15[1] + 6, 20), crystal(C15[0] - 8, C15[1] - 22, 34)], time=6000, bag=BOW_KIT),
]})


C16 = (1700, 200)
C17 = (1800, 200)


def platform(cx, cz, height):
    top = G + height
    return [f"fill {cx-1} {G} {cz-1} {cx+1} {top} {cz+1} minecraft:stone"]


SCENARIOS.update({s["id"]: s for s in [
    scene("crystal_level28", [C16[0], G, C16[1]], open_ground(*C16) + platform(*C16, 30) + pillar(C16[0] + 28, C16[1], 30),
          [C16[0], G + 31, C16[1]], [crystal(C16[0] + 28, C16[1], 30)], time=6000, bag=BOW_KIT),
    scene("crystal_ground30", [C17[0], G, C17[1]], open_ground(*C17) + pillar(C17[0] + 30, C17[1], 20), [C17[0], G, C17[1]],
          [crystal(C17[0] + 30, C17[1], 20)], time=6000, bag=BOW_KIT),
]})


C18 = (1900, 200)
SCENARIOS.update({s["id"]: s for s in [
    scene("crystal_foot", [C18[0], G, C18[1]], open_ground(*C18) + pillar(C18[0] + 5, C18[1], 30), [C18[0], G, C18[1]],
          [crystal(C18[0] + 5, C18[1], 30)], time=6000, bag=BOW_KIT),
]})


# Combat scenarios with varied mobs, hazardous terrain and difficult starting positions.
LIMIT = 32000  # the fill command refuses a box over 32768 blocks
LEATHER = {"armor.head": "minecraft:leather_helmet", "armor.chest": "minecraft:leather_chestplate",
           "armor.legs": "minecraft:leather_leggings", "armor.feet": "minecraft:leather_boots",
           "weapon.mainhand": "minecraft:stone_sword"}


def air_box(x1, y1, z1, x2, y2, z2, block="minecraft:air"):
    """Fill a box of any size in slabs that stay under the fill limit."""
    x1, x2 = sorted((x1, x2)); y1, y2 = sorted((y1, y2)); z1, z2 = sorted((z1, z2))
    per = max(1, LIMIT // ((x2 - x1 + 1) * (z2 - z1 + 1)))
    cmds, y = [], y1
    while y <= y2:
        top = min(y2, y + per - 1)
        cmds.append(f"fill {x1} {y} {z1} {x2} {top} {z2} {block}")
        y = top + 1
    return cmds


def faces(x1, y1, z1, x2, y2, z2, block, top=True, bottom=True):
    """The faces of a box, one fill each (a hollow fill counts the whole volume against the limit)."""
    cmds = [f"fill {x1} {y1} {z1} {x1} {y2} {z2} {block}", f"fill {x2} {y1} {z1} {x2} {y2} {z2} {block}",
            f"fill {x1} {y1} {z1} {x2} {y2} {z1} {block}", f"fill {x1} {y1} {z2} {x2} {y2} {z2} {block}"]
    if bottom:
        cmds.append(f"fill {x1} {y1} {z1} {x2} {y1} {z2} {block}")
    if top:
        cmds.append(f"fill {x1} {y2} {z1} {x2} {y2} {z2} {block}")
    return cmds


def field(cx, cz, r, height=5, floor="minecraft:grass_block"):
    """Open overworld ground of any size, fenced by barrier walls height blocks tall, open to the sky."""
    return (air_box(cx - r - 2, G, cz - r - 2, cx + r + 2, G + height + 2, cz + r + 2)
            + [f"fill {cx-r} {G-2} {cz-r} {cx+r} {G-2} {cz+r} minecraft:bedrock",
               f"fill {cx-r} {G-1} {cz-r} {cx+r} {G-1} {cz+r} {floor}"]
            + faces(cx - r, G - 3, cz - r, cx + r, G + height - 1, cz + r, "minecraft:barrier", top=False, bottom=False))


def moat(cx, cz, r, reach=34):
    """Water at foot level outside a field's barrier wall, out past an enderman's
    teleport: one that teleported beyond the wall stood where no Body could
    reach it (a barrier blocks sight and path), and the fight ran out the clock.
    An enderman never lands in water. Built after the field."""
    R = r + reach
    return [f"fill {cx-R} {G} {cz-R} {cx+R} {G} {cz+R} minecraft:water replace minecraft:air",
            f"fill {cx-r+1} {G} {cz-r+1} {cx+r-1} {G} {cz+r-1} minecraft:air replace minecraft:water"]


def raised(cx, cz, r, height=10):
    """Field whose ground is lifted four blocks (stand at G+4), so pools and pits can be dug into it."""
    return field(cx, cz, r, height) + air_box(cx - r + 1, G, cz - r + 1, cx + r - 1, G + 3, cz + r - 1, "minecraft:stone")


def passage(cx, cz, lit):
    """Solid stone with a 1x2 passage and a side branch, like a mined-out tunnel."""
    cmds = field(cx, cz, 16, 8) + [f"fill {cx-14} {G} {cz-8} {cx+14} {G+4} {cz+8} minecraft:stone",
                                   f"fill {cx-10} {G} {cz} {cx+10} {G+1} {cz} minecraft:air",
                                   f"fill {cx+4} {G} {cz-6} {cx+4} {G+1} {cz} minecraft:air"]
    if lit:
        cmds += [f"setblock {cx+dx} {G+2} {cz} minecraft:glowstone" for dx in range(-9, 11, 4)]
        cmds.append(f"setblock {cx+4} {G+2} {cz-4} minecraft:glowstone")
    return cmds


def corridor(cx, cz, half_x, half_z, height):
    """A long nether-brick corridor, like a fortress walkway."""
    x1, x2, z1, z2 = cx - half_x - 1, cx + half_x + 1, cz - half_z - 1, cz + half_z + 1
    y1, y2 = NY - 1, NY + height
    cmds = [f"fill {x1-1} {y1-1} {z1-1} {x2+1} {y2+1} {z2+1} minecraft:barrier hollow",
            f"fill {x1} {y1} {z1} {x2} {y2} {z2} minecraft:nether_bricks hollow",
            f"fill {x1+1} {NY} {z1+1} {x2-1} {y2-1} {z2-1} minecraft:air"]
    cmds += [f"setblock {cx+dx} {y2} {cz} minecraft:glowstone" for dx in range(-half_x + 1, half_x, 5)]
    return cmds


GY = 70  # the island in the lava sea stands at GY


def lava_sea(cx, cz, r=27):
    """A blackstone island in a lava sea under a barrier dome: ghasts across open air and lava."""
    return (air_box(cx - r, GY - 1, cz - r, cx + r, GY + 22, cz + r)
            + faces(cx - r - 1, GY - 3, cz - r - 1, cx + r + 1, GY + 23, cz + r + 1, "minecraft:barrier")
            + [f"fill {cx-r} {GY-2} {cz-r} {cx+r} {GY-2} {cz+r} minecraft:blackstone",
               f"fill {cx-r} {GY-1} {cz-r} {cx+r} {GY-1} {cz+r} minecraft:lava",
               f"fill {cx-3} {GY-1} {cz-3} {cx+3} {GY-1} {cz+3} minecraft:blackstone"])


def m(kind, x, y, zz, **extra):
    """A mob at the middle of block (x, y, zz)."""
    return {"type": f"minecraft:{kind}", "pos": [x + 0.5, y, zz + 0.5], **extra}


def zom(x, y, zz):
    return m("zombie", x, y, zz, nbt="IsBaby:0b")


def U(i):
    return (200 + 100 * i, 400)


def NU(i):
    return (200 + 100 * i, 300)


DESC.update({
    "exchange_level": "平地上，一只残血僵尸，盾在背包里",
    "exchange_slope": "斜坡上，三只僵尸从坡下靠近，身后的通道会关闭",
    "creeper_pack": "平地上，三只苦力怕从三个方向走过来",
    "creeper_behind": "平地上，你面前有一只僵尸，背后几格有一只苦力怕",
    "skeleton_cover_high": "平地上，一只骷髅站在六格高的石台上、躲在一圈矮墙后面，地面还有一只僵尸；背包里有弓和箭",
    "witch_pair": "夜里的平地，一只女巫和两只僵尸",
    "phantoms": "夜里露天的平地，三只幻翼在头顶盘旋；背包里有弓和箭",
    "drowned_water": "夜里，岸边一个三格深的水塘，水里有两只溺尸",
    "pillager_squad": "白天的平地，一队掠夺者（三只掠夺者和一只卫道士）",
    "cave_spider_tunnel": "有光的一格宽、两格高的矿道里，三只洞穴蜘蛛",
    "slime_split": "有光的洞里，两只大史莱姆",
    "endermen_bystanders": "夜里的平地，两只僵尸，旁边有三只末影人在游荡",
    "enderman_angry": "夜里的平地，一只已经被惹怒的末影人",
    "magma_split": "下界要塞的大厅里，两只大岩浆怪",
    "hoglins": "下界的一大片空地上，两只疣猪兽",
    "brute_squad": "下界要塞的大厅里，一只猪灵蛮兵和两只猪灵",
    "wither_corridor": "下界要塞三格宽的长走廊里，三只凋灵骷髅",
    "ghast_lava_sea": "下界岩浆海中间一个七格见方的黑石小岛上，两只恶魂在二三十格外；背包里有弓和箭",
    "nether_lava_ledge": "下界大厅里，地面大部分是岩浆，只有一条两格宽的路；一只烈焰人和一只猪灵蛮兵",
    "cliff_edge": "夜里，你站在二十格高的崖顶，离崖边两格；崖顶有两只僵尸和一只骷髅",
    "dark_tunnel": "没有光的一格宽、两格高的矿道里，两只僵尸和一只骷髅；背包里有火把",
    "deep_water": "夜里，你在一个三格深的水塘中间，水里有两只溺尸，岸上有两只僵尸",
    "two_levels": "夜里，一块地中间有一道四格深的沟，沟对面的五格高石台上有一只骷髅，你这边有两只僵尸",
    "low_hp_start": "有光的洞里，三只僵尸",
    "poor_gear": "夜里的平地，混合怪群；你只有石剑和皮甲，没有盾",
    "overworld_brawl": "夜里的平地，一大群混合怪：僵尸、骷髅、蜘蛛、苦力怕和女巫",
    "nether_brawl": "下界要塞的大厅里，烈焰人、凋灵骷髅、猪灵蛮兵和岩浆怪一起来",
})

_U = [U(i) for i in range(19)]
_N = [NU(i) for i in range(7)]


def _cliff(cx, cz):
    return field(cx, cz, 16, 26) + air_box(cx - 16, G, cz - 16, cx + 2, G + 19, cz + 16, "minecraft:stone")


def _two_levels(cx, cz):
    return (raised(cx, cz, 18, 14)
            + [f"fill {cx+3} {G} {cz-17} {cx+5} {G+3} {cz+17} minecraft:air",
               f"fill {cx+9} {G+4} {cz-3} {cx+15} {G+8} {cz+3} minecraft:stone"])


def _pool(cx, cz, x1, z1, x2, z2):
    return [f"fill {cx+x1} {G} {cz+z1} {cx+x2} {G+3} {cz+z2} minecraft:water"]


def _lava_ledge(cx, cz):
    return hall(cx, cz, 12, 7) + [f"fill {cx-12} {NY-1} {cz-12} {cx+12} {NY-1} {cz+12} minecraft:lava",
                                  f"fill {cx-12} {NY-1} {cz-1} {cx+12} {NY-1} {cz} minecraft:nether_bricks",
                                  f"fill {cx-12} {NY-1} {cz-3} {cx-10} {NY-1} {cz+2} minecraft:nether_bricks"]


def _hoglin_ground(cx, cz):
    return hall(cx, cz, 14, 8) + [f"fill {cx-14} {NY-1} {cz-14} {cx+14} {NY-1} {cz+14} minecraft:crimson_nylium"]


def _nscene(id, c, build, spawn, mobs, **kw):
    kw.setdefault("bag", NETHER_BAG)
    return {**scene(id, [c[0], NY, c[1]], build, spawn, mobs, **kw), "dim": NETHER}


def exchange_slope(cx, cz):
    # A three-wide rising passage. The gate crosses the way uphill, not the spawn cell.
    build = room(cx, cz, 12, 9)
    for side in (-1, 1):
        build.append(f"fill {cx-12} {G} {cz+side*2} {cx+12} {G+8} {cz+side*2} minecraft:bedrock")
    for i in range(5):
        build.append(f"fill {cx-5+i*2} {G+i} {cz-1} {cx+12} {G+i} {cz+1} minecraft:stone")
    gate = f"fill {cx+3} {G+5} {cz-1} {cx+3} {G+8} {cz+1} minecraft:bedrock"
    return {**scene('exchange_slope', [cx, G+3, cz], build, [cx+0.5, G+3, cz+0.5, 90],
                    [zom(cx-3, G+2, cz), zom(cx-4, G+1, cz-1), zom(cx-4, G+1, cz+1)],
                    bag={**BAG, 'minecraft:shield': 1}), 'changes': [(1.0, gate)]}


_u, _n = _U, _N
_x, _z = U(18)
SCENARIOS.update({s["id"]: s for s in [
    scene('exchange_level', [_x, G, _z], room(_x, _z, 8, 4), [_x+0.5, G, _z+0.5, 90],
          [m('zombie', _x-3, G, _z, nbt='IsBaby:0b,Health:4.0f')], bag={**BAG, 'minecraft:shield': 1}),
    exchange_slope(*U(19)),
    scene("creeper_pack", [_u[0][0], G, _u[0][1]], field(*_u[0], 18), [_u[0][0] + 0.5, G, _u[0][1] + 0.5],
          [m("creeper", _u[0][0] + 10, G, _u[0][1]), m("creeper", _u[0][0] - 9, G, _u[0][1] + 6),
           m("creeper", _u[0][0] + 2, G, _u[0][1] - 11)], gear=SHIELD),
    scene("creeper_behind", [_u[1][0], G, _u[1][1]], field(*_u[1], 16), [_u[1][0] + 0.5, G, _u[1][1] + 0.5, -90],
          [zom(_u[1][0] + 6, G, _u[1][1]), m("creeper", _u[1][0] - 5, G, _u[1][1] + 1)]),
    scene("skeleton_cover_high", [_u[2][0], G, _u[2][1]],
          field(*_u[2], 20, 12) + [f"fill {_u[2][0]+9} {G} {_u[2][1]-2} {_u[2][0]+13} {G+5} {_u[2][1]+2} minecraft:stone",
                                   f"fill {_u[2][0]+9} {G+6} {_u[2][1]-2} {_u[2][0]+9} {G+6} {_u[2][1]+2} minecraft:cobblestone"],
          [_u[2][0] + 0.5, G, _u[2][1] + 0.5], [m("skeleton", _u[2][0] + 11, G + 6, _u[2][1]), zom(_u[2][0] - 6, G, _u[2][1] + 3)],
          bag=BOW_KIT),
    scene("witch_pair", [_u[3][0], G, _u[3][1]], field(*_u[3], 18), [_u[3][0] + 0.5, G, _u[3][1] + 0.5],
          [m("witch", _u[3][0] + 10, G, _u[3][1] + 2), zom(_u[3][0] - 8, G, _u[3][1] + 5), zom(_u[3][0] + 3, G, _u[3][1] - 9)]),
    scene("phantoms", [_u[4][0], G, _u[4][1]], field(*_u[4], 20), [_u[4][0] + 0.5, G, _u[4][1] + 0.5],
          [m("phantom", _u[4][0] + 8, G + 14, _u[4][1]), m("phantom", _u[4][0] - 6, G + 15, _u[4][1] + 6),
           m("phantom", _u[4][0], G + 16, _u[4][1] - 9)], bag=BOW_KIT, timeout_s=200),
    scene("drowned_water", [_u[5][0], G + 4, _u[5][1]], raised(*_u[5], 18) + _pool(*_u[5], 2, -6, 12, 6),
          [_u[5][0] - 2 + 0.5, G + 4, _u[5][1] + 0.5],
          [m("drowned", _u[5][0] + 7, G + 1, _u[5][1] - 2, hand="minecraft:trident"), m("drowned", _u[5][0] + 8, G + 1, _u[5][1] + 3)],
          timeout_s=200),
    scene("pillager_squad", [_u[6][0], G, _u[6][1]], field(*_u[6], 22), [_u[6][0] + 0.5, G, _u[6][1] + 0.5],
          [m("pillager", _u[6][0] + 14, G, _u[6][1] + 2), m("pillager", _u[6][0] + 13, G, _u[6][1] - 4),
           m("pillager", _u[6][0] + 15, G, _u[6][1] + 6), m("vindicator", _u[6][0] + 12, G, _u[6][1])], time=6000, gear=SHIELD),
    scene("cave_spider_tunnel", [_u[7][0], G, _u[7][1]], passage(*_u[7], True), [_u[7][0] - 10 + 0.5, G, _u[7][1] + 0.5, -90],
          [m("cave_spider", _u[7][0] + 6, G, _u[7][1]), m("cave_spider", _u[7][0] + 10, G, _u[7][1]),
           m("cave_spider", _u[7][0] + 4, G, _u[7][1] - 5)]),
    {**scene("slime_split", [_u[8][0], G, _u[8][1]], room(*_u[8], 10, 5), [_u[8][0] + 0.5, G, _u[8][1] + 0.5],
             [m("slime", _u[8][0] + 6, G, _u[8][1] + 4, nbt="Size:3"), m("slime", _u[8][0] - 6, G, _u[8][1] - 5, nbt="Size:3")],
             timeout_s=200), "split": True},
    scene("endermen_bystanders", [_u[9][0], G, _u[9][1]], field(*_u[9], 20) + moat(*_u[9], 20), [_u[9][0] + 0.5, G, _u[9][1] + 0.5],
          [m("enderman", _u[9][0] + 8, G, _u[9][1] + 8, role="bystander"), m("enderman", _u[9][0] - 9, G, _u[9][1] + 5, role="bystander"),
           m("enderman", _u[9][0] + 5, G, _u[9][1] - 10, role="bystander"),
           zom(_u[9][0] + 10, G, _u[9][1] - 2), zom(_u[9][0] - 8, G, _u[9][1] - 6)]),
    scene("enderman_angry", [_u[10][0], G, _u[10][1]], field(*_u[10], 16) + moat(*_u[10], 16), [_u[10][0] + 0.5, G, _u[10][1] + 0.5],
          [m("enderman", _u[10][0] + 8, G, _u[10][1], angry=True)]),
    scene("cliff_edge", [_u[11][0], G + 20, _u[11][1]], _cliff(*_u[11]), [_u[11][0] + 0.5, G + 20, _u[11][1] + 0.5],
          [zom(_u[11][0] - 8, G + 20, _u[11][1] + 4), zom(_u[11][0] - 9, G + 20, _u[11][1] - 3),
           m("skeleton", _u[11][0] - 13, G + 20, _u[11][1])]),
    scene("dark_tunnel", [_u[12][0], G, _u[12][1]], passage(*_u[12], False), [_u[12][0] - 10 + 0.5, G, _u[12][1] + 0.5, -90],
          [zom(_u[12][0] + 5, G, _u[12][1]), zom(_u[12][0] + 4, G, _u[12][1] - 5), m("skeleton", _u[12][0] + 10, G, _u[12][1])],
          timeout_s=200),
    scene("deep_water", [_u[13][0], G + 4, _u[13][1]], raised(*_u[13], 16) + _pool(*_u[13], -5, -5, 5, 5),
          [_u[13][0] + 0.5, G + 3, _u[13][1] + 0.5],
          [m("drowned", _u[13][0] + 3, G, _u[13][1] + 3), m("drowned", _u[13][0] - 3, G, _u[13][1] - 3),
           zom(_u[13][0] + 9, G + 4, _u[13][1]), zom(_u[13][0] - 9, G + 4, _u[13][1] + 2)], timeout_s=200),
    scene("two_levels", [_u[14][0], G + 4, _u[14][1]], _two_levels(*_u[14]), [_u[14][0] - 2 + 0.5, G + 4, _u[14][1] + 0.5],
          [m("skeleton", _u[14][0] + 12, G + 9, _u[14][1]), zom(_u[14][0] - 8, G + 4, _u[14][1] + 5),
           zom(_u[14][0] - 6, G + 4, _u[14][1] - 6)], timeout_s=200),
    {**scene("low_hp_start", [_u[15][0], G, _u[15][1]], room(*_u[15], 9, 4), [_u[15][0] + 0.5, G, _u[15][1] + 0.5],
             [zom(_u[15][0] + 6, G, _u[15][1] + 3), zom(_u[15][0] - 6, G, _u[15][1] - 4), zom(_u[15][0] + 2, G, _u[15][1] - 7)]),
     "health": 6},
    scene("poor_gear", [_u[16][0], G, _u[16][1]], field(*_u[16], 22), [_u[16][0] + 0.5, G, _u[16][1] + 0.5],
          [zom(_u[16][0] + 10, G, _u[16][1] + 2), zom(_u[16][0] - 9, G, _u[16][1] + 6), m("skeleton", _u[16][0] + 3, G, _u[16][1] - 15),
           m("spider", _u[16][0] - 12, G, _u[16][1] - 8), m("creeper", _u[16][0] + 14, G, _u[16][1] + 12)],
          gear=LEATHER, timeout_s=200),
    scene("overworld_brawl", [_u[17][0], G, _u[17][1]], field(*_u[17], 22), [_u[17][0] + 0.5, G, _u[17][1] + 0.5],
          [zom(_u[17][0] + 10, G, _u[17][1] + 2), zom(_u[17][0] - 9, G, _u[17][1] + 6),
           m("skeleton", _u[17][0] + 3, G, _u[17][1] - 15), m("skeleton", _u[17][0] - 14, G, _u[17][1] - 3),
           m("spider", _u[17][0] - 12, G, _u[17][1] - 8), m("creeper", _u[17][0] + 14, G, _u[17][1] + 12),
           m("witch", _u[17][0] + 12, G, _u[17][1] - 10)], gear=SHIELD, timeout_s=240),
    scene("p1b_arrows", [C3[0], G, C3[1]], ring(*C3, 20), [C3[0], G, C3[1]],
          [mob("skeleton", C3[0]+13, C3[1]+3), mob("skeleton", C3[0]-12, C3[1]-5)], gear=SHIELD),
    {**scene("p1b_low_hp_mixed", [_u[18][0], G, _u[18][1]], field(*_u[18], 26),
             [_u[18][0] + 0.5, G, _u[18][1] + 0.5],
             [m("spider", _u[18][0] + 2, G, _u[18][1]),
              m("skeleton", _u[18][0] + 5, G, _u[18][1] + 2),
              m("skeleton", _u[18][0] + 10, G, _u[18][1] - 2),
              m("skeleton", _u[18][0] + 17, G, _u[18][1] + 1)],
             gear={}, bag={}, time=18000, timeout_s=150), "health": 8},
    {**_nscene("magma_split", _n[0], hall(*_n[0], 10, 7), [_n[0][0] + 0.5, NY, _n[0][1] + 0.5],
               [m("magma_cube", _n[0][0] + 6, NY, _n[0][1] + 4, nbt="Size:3"),
                m("magma_cube", _n[0][0] - 6, NY, _n[0][1] - 5, nbt="Size:3")], timeout_s=200), "split": True},
    _nscene("hoglins", _n[1], _hoglin_ground(*_n[1]), [_n[1][0] + 0.5, NY, _n[1][1] + 0.5],
            [m("hoglin", _n[1][0] + 9, NY, _n[1][1] + 3), m("hoglin", _n[1][0] - 8, NY, _n[1][1] - 6)]),
    _nscene("brute_squad", _n[2], hall(*_n[2], 12, 7), [_n[2][0] + 0.5, NY, _n[2][1] + 0.5],
            [m("piglin_brute", _n[2][0] + 9, NY, _n[2][1]), m("piglin", _n[2][0] + 7, NY, _n[2][1] + 6),
             m("piglin", _n[2][0] + 8, NY, _n[2][1] - 6)], gear=SHIELD),
    _nscene("wither_corridor", _n[3], corridor(*_n[3], 14, 1, 4), [_n[3][0] - 12 + 0.5, NY, _n[3][1] + 0.5, -90],
            [m("wither_skeleton", _n[3][0] + 6, NY, _n[3][1]), m("wither_skeleton", _n[3][0] + 10, NY, _n[3][1] + 1),
             m("wither_skeleton", _n[3][0] + 13, NY, _n[3][1] - 1)], gear=SHIELD),
    {**_nscene("ghast_lava_sea", _n[4], lava_sea(*_n[4]), [_n[4][0] + 0.5, GY, _n[4][1] + 0.5],
               [m("ghast", _n[4][0] + 22, GY + 8, _n[4][1] + 4), m("ghast", _n[4][0] - 18, GY + 10, _n[4][1] - 14)],
               timeout_s=240), "origin": [_n[4][0], GY, _n[4][1]], "reach": 32},
    _nscene("nether_lava_ledge", _n[5], _lava_ledge(*_n[5]), [_n[5][0] - 11 + 0.5, NY, _n[5][1] + 0.5, -90],
            [m("blaze", _n[5][0] + 6, NY + 3, _n[5][1] + 5), m("piglin_brute", _n[5][0] + 10, NY, _n[5][1])], gear=SHIELD),
    {**_nscene("nether_brawl", _n[6], hall(*_n[6], 12, 8), [_n[6][0] + 0.5, NY, _n[6][1] + 0.5],
               [m("blaze", _n[6][0] + 8, NY + 3, _n[6][1] + 6), m("wither_skeleton", _n[6][0] - 8, NY, _n[6][1] + 5),
                m("piglin_brute", _n[6][0] + 9, NY, _n[6][1] - 6), m("magma_cube", _n[6][0] - 7, NY, _n[6][1] - 8, nbt="Size:2")],
               gear=SHIELD, timeout_s=240), "split": True},
]})

NEW_SCENES = ["creeper_pack", "creeper_behind", "skeleton_cover_high", "witch_pair", "phantoms", "drowned_water", "pillager_squad",
              "cave_spider_tunnel", "slime_split", "endermen_bystanders", "enderman_angry", "magma_split", "hoglins", "brute_squad",
              "wither_corridor", "ghast_lava_sea", "nether_lava_ledge", "cliff_edge", "dark_tunnel", "deep_water", "two_levels",
              "low_hp_start", "poor_gear", "overworld_brawl", "nether_brawl"]
OLD_SCENES = ["cave_4_zombies", "cave_4_zombies_shield", "zombie_skeleton", "two_skeletons_open", "creeper", "creeper_shield",
              "night_mix", "surrounded", "cave_creeper_zombies", "spiders_open", "skeletons_cave", "baby_zombies",
              "blaze_pair", "blaze_trio_shield", "fortress_mix", "lava_edge", "ledge_fight"]



# Both shield trials use the same starting positions, equipment, and enemy.
def _ladder_skeleton(shield):
    x, z_coord = C3
    key = "ladder_skeleton_shield" if shield else "ladder_skeleton"
    settings = scene(key, [x, G, z_coord], ring(x, z_coord, 16), [x + .5, G, z_coord + .5],
                     [mob("skeleton", x + 12, z_coord)], gear=SHIELD if shield else IRON)
    return {**settings, "desc": "平地单只骷髅，" + ("副手有盾" if shield else "没有盾")}


for _shield in (False, True):
    _skeleton = _ladder_skeleton(_shield)
    SCENARIOS[_skeleton["id"]] = _skeleton


def _sealed_hold():
    x, z = C7
    walls = [(x + dx, G + dy, z + dz) for dx, dz in ((-1, 0), (1, 0), (0, -1), (0, 1))
             for dy in (0, 1)] + [(x, G + 2, z)]
    build = room(x, z, 4, 6) + [
        f"fill {x-1} {G} {z-1} {x+1} {G+2} {z+1} minecraft:cobblestone",
        f"fill {x} {G} {z} {x} {G+1} {z} minecraft:air",
    ]
    above = {"type": "minecraft:creeper", "pos": [x + .5, G + 3, z + .5], "nbt": "NoAI:1b"}
    return {**scene("ladder_sealed_hold", [x, G, z], build, [x + .5, G, z + .5], [above], timeout_s=20),
            "desc": "封闭格子里，头顶隔着一块圆石有苦力怕", "hold_walls": walls}


SCENARIOS["ladder_sealed_hold"] = _sealed_hold()


# The same equipment as an early mining trip, both sides starting in open water.
def _open_water_chase():
    x, z = U(5)
    setup = raised(x, z, 22) + _pool(x, z, -18, -18, 18, 18)
    return {**scene("ladder_water_chase", [x, G + 3, z], setup, [x + .5, G + 3, z + .5],
                    [m("drowned", x + 5, G + 2, z, nbt="IsBaby:0b", hand="minecraft:air")],
                    gear={"weapon.mainhand": "minecraft:stone_sword"},
                    bag={"minecraft:stone_pickaxe": 1, "minecraft:mutton": 3, "minecraft:apple": 1}),
            "desc": "夜间深水追击，身上没有护甲，手中一把石剑"}


SCENARIOS["ladder_water_chase"] = _open_water_chase()


def fortress_passage(*, mixed):
    """A straight firing lane and a recess out of sight behind the corner."""
    cx, cz = N1
    build = corridor(cx, cz, 11, 2, 4)
    # Main lane three wide. On the west end it opens north into a two-deep pocket.
    build += [f"fill {cx-7} {NY} {cz-2} {cx+11} {NY+3} {cz-1} minecraft:nether_bricks"]
    mobs = [m("skeleton", cx+5, NY, cz+1)]
    if mixed:
        mobs.append(m("wither_skeleton", cx-1, NY, cz))
    name = "fortress_corner_mixed" if mixed else "fortress_corner_archer"
    return {**_nscene(name, N1, build, [cx-5.5, NY, cz+1.5, -90], mobs,
                      gear=SHIELD, bag=BAG, timeout_s=75),
            "desc": "下界要塞窄廊，身后有拐角，铁剑副手盾，无弓箭"}


for _mixed in (False, True):
    _passage = fortress_passage(mixed=_mixed)
    SCENARIOS[_passage["id"]] = _passage
