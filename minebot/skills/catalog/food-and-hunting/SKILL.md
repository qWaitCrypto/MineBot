---
name: food-and-hunting
description: Read this when hunger is low, the bag is short of food or a job needs animal drops (meat, wool, leather, feathers). The food table, a food ladder item that eats, cooks and hunts, and how to write any hunt so it follows the animal, never a coordinate.
tools:
  - read_nearby_entities
  - clear_furnace
  - engage_entity
  - move_to
  - explore_for
  - pickup_items
  - smelt_item
  - craft_item
  - collect_resource
  - search_for_block
  - store_items
---

# Food And Hunting

## Purpose

Animals walk. A hunt written as "walk to where the cow was" sends the Body
to an empty spot again and again. Read again after each move. The `food`
program illustrates eating, cooking and finding another source. The
reserve and timing can be set for the current trip and supplies.

## Done When

Food is 18 or more, where health grows back, and at least 6 pieces of food
are in the bag for what comes (a copy with another number keeps another reserve).

## Approach

`facts.edible` maps each food to its `hunger`, `cooks_to` or
`smelted_from`, where it comes from (`hunt`, `harvest`, `fish`, `made`)
and `harm`, what else eating it does. `{"item": "food"}` counts, and
`{"carried": "food"}` names the one that fills most, of what only fills hunger.

`smelt_item` loads as much as the fuel can cook and frees the Body.
Keep `p = r.position`. `facts.furnace_ready(p)` returns a boolean. True means the batch
is estimated ready. `clear_furnace(pos=p)` takes the output.
For raw records in `facts.known_furnaces`, check both `done_by_now > 0` and
`ready_in_s == 0`. Test missing values with `is None` since `0` is false in Python.
A furnace takes 8 cobblestone and a
table, which `craft_item` makes from 4 planks or a log, so the item makes one
where the Body stands when none is within reach and walks to a known one
when materials or working space are short. Logs and planks burn; with raw food and
nothing to burn, two logs come first.

For a trip, set the measure to the intended reserve. For example,
`{"count":"cooked_meat","target":8}` counts cooked meat and fish. Raw
ingredients and crops do not satisfy it. The default counts safe food
including raw beef, so six items can have very different food values.

