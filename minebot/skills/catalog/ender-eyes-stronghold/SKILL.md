---
name: ender-eyes-stronghold
description: Read this when blaze rods are in hand (or coming) and the next need is ender pearls, eyes of ender and the stronghold - hunting endermen safely, crafting eyes, throwing them and crossing two throws, entering the stronghold and filling the End portal.
tools:
  - set_walk_gaze
  - engage_entity
  - search_for_entity
  - read_nearby_entities
  - pickup_items
  - craft_item
  - use_item
  - move_to
  - explore_for
  - dig_down
  - search_for_block
  - use_on_block
  - read_nearby_blocks
  - read_state
---

# Ender Eyes And Stronghold

## Purpose

Eyes of ender give bearings toward a stronghold and fill empty portal
sockets. A fully empty frame takes twelve eyes. A throw has a one-in-five
chance to break an eye. Fifteen pearls and eight rods yield up to fifteen
eyes with one powder left, a margin of three over an empty frame.
Flight reports and the gaze setting have test coverage. A flight report
alone cannot verify a portal location.

## Done When

- The End portal in the stronghold is lit (all 12 frame blocks hold an eye),
  and the Body stands next to it. `read_nearby_blocks` shows `end_portal`
  blocks inside the frame.
- Pearls, powder and eyes count once picked up or crafted, in the inventory
  or in a chest.
- A crossing point of two throws is a guess about where the stronghold lies,
  not a found stronghold. Only the portal room counts.

## Approach

**Materials.** Endermen drop 0 to 1 pearl each. Bartering can also yield
pearls. Each eye costs one pearl and one powder, and a blaze rod gives two
powder. `craft_item` with `ender_eye` can make the powder along the way.

**Bearing evidence.** `use_item` with `ender_eye` reports `thrown_entity`
with `direction`, `yaw_degrees` and `ended`. A dropped eye is picked up
by the throw itself: `thrown_entity.retrieval` gives the eye count before the
throw, after it and after retrieval, `came_back`, or `why_not` (not_found,
out_of_reach, time_ran_out); `retrieve: false` leaves it lying. A shatter
consumes it. From the second throw on, `thrown_entity_crossing` gives a
crossing with `uncertainty_blocks`, or says no crossing can be read and how
far apart sideways the throws were. Near the stronghold, the eye can fly into
the ground.

A bearing gives horizontal coordinates. For an overland waypoint
`move_to(xz=[x,z], radius=r)` accepts any arrival height, including a cave.
A guessed Y in `pos=[x,y,z]` can cost a pillar or a tunnel. Check the actual
ground and compare the next throw with the remaining uncertainty.

**Portal evidence.** Stronghold brick variants and `end_portal_frame` are
search targets. The frame sits over lava, with a silverfish spawner near it.
Empty frames consume an eye each via `use_on_block`. A block read showing
`end_portal` inside the ring confirms activation. When ready to cross,
`move_to(pos=p, through_portal=True)` takes an observed `end_portal` cell.
An `xz` walk can bridge over it. Entry changes dimension and limits escape,
so the kit and respawn facts in `end-preparation` matter.

## Routes

### A. Hunting endermen in the Overworld at night
- Endermen spawn at night on open dark ground across the Overworld, where
  the block's light is 0. They come few at a time and spread out, so one
  standing spot sees few. Ender pearls drop where they die.
- `explore_for` with `entity_targets: ["enderman"]`, `space: "surface"` and
  `dark: true` walks wide open ground at night and stops when one is in
  sight. Deserts and plains give long sight lines. Walking at night meets
  the other night mobs too: zombies, skeletons, creepers and spiders.
- Coverage is kept with the world. Endermen move and spawn, so a smaller
  `revisit_after_s` walks ground already seen again.
- Set `set_walk_gaze` first: `keep_off_faces: true` keeps every walk, shot
  and use from looking an enderman in the face, and `look_down: true` keeps
  walks looking at the ground. A look at an enderman's face angers it. A
  death turns the settings off; STATE says so; set them again.
