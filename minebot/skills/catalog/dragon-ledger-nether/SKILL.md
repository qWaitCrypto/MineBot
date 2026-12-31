---
name: dragon-ledger-nether
description: Nether supplies for the Ender Dragon goal. Gold armour, blaze rods, pearls, eyes and stronghold bearings have different costs and dependencies. Travel time counts toward a running pace. End equipment is in dragon-ledger-end.
tools:
  - craft_item
  - equip_item
  - discard_item
  - pickup_items
  - engage_entity
  - read_nearby_entities
---

# Dragon Ledger: Nether To End

## Purpose

These optional needs track materials for eyes of ender and the End portal.
Add a need with `update_life_project` and
`template` "dragon-ledger-nether/<id>". The how is in `nether-expedition`
and `ender-eyes-stronghold`. Each measure tracks its own resource gap.

## Done When

The End portal in the stronghold is lit and the Body stands beside it, with
the End kit of `dragon-ledger-end` carried or on its way.

## Approach

- **Counts.** 12 eyes fill an empty frame; about one throw in five breaks
  an eye, and locating may take 2 to 4 throws. Each eye takes one powder
  and one pearl. Six rods make twelve powder. With fourteen pearls that
  leaves two spare pearls, but no spare powder for replacing lost eyes.
- **Paces** count from when a need is put on. The time spent reaching a
  fortress or barter site counts against a pace that has already begun.
- **Materials and routes.** Worn gold changes how ordinary piglins react.
  Fortresses supply rods, and piglin trades or endermen supply pearls.
  Eyes consume powder and pearls, competing with spare pearls for travel.
  Bastions and loot cost travel and exposure while these gaps are open.
- **Fortress.** A line of `search_for_block` readings for `nether_bricks`
  covers a strip. Written endpoints distinguish new ground from a repeat.
  A two-block-high entrance admits the Body and excludes wither skeletons.
  A passage over a lava sea has a fall below every open edge.
- **Blazes and wither skeletons.** A wall blocks shots, a gap permits
  contact in both directions, and a raised shield only covers its facing.
  The spawner room can have several lines of fire. A doorway narrows the
  number of attackers that can strike together.
- **Barter.** One gold ingot offered to an adult piglin buys one trade,
  lasting about six seconds in Java Edition. Its drop is picked up separately. Opening chests, mining gold in view,
  or hitting a zombified piglin can draw nearby mobs into a fight.
- **Gaze and return costs.** `set_walk_gaze keep_off_faces` keeps the
  crosshair off eyes during travel. Death resets that setting. Food,
  bridging blocks and health spent reaching a site reduce what remains
  for the return path and any fights on it.

## Routes

### Example needs

```json
{"id": "gold-helmet", "intent": "the Body wears a golden_helmet", "why": "Ordinary piglins' aggro changes when the Body wears gold. Brutes still attack.", "measure": {"holds": {"wears": "golden_helmet"}},
 "program": {"code": "if facts.get('inventory') is None:\n    report('the inventory is not in this sample; nothing was tried')\n    return\nif not facts.count('golden_helmet'):\n    if not craft_item(item='golden_helmet', count=1, intent='a golden_helmet is in the inventory'):\n        return\nequip_item(item='golden_helmet', target='auto', intent='the golden_helmet is worn')"}}
```

```json
{"id": "rods", "template": "nether-expedition/blaze-rods", "intent": "at least 6 blaze_rod are in the inventory or the home chest", "measure": {"count": "blaze_rod", "target": 6, "include_stored": true}, "why": "12 powder for 12 eyes."}
```