The item eats ready food at food 17 or less, cooks, then takes the nearest
source the table lists: a creature (`engage_entity` within 16, else
`move_to` and read again) or a `harvest` block (`collect_resource` with
the food's name). With none in sight, `explore_for` looks for both, not
from below the ground surface (STATE `Surface`). A `chance` source is left
out; fish need a rod and a wait.

### A local round for a reserve

Decide what can be spent here before offering a hunt. For a future farm,
leave the hunt off the ladder or pause it, including other jobs that hunt
the same animals. A preference in `when` helps Decision choose. It cannot
protect a flock if the job starts by fallback. A minimum for the start
belongs in `where`, and a limit during a round belongs in the program.

For example, an expedition needs 8 feathers in the bag. In a flock where
any two birds can be kept, this example takes at most three this round.
Set the reserve, trip target and effort to your plan. Each call rechecks
the local count and actual pickups. The count says nothing about age or
identity. Leave out this method for named or protected animals.

```python
target = 8
reserve = 2
for attempt in range(3):
    if facts.count('feather') >= target:
        break
    birds = [e for e in facts.entities if e.get('type') == 'chicken'
             and e.get('alive') is not False and e.get('health') != 0
             and e.get('distance') is not None and e['distance'] <= 12]
    if len(birds) <= reserve:
        report('Local flock at reserve or out of reach')
        break
    result = engage_entity(target='chicken', within=12, intent='one chicken taken and its drops collected')
    if not result.ok:
        break
```

### Yield and time

Hunger values are points on the 20-point bar. These are adult drops without
Looting. Meat from animals killed while burning can already be cooked.

| Animal | Pieces | Raw item and points | Cooked item and points | Gain |
|---|---|---|---|---|
| Cow | 1–3 | `beef` 3 | `cooked_beef` 8 | 5 |
| Sheep | 1–2 | `mutton` 2 | `cooked_mutton` 6 | 4 |
| Pig | 1–3 | `porkchop` 3 | `cooked_porkchop` 8 | 5 |
| Chicken | 1 | `chicken` 2 | `cooked_chicken` 6 | 4 |
| Rabbit | 1 | `rabbit` 3 | `cooked_rabbit` 5 | 2 |

Raw chicken can cause Hunger. A furnace cooks one piece in 10 seconds,
a smoker in 5. Wheat needs seven growth advances. With light of at least
9, hydrated farmland and normal random ticks, a plant surrounded by
hydrated farmland averages about 24 minutes in alternating rows or
48 minutes in a solid patch. Edges and dry soil can take longer.
Growth varies per plant and requires ticking chunks. A 9×9 field with
one central water cell holds 80 plants. A fully mature harvest yields
80 wheat, enough for 26 bread at 5 points each with 2 wheat left.
A new planting provides no food during that wait. Existing meals cover
the growing time, while mature crops or meat can feed the Body now.

## Routes

### food

```json
{"id": "food", "standing": true, "intent": "food is 18 or more and at least 6 pieces of food are in the inventory", "measure": {"holds": {"all": [{"hunger": {"at_least": 18}}, {"item": "food", "at_least": 6}]}},
 "program": {"code": "bag = facts.get('inventory')\nif bag is None:\n    report('the inventory is not in this sample; nothing was tried')\n    return\nfood = facts.edible\ndef good(k):\n    e = food.get(k)\n    if not e:\n        return False\n    if 'harm' not in e:\n        return True\n    cooked = food.get(e.get('cooks_to') or '')\n    return bool(cooked) and 'harm' not in cooked\nhungry = facts.get('food', 20) <= 17\nready = [k for k in bag if k in food and 'harm' not in food[k] and not food[k].get('cooks_to')]\nif hungry and ready:\n    best = max(ready, key=lambda k: (food[k]['hunger'], k))\n    consume_item(item=best, intent='the food that fills the most hunger is eaten')\n    return\novens = [f for f in facts.known_furnaces if f.get('block','furnace').split(':')[-1] in ('furnace','smoker') and f.get('distance',99) <= 32 and f.get('pos')]\nif any((f.get('done_by_now') or 0) > 0 and f.get('ready_in_s') == 0 for f in ovens):\n    clear_furnace(pos={'known_block': ['furnace', 'smoker'], 'within': 32, 'ready': True}, take='output', intent='what the furnace finished is in the inventory')\n    return\nfuel = facts.fuel_capacity\nmeat = 'cooked_meat' in facts.gaps\ncookable = [k for k in bag if (food.get(k) or {}).get('cooks_to') and (not meat or food[k]['cooks_to'].startswith('cooked_'))]\nif cookable and not fuel and sum(bag[k] for k in cookable) >= 3:\n    collect_resource(item='logs', count=2, intent='2 logs are in the inventory to burn')\n    return\nif cookable and fuel:\n    raw = max(cookable, key=lambda k: (bag[k], k))\n    here = facts.count('furnace') or any(f['distance'] <= 8 for f in ovens)\n    space = (facts.get('transfer_capacity') or {}).get('empty_slots')\n    if not here and space == 0 and not ovens:\n        if hungry and facts.count('food'):\n            consume_item(item={'carried': 'food'}, intent='eat from the full inventory')\n        else:\n            report('No slot for a new furnace. Make space or use an existing one.')\n        return\n    if not here and facts.count('cobblestone') >= 8 and (not ovens or space is None or space >= 2):\n        if not (facts.count('crafting_table') or any(k.endswith(('_log','_wood','_stem','_hyphae')) for k in bag) or sum(bag[k] for k in bag if k.endswith('_planks')) >= 4):\n            collect_resource(item='logs', count=2, intent='2 logs are in the inventory')\n            return\n        craft_item(item='furnace', count=1, intent='a furnace is in the inventory')\n        return\n    if not here and ovens:\n        here = bool(move_to(pos={'known_block': ['furnace', 'smoker'], 'within': 32}, radius=3, intent='the Body stands within 3 blocks of the furnace'))\n        if not here and not hungry:\n            return\n    if here:\n        smelt_item(input_item=raw, count={'smeltable': raw, 'at_most': 8}, intent='the raw food is in a furnace, cooking while the Body works on')\n        return\nif hungry and cookable:\n    consume_item(item={'carried': 'food'}, intent='the food that fills the most hunger is eaten')\n    return\nhave = sum(n for k, n in bag.items() if k in food and 'harm' not in food[k])\ngap = facts.gaps.get('cooked_meat', facts.gaps.get('food', 6 - have))\nif gap <= 0:\n    return\nif facts.get('dimension','').split(':')[-1] != 'overworld':\n    report('nothing tried: the animals and crops of the food table are hunted and picked in the Overworld')\n    return\nkinds = sorted(set(a for k in food if good(k) for a in food[k].get('hunt', [])))\nplants = {}\nfor k in ([] if meat else food):\n    if good(k) and 'chance' not in food[k]:\n        for b in food[k].get('harvest', []):\n            plants[b] = k\nground = facts.get('surface') or {}\nunder = ground.get('sky') in ('blocked', 'none') and (ground.get('height_from_ground') or 0) < 0\ndef distance(e):\n    if e.get('dist') is not None:\n        return e['dist']\n    if e.get('dist2') is not None:\n        return max(0,e['dist2'])**0.5\n    p = e.get('pos') or e.get('position')\n    if p and facts.get('position'):\n        return sum((a-b)**2 for a,b in zip(p,facts.position))**0.5\n    return e.get('dist',e.get('distance',999))\ndef kind(e):\n    return e.get('entity_type',e.get('type','')).split(':')[-1]\nwalked = False\nfor i in range(3):\n    r = read_nearby_entities(radius=64, limit=128)\n    if not r or not isinstance(r.got,dict) or 'entities' not in r.got:\n        report('the entity read failed: ' + str((r.reason if r is not None else None) or 'no entities'))\n        return\n    targets = [e for e in r.got['entities'] if kind(e) in kinds and not e.get('hostile') and distance(e) <= 64]\n    s = search_for_block(block_types=sorted(plants), search_radius=32) if plants else None\n    spot = s.got.get('target') if s and isinstance(s.got, dict) else None\n    item = plants.get((spot or {}).get('type', '').split(':')[-1])\n    if item and (not targets or spot.get('distance', 99) <= min(distance(t) for t in targets)):\n        collect_resource(item=item, count=bag.get(item, 0) + gap, intent='more ' + item + ' is in the inventory')\n        return\n    if not targets:\n        if under:\n            report('no animal or crop of the food table within 64 blocks, and explore_for searches the surface, not from below the ground')\n            return\n        if i:\n            report('explore_for ended, and the read after it shows no animal or crop of the food table within 64 blocks')\n            return\n        if not explore_for(entity_targets=kinds, block_targets=sorted(plants) or None, space='surface', intent='food to hunt or pick is in sight'):\n            return\n        continue\n    e = min(targets, key=lambda t: (distance(t),str(t.get('id'))))\n    if distance(e) <= 16:\n        engage_entity(target=kind(e), within=16, intent='the nearest such creature is dead and what it dropped is picked up')\n        return\n    if walked or not e.get('pos'):\n        report('the nearest ' + kind(e) + ' is ' + str(int(distance(e))) + ' blocks off' + (' after one walk toward it' if walked else ', with no position read'))\n        return\n    walked = True\n    if not move_to(pos=[int(c//1) for c in e['pos']], radius=4, intent='the Body stands near the creature'):\n        return"}}
```

## Problems And Handling

- **The search ended `found`.** The match is what was in sight then; the
  program reads again before walking or hunting.
- **The search ended `budget_spent` with no animal.** The ground it saw is
  kept, so the next call goes on past it. Grassland and
  forest edges hold animals; desert, ocean and bare stone hold few. A
  `direction` or `biome` hint shapes where it walks first.
- **`engage_entity` ended `none_within`.** The animal moved off; read again before walking.
- **Raw food, no furnace near and fewer than 8 cobblestone.** Stone or a
  carried furnace comes first; raw food still fills hunger.
- **Hungry underground.** Glow berries in a cave are picked there; a
  surface search from below the ground finds no route.
- **The meat stayed on the ground.** A full bag needs a compatible stack
  or a free slot. A chest holds the surplus. Items discarded on the path
  can go straight back into the bag.

## Cautions

- Breeding takes two of a kind and their food (wheat for cows and sheep,
  carrots for pigs, seeds for chickens).
