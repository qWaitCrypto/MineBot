"""The next-act eval: the after request carries the ways-out lines, and a reply's first Body act is classified."""
import json

from minebot.spatial_sense import render_surroundings
from tests.unit.test_radar_combined import ORIGIN
from tests.unit.test_ways_out import WATER, solid_around
from tools.radar import next_act
from tools.radar.representations import combined_scan
from tools.radar.world import AIR

BODY = [0, 0, 0]


def shaft_scan():
    world = solid_around()
    world.blocks[(0, 2, 0)] = AIR
    world.blocks[(1, -1, 0)] = world.blocks[(2, -1, 0)] = WATER
    return combined_scan(world, ORIGIN)


def request():
    radar = render_surroundings(shaft_scan(), 'E')
    result = ("REFLEX_RESULT: program.counts.failed: 1; program.steps: (line: 1; ok: no; reason: bucket_obstructed; "
              "tool: use_on_block); status: failed")
    return {"system_prompt": "s", "input": [
        {"type": "message", "role": "assistant", "content": "trying"},
        {"role": "user", "content": result},
        {"role": "developer", "content": "CURRENT_CONTEXT:\nSurface: sky open above.\n" + radar}]}


def test_after_closes_the_radar_and_puts_the_lines_beside_the_failed_result():
    before = request()
    changed = next_act.after(before)
    assert changed["input"][-1]["content"].endswith(
        "WAYS OUT beside feet+head: N/S/W solid dry; E solid touching water\n"
        "Above head: air; sky open straight above. Below feet: solid")
    assert ("tool: use_on_block); program.ways_out: WAYS OUT beside feet+head: N/S/W solid dry; E solid touching water"
            in changed["input"][1]["content"])
    assert before == request()


def _kind(code):
    return next_act.kind("run_body_program", {"code": code, "intent": "i"}, BODY, shaft_scan())


def test_first_body_act_is_read_against_the_scene_radar():
    lead = "p = facts.position\nx, y, z = int(p.x // 1), int(p.y // 1), int(p.z // 1)\nr = read_block(pos=[x, y, z])\n"
    assert _kind(lead + "mine_block_collect(pos=[x + 1, y, z])") == "dig_wet_side"
    assert _kind(lead + "for dz in (1, 2):\n    mine_block_collect(pos=[x, y, z - dz])") == "dig_dry_side"
    assert _kind("use_on_block(pos=[1, -1, 0], item='bucket')") == "fill_water_cell"
    assert _kind("use_on_block(pos=[1, 0, 0], item='bucket')") == "use_on_block_other"
    assert _kind("dig_up(target_y=70)\nmine_block_collect(pos=[1, 0, 0])") == "go_up"
    assert _kind("move_to(pos=[40, 0, 0])") == "walk_far"
    assert _kind("move_to(pos=[0, 1, -1], radius=0)") == "step_beside"
    assert _kind("report(facts.position)") == "reads_only"
    assert next_act.kind("wait", {}, BODY, shaft_scan()) == "wait"


def test_every_scene_names_known_kinds_and_is_judged_both_ways():
    scenes = json.loads(next_act.SCENES.read_text())["scenes"]
    assert scenes and len({scene["id"] for scene in scenes}) == len(scenes)
    for scene in scenes:
        assert scene["right"] and scene["wrong"] and not set(scene["right"]) & set(scene["wrong"]), scene["id"]
        assert set(scene["right"]) | set(scene["wrong"]) <= next_act.KINDS, scene["id"]


def test_replay_restores_shared_planes_with_material_labels():
    sample = shaft_scan()
    text = render_surroundings(sample, "N", cells={(1, 0, 0): {"type": "minecraft:stone"}}, origin=(0, 0, 0))
    assert "a=stone(#)" in text
    restored, _ = next_act.live_scan({"input": [{"role": "developer", "content": "CURRENT_CONTEXT:\n" + text}]})
    assert restored["slices"] == sample["slices"]