- To fight one: health full, armour on, sword in hand. Stand under a roof
  two blocks high, such as a dug-out hole or a doorway with a block above.
  Endermen are three blocks tall and cannot follow you in. Then
  `engage_entity` the one you have angered. Fight one at a time: in the End,
  two angry endermen killed a full-health Body in 7 seconds.
- Arrows do not hurt endermen; they teleport away. Rain and water hurt them,
  and they teleport off.
- Do this from a home or a sealed spot you can go back to. It is still a
  night outside. Read `hostile-survival`.

### B. Warped forest in the Nether
- Many endermen live there, and few other mobs do. Soul sand valleys hold
  them too, beside skeletons and ghasts. `explore_for` with `biome:
  "warped_forest"` walks that ground first where the client has it loaded.
- Check food for the hunt and return trip. Walk open ground looking for one
  on your level. Move on when the area is empty.
- With health and gear to spare, use `engage_entity` on one isolated enderman
  on clear, level ground. A nearby two-high doorway also works. Check sword
  reach from cover before spending time building a shelter.
- A survey with `read_nearby_entities(match="enderman", radius=64)` filters before
  the result limit. Check `in_sight` for a clear eye ray. Nearby walls, trees
  and even a low roof edge can hide a tall mob's eyes while its body is in
  sword reach. Change the viewing angle or choose another target if blocked.
- From cover with a clear view, briefly set `keep_off_faces: false` and use `watch_entity` on one
  target's head with `until_aggressive=True`. Restore face avoidance. Check `distance_change`
  and sight. Aggression alone does not prove it can reach you. A clear path
  for a player may be too low for a taller mob. To keep cover while a target
  approaches, `engage_entity(target=id, hold_position=True)` waits and strikes
  within reach. Collect any drops separately when safe.
- On `not_reachable_without_breaking` or `no_route_found`, skip that UUID
  for this pass and look elsewhere. Check `r.drops` after a kill. If pickup exhausted its candidates,
  only call `pickup_items` again on evidence of a remaining drop. Check inventory before searching again.

### C. Bartering
Gold to piglins, as in `nether-expedition`. It is slow, because few trades
give pearls, but it carries no gaze risk.

## Problems And Handling

- **An enderman is angry at you and you did not mean it.** Either the gaze
  was level, or you hit it. Get under a 2-high roof, or stand in water if
  any is near. Do not run in the open: it teleports next to you.
- **Decision's own moves may still look up.** The look-down setting covers
  your calls, plans and Decision's moves. Earlier, Decision's step moves
  angered endermen. If anger keeps happening while you
  stand, look at STATE for the gaze line.
- **Several endermen in view.** Calm endermen need nothing. Do not write a
  rule like "move away from every hostile". That rule walked the Body off
  the End island. Anger one at a time.
- **The eye result says `use_unverified`.** It says this even when the eye
  flew; this is how the result reads a thrown item. Read `thrown_entity` for
  the direction, and the inventory for how many eyes are left.
- **No crossing can be read.** The bearings differ by no more than a bearing
  can be off. Distance walked along the bearing adds no sideways spacing; the
  result states the spacing a crossing at a given range needs.
- **The eye hits terrain at once.** Throw from open ground or a hilltop. A
  test had to raise the throw to Y 180 to clear terrain.
- **A thrown pearl is a teleport, not an attack.** In the End a pearl thrown
  toward the island centre landed the Body in the void. Throw pearls only at
  solid ground you can see, and never repeat a pearl throw without reading
  where the first one put you.
- **Silverfish** come out of stone bricks and the spawner. Kill the spawner
  room's silverfish, or break the spawner with a pickaxe, before you fill the
  frame.
- **Lava under the portal frame.** The portal room has a lava pool under the
  frame. Do not walk inside the ring until the portal is lit, and fill the
  frame from outside.

## Cautions

- Count eyes before you leave home. Carry spare pearls and powder.
- Mark the stronghold and the portal room in memory and your places
  (`update_life` places). After a death you will need to come back.
- Do not throw your last eyes for direction. Keep 12 minus the frame's
  filled count for the portal.
- Exact facts (eye break rate, stronghold rings, room layout in 26.1.2):
  `wiki_read` "Eye of Ender" and "Stronghold".
