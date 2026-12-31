---
name: nether-expedition
description: Nether travel and search coverage, fortress terrain, blaze drops, piglin bartering and portal links.
tools:
  - equip_item
  - explore_for
  - search_for_block
  - search_for_entity
  - read_nearby_entities
  - move_to
  - engage_entity
  - ranged_attack
  - raise_shield
  - place_block
  - pillar_up
  - discard_item
  - pickup_items
  - set_walk_gaze
  - consume_item
  - read_state
---

# Nether Expedition

## Purpose

Relate travel, combat and trading to the resources or discoveries you need.
One blaze rod makes two powder. One eye uses one powder and one pearl.
Thrown eyes can break and some portal frames already contain eyes.

## Done When

Compare what you collected or stored with your intended outcome.
A kill or trade can leave the drop on the ground.

### Home and expeditions

A portal near home makes the way back short. A far bed or portal is
useful when it shortens a different leg. Check whether armour is worn, food and blocks are carried,
and where spares are stored. These are facts about the trip, not a universal kit.

## Approach

Nether and Overworld X/Z coordinates scale 1:8. Links can be asymmetric.
PLACES records portal endpoints. Nearby portals can share a destination.
Water evaporates here. Cobblestone resists ghast fireballs. Lava destroys
many dropped items. Away from loaded chunks the drop timer pauses.
`set_walk_gaze` can keep your eyes down near endermen. Death resets gaze.

## Routes

### Finding a fortress

`explore_for` walks without digging or building. A blocked direction
describes that walking route. `explore.by_direction` reports obstacles.
Tunnels, bridges and a changed vantage point alter the accessible ground.
Scanning from the same place repeats coverage. `nether_bricks` can be
detected through rock.
- `explore_for` with `block_targets: ["nether_bricks"]` looks while it
  walks. `search_for_block` reads a box even inside netherrack and basalt.
  `search_radius` sets the X/Z half-width and `y_radius` sets the vertical
  half-height, each up to 64 blocks. Omitting `y_radius` limits it to 16.
  `coverage` gives the actual bounds and missing chunks. `search_history`
  lists previous scans. `search_history(view="coverage")` adds aggregate bounds.

### Blazes

- Blazes fly, shoot three fireballs in a burst, and do not take fire damage.
  Without Looting a player kill drops 0 or 1 rod. Fireballs can ignite you,
  and water does not work in the Nether.
- A wall two blocks high stops fireballs; a one-block gap in it still lets a
  blow or an arrow through. A raised shield (`raise_shield`) facing the
  fireballs stops them too.
- A high hovering blaze may need a clear bow shot. For lower targets,
  `engage_entity` handles approach. `within` bounds initial target selection.
- A blaze spawner is a renewable source of rods while you stay nearby.
  Mining it permanently stops its waves and gives no rods. Weigh the
  remaining shortage against the pressure of another wave. Moving away
  pauses it. A low ceiling limits flight. A bend
  or short wall can expose one target at a time. From cover, a step
  forward may bring a target within sword reach. Moving away down a
  straight corridor can leave the entire corridor exposed.
- `sweep=False` limits pursuit after a kill. Shield cover extends
  to ordinary walking by default. Compare inventory after combat.
  `pickup_items(expected_items=['blaze_rod'], radius=32)` can approach
  a distant drop directly and check the bag. Choose the radius you want to search.

- This optional ladder example delegates one attempt. Choose its start conditions for the situation.

  {"id": "blaze-rods", "intent": "at least 6 blaze_rod are in the inventory or the home chest", "skills": ["nether-expedition"], "measure": {"count": "blaze_rod", "target": 6, "include_stored": true},
   "program": {"code": "engage_entity(target='blaze', sweep=False)"}}

### Bartering

Wearing gold keeps ordinary neutral piglins calm. Mining gold and opening
chests can provoke them. Brutes attack even through gold armour.
`discard_item` can offer a gold ingot to an adult piglin. The item it
throws back varies. `pickup_items` and an inventory delta confirm a gain.
Endermen also drop pearls.

## Problems And Handling

Overlapping shots and melee depend on sight lines and footing. A bend can
isolate targets. Fire continues after breaking sight. In lava Decision can
choose to leave it. An old retreat order can interrupt a new approach.

## Cautions

A bed explodes in the Nether. Hitting a zombified piglin can anger a group.
Blaze rods cannot be had on peaceful because blazes do not spawn. Flint and steel relights an intact portal.
