---
name: dragon-ledger-overworld
description: Materials, recipe counts and time costs from a fresh world to an Overworld portal for the Ender Dragon goal (击败末影龙). Includes the iron pickaxe, buckets, flint and steel, casting and mining obsidian. Related supplies are in dragon-ledger-nether.
tools:
  - search_for_block
  - ensure_tool_for
  - craft_item
  - collect_resource
  - use_on_block
  - place_block
  - clear_area
  - read_blocks
  - move_to
---

# Dragon Ledger: Overworld

## Purpose

What it takes to get from nothing to the Nether, as needs ready to put on
the ladder. Put one on with
`update_life_project {"id": "buckets", "template": "dragon-ledger-overworld/buckets"}`
and change any field beside the template: its count, its `when`, its
place on the ladder (`before`), and a `pace` if you want to hear when
its gap stops closing. Which needs, in what order and how fast is yours to
judge from the Body's facts and the goal.

## Done When

The Body stands in `the_nether` through its own portal, and both portal
cells are written down (`update_life` places, memory).

## Approach

What the Nether asks for, and where each comes from:

- an iron pickaxe: 3 iron_ingot; iron ore needs a stone pickaxe or better;
- buckets: 3 iron_ingot each; one holds water, each other one carries one
  cell's lava from the pool;
- flint and steel: 1 iron_ingot and 1 flint (gravel drops flint about one
  break in ten);
- a lava pool the Body knows (`lava_seen` in its facts, or one written in
  memory);
- 10 obsidian standing in a frame. Cast in place from lava and water it
  needs no diamond; mined, it needs a diamond pickaxe (3 diamonds);
- what the Nether itself asks of the Body: `nether-expedition` has it.

Lava pools, gravel and animals seen on the way stay known (`lava_seen`,
memory) and count as sources later. Iron, coal and lava lie below ground;
lava floods the deep caves near y -54 and lies in surface pools.

## Routes

### The needs

```json
{"id": "iron-pickaxe", "template": "resource-progression/iron-pick", "intent": "an iron_pickaxe is in the inventory", "measure": {"count": "iron_pickaxe", "target": 1}, "why": "Recipe 3 iron_ingot and 2 sticks. Iron ore needs a stone_pickaxe or better; diamond, gold and redstone ore need iron or better."}
```

```json
{"id": "buckets", "template": "resource-progression/bucket", "intent": "three buckets, filled or empty, are in the inventory", "measure": {"count": "buckets", "target": 3}, "why": "Recipe 3 iron_ingot. One carries the water that casts; each other one carries one frame cell's lava from the pool a trip."}
```

```json
{"id": "flint-and-steel", "intent": "a flint_and_steel is in the inventory", "measure": {"count": "flint_and_steel", "target": 1}, "why": "Recipe 1 iron_ingot and 1 flint; gravel drops flint about one break in ten. Lights the portal, and relights it from either side.",
 "program": {"code": "if facts.get('inventory') is None:\n    report('the inventory is not in this sample; nothing was tried')\n    return\nif facts.count('flint') and facts.count('iron_ingot'):\n    craft_item(item='flint_and_steel', count=1, intent='a flint_and_steel is in the inventory')\nelif not facts.count('flint'):\n    collect_resource(item='flint', count=1, intent='one flint is in the inventory')\nelse:\n    report('flint is carried and no iron_ingot: the recipe takes 1 iron_ingot (raw_iron smelted)')"}}
```

```json
{"id": "water", "intent": "a water_bucket is in the inventory", "measure": {"count": "water_bucket", "target": 1}, "why": "Water casts the frame and breaks a fall. water_seen is a clue: flowing water leaves the bucket empty. After a miss, a fresh read can reveal another source or a stand with a clear line to it.",
 "program": {"code": "pos = facts.get('water_seen')\nif not pos:\n    r = search_for_block(block_types=['water'], search_radius=64)\n    if not r or not isinstance(r.got,dict):\n        report('no water known: water_seen is empty and the search within 64 blocks ended ' + str((r.reason if r is not None else None) or 'empty'))\n        return\n    pos = (r.got.get('target') or {}).get('pos')\nif not pos:\n    report('no water known: the search within 64 blocks named no position')\n    return\nuse_on_block(pos=pos, item='bucket', required_watched_item_deltas={'bucket':-1,'water_bucket':1}, intent='a water_bucket is in the inventory')"}}
```

