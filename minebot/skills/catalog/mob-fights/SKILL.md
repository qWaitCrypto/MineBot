---
name: mob-fights
description: Read this before a fight with hostile mobs, and again when a fight cost much health - what engage_entity does by itself, how each kind of mob fights, and what changes the outcome.
tools:
  - engage_entity
  - ranged_attack
  - raise_shield
  - set_movement
  - set_walk_gaze
  - equip_item
  - consume_item
  - move_away
  - pillar_up
  - dig_down
---

# Mob Fights

## Purpose

How fights go: what the Body does in one, how each kind of mob fights, and
what changes the outcome. Which mob, when, and from where is your choice. The Body does the
footwork once `engage_entity` starts.

## Done When

- A fresh entity read shows no hostile mob left within reach, or none that
  is coming at the Body.
- Health and food are back up (eat), or the Body is behind a wall to rest.

## Approach

Decision can choose engagement, target, range, movement, recovery and
authorized methods while you think. Its choices depend on the scene.
Your stance explains what makes this fight worthwhile, which costs
matter, and where to regroup. A survey alone leaves the Body defending
itself while the opponent gets time to act.

A fight has a tempo. When nearby enemies keep arriving, finishing a
reachable opponent can reduce incoming damage more than moving back.
A shield buys time to close or change angles. Waiting in the same firing
line costs durability. A corner can isolate one opponent and give time
to eat. Distance alone leaves a shooter dangerous. Check actual drops,
health, lines of fire and wear before repeating the same approach.

An Agent-authored standing order uses a physical `where` predicate and a
generic Body call. The call is bound through the same argument and `where`
checks as every other Body rule. The shape is

```json
{"when":"health is low and a hostile is reaching the Body",
 "then":"retreat",
 "where":{"health":{"at_most":8},"hostiles":{"at_least":1}},
 "call":{"tool":"move_away","arguments":{"danger_pos":"nearest_hostile","from_hostiles":true}}}
```

The rule text remains the Agent's description. The Body reports the supplied
facts and executes the bound call. An immediate fuse, drowning, lava, or other
life-saving instinct remains a higher-priority fact and execution path.

When the position matters, `engage_entity(target=id, hold_position=True)`
waits for that target to enter reach, guards and swings without chasing,
building, stepping back or walking out to collect drops. Knockback and
emergency protection can still move you. For a small reach or sight adjustment
within the starting foot cell, use `stay_in_cell=True` instead. Both report
`target_distance` from eyes to hitbox, `max_range`, and any `short_by` or
`sight_blocked_by` on a missed opportunity.

What `engage_entity` does by default once it fights:
- It strikes when the sword is charged and the mob is within reach,
  measured from the eyes to the mob's box the way the game measures it.
- During recharge it can block contact attacks and step back where footing allows.
- It closes on a mob that shoots, stepping aside as each shot comes.
- It turns toward the shooter of an incoming ghast fireball and strikes
  when the ball comes within reach. A ball can explode against a ledge
  first and destroy the blocks underfoot.
- It waits for a mob that is coming, and walks up to one that is not.
  After a kill it can continue with other hostiles in sight within
  10 blocks. Approaching uses existing terrain. `allow_place` permits
  building a way across gaps and `allow_break` permits breaking through.
  `disengage_health` is an optional health floor.
- In a hostile melee the Body draws a carried shield into an empty off hand.
  It keeps any item already there. During pursuit it can close behind
  the shield while blocking an imminent hit. Nearby blasts also trigger cover.

Off-hand shield cover is on by default between actions, between bow
draws and on ordinary walking routes, including walking into melee.
The Body can turn to a ready shooter and step sideways or backwards along
the route. A shield takes time to raise, covers the front and slows travel.
An open escape may be quicker on foot with the shield down. Use
`set_movement(guard_shots=False)` to favor dodging and faster travel.
Death restores the default. In either mode the Body can raise a
shield during a visible draw if one arrow could kill it and the flight
leaves too little time to block. A raised shield can carry briefly into
the next action.

What changes a fight:
- Health at the start, a sword in the hand, armour worn, a shield in the
  off hand (`equip_item`).
- The ground: mobs knock the Body back, so a drop or lava within a few
  blocks turns a hit into a fall; dark ground spawns more mobs.
- How many reach the Body at once: a corner or a gap lets several come one
  by one.

## Routes

How each kind of mob fights:
- **Zombies, husks, spiders**: walk up and strike. Spiders climb walls.
  A baby zombie runs faster than the Body sprints.
- **Skeletons, strays, pillagers**: shoot from range and back off when the
  Body comes close, slower than it closes. A wall between breaks their
  line; several then come around it one by one.
- **Drowned with a trident** throw it from range, often from the water.
  Standing on the bank in their sight gets the Body speared again and
  again. Close on them where they come out, or get out of their sight.
  An `engage_entity` that ends with `struck_out_of_reach` means this: the
  mob keeps hitting the Body from where the walk cannot get; the same spot
  gives the same result.
