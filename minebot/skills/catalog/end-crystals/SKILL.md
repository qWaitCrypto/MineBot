---
name: end-crystals
description: Read this while End crystals still stand on the obsidian pillars, the first stage of the dragon fight - how open and walled-in crystals are reached and destroyed.
tools:
  - read_nearby_entities
  - read_state
  - move_to
  - ranged_attack
  - pillar_up
  - mine_block_collect
  - dig_down
  - engage_entity
  - read_nearby_blocks
---

# End Crystals

## Purpose

Remove every End crystal so the dragon cannot heal. Usually the first stage
of `end-dragon-fight`.

## Done When

- Confirm the pillars are clear from fresh observations. An empty read only
  covers what the client tracks. A hit or explosion can clear one pillar
  while the dragon still heals from another.

## Approach

- `read_nearby_entities(match="end_crystal", radius=160)` includes crystals
  tracked beyond bow range. Check coverage. `in_sight` is eye contact with
  the target. An arrow follows a curve and may pass above a rim.
- `ranged_attack(target="end_crystal", near=pos, max_range=64)` handles aim,
  arrow drop and lobs. With a pickaxe in the hotbar it can open a firing
  gap through reachable bars. Let it try with the cage intact. One arrow
  can pass through a much smaller opening than the Body can walk through.
- The blast starts at the base of the crystal and reaches 12 blocks.
  An opening at eye level with cover below can let the arrow through
  while shielding most of the Body. Clearing the lower bar as well can
  expose enough of the Body to kill through full diamond armour.
  `blast_damage` on the entity estimates direct HP cost **from here, with
  current cover**. The shot checks again after opening a gap. Knockback,
  the fall, the dragon and nearby endermen are additional risks.

## Routes

- A ground shot at range leaves room to move. `shot_blocked_at` names
  the obstruction. `clear_shot_from`, when available, is another possible
  line of fire. Check the route to it.
- To reach bars, the pickaxe needs to be within arm's reach. A lower
  stand can keep the pillar rim or a solid block between you and the
  explosion. If you build up, check the overhead column, dragon and
  descent first. A blast can throw you off even if you survive the hit.

### crystals

```json
{"id": "crystals", "standing": true, "intent": "no End crystal is in sight of the Body", "skills": ["end-crystals"], "measure": {"holds": {"not": {"entities": "end_crystal", "in_sight": true}}},
 "program": {"code": "r = read_nearby_entities(radius=64, limit=128)\nif not r or not isinstance(r.got, dict):\n    report('the entity read failed: ' + str((r.reason if r is not None else None) or 'no entities'))\n    return\nfor e in r.got.get('entities', []):\n    if e.get('type', '').split(':')[-1] == 'end_crystal' and e.get('in_sight') and e.get('pos'):\n        report(ranged_attack(target='end_crystal', near=e['pos'], max_range=64))\n        return\nreport('no End crystal in sight within 64 blocks of this read')"}}
```

This example covers visible crystals only. A release is not a hit. A fresh
entity read shows which tracked crystals remain.

## Problems And Handling

- **`blast_exceeds_budget`** means no shot was fired. The opening may have
  changed. A different angle, distance or cover changes the cost.
- **Pillar or descent stopped:** read the returned position and reason; try
  another side or another way, not the same attempt unchanged.
- **Being thrown / falling:** see `end-dragon-fight`.

## Cautions

- An exploded crystal comes back only if the dragon is summoned again.
