---
name: end-preparation
description: Read this once the End portal is found (or nearly) and before jumping in - what to carry, where to set the respawn bed and store spares, and how to come back after a death in the End. Hands over to end-dragon-fight.
tools:
  - read_inventory
  - craft_item
  - smelt_item
  - collect_resource
  - store_items
  - take_items
  - place_block
  - go_to_bed
  - equip_item
  - move_to
  - read_state
---

# End Preparation

## Purpose

Arrive with what the fight needs. The arrival platform is one-way. Until
the dragon dies, death is the only way out. In a one-life challenge, keep
the supplies you need with you and skip all respawn preparations.

## Done When

- The inventory holds the kit below, or a version you chose and wrote down,
  with the reasons for what you left out.
- If a retry is allowed and worth preparing, a bed near the portal
  can set your respawn point. A nearby chest can hold spare gear and food.
- Then mount `end-dragon-fight` on the ladder item that kills the dragon,
  and go in.

## Approach

**Entry.** `move_to(through_portal=True)` crosses the nearest loaded portal
within 16 blocks. Give `pos` on an observed `end_portal` block to choose the
portal. The Body finds a lip and steps into an open part. A horizontal
`xz` walk can build a floor over the opening. Check the arrival dimension
and the ground beside the arrival point before moving again.

**Example kit.** Full diamond armour, sword and pickaxe, bow and two stacks
of arrows, four stacks of cobblestone and two of obsidian, two water buckets,
a stack of cooked meat, 16 golden apples and 16 pearls. The bed route used
20 beds. A diamond pickaxe lets the Body dig out of a buried arrival
platform. Extra gear costs preparation time and inventory slots.

**Supplies.** Arrows use flint, sticks and feathers. Beds use wool and
planks. Each golden apple costs eight gold ingots and an apple.

**Recovery near the portal.** A bed near the stronghold cuts the return
trip. `go_to_bed(bed_intent="set_spawn")` checks for a respawn message even
by day. `place_bed_and_sleep` retrieves the bed afterwards, so it cannot
serve as a lasting spawn. A nearby chest can hold spares for equipping on
return. A death can drop the carried kit into the void.

**Gaze.** `set_walk_gaze(keep_off_faces=true)` reduces accidental enderman
aggro. A death resets the gaze setting. `end-dragon-fight` covers the fight
and terrain.

## Routes

### Sword route

A perched dragon takes full melee damage on the head. A sword is reusable.
Armour absorbs part of the damage taken in reach. Open crystals can be hit
by arrows. A climb to a caged crystal consumes blocks and exposes the
climber to knockback. Standing crystals can heal either kind of damage
to the dragon. See `end-crystals` and `end-dragon-fight`.

### Bed route

A bed beside the perched head explodes when used. Each attempt costs a
bed (three matching wool and three planks), space in the bag, timing and
cover such as obsidian. The explosion also reaches an exposed player.
See `end-dragon-beds`.

## Problems And Handling

- **Supply gaps.** Arrows pay for shots and blocks for climbs. Food
  supports healing, pearls move the Body and golden apples add absorption.
  A larger kit takes longer to gather. Armour, a sword, a bow, arrows,
  blocks and water each occupy space.

- **The inventory is full.** Leave tools you will not use in the End (axe,
  shovel, hoe, spare pickaxes) in the chest.
- **You died in the End and woke at the world spawn.** The bed by the
  stronghold was gone, or you never slept in it. Walk back with the spares
  from home. Next time sleep in the stronghold bed.
- **You died in the End and woke at the stronghold bed.** Take the spare
  set, equip it, and check STATE for settings the death turned off (the gaze,
  the movement). Go back in only with a plan for what killed you.
- **Endermen near the portal room.** Eyes off their faces, and stand under a 2-high
  roof if one gets angry. Read `ender-eyes-stronghold`.

## Cautions

- Losing the only set you own adds the cost of replacing it before another attempt.
- An open stronghold portal at night leaves any nearby surface approach exposed to mobs.
- The current inventory is evidence for what the trip can draw on.
- `wiki_read` "Ender Dragon" and "End" give the version facts (26.1.2).
