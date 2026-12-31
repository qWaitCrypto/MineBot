---
name: first-days
description: How a life in the world gets started - the stone kit, a bed from wool, a home with a chest and a respawn point, iron by shaft and furnace, the bag, ore depths and tool wear, with ladder templates. When the goal is the Ender Dragon, dragon-ledger-overworld leads and takes the stone kit, food and nights from here.
tools:
  - read_nearby_entities
  - clear_furnace
  - ensure_tool_for
  - craft_item
  - collect_resource
  - dig_down
  - smelt_item
  - equip_item
  - engage_entity
  - pickup_items
  - store_items
  - discard_item
  - explore_for
  - move_to
  - clear_area
  - build_structure
---

# First Days

## Purpose

How the first things of a life are made: a stone kit, a bed, a home the
Body comes back to, and iron with what it makes. What comes first, and when,
is yours. `update_life_project` takes a program by `template`, such as
`first-days/iron`, with the `when` and any `where` you choose.

## Done When

Each template says its own end in its intent. A home is set when `read_life` shows it with its chest in
`storage`.

## Approach

**The stone kit.** `ensure_tool_for` `stone_pickaxe` makes the wooden
pickaxe it needs first (logs, planks, sticks, a crafting table). At a
crafting table a stone_pickaxe takes 3 cobblestone and 2 sticks, a
stone_sword 2 cobblestone and a stick, a furnace 8 cobblestone. Stone lies
under the Overworld's soil; any pickaxe breaks it into cobblestone.

**A bed.** 3 wool of one colour and 3 planks. A sheep killed drops 1 wool
(shears, 2 iron, take 1 to 3 from a live one). Wild sheep are mostly white;
black, gray, light gray and brown ones are rarer. Sheep live on the
Overworld's grass. `engage_entity` takes one within 16 blocks;
`explore_for` walks toward ground not yet seen and stops when one is in
sight. Plains and meadows hold flocks; a call that ends `budget_spent` is
continued by the next one.

**Sleep and the respawn point.** A bed slept in is the respawn point;
`go_to_bed` leaves a placed bed standing, `place_bed_and_sleep` breaks the
carried one again after. When sleep works and what it gives is in
`hostile-survival`.

**A home.** `place_block` the bed and a chest (`craft_item` chest: 8
planks), with the furnace and table beside them, on a cell the Body can
stand on. `update_life` `places: [{at: <the home cell>, role: "home"}, {at: <the
chest>, holds: ["*"]}]` registers it, so `store_items` and `take_items` know the chest.

**Iron.** Iron ore is common around y 16 and in mountains near y 232. A
stone pickaxe or better harvests it. One coal or charcoal smelts 8 items.
A regular furnace takes about 10 seconds per item.
`dig_down` digs your own shaft with `target_y` absolute or `{"below_body": n}`,
up to `max_steps` blocks per call.

**Using the furnace.** On `loaded`, keep `p = r.position` (the `furnace_pos` in
`report(r)`). `facts.furnace_ready(p)` returns a boolean. True means the batch
is estimated ready. To wait, use `if until(lambda: facts.furnace_ready(p), timeout=r.get('seconds_to_finish') + 10): clear_furnace(pos=p)`.
`seconds_to_finish` comes from the load report.
`facts.known_furnaces` lists nearby records in this dimension with `pos`,
approximate `distance`, estimated `done_by_now` and seconds left in `ready_in_s`.
For these raw records, check both `done_by_now > 0` and `ready_in_s == 0`.
Test missing values with `is None` since `0` is false in Python.
The estimate assumes smelting continues
while its area stays loaded. Furnace calls walk to within reach of the furnace themselves.
A program's `wait` lends the Body by default. Other work can move it, so
waking may mean a return trip to that `pos`; a held wait on a batch leaves
the Body idle for its whole length, the time it could have mined. `clear_furnace(pos=...)` approaches that furnace and
`take='output'` (the default) leaves unfinished input smelting.

**Spending iron.** At a crafting table an iron pickaxe takes 3 iron ingots and
2 sticks. 2 planks make 4 sticks. The pickaxe tier decides what you can mine
and how fast. Worn iron armour reduces damage but uses the same ingots (5
helmet, 8 chestplate, 7 leggings, 4 boots). A sword costs 2, a bucket 3 and
shears 2. One ingot and six planks make a shield. In the off hand it frees
the sword hand while the Body times blocks against incoming attacks. Include
the planks when sharing wood between tools, fuel and protection.

**Nights.** Night lasts about eight minutes unless skipped by sleep.
A lit tunnel can support mining and smelting at any hour. The Body uses
carried torches for lighting. One coal or charcoal and one stick make four.
Check `facts.light` and openings to dark ground. See `mob-fights` for
encounters and `hostile-survival` for beds and cover.

**Shaping the ground.** A room in a hillside, a level floor, steps down:
`clear_area` empties a box and `build_structure` fills one, a call each,
where single digs and places spend a step a cell.

**Diamonds** lie below y 16, most near y -58, and need an iron pickaxe or
better. A diamond pickaxe mines obsidian (`nether-portal`).