```json
{"id": "frame", "intent": "a lava_bucket is in the inventory", "why": "The portal itself, cast beside a lava pool: its work fills a lava bucket, the pours are yours at the site. lava_seen is a clue. After a miss, a fresh observation can show another source or a stand where the bucket ray reaches it first.", "measure": {"count": "lava_bucket", "target": 1},
 "program": {"code": "pos = facts.get('lava_seen')\nif not pos:\n    r = search_for_block(block_types=['lava'], search_radius=64)\n    if not r or not isinstance(r.got,dict):\n        report('no lava known: lava_seen is empty and the search within 64 blocks ended ' + str((r.reason if r is not None else None) or 'empty'))\n        return\n    pos = (r.got.get('target') or {}).get('pos')\nif not pos:\n    report('no lava known: the search within 64 blocks named no position')\n    return\nuse_on_block(pos=pos, item='bucket', required_watched_item_deltas={'bucket':-1,'lava_bucket':1}, intent='a lava_bucket is in the inventory')"}}
```

```json
{"id": "diamond-pickaxe", "intent": "a diamond_pickaxe is in the inventory", "measure": {"count": "diamond_pickaxe", "target": 1}, "why": "Recipe 3 diamonds and 2 sticks. Obsidian drops only to a diamond_pickaxe or better; the cast frame needs none.", "program": {"code": "craft_item(item='diamond_pickaxe', count=1, intent='a diamond_pickaxe is in the inventory')"}}
```

```json
{"id": "obsidian", "intent": "at least 10 obsidian are in the inventory or the home chest", "measure": {"count": "obsidian", "target": 10, "include_stored": true}, "why": "The mined route, for a frame built by placing; with the water kept poured a deep lake gives the most, layer by layer.", "program": {"code": "collect_resource(item='obsidian', count=10, intent='10 obsidian are in the inventory')"}}
```

`collect_resource(item='obsidian', count=n)` works toward a total in the
bag. With a diamond or netherite pickaxe the Body can resume mining a
water-covered floor. To make more it looks for still lava within 48 blocks,
pours water and mines layer by layer. Only a new pour needs a water bucket.
The Body can fill an empty bucket at open water. Check `r.got['after_count']`
and the cast report before deciding whether to keep working this site.

An intact frame lights with flint and steel on the inward face of bottom
obsidian (`use_on_block`). An unenchanted diamond pickaxe takes about
9.4 seconds per block of obsidian on dry ground. Casting takes ten lava
sources and one delivery per bucketful. Crossing in survival takes about
four seconds in the portal. The two portal cells have separate coordinates.

### Casting the frame in place

Lava poured into a cell where water stands above it or beside it turns to
obsidian at once, and never flows. Water below it does not count. So the
frame is cast in trips: water into one cell, lava into the cells it stands
above or beside, the water scooped back. Beside the pool, each trip fills
the lava buckets at the pool and walks back.

One layout uses flat ground near the pool and a 4 x 5 plane with empty
corners. `read_blocks` can check the plane and its front, and the `frame`
need can measure the plane as its box. Each pour takes a solid face to aim
at. The floor supports the bottom row. Cobblestone pillars behind the
sides and a block behind the top row's first cell can support the rest
without blocking the bucket's ray from the front.

Two raised stand cells in front of the frame can keep the Body above the
flowing water and in reach of left and right pours. `use_on_block` takes
`stand_points` as feet cells. Two lava buckets can cover two cells in a
trip. For the left half, water in the lower corner reaches two bottom
cells, water below the upper corner reaches two side cells below it, and
water in the upper corner reaches the side and top cells. The remaining
right-hand cells can use the same principle. The water must reach the
lava cell when lava is poured. Scooping the water between groups lets it
run off and frees walking space.

`use_on_block` with `{"pos": <cell>, "item": "lava_bucket"}` clicks a
solid neighbour's face into the target cell. `"item": "bucket"` on the
water cell with `required_watched_item_deltas` can verify the scoop. Flint
and steel lights completed bottom-row obsidian from the front.

A placed frame can carry a `measure` with `count: "obsidian"`, `target: 10`,
`dimension: "overworld"` and the two opposite corners of its actual plane
as `box`. `needs_view` reports the measured cells.

## Problems And Handling

- **A need's gap stops closing.** Its tries (`needs_view`) name what each
  attempt did and why it ended.
- **A cell turned to cobblestone.** Lava flowed into water instead of
  being poured where water stood: the cell was poured before its water, or
  the water was below it. Mine it out and pour that cell again.
- **A pour said no support face.** The cell has no solid neighbour to click:
  an existing frame block or a temporary mould can supply the face.
- **A walk found no route by the frame.** Running water lies round it;
  scooping the trip's water lets it run off in a few seconds.
- **No lava pool seen.** Lava floods the deep caves near y -54 and lies in
  surface pools.

## Cautions

- Items carried into lava burn, and a death there loses what the Body
  carried; stored items stay (`store_items`).
- Lava does not light a portal and flows onto the Body; flint and steel lights it.
- Poured lava runs downhill, and the block under the Body beside a pool can
  open onto lava below.
