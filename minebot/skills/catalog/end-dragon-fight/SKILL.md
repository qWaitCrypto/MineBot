---
name: end-dragon-fight
description: Read this before or on entering the End when the goal is the Ender Dragon. How the fight works (crystals heal it, it is killed at its head while it perches) and what in the End takes the Body's life (its breath, its charges and wings, endermen, the void).
tools:
  - read_nearby_entities
  - read_state
  - move_to
  - ranged_attack
  - engage_entity
  - consume_item
  - pillar_up
  - dig_down
  - place_block
  - use_on_block
  - equip_item
  - set_walk_gaze
  - set_movement
---

# End Dragon Fight

## Purpose

Kill the Ender Dragon. This skill is knowledge of how the dragon and the End
behave; the plan is yours, made from what you see, and the Body and Decision
do the moment-to-moment moves inside it.

## Done When

- The dragon is gone from a fresh entity read and does not reappear, and the
  exit portal in the middle of the island is open.
- A hit, an explosion or a low health number is not a kill.

## Approach

### How the fight works

- **Crystals heal it.** An End crystal on top of an obsidian pillar heals the
  dragon 1 health every half second whenever the dragon is within about 32
  blocks of it, whatever the dragon is doing: circling, flying in or
  perched. A circle can bring the dragon back into healing range after
  a perch elsewhere. Four seconds of healing can undo a diamond sword
  blow on its head (7 health). Time in melee also exposes the Body to
  breath and wing pushes. Breaking the crystal whose beam is healing the
  dragon deals 10 damage to the dragon. See `end-crystals`.
- **Arrows are finite.** What you carry into the End is all you have; a
  death does not bring more. An open crystal takes one to three. While a
  crystal heals the dragon, arrow damage can be restored.
- **It is killed at its head while it perches.** The dragon lands on the exit
  portal and perches there for a while. A sword blow on its head does full
  damage, on the body or wings a quarter; arrows glance off a perched dragon.
  A perch ends after it takes about 50 damage, so a few perches of blows on
  the head kill it. Once no crystal stands, arrows at the flying dragon do
  damage too (at the head, full; elsewhere a quarter).
- **Read its phase.** `read_nearby_entities(match="ender_dragon", radius=64)`
  returns `phase`, `phase_id` and `projectiles_glance` on the dragon's row.
  `pos` tracks its body, `head_pos` its head when measured. A low altitude or
  a small `distance` to a wing alone tells you little about a sword strike.
  Circling high, it does not come at anyone. Flying in and landing, it comes
  down onto the exit portal; perched and looking around, it turns on whoever
  is nearest within 20 blocks and breathes fire at them, and with nobody that
  near it takes off after about 5 seconds and charges the nearest player
  within 150 blocks. A charge's blow throws a Body tens of blocks.
- **A blow up high is a fall.** Each touch of its breath pushes the Body
  about half a block out from the cloud, and a charge or a wing throws it far.
  On a pillar top, a tower or any edge above a drop, one hit can send the
  Body over; most deaths in this fight are that fall, not the blow. The
  perched dragon is fought from the ground in front of its head, never from
  a pillar or a raised edge.
- **Climbing to a crystal.** First check the firing angle from the ground.
  For a cage, `ranged_attack` with a pickaxe in the hotbar can open its own
  gap. Preserve cover below the arrow. A clear opening at the crystal's base
  can expose the whole Body to a lethal blast even in diamond armour. See
  `end-crystals` for reading the cost and choosing an angle.
- **A way down.** A climb between dives can put the pillar between you
  and the dragon. Check the column above your start cell with `read_blocks`.
  `pillar_up` breaks overhead blocks, which can take a long time under
  obsidian. On a narrow column the only dry way down may be the column
  itself. You can give Decision a descent with `update_life`, using the
  actual ground height and a condition specific to that column. For example
  `{"when":"on my column above a drop with the dragon approaching","then":"descend the column","call":{"tool":"dig_down","arguments":{"target_y":<ground y>}}}`.
  Retire the rule once down.
- **Its wings push.** While it is not perched, anything beside its wings is
  flung, off the island if the edge is near. Once no crystal stands,
  `engage_entity` on it holds the Body out of its push reach while it moves
  faster than a chase, and goes in when it stands still; while a crystal
  stands, the same call keeps the Body under its wings and breath for blows
  that are healed back.
- **Its breath lies on the ground** around the exit portal as clouds that
  take health every second through any armour. The frame says when the Body
  stands where the place takes health, and which steps end out of it.
