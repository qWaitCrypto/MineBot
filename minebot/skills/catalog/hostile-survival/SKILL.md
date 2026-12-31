---
name: hostile-survival
description: Mob reach, exposure, beds, healing, posture and recovery. Includes cover, sleep, tunnel and rest templates.
tools:
  - read_block
  - read_nearby_entities
  - collect_resource
  - read_state
  - observe_environment
  - place_block
  - go_to_bed
  - place_bed_and_sleep
  - equip_item
  - consume_item
  - engage_entity
  - move_away
  - pillar_up
  - dig_down
  - dig_up
  - go_to_surface
  - store_items
  - take_items
  - pickup_items
---

# Hostile Survival

## Purpose

Assess what can actually reach the Body and the cost of acting or waiting.

## Done When

Check the effect you intended against the new position, threats and health.

## Approach

### The clock and where mobs spawn
- A `dusk` BODY_EVENT gives the time until night. Programs read
  `facts.time % 24000`. Sunset starts at tick 12000. The nominal night
  (13000–23000) takes 8 minutes 20 seconds at 20 ticks per second. The
  Body's night phase runs to 23460. Sleep and spawning have separate windows.
- Common Overworld hostiles can spawn where block light is 0 and sky light
  is low enough. Caves can spawn them at any hour. Torches remove spawnable
  spots within their light. Walls change who can already reach the Body.
  The clock does not clear a cave.
- In daylight zombies and skeletons burn (unless shaded or helmeted) and
  spiders leave a player alone unless hit; creepers stay as they are.
  Phantoms come to a player under open sky at night who has not slept for
  three nights or more; move_away does not lose them.

### Beds and the respawn point
- Sleep advances the clock when the server's sleeping-player requirement
  is met. It works at night or in a thunderstorm, subject to nearby monsters.
  A bed in the Nether or End explodes when used.
- `go_to_bed` accepts bed_intent values `approach`, `set_spawn` and `sleep`.
  Daytime sleep returns `bed_not_night`. `place_bed_and_sleep` recovers the
  bed afterward, so its respawn point no longer works.
- A held wait keeps every other item off the Body. A free wait lends it
  to other work. The clock and the actual line of fire change independently.

### Equipment and food
- `Wearing` shows the armour in use. `engage_entity` draws a melee weapon
  from the bag. See `mob-fights` for damage, blows and drops.
- At food 6 or below the Body cannot sprint. Natural healing needs food
  18 or more. It normally restores 1 HP per 4 seconds and is faster at
  food 20 with saturation. At food 0 hunger takes health.

### Rules

`update_life` rules give Decision options. Use `where` for measured conditions.
`facts.exposure_here` includes estimated routes and shots. Check its
`sources` against sight lines and recent damage. `facts.hurt_here` covers
the ground itself. Conditions can change between planning and acting.

### Posture

`update_life` changes the fields you supply. A null field restores its default.

```json
{"safe_within_s": 10, "safe_max_damage": 0, "better_by_s": 1, "health_time_price_s": 4, "step_damage_cap": 2, "reask_sooner_by_s": 1, "melee_order": "creeper_last", "meet_threats": "defend"}
```

- `safe_within_s` and `safe_max_damage` describe tolerated exposure.
  An individual move may override them with `until: {within_s, max_damage}`.
- `better_by_s` measures time gained by retreat. `reask_sooner_by_s`
  measures a change in time to contact. `health_time_price_s` prices a
  health point in walking seconds. `step_damage_cap` limits a single cell.
- `melee_order` selects unnamed targets. `meet_threats` expresses a
  preference for `defend`, `keep_away` or `fight`. Direct combat calls
  work with all three. With `creeper_last`, `engage_entity` targeting
  `nearest_hostile` can choose a creeper when no other hostile is near.
  With `nearest`, distance decides. A project stance can persist after the work ends.

## Routes

`shelter_in_place(action="seal")` can spend blocks, dig down or move to dry
ground. Automatic seals reserve obsidian and metal or gem blocks.
`action="look_out"` opens a temporary port in an owned wall. A closed wall
breaks sight while enemies can remain just outside. A move can dig through it.

### Cover
`dig_down` two or three blocks, then `place_block` above your head to
seal out walkers. The shaft can open into a cave.
`pillar_up(blocks=3)` climbs three levels and leaves line of sight to
archers. Allowed materials can be mixed. To choose them, pass
`scaffold_blocks=['dirt','cobblestone']`. Sand needs support underneath.
To exit a hole, allow the walk to dig through.