**Wear.** A pickaxe lasts 59 uses in wood, 131 in stone, 250 in iron, 1561
in diamond; `read_state` shows what is left. One that breaks deep down with
nothing to craft another leaves the hands. A spare, or its makings (3
cobblestone, 2 sticks, and a crafting table or 4 planks for one), is a craft
away.

The bag:

- **Room in the bag.** STATE counts 36 slots. A craft needs room for the result.
  Compatible stacks can take
  more items even with no room for a new stack. `store_items` walks to
  matching chests at home or a named `place` in this dimension. `keep`
  reserves supplies. `free_slots` stops storage once that many slots are
  empty. Stored gear survives death but fetching it costs a return trip.
  `{"slots_used": {"at_least": n}}` reads occupancy in a `where`.
- **Mine storage.** A chest costs 8 planks. When the bag fills far from
  home, `place_block` by the tunnel and registering
  `places: [{at: <the chest>, holds: ["*"]}]` via `update_life` make
  that chest available to `store_items`.
- **Discards.** Cover takes a block, a wall about 10. A stack can hold 64.
  Store supplies in a chest. Walking over drops can pick them up again.
  `discard_item` aims for open air. Optional `away_from` waypoints help aim
  off the route. Walks skirt drops when practical. Check net free slots.

## Routes

### stone-kit

```json
{"id": "stone-kit", "standing": false, "intent": "a stone_pickaxe, a stone_sword and a furnace are in the inventory", "measure": {"holds": {"all": [{"tool": "pickaxe", "tier": "stone"}, {"tool": "sword", "tier": "stone"}, {"any": [{"item": "furnace"}, {"near_block": "furnace", "within": 8}]}]}},
 "program": {"code": "def stone(kind):\n    return any(facts.count(t + '_' + kind) for t in ('stone','copper','iron','diamond','netherite'))\nif facts.get('inventory') is None:\n    report('the inventory is not in this sample; nothing was tried')\n    return\nif not stone('pickaxe'):\n    if not ensure_tool_for(resource='stone_pickaxe', intent='a stone_pickaxe is held in the main hand'):\n        return\n    if not stone('pickaxe'):\n        report('ensure_tool_for ended and no stone_pickaxe or better is in the inventory')\n        return\ndef need_furnace():\n    return not facts.count('furnace') and not any(f.get('block','furnace').split(':')[-1] == 'furnace' and f.get('distance',99) <= 8 for f in facts.known_furnaces)\nif facts.count('cobblestone') < 8 and (need_furnace() or not stone('sword')):\n    if not collect_resource(item='cobblestone', count=24, intent='24 cobblestone are in the inventory'):\n        return\nif not stone('sword') and facts.count('cobblestone') >= 2:\n    if not craft_item(item='stone_sword', count=1, intent='a stone_sword is in the inventory'):\n        return\nif need_furnace() and facts.count('cobblestone') >= 8:\n    craft_item(item='furnace', count=1, intent='a furnace is in the inventory')"}}
```

### iron

```json
{"id": "iron", "intent": "the measured iron_ingot stock is ready", "measure": {"count": "iron_ingot", "target": 24},
 "program": {"code": "gap = facts.gaps.get('iron_ingot')\nif gap is None:\n    handoff('Need a measured iron_ingot target and a complete inventory to size the batch')\nif gap <= 0:\n    return\nbatch = min(24, gap)\nraw = facts.get('inventory',{}).get('raw_iron',0)\n\nif facts.get('inventory') is None:\n    report('the inventory is not in this sample; nothing was tried')\n    return\novens = [f for f in facts.known_furnaces if f.get('block','furnace').split(':')[-1] in ('furnace','blast_furnace') and f.get('distance',99) <= 32 and f.get('pos')]\nif any((f.get('done_by_now') or 0) > 0 and f.get('ready_in_s') == 0 for f in ovens):\n    clear_furnace(pos={'known_block': ['furnace', 'blast_furnace'], 'within': 32, 'ready': True}, take='output', intent='what the furnace finished is in the inventory')\n    return\nbag = facts.inventory\nfuel = facts.fuel_capacity\nif raw and fuel:\n    nearby = [f for f in ovens if f.get('block','furnace').split(':')[-1] in ('furnace',)]\n    if not facts.count('furnace') and not any(f['distance'] <= 8 for f in nearby):\n        if nearby:\n            if not move_to(pos={'known_block': 'furnace', 'within': 32}, radius=3, intent='the Body stands within 3 blocks of the furnace'):\n                return\n        elif facts.count('cobblestone') >= 8:\n            if not craft_item(item='furnace', count=1, intent='a furnace is in the inventory'):\n                return\n        else:\n            collect_resource(item='cobblestone', count=8, intent='8 cobblestone are in the inventory for a furnace')\n            return\n    if facts.count('furnace') or any(f.get('distance',99) <= 8 and f.get('block','furnace').split(':')[-1] in ('furnace',) for f in facts.known_furnaces):\n        smelt_item(input_item='raw_iron', count={'smeltable': 'raw_iron', 'at_most': batch}, intent='the raw_iron is in a furnace, smelting while the Body works on')\n        return\n    report('the furnace step ended and no furnace is in the inventory or within 8 blocks')\n    return\nif not (facts.count('coal') or facts.count('charcoal')) or fuel < raw:\n    if not collect_resource(item='coal', count=16, intent='16 coal are in the inventory') or facts.count('coal') <= bag.get('coal',0):\n        return\nif raw:\n    return\nif not facts.get('position'):\n    report('the position is not in this sample; no shaft was dug')\n    return\nfor i in range(9):\n    y = int(facts.position.y // 1)\n    if y <= 24:\n        collect_resource(item='raw_iron', count=batch, intent=str(batch) + ' raw_iron are in the inventory')\n        return\n    if y >= 57:\n        r = dig_down(target_y={'below_body': 40}, max_steps=40, intent='the Body stands 40 blocks lower in its own shaft')\n    else:\n        r = dig_down(target_y=16, max_steps=40, intent='the Body stands at y 16 in its own shaft')\n    if not r:\n        return\n    if not facts.get('position') or facts.position.y >= y:\n        report('dig_down ended and the Body is no lower than y ' + str(y))\n        return"}}
```

