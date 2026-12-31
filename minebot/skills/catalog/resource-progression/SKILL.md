---
name: resource-progression
description: Acquire resources through live recipe, inventory, tool-tier, crafting, smelting, and equipment truth when a goal has material prerequisites.
tools:
  - collect_resource
  - craft_item
  - ensure_tool_for
  - equip_item
  - read_inventory
  - smelt_item
  - clear_area
  - build_structure
---

# Resource Progression

## Use When

A goal needs materials, tools, crafting or smelting across several steps.

## Do Not Use When

A single direct action whose prerequisites are already known.

## Method

The live inventory and recipe dependencies show which capabilities are
available. `ensure_tool_for` can gather, craft at a table and equip a tool.
Some blocks require a particular tier, such as diamond for obsidian.
`craft_item` can make intermediate planks, sticks and a table and reports
`made_along_the_way`. Its `missing` field lists materials still short.
A recipe may spend any interchangeable ingredient. To save a material for
later work, pass `keep=['spruce_planks']` on the craft. This covers intermediate
recipes too. Check `inventory_change` for actual quantities used and gained.

`collect_resource` covers candidate discovery, stand-point selection,
travel, mining, pickup and inventory evidence for a count objective.
Choose a useful target for this visit from future demand, existing stock,
space and the cost of returning. For 32 arrows from scratch the recipe
takes 8 flint, 8 feathers and 8 sticks. With 3 flint in the bag, one
`collect_resource(item='flint', count=8)` asks for a final stock of 8.
Count what reached the bag. Gravel mined is only effort. If another 20
arrows are needed, `craft_item(item='arrow', count=20)` asks for 20 new
arrows. Reduce that batch to what the available ingredients can make.
When a substitute meets the purpose, remove the leftover input jobs.
`mine_block_collect` targets an exact block at pos. It mines one log or a connected ore vein. Use
`group_limit=24` to take a trunk, or `group_limit=1` for precise ore removal.
`mined_count` counts breaks and `unmined(positions)` skips cells already broken.
`get_to_block` targets an interaction position.
`move_to` reaches coordinates and leaves reach and
line of sight to be established separately.

Ground in the way of the mining is changed by the box: `clear_area` opens
a working room, a strip or a stair cut from the top layer down, and
`build_structure` lays a floor over a drop or walls off lava and water, one
call each where single digs and places take a program step a cell. A clear
with liquid against its box digs nothing and names the cells to seal.

An iron pickaxe takes 3 iron ingots and 2 sticks at a crafting table.
2 planks make 4 sticks. The pickaxe tier determines what you can mine and
how fast. Worn armour reduces damage, but its ingots are then unavailable
for tools. A bucket costs 3 ingots, a sword 2, a shield or flint and steel 1.
An iron helmet costs 5, a chestplate 8, leggings 7 and boots 4. Setting
materials aside keeps a planned recipe within reach, but leaves less for
other crafts. Each craft also needs room for the result.

```json
{"id": "iron-pick", "standing": false, "intent": "an iron_pickaxe is in the inventory", "measure": {"count": "iron_pickaxe", "target": 1},
 "program": {"code": "ensure_tool_for(resource='iron_pickaxe', intent='an iron_pickaxe is held')"}}
```

```json
{"id": "bucket", "standing": false, "intent": "a bucket is in the inventory", "measure": {"count": "bucket", "target": 1},
 "program": {"code": "craft_item(item='bucket', count=1, intent='a bucket is in the inventory')"}}
```

The `resource-progression/iron-armour` template equips a piece already
in the bag or crafts one the current ingots can make.

```json
{"id": "iron-armour", "standing": false, "intent": "the Body wears an iron_helmet, an iron_chestplate, iron_leggings and iron_boots", "measure": {"holds": {"all": [{"wears": "iron_helmet"}, {"wears": "iron_chestplate"}, {"wears": "iron_leggings"}, {"wears": "iron_boots"}]}},
 "program": {"code": "if facts.get('inventory') is None:\n    report('the inventory is not in this sample; nothing was tried')\n    return\npieces = [('chest','iron_chestplate',8),('legs','iron_leggings',7),('head','iron_helmet',5),('feet','iron_boots',4)]\ndef worn():\n    return [str(v).split(':')[-1] for v in (facts.get('armor') or {}).values()]\nfor slot, piece, cost in pieces:\n    if facts.count(piece):\n        try:\n            if not equip_item(item={'unworn_armour':'iron','slots':[slot]}, target='auto', intent='the ' + piece + (' is' if slot in ('chest','head') else ' are') + ' worn'):\n                return\n        except ProgramError:\n            continue\nfor slot, piece, cost in pieces:\n    if not facts.count(piece) and piece not in worn() and facts.count('iron_ingot') >= cost:\n        words = ('an ' + piece + ' is' if slot in ('chest','head') else piece + ' are')\n        if not craft_item(item=piece, count=1, intent=words + ' in the inventory'):\n            return\n        if not facts.count(piece) or not equip_item(item=piece, target='auto', intent='the ' + piece + (' is' if slot in ('chest','head') else ' are') + ' worn'):\n            return\nmissing = [piece for slot, piece, cost in pieces if piece not in worn() and not facts.count(piece)]\nif missing:\n    report('not worn: ' + ', '.join(missing) + '; ' + str(facts.count('iron_ingot')) + ' iron_ingot carried, and the cheapest of them takes ' + str(min(c for s, p, c in pieces if p in missing)))"}}
```

**The deep dark.** Below about y 0, grey-blue sculk blocks, sculk sensors and
sculk shriekers mark the deep dark. Each shriek brings the Warden closer; it has
far more health than any weapon here can take and kills in two or three blows.
A sensor hears steps, block breaks and placed blocks within 8 blocks;
walking while sneaking makes no sound it hears. Stepping on a shrieker, or a
sound it is wired to, sets it off; the Warden climbs out of the ground at
the fourth shriek (one shriek fades every 10 minutes). It finds the Body by
sound and smell, not sight, its sonic boom passes through walls, and it
digs back down after about a minute with nothing to follow.

## Evidence Of Success

Inventory delta, recipe output, equipment state and the Body's terminal
result; a fluent message is not evidence.

## Failure And Adaptation

An unchanged inventory and recipe have the same shortage on the next call.
A new inventory read shows what changed and what is still missing. A failure
with `canRetry=false` (`r.can_retry` is `False` in Python) gives no useful
unchanged retry. With a matching failure in attempt memory, a repeat yields
`same_as_before` without dispatch. The options include another method,
a different target, or a result that lets you end the program.

## Boundaries

No success is claimed without the Body's result.
