---
name: nether-portal
description: Portal geometry, frame repair with r.align, mined or cast obsidian, ignition and dimension crossing.
tools:
  - collect_resource
  - ensure_tool_for
  - use_on_block
  - place_block
  - read_nearby_blocks
  - move_to
  - store_items
  - read_state
  - clear_area
  - build_structure
  - build_cells
---

# Nether Portal

## Purpose

Build, repair or cross a Nether portal.

## Done When

Portal blocks confirm ignition. A change in the Body's dimension confirms crossing.

## Approach

A minimal frame takes ten obsidian. Corners can be other blocks.
A partial frame needs only the missing cells. A diamond or netherite pick
harvests obsidian. Water cools lava sources and can protect new drops from
lava beneath. `collect_resource(item="obsidian", count=10)` targets ten
in the bag. Mining lets you carry the frame to a clear site. Casting
avoids the pickaxe cost but takes a lava source per missing block.
Compare the source trips with the cost of getting the pickaxe.

## Routes

### Building with mined obsidian

This template is for a **new frame with ten carried obsidian** and four
solid corners. With insufficient stock it reports a pattern candidate.
Adapt the site or plane for repairs. build_cells can break existing
blocks to replace them, including those occupying the opening.

```json
{"id": "portal", "standing": false, "intent": "the Body stands in the_nether through its own portal", "skills": ["nether-portal"], "measure": {"holds": {"dimension": "nether"}}, "program": {"code": "site = None\nif site is None:\n    if not facts.get('position'):\n        report('Cannot lay out the frame without the Body position')\n        return\n    if facts.count('obsidian') < 10 or facts.count('cobblestone') < 4:\n        p = facts.block_pos\n        r = read_blocks(start=p.offset(-6,-5,-6), end=p.offset(6,6,6))\n        report('New frame kit incomplete. Nearby pattern candidate:', r.align([' OO ','O..O','O..O','O..O',' OO '], {'O':'obsidian','.':'air'},'vertical'))\n        return\n    p = facts.position\n    site = [int(p.x // 1) - 1, int(p.y // 1), int(p.z // 1) + 2]\nx,y,z = site\ncells = pattern(site, ['COOC','O..O','O..O','O..O','COOC'], {'C':'cobblestone','O':'obsidian','.':'air'}, 'xy')\nif not build_cells(cells=cells, intent=f'the frame stands at {site} with its opening empty'):\n    return\nif use_on_block(item='flint_and_steel', pos=[x+1,y,z], expected_block_types=['nether_portal'], intent=\"nether_portal blocks fill the frame's inside\"):\n    move_to(pos=[x+1,y+1,z], through_portal=True, timeout_s=120, intent='the Body stands in the_nether')"}}
```

- **Light** with `use_on_block`, flint and steel, on a bottom obsidian
  block (`expected_block_types` `nether_portal`). No portal: a frame block
  is missing or misplaced; `read_blocks` the frame.
- **Crossing.** `move_to(through_portal=True)` walks into a portal cell
  and waits for a dimension change. Survival travel takes about four seconds.
  An ordinary radius goal can be reached outside the portal.
- A return link can lead to a different portal. PLACES records endpoints.
  Arrival footing and surrounding blocks determine which routes are open.
- Storing spares in a chest protects them from death drops and costs a trip to retrieve them.

### Repair a partial frame

A portal needs ten **standing** obsidian around a clear 2×3 opening.
A single read can find a partial frame in either direction and give exact
work coordinates. Useful before picking a site and after a failed ignition.

    p=facts.block_pos
    r=read_blocks(start=p.offset(-6,-5,-6),end=p.offset(6,6,6))
    a=r.align([" OO ","O..O","O..O","O..O"," OO "],{"O":"obsidian",".":"air"},"vertical")
    report(a)

a.matched counts frame blocks out of 10. Check a.ties and a.plane.
In yz every block shares X. In xy every block shares Z. The cap is four
blocks above the base. a.diff lists missing obsidian and blocked air cells.
None means no fit. Scattered matches can be accidental.

Keep a.targets for repairs. Fill only missing frame cells.

### Alternative for a nearly complete frame or nearby lava sources

When mining is impractical, cast missing obsidian in place. Bring water
and a reusable lava bucket. Contain runoff, support the target cell and
cool a lava source there with water. Flowing lava makes cobblestone.

## Problems And Handling

On `liquid_at_boundary`, `clear_area` has dug nothing. Leaving a solid
block between the excavation and the liquid can keep the opening dry. The actual opening must be clear, including stray corner material.

## Cautions

Zombified piglins can cross. Portal links scale horizontal coordinates
8:1 from the Overworld to the Nether.