The `iron` program works toward your `iron_ingot` measure (default 24).
It descends in legs of up to 40 blocks. At mining depth the Body searches
for ore and requests up to 24 of the outstanding amount per round.
It smelts what fuel permits. For stock use `collect_resource` with the
total to carry. For a vein already in view, `mine_block_collect(pos=p)`
takes connected ore by default. A nearby extra block may save a return
trip. Check footing and exposure before extending the work. Use a limit
when preserving adjacent blocks matters. Skip `r.got['mined_positions']`
in that scan. `dig_down` accepts
`max_steps` up to 64. From y 25 through 56 the program aims for y 16.
`iron` walks back to the furnace the Body's record knows (`known_block`)
before it makes another.

### bed

```json
{"id": "bed", "standing": false, "intent": "a bed carried or one placed", "measure": {"holds": {"any": [{"item": "bed"}, {"near_block": "bed"}]}},
 "program": {"code": "if facts.get('inventory') is None:\n    report('the inventory is not in this sample; nothing was tried')\n    return\nwool = [c for c in ('white','black','gray','light_gray','brown') if facts.count(c + '_wool') >= 3]\nif wool:\n    if not any(k.endswith(('_planks','_log','_wood','_stem','_hyphae')) for k in facts.inventory):\n        collect_resource(item='logs', count=1, intent='a log is in the inventory for the planks of the bed')\n        return\n    craft_item(item=wool[0] + '_bed', count=1, intent='a ' + wool[0] + '_bed is in the inventory')\n    return\nkinds = ['sheep']\nif facts.get('dimension','').split(':')[-1] != 'overworld':\n    report('nothing tried: sheep live in the Overworld')\n    return\ndef distance(e):\n    if e.get('dist') is not None:\n        return e['dist']\n    if e.get('dist2') is not None:\n        return max(0,e['dist2'])**0.5\n    p = e.get('pos') or e.get('position')\n    if p and facts.get('position'):\n        return sum((a-b)**2 for a,b in zip(p,facts.position))**0.5\n    return e.get('dist',e.get('distance',999))\ndef kind(e):\n    return e.get('entity_type',e.get('type','')).split(':')[-1]\nwalked = False\nfor i in range(3):\n    r = read_nearby_entities(radius=64, limit=128)\n    if not r or not isinstance(r.got,dict) or 'entities' not in r.got:\n        report('the entity read failed: ' + str((r.reason if r is not None else None) or 'no entities'))\n        return\n    targets = [e for e in r.got['entities'] if kind(e) in kinds and not e.get('hostile') and distance(e) <= 64]\n    if not targets:\n        if i:\n            report('explore_for ended, and the read after it shows no sheep within 64 blocks')\n            return\n        if not explore_for(entity_targets=['sheep'], space='surface', intent='a sheep is in sight'):\n            return\n        continue\n    e = min(targets, key=lambda t: (distance(t),str(t.get('id'))))\n    if distance(e) <= 16:\n        engage_entity(target='sheep', within=16, intent='the nearest sheep is dead and what it dropped is picked up')\n        return\n    if walked or not e.get('pos'):\n        report('the nearest sheep is ' + str(int(distance(e))) + ' blocks off' + (' after one walk toward it' if walked else ', with no position read'))\n        return\n    walked = True\n    if not move_to(pos=[int(c//1) for c in e['pos']], radius=4, intent='the Body stands near the sheep'):\n        return"}}
```

The program checks for three wool of one colour before searching for sheep
in the Overworld.

## Problems And Handling

- **craft_item says what is `missing`.** Gather it before crafting again.
- **One coal smelts 8.** Load only what the fuel can smelt. Get more fuel for the rest.
- **Searching for sheep from underground.** Use `space=surface` to search
  their habitat, or leave the sheep for a later trip to the surface.

## Cautions

- Below the surface `dig_down` and `collect_resource` meet caves, lava and
  mobs. Cover needs a block, and no mob spawns in the light around a torch.
