---
name: evidence-led-exploration
description: Choose where to search from environment observations, Minecraft knowledge and the ground already covered; search while travelling.
tools:
  - explore_for
  - move_to
  - observe_environment
  - read_state
  - collect_resource
  - engage_entity
  - mine_block_collect
---

# Exploration

## Use When

The Body perceives about 64 blocks. When nothing useful is in that range,
decide where to search. `observe_environment` gives compass sectors, biomes,
heights, water, difficulty, surface or underground position, nearby
entities, and `covered`: per direction, how many cells the Body's searches
have seen, how far out, and how long ago. Samples are loaded client facts;
gaps remain unknown.

## Do Not Use When

Act on an already known useful target instead of searching again. Stop when
the goal is complete or the user cancels it.

## Method

For a chosen waypoint, `move_to(xz=[x,z], radius=r)` measures arrival
horizontally. It allows any height, including underground. A specific
`pos=[x,y,z]` can require digging or building to reach that height.

`explore_for` walks without stopping toward the nearest ground the Body has
not seen, looks for the targets while it walks, and ends when one is in
sight. One call walks the whole frontier; it is not a leg in one direction.
It does not dig or build.

Where a thing lives is your knowledge. The hints shape where it walks first,
not where it may go:

- `direction`: one of the eight compass names.
- `space`: `surface` keeps to the open surface; `cave` keeps to the current
  height; `any` follows any reachable route.
- `biome`: part of a biome name, such as `plains` or `warped_forest`. It
  works where the client has that ground loaded.
- `dark`: prefers ground at light 7 or less. It is a search bias. Common
  Overworld hostiles need block light 0 and sufficiently low sky light.

`sight` (16 to 64, default 48) is how far it looks while walking.
`max_distance` (default 512) is how far from where the call starts the
Body may get, in a straight line, and `timeout_s` (default 240) how long it
may take. The next call starts where the Body stands. A recent heading
can guide it forward. A biome or direction alone guides travel until the
budget runs out. To stop on a find, give block or entity targets, including
tags such as `block_targets=['#logs']`.

A direction in unknown terrain is a hypothesis, not evidence that a sheep,
ore or structure exists there. Check difficulty and time before relying on
natural mob spawning.

## Evidence Of Success

On `found`, `r.target` holds the match (kind, name, pos, distance).
`r.position` is where it was seen. `r.final_position` is where you stopped.
A match can be visible at the start and still be far away. Approaching
and collecting it take separate actions. `report(r)` includes the search
observations even on `budget_spent`.

The result's `explore.by_direction` gives, per compass direction from the
start, the ground seen now and before, how far it reached, what blocked it,
and the biomes. `explore.creatures_seen` lists what was met on the way;
`explore.walked` is the path walked and `explore.net` how far the Body got
from the start.

`r.coverage` also gives `biome_samples` at surveyed cells. Each
`creature_samples` entry is a sighting of one individual, with its position
and age in seconds when the search ended. Check again on arrival.

## Failure And Adaptation

- `budget_spent`: the ground seen is kept with the world, so a later call
  goes on from there. A wider budget, another hint or another goal are all
  open.
- `no_route` or `nothing_unseen_in_reach`: no walk leads to unseen ground
  from here. A tunnel, a bridge, a boat, or `move_to` a chosen point opens
  new ground.
- Ground seen less than `revisit_after_s` ago (default 900) is excluded
  when picking new frontiers. A path can still cross it and targets there
  can still be seen. A smaller value reopens old ground for exploration.
- Coverage is kept across target lists. Ground seen while looking for one
  thing was seen; what it held for another target is in the result only if
  that target was asked.
- Ordinary chat does not cancel travel; explicit cancel does.

## Boundaries

All physical movement and pathfinding use the upstream Baritone Body.
Environment sampling does not claim to observe unloaded terrain.