A closed hole stays closed only while nothing walks the Body out. To keep the
Body in it, give the program a scope: `run_body_program` with
`constraints_delta` (or `apply_constraints`) adding a box around the cell.
The reflex layer and your ladder keep working inside the box; a move out of it
is stopped. `until {"next_edge": "day"}` ends it when day comes;
`timeout_s` is the hard deadline (a night is about 500 s, dusk to day
about 600 s).
Inside a scope `collect_resource` gathers only what lies inside the box.
`mine_block_collect` on a block within reach still runs; the rest of the ore
vein or trunk it takes along is cut at the box. `dig_down` ending inside the
box still runs.

```json
{"add": {"cover": {"dimension": "overworld", "min": [x, y, z], "max": [x, y + 1, z],
  "until": {"next_edge": "day"}, "timeout_s": 780}}}
```

### Templates

`cover` digs three blocks down in the Body's own shaft and places a carried
block above its head. To go to a known bed, use
`go_to_bed(bed_intent='approach')`.

```json
{"id": "cover", "intent": "the Body stands in its own shaft with a block above its head", "skills": ["hostile-survival"], "measure": {"holds": {"open_sky": false}},
 "program": {"code": "if not facts.get('position'):\n    report('no position read')\n    return\nif not dig_down(target_y={'below_body': 3}, max_steps=3, intent='the Body stands three blocks below where it was'):\n    return\nreturn place_block(pos=facts.block_pos.above(2), block_type={'carried': 'blocks'}, intent='a block closes the shaft above the head of the Body')"}}
```

`sleep` uses a recorded bed whose block still stands, or a carried one;
its measure is day again.

```json
{"id": "sleep", "intent": "it is day again, the night slept through in a bed", "skills": ["hostile-survival"], "measure": {"holds": {"daylight": "day"}},
 "program": {"code": "try:\n    bed = read_block(pos={'known_block':'bed','within':64})\nexcept ProgramError:\n    bed = None\nif bed and isinstance(bed.got,dict) and (bed.got.get('data') or {}).get('type','').endswith('bed'):\n    go_to_bed(search_radius=64, bed_intent='sleep', intent='the Body sleeps in its own bed')\n    return\nif facts.get('inventory') is None:\n    report('no inventory read')\n    return\nif any(k == 'bed' or k.endswith('_bed') for k in facts.inventory):\n    place_bed_and_sleep(intent='the Body slept and the bed is back in the inventory')\n    return\nreport('no bed placed within 64 blocks or carried')"}}
```

`tunnel` digs down up to 20 blocks a run until y 16; a copy with another
number stops elsewhere. The Body places carried torches as it digs in low
light (`torches_placed`). Height says nothing of a cave opening.

```json
{"id": "tunnel", "intent": "the Body stands at y 16 or lower in its own shaft", "skills": ["hostile-survival"], "measure": {"holds": {"y": {"at_most": 16}}},
 "program": {"code": "if not facts.get('position'):\n    report('no position read')\n    return\ny = int(facts.position.y // 1)\ndig_down(target_y=max(16, y - 20), max_steps=20, intent='the Body stands up to 20 blocks lower in its own shaft')"}}
```

`rest` waits for health and lends the Body to other work. A roof by itself
says nothing about exposure. A held wait, after a Body step, keeps other
ladder work from taking the Body for the duration of the wait: what it buys is
the Body staying put (in cover, guarding), and a wait for daylight or dusk
that needs neither is free.

```json
{"id": "rest", "intent": "the Body rests until its health is full", "skills": ["hostile-survival"], "measure": {"holds": {"health": {"at_least": 20}}},
 "program": {"code": "if not until(lambda f: f.get('health',0) >= 20, timeout=600, meanwhile='free'):\n    report('health stayed below 20 for 600 s')", "timeout_s": 610}}
```

## Problems And Handling

A retreat that leaves the attacker in reach has gained little. Walls block
shots, and knockback can interrupt a creeper fuse. Check remaining exits.
A pillar changes melee reach while leaving a clear shot for archers.

## Cautions

Below food 18 waiting alone cannot heal. Drops expire after about five
minutes in loaded chunks. A death notice records the location and inventory.
`pickup_items` can recover surviving drops, `take_items` retrieves stored spares.
