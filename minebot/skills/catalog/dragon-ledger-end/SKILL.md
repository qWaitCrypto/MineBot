---
name: dragon-ledger-end
description: End equipment and combat mechanics for the Ender Dragon goal. Bow and arrow recipes, block counts for climbs, crystal healing, perch damage, timing, cover and the costs of replacing supplies. Related mechanics in end-dragon-fight.
tools:
  - craft_item
  - collect_resource
---

# Dragon Ledger: The End

## Purpose

The measured supplies include a bow, 64 arrows and 128 blocks. The amounts
are editable with `template` "dragon-ledger-end/<id>". Equipment carried
through the portal is available on arrival. Kit gaps, crystal healing and
opportunities to hit the head are separate observations. See
`end-dragon-fight`, `end-crystals` and `end-preparation`.

## Done When

The dragon is gone from a fresh entity read and the exit portal is open.

## Approach

- **Room to recover** (`end-preparation`). A bow and arrows cover open
  crystals, while blocks and a water bucket give options near pillars.
  Food, armour, spare pearls and a second kit by the respawn bed reduce
  the cost of long fights and a return after death.
- **Measured kit needs.** Spending arrows and blocks in the fight reopens
  their measured gaps. Pausing or retiring a stockpiling need changes
  which of those gaps can ask for work.
- **Terrain and targets.** `set_walk_gaze` can keep eyes off endermen on
  the walk from the arrival platform. The `crystals` item shoots visible
  crystals. A caged crystal may need an elevated shot through the bars.
  A climb exposes the Body to knockback, and the come-down rule of
  `end-dragon-fight` can offer a route down. Each standing crystal heals
  the dragon within about 32 blocks for 1 health per half second. Four
  seconds of uninterrupted healing can replace a 7-damage sword blow.
  A melee pass (`end-dragon-fight`) is a one-off program. The Body can also
  shoot during flight or use a bed blast from cover.
- **The kit at hand.** No call arranges the hotbar: the Body takes to hand
  what each call uses. A sword, bow, arrows, pickaxe, blocks, water bucket,
  food and pearls each occupy inventory slots. A chest can store spare tools.
- **Healing in cover.** `until(lambda f: f.health >= 20, timeout=60, meanwhile='free')`
  waits for health and leaves the Body available to other items. With
  `meanwhile='hold'`, ladder work cannot move the Body out of that cover.

## Routes

### The kit needs

```json
{"id": "bow", "intent": "a bow is in the inventory", "measure": {"count": "bow", "target": 1}, "why": "Arrows can damage open crystals and the flying dragon. A standing crystal can heal the dragon.", "program": {"code": "craft_item(item='bow', count=1, intent='a bow is in the inventory')"}}
```

```json
{"id": "arrows", "intent": "at least 64 arrow are in the inventory", "measure": {"count": "arrow", "target": 64}, "why": "One to three per open crystal; the rest for the dragon.", "program": {"code": "craft_item(item='arrow', count=4, intent='4 more arrow are in the inventory')"}}
```

```json
{"id": "blocks", "intent": "at least 128 whole blocks are in the inventory", "measure": {"count": "blocks", "target": 128}, "why": "Pillars to the caged crystals, bridges, and walls against breath.", "program": {"code": "collect_resource(item='cobblestone', count=128, intent='128 cobblestone are in the inventory')"}}
```

Feathers come from chickens and flint from gravel; string from spiders at
night. One flint, stick and feather make four arrows, so 64 arrows
cost 16 of each. A bow takes three string and three sticks.

## Problems And Handling

- **A death in the End.** A respawn bed and spares shorten the return.
  Death resets walk gaze, and the last known hazard may still be there.
- **The dragon's health stops falling.** A standing crystal can undo
  damage. The head is the sword's effective target during a perch.
- **Thrown off a pillar.** A route down and cover reduce exposure while
  waiting for a shot.

## Cautions

- Knockback near pillar tops and edges can send the Body into a long fall.
- Beds explode in the End. The blast reaches the Body at the bed without cover.
- A pearl teleports the Body to the impact point. Visible ground gives a known landing.