- **Endermen** fill the End. A calm one does nothing. One turns on the Body
  when the Body looks it in the face, hits it, or blows up a crystal beside it
  (the game counts the blast as the Body's); arrows never hurt them. The ones
  the dragon's breath or wings hurt go after the dragon. An angry one hits
  hard; it is 3 blocks tall and cannot follow under a 2-high roof.
- **The Body's eyes are your setting.** `set_walk_gaze` `keep_off_faces`
  keeps every walk, shot and use from looking an enderman in the face (a shot
  whose line would pass a face waits or ends with `enderman_in_line` and
  where it stands); `look_down` keeps walks looking at the ground. A death
  ends both; STATE says which are on.
- **The void and the edge.** You arrive, and come back after a death, on an
  obsidian platform off the island's outer edge. Falling off the island kills.
  The frame says where the ground falls away beside the Body and which steps
  end at an edge.
- **Beds explode** when used in the End; one blown beside the dragon's head
  does heavy damage, and one blown where the Body stands hurts or kills it.

### Planning

- Arrive prepared (`end-preparation`). Read before acting: the dragon, the
  crystals, the endermen near you, where the edge is.
- Write the fight as ladder items, one stage each with its own "when", and
  mount the stage skills (`end-crystals`, `end-dragon-beds`) on the items
  that need them.

Use the dragon's current phase, crystal observations, ground and available
weapons when planning an attack. A wider entity read with
`match="end_crystal"` includes tracked crystals beyond shooting range.
Pillars outside the client's tracking range remain unknown.
Arrows can hit the flying dragon and glance off during a perch. The Body can
reach the head with `engage_entity` from the ground. `disengage_health`
gives a melee attempt an optional health floor.

- Write a short program: read the fight, take one step (one arrow, blows
  for about ten seconds, or one walk), then return. Decision can choose
  again on fresh facts when the dragon perches or takes off.
- After each stage read the dragon's health and the crystals again. If its
  health stops falling for a whole stage, the plan is wrong: change it, do
  not repeat the same item.
- Your standing rules reach Decision in every frame. A rule without a call
  is words Decision weighs; leaving a place that takes health is always on
  offer. Rules are conditions and intentions, not attack orders.
- Write a rule's condition in the frame's own words ("the Body is not
  standing in a place that takes health", "the ground falls away beside the
  Body"): the frame says what is seen as a place, not by its kind, so a
  condition naming a kind of cloud reads as never met and the rule fires
  inside it.
- To wait for healing use `until(lambda f: f.health >= 20, timeout=60, meanwhile='free')`.
  Other items can run during the wait; it does not keep the Body in cover.

## Routes

- **Sword and bow.** The head takes full melee damage during a perch.
  Arrows can hit the head during flight and glance off the perched dragon.
  Each remaining crystal can restore damage within its healing range.
- **Beds.** A blast beside the perched head damages the dragon. Crystal
  healing can replace the damage. `place_block` places the bed without
  triggering it. `use_on_block` triggers it from a chosen position.
  A solid block between the bed and the Body reduces exposure.
  `place_bed_and_sleep` attempts immediate use beside the bed, where the
  explosion can kill at full health. See `end-dragon-beds` for distances.

### A melee pass

A melee pass is an act, not a state the ladder can measure, so it runs as a
one-off program (`run_body_program`), not as a ladder item:

```python
engage_entity(target='ender_dragon', within=24, timeout_s=10)
```

The program makes a bounded melee attempt. Its return says nothing by itself
about a hit or a kill. `dig_down` can take the Body back down a known column.
Height alone does not identify a column or a landing. `move_to`, `consume_item`
and `ranged_attack` are separate actions for repositioning, eating and shooting.

## Problems And Handling

- **Thrown or falling.** Even from ground level a wing can send you far up.
  With `cushion_falls` on, the Body tries to pour and recover water on a
  lethal fall. A stream descent leaves its source at the top. An empty
  bucket gives no protection on the next launch. Without usable water the
  Body may spend one pearl and 5 HP if it can reach solid ground in time.
  Neither reflex rescues a fall into the void.
- **Death:** read the inventory, set your eyes and legs again, and rethink the
  plan from where the danger was. Do not repeat it unchanged.
- **Results are not progress:** a completed attack or walk says nothing about
  the dragon; its health and the crystals do.

## Cautions

- `move_to` a point below the ground you stand on digs down to it; give the
  surface y.
- The dragon egg and exit portal appear after the kill; there is no need to
  take the egg.
