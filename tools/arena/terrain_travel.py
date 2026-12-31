"""Body-only terrain regressions. Run only on a fresh disposable world with a local terrain.json."""
import json
import math
import os
from pathlib import Path
import sys
import time

from arena import Rcon, check_disposable
from minebot.game.real_client_ipc import RealClientIpc


def run(world, cases):
    root = Path(world)
    config = json.loads((root / "terrain.json").read_text())
    if int((root / "seed.txt").read_text().strip()) != config["seed"]:
        raise ValueError("Terrain plan does not match the world seed")
    start = config["start"]
    ipc = RealClientIpc(port=check_disposable(root, os.environ["ARENA_SERVER_DIR"]))
    ipc.connect()
    console = Rcon()
    def cmd(line):
        result = console.call(line)
        if 'Incorrect' in result or 'Unknown' in result:
            raise ValueError((line, result))
        return result
    if 'EasyBot' not in cmd('list'):
        raise ValueError("Arena bot not connected")
    cmd('gamerule spawn_mobs false')
    cmd('time set day')
    cmd('weather clear')
    def ready(x, y, z):
        cmd('clear EasyBot')
        cmd('effect give EasyBot instant_health 1 10 true')
        cmd('effect give EasyBot saturation 1 10 true')
        cmd('give EasyBot diamond_pickaxe')
        cmd('give EasyBot water_bucket')
        cmd('give EasyBot cobblestone 303')
        cmd(f'tp EasyBot {x} {y} {z}')
        time.sleep(2)
        d = ipc.state()
        print('start', d['position'], d.get('surface'), flush=True)
    failed = []
    def go(case, objective=None, timeout=100):
        now = time.monotonic()
        previous = None
        method = case if case in ('stream', 'bucket') else 'route'
        def sample(d):
            nonlocal previous
            pos = d.get('position', d.get('pos'))
            nav = d.get('navigation', {})
            step = nav.get('movement')
            if pos and (previous != step or int(time.monotonic()-now) % 5 == 0):
                print(round(time.monotonic()-now, 2), step, [round(v, 1) for v in pos], flush=True)
            previous = step
        opts = dict(action_id='terrain-' + str(time.time_ns()), timeout_ms=timeout*1000, on_progress=sample)
        r = (ipc.command(objective, **opts) if objective else
             ipc.action('ascend', dict(make_way=True, timeout_ticks=timeout*20, descent=method), **opts))
        d = r.payload
        print('end', case, r.reason, round(time.monotonic()-now, 2), d.get('position'), d.get('health'),
              d.get('scaffold_blocks'), d.get('surface'), d.get('cushion'), d.get('water_taken_back'),
              d.get('descent_landing'), d.get('stream_touchdown'), flush=True)
        time.sleep(.65)
        s = ipc.state()
        print('settled', s.get('position'), s.get('health'), s.get('on_ground'), s.get('selected_item'), flush=True)
        x, y, z = s['position']
        valid = s['on_ground'] and s['health'] == 20 and d.get('health') == 20
        if objective:
            _, tx, ty, tz, radius = objective.split(':')
            valid &= r.reason == 'goal_reached' and math.dist(
                (math.floor(x), math.floor(y), math.floor(z)), tuple(map(int, (tx, ty, tz)))) <= int(radius)
        elif case in ('stream', 'bucket'):
            valid &= r.reason == 'surface_reached' and s['surface']['terrain_access']
            if case == 'bucket':
                valid &= list(map(math.floor, (x, y, z))) == d.get('descent_landing')
                valid &= d.get('water_taken_back') is True and d.get('cushion') == 'cushioned'
            else:
                valid &= d.get('stream_touchdown') == d['descent_landing'] and not s.get('in_water')
        else:
            valid &= r.reason == 'surface_reached' and s['surface']['terrain_access']
            if case == 'bridge':
                valid &= y < config["bridge"]["landing_below"]
            elif case == 'crown':
                # One step onto a dry bank above the new water is connected to grade.
                valid &= 146 <= y <= 147
            elif case != 'ledge':
                valid &= y == 146
        print('PASS' if valid else 'FAIL', case, flush=True)
        if not valid:
            failed.append(case)
    if 'return' in cases:
        ready(*start)
        go('return', 'near:' + ':'.join(map(str, config["return"])), 200)
    for case in cases:
        if case == 'return':
            continue
        cmd('tp EasyBot ' + ' '.join(map(str, start)))
        time.sleep(2)
        if case in ('stream', 'bucket', 'bridge'):
            bridge = config["bridge"]
            x, y, z = bridge["top"]
            cmd(f'fill {x} {bridge["base_y"]} {z} {x} {y} {z} cobblestone')
            cmd(f'fill {x} {y} {z} {x + 20} {y} {z} cobblestone')
            ready(x + 20.25, y + 1, z + .5)
        elif case in ('pit', 'tree', 'hill', 'ledge', 'shaft', 'pillar', 'crown', 'gap', 'tower'):
            cmd('forceload add -16 -16 16 16')
            time.sleep(1)
            cmd('fill -10 130 -10 10 145 10 stone')
            cmd('fill -10 146 -10 10 180 10 air')
            y = 146
            if case in ('pit', 'shaft'):
                cmd('fill 0 133 0 0 145 0 air')
                if case == 'shaft':
                    cmd('setblock 0 145 0 stone')
                y = 133
            elif case == 'pillar':
                cmd('fill 0 146 0 0 162 0 cobblestone')
                y = 163
            elif case == 'gap':
                cmd('fill 2 130 -10 6 145 10 air')
            elif case in ('tree', 'crown'):
                if case == 'crown':
                    y = 151
                cmd('fill -3 149 -3 3 150 3 oak_leaves[persistent=true]')
            elif case == 'ledge':
                cmd('fill -8 146 -2 0 149 2 stone')
                y += 4
            ready(.5, y, .5)
        else:
            raise ValueError(case)
        if case in ('pillar', 'gap', 'tower'):
            cmd('clear EasyBot water_bucket')
        target = {'gap': 'near:8:146:0:1', 'tower': 'near:0:155:0:1'}
        go(case, target.get(case), timeout=50)
    if failed:
        raise AssertionError(failed)


if __name__ == '__main__':
    run(sys.argv[1], sys.argv[2:])