- **Witches** throw a potion about every 3 seconds at a target within 10
  blocks, and walk after one that is farther. Against a Body not yet
  slowed and 8 or more blocks away the potion slows; against one with 8
  health or more and not yet poisoned it poisons; otherwise it harms, up to
  3 hearts that armour does not stop. A witch drinks to heal. About five
  iron-sword blows kill her. A slowed Body moving away stays inside her
  throw, and each throw then harms.
- **Creepers**: the fuse is about 1.5 seconds. Distance or breaking line of
  sight can interrupt it before detonation. A hit knocks it back. Arrows
  can hit from outside the blast radius.
- **Slimes and magma cubes** split into smaller ones when killed. A big one
  hurts on touch; the edge of reach is out of its touch.
- **Endermen**: a look at the face angers one (`set_walk_gaze` with
  `keep_off_faces` prevents that). An angry one teleports beside the Body.
  Arrows never hit it, and water hurts it. A space two blocks high keeps it
  out, because an enderman is three blocks tall.
- **Blazes** shoot fireballs in bursts of three that set the Body on fire.
  Cover stops a burst; between bursts there is time to close in.
- **Ghasts**: hit their fireballs back with `engage_entity`, or shoot them
  with a bow. Stand away from edges over lava, because a blast knocks the
  Body back.
- **Piglin brutes** always attack, and their axe hits hard. **Wither
  skeletons** wither the Body with each hit; a shield takes the hit it
  faces.
- **Hoglins** throw the Body up and back. Fight them away from edges.
- **Phantoms** dive from the air. Strike them as they come down; sleeping
  in a bed stops them from spawning.

## Problems And Handling

- Low health needs a place mobs cannot reach, such as a wall or a shaft, before eating.
- A fight that ends out of reach or without a path is evidence about this ground. Change the tactic.

## Cautions

Keep the encounter's current action long enough to land a hit, eat, or gain real distance. Do not alternate `engage_entity`, `consume_item`, and `move_away` on every frame. A rule with `where` may choose `fight` or `retreat`, while a fuse, drowning, lava, or a physically stuck route remains an immediate life-saving response.

### Damage and drops

Java Normal examples in HP (2 HP is one heart). Incoming values are
ordinary hits before enchantments, blocking or effects. Iron means all
four iron pieces worn (15 armour, no toughness). Outgoing counts assume
a full-health target with no extra armour and fully charged unenchanted
stone or iron sword blows, without critical hits.

| Mob | Incoming bare / full iron | Blows with stone / iron | Drops relevant to a goal |
| --- | --- | --- | --- |
| Zombie | 3 / 1.38 melee | 5 / 4 | Rotten flesh, occasional iron, carrot or potato |
| Skeleton | 3–5 / 1.38–2.50 per ordinary arrow | 4 / 4 | Arrows for shooting, bones for bone meal |
| Spider | 2 / 0.88 melee | 4 / 3 | String for a bow, rod or wool |
| Creeper | A close, exposed blast can kill through iron. Distance and blast exposure change the damage. | 4 / 4 | Gunpowder for TNT or rockets if killed without exploding |
| Enderman | 7 / 3.78 melee | 8 / 7 | Ender pearls for eyes or travel |

The Body reports current `body_blow` estimates, including `blows_to_kill`,
and alternatives for carried weapons where available. They use the target's
current health and armour and the weapon's remaining uses. Compare those
estimates with exposure, worn armour, current health and whether food
allows regeneration. A hostile in sight can be unrelated to the work.

### Timing facts

Action timing is reported in game ticks. Reference weapon cooldowns are 5
empty-hand, 13 sword, 17 pickaxe, 20 shovel or hoe, and 25 axe. Shield
activation takes 5 ticks, a full bow draw takes 20, and a creeper fuse is 30
ticks. The frame reports current cooldown, draw, shield, fuse, and projectile
arrival ticks. It also reports recorded source damage, target health, and
charged blows from the carried weapon. Unknown values stay unknown.

### Standing-order form

A standing order is an Agent-authored rule with a physical `where` predicate
and a generic Body call. Its arguments are bound to current facts.
The optional `valid_for` is `session` or `encounter`. `for_s` gives a time
limit in seconds. `until` ends the order when its fact predicate holds.
`version` identifies a replacement, and `reason` records the Agent's short
explanation. The live frame shows the active order id, version and lifecycle
in a bounded list. Expiry, replacement and trigger counts are trace events.

The fields fit together like this (the angle-bracket parts are the Agent's
own choice; the form implies no tactic):

```json
{"id":"<order id>","version":1,"valid_for":"encounter",
 "when":"<the situation, in the Agent's words>","then":"<what to do>",
 "where":{"<predicate>":"<its bound>"},
 "call":{"tool":"<a Body tool>","arguments":{"<argument>":"<value>"}},
 "reason":"<why>"}
```

The Body evaluates supplied facts, binds the call, and reports the result.
Encounter orders end with the encounter. Session orders end at their limit or
`until` condition.