```json
{"id": "pearls", "intent": "at least 14 ender_pearl are in the inventory or the home chest", "measure": {"count": "ender_pearl", "target": 14, "include_stored": true}, "why": "12 eyes and the throws that break.",
 "program": {"code": "def distance(e):\n    if e.get('dist') is not None:\n        return e['dist']\n    if e.get('dist2') is not None:\n        return max(0,e['dist2'])**0.5\n    p = e.get('pos') or e.get('position')\n    if p and facts.get('position'):\n        return sum((a-b)**2 for a,b in zip(p,facts.position))**0.5\n    return e.get('dist',e.get('distance',999))\ndef kind(e):\n    return e.get('entity_type',e.get('type','')).split(':')[-1]\nr = read_nearby_entities(radius=64, limit=128)\nif not r or not isinstance(r.got,dict) or 'entities' not in r.got:\n    report('the entity read failed: ' + str((r.reason if r is not None else None) or 'no entities'))\n    return\nseen = r.got['entities']\npiglins = [e for e in seen if kind(e) == 'piglin' and e.get('id') and not e.get('baby') and distance(e) <= 6]\nbag = facts.get('inventory',{})\ngold = any(str(k).split(':')[-1].startswith('golden_') for k in (facts.get('armor') or {}).values())\nif not (piglins and bag.get('gold_ingot') and gold):\n    report('no barter tried: ' + ', '.join(w for w, lack in (('no adult piglin within 6 blocks', not piglins), ('no gold_ingot carried', not bag.get('gold_ingot')), ('no golden armour worn', not gold)) if lack))\n    return\nprevious = [e.get('id') for e in seen if kind(e) == 'item']\ne = min(piglins,key=lambda t: (distance(t),str(t['id'])))\nif not discard_item(item='gold_ingot', count=1, toward_entity_id=str(e['id']), intent='one gold_ingot fewer is in the inventory'):\n    return\ndef traded():\n    r = read_nearby_entities(radius=8, limit=128)\n    return r and isinstance(r.got,dict) and any(kind(t) == 'item' and t.get('id') not in previous and 'gold_ingot' not in str(t.get('item','')) for t in r.got.get('entities',[]))\nif until(lambda: traded(), timeout=10, meanwhile='free'):\n    pickup_items(radius=8, intent='the dropped trade is in the inventory')\nelse:\n    report('no traded item appeared within 8 blocks in 10 s after the gold_ingot was thrown')"}}
```

```json
{"id": "eyes", "intent": "at least 12 ender_eye are in the inventory or the home chest", "measure": {"count": "ender_eye", "target": 12, "include_stored": true}, "why": "The frame takes 12.",
 "program": {"code": "for i in range(12):\n    if not facts.get('inventory') or not (facts.count('blaze_powder') or facts.count('blaze_rod')):\n        if not i:\n            report('no ender_eye crafted: no blaze_powder or blaze_rod is in the inventory')\n        return\n    pearls = facts.count('ender_pearl')\n    if not pearls:\n        if not i:\n            report('no ender_eye crafted: no ender_pearl is in the inventory')\n        return\n    if not craft_item(item='ender_eye', count=1, intent='one more ender_eye is in the inventory') or facts.count('ender_pearl') >= pearls:\n        return"}}
```

`pearls` shows a barter attempt. `ender-eyes-stronghold` has the separate
enderman route. Making eyes spends rods and pearls. If their stockpiling needs stay active,
their gaps grow as crafting consumes those materials.

Stronghold location depends on the intersection of observed bearings.
The throw and recovery mechanics are in `ender-eyes-stronghold`.

## Problems And Handling

- **Rods pace.** Each attempt records visibility of the spawner and
  approach, so an exposed corridor and a search delay can be distinguished.
- **Barter variance.** Dozens of ingots can yield no pearls. Endermen
  occur in warped forests and outdoors at night in the Overworld.
- **Group aggression.** Several zombified piglins can pursue one hit.
  A sealed passage blocks contact. A portal crossing takes about four seconds.
- **Fire.** Placed water evaporates here. Burning can continue after leaving
  lava and lost health costs food and time to restore.

## Cautions

- Beds explode in the Nether. Digging below the Body can expose it to
  lava or a fall. The example measures include remembered chest stock.
  Crafting uses the rods and pearls the Body carries.
