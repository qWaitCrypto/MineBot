---
name: end-dragon-beds
description: Read this only when you choose beds over the sword for the perched dragon - damage it with exploding beds from behind cover, using the head-to-bed distance the frame reports.
tools:
  - place_block
  - use_on_block
  - equip_item
  - move_to
  - read_state
---

# End Dragon Beds

## Purpose

Deal heavy damage to the dragon with beds, which explode when used in the End.
With crystals still healing the dragon, the same blast may leave less
lasting damage. Its phase and distance to the bed determine exposure.

## Done When

- The dragon is dead (gone from the entity read; exit portal open).
- For one perch: the bed cell is empty and the dragon's health is lower.

## Approach

A perch gives the blast a nearby target. The exit portal is where the dragon
lands, and its edge offers space for an obsidian support with the bed's head
aimed toward the perch. Food, cover blocks and spare beds give you room to
recover and try another perch. The frame reports the head-to-bed distance.

A short distance gives the blast a better chance of hitting the head. A
solid block between the bed and the Body absorbs blast exposure. A stance
to the side and below it can give cover and keep the bed within 4.5 blocks
for `use_on_block`. Fresh health, phase and bed state show what the blast
did and whether another bed fits this perch.

## Routes

**Single bed per perch:** safest. One bed, one blast, back to cover.

**Several beds per perch:** more damage per perch at the cost of more
exposure and health while the dragon stays down.

**Bed as finisher only:** clear crystals with arrows (`end-crystals`), let the
dragon drop low with arrows, then one or two beds to end it.

## Problems And Handling

- **The bed is still there after use:** there is no observed explosion.
  The reported bed position and reach can explain an ineffective click.
- **Head never comes close:** move the next bed nearer to the portal centre;
  the distance in the frame is your guide.
- **You take blast damage:** the cover is wrong. Put a solid block between you
  and the bed, stand lower.
- **Dragon takes off:** stop placing beds; retreat from the portal and wait.
- **Health falling:** leave the portal area, eat, come back for the next perch.

## Cautions

- `place_bed_and_sleep` lies down beside the bed as soon as it is placed.
  Beds explode in the End and Nether, exposing the Body to the full blast
  from that position. Separate `place_block` and `use_on_block` calls let
  you move behind cover before interacting. The dragon lands on the exit
  portal, so standing on it exposes the Body as it arrives.
