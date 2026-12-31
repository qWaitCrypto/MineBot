from __future__ import annotations

import math
from collections import Counter, defaultdict
from typing import Callable

from minebot.spatial_sense import (
    DIRECTIONS, DROP_RANGE, LAYERS, RAY_RANGE, SLICE_RADIUS, compass_heading, render_surroundings,
)
from tools.radar.world import Block, World, direction

LEGEND = ('N=-Z E=+X S=+Z W=-X; yaw: Minecraft degrees (0=S,-90=E); '
          'A=air, G=ground, W0/W~=water source/flow, L0/L~=lava source/flow, '
          'B=player-built, T=wood, V=leaves; slice glyphs W/w and L/l distinguish source/flow; ^n is height above feet, vn below.')


def _xyz(pos: dict) -> tuple[int, int, int]:
    return int(pos['x']), int(pos['y']), int(pos['z'])


def _label(b: Block) -> str:
    if b.fluid:
        return ('W' if b.fluid == 'water' else 'L') + ('0' if b.fluid_source else '~')
    return {'air':'A','ground':'G','built':'B','wood':'T','leaves':'V'}.get(b.group,b.group[:3].upper())


def _surface(world: World, x: int, z: int, feet: int) -> tuple[int, Block] | None:
    # Visible top block, including water/lava columns; surface() is for standing terrain.
    for y in range(min(319, feet+48), max(-64,feet-64)-1, -1):
        b=world.block(x,y,z)
        if not b.air: return y,b
    return None


def topdown(world: World, pos: dict, yaw: float) -> str:
    x,y,z=_xyz(pos); rows=[]
    for dz in range(-7,8):
        cells=[]
        for dx in range(-7,8):
            top=_surface(world,x+dx,z+dz,y)
            if top is None: cells.append(' .'); continue
            sy,b=top; h=sy-(y-1)
            cells.append(f'{_label(b)}{h:+d}')
        rows.append(' '.join(cells))
    return f"TOP 15x15 center=you facing={_facing(yaw)}; cell=class,height-from-feet\n"+'\n'.join(rows)


def _slice_char(block: Block) -> str:
    if block.fluid:
        return ('W' if block.fluid == 'water' else 'L') if block.fluid_source else ('w' if block.fluid == 'water' else 'l')
    return _label(block)[:1]


def slices(world: World, pos: dict, yaw: float) -> str:
    x,y,z=_xyz(pos); rows=[]
    for dy,name in ((-1,'floor'),(0,'feet'),(1,'head')):
        rows.append(name+':')
        for dz in range(-4,5):
            rows.append(''.join(_slice_char(world.block(x+dx,y+dy,z+dz)) for dx in range(-4,5)))
    return f"SLICE 9x9 exact blocks; N at top; facing={_facing(yaw)}\n"+'\n'.join(rows)


def _facing(yaw: float) -> str:
    # Minecraft yaw 0 south, -90 east.
    return direction(-math.sin(math.radians(yaw)), math.cos(math.radians(yaw)))


def lidar(world: World, pos: dict, yaw: float) -> str:
    x,y,z=_xyz(pos); out=[]
    for i in range(16):
        bearing=(yaw+i*22.5)%360
        rad=math.radians(bearing)
        dx,dz=-math.sin(rad),math.cos(rad)
        readings=[]
        for dy in (-1,0,1):
            hit='--'
            for dist in range(1,17):
                b=world.block(round(x+dx*dist),y+dy,round(z+dz*dist))
                if not b.air:
                    hit=f'{dist}:{_label(b)}'; break
            readings.append(hit)
        drop='-'
        for dist in range(1,9):
            floor=world.block(round(x+dx*dist),y-1,round(z+dz*dist))
            if floor.air:
                for depth in range(1,33):
                    if world.block(round(x+dx*dist),y-1-depth,round(z+dz*dist)).solid:
                        drop=str(depth); break
                break
        out.append(f'{i*22.5:05.1f}° {direction(dx,dz):2} '+','.join(readings)+f' drop={drop}')
    return f"LIDAR 16 bearings x floor/body/head; range<=16, drop depth at first ledge; facing={_facing(yaw)}\n"+'\n'.join(out)


def salience(world: World, pos: dict, yaw: float) -> str:
    x,y,z=_xyz(pos); cells=[]
    # Background classes and salience are based on observed blocks, not hand-coded target lists.
    for dx in range(-48,49,2):
        for dz in range(-48,49,2):
            d=math.hypot(dx,dz)
            if not d: continue
            top=_surface(world,x+dx,z+dz,y)
            if top is None: continue
            sy,b=top; cells.append((dx,dz,d,sy-(y-1),b.group,b))
    counts=Counter(c[4] for c in cells); total=max(1,len(cells)); sector_data=defaultdict(list)
    for dx,dz,d,h,group,b in cells:
        ring='0-4' if d<4 else '4-16' if d<16 else '16-48'
        sector=direction(dx,dz)
        p=counts[group]/total
        # Surprise-weighted salience, plus vertical/discontinuity change from player height.
        sal=-math.log(max(p,1/total))+min(2,abs(h)/8)
        sector_data[(sector,ring)].append((sal,d,h,group,b))
    out=[]
    for sec in ('N','NE','E','SE','S','SW','W','NW'):
        for ring in ('0-4','4-16','16-48'):
            items=sector_data[(sec,ring)]
            if not items: continue
            groups=defaultdict(list)
            for item in items: groups[item[3]].append(item)
            salient=[]
            for group,vals in groups.items():
                vals.sort(key=lambda a:a[1]); best=vals[0]
                # Include a class only if it is locally surprising or a sharp height change.
                if best[0]>=math.log(3):
                    code={'water_src':'W0','water_flow':'W~','lava_src':'L0','lava_flow':'L~'}.get(group,group[:3])
                    salient.append((best[0],f'{code}x{len(vals)}@{best[1]:.0f}/{best[2]:+d}'))
            # openness = fraction of sampled columns with an unobstructed 2-block standing volume
            cols=[c for c in cells if direction(c[0],c[1])==sec and ('0-4' if c[2]<4 else '4-16' if c[2]<16 else '16-48')==ring]
            openness=sum(world.block(x+c[0],y,c[1]+z).air and world.block(x+c[0],y+1,z+c[1]).air for c in cols)/max(1,len(cols))
            if salient or ring == '0-4':
                code={'0-4':'0','4-16':'1','16-48':'2'}[ring]
                out.append(f'{sec}{code}:O{round(openness*100)} '+','.join(s for _,s in sorted(salient,reverse=True)[:2]))
    return f"SURPRISE bg=-ln(p),height bonus;face={_facing(yaw)}\n"+' '.join(out)


def combined_scan(world: World, pos: dict) -> dict:
    """Offline adapter for the column scan in the client's SpatialSense.java."""
    x, y, z = _xyz(pos)

    def cell(xx: int, yy: int, zz: int) -> str:
        block = world.loaded_block(x + xx, y + yy, z + zz)
        if block is None:
            return '?'
        if block.air:
            return 'A'
        if block.fluid in ('water', 'lava'):
            glyph = 'W' if block.fluid == 'water' else 'L'
            return glyph if block.fluid_source else glyph.lower()
        if 'log' in block.name or block.name.endswith('_wood'):
            return 'T'
        return 'S' if block.solid else 'X'

    def depth(xx: int, floor: int, zz: int, support: str, span: dict) -> str:
        if support == '?':
            return '?'
        for d in range(DROP_RANGE + 1):
            below = support if d == 0 else cell(xx, floor - d, zz)
            if below in "WwLl" and "fluid" not in span:
                span.update(fluid="water" if below in "Ww" else "lava", fluid_below_floor=d)
            if below == '?':
                return '?'
            if below in 'ST':
                return str(d)
        return f'>{DROP_RANGE}'

    rays = []
    for name, (dx, dz) in DIRECTIONS.items():
        span = None
        walked = height = 0
        drop, blocker = '-', '--'
        for step in range(1, RAY_RANGE + 1):
            xx, zz = dx * step, dz * step
            feet, head = cell(xx, height, zz), cell(xx, height + 1, zz)
            if feet in 'ST' and head == 'A':
                above, lift = cell(xx, height + 2, zz), cell(xx - dx, height + 2, zz - dz)
                if above == lift == 'A':
                    height += 1
                    walked = step
                    continue
                blocker = f'{step}:{above if above != "A" else lift}'
                break
            if feet != 'A' or head != 'A':
                blocker = f'{step}:{feet if feet != "A" else head}'
                break
            support = cell(xx, height - 1, zz)
            if support not in 'ST':
                span = dict(first_step=step, floor_dy=height - 1)
                for width in range(17):
                    bx, bz = (step + width) * dx, (step + width) * dz
                    block = cell(bx, height - 1, bz)
                    if block in 'ST':
                        span.update(width=width, support_step=step + width,
                                    feet=cell(bx, height, bz), head=cell(bx, height + 1, bz))
                        break
                    if block not in 'AWwLl' or width == 16:
                        span.update(observed_width=width)
                        break
                drop = f'{step}:{depth(xx, height - 1, zz, support, span)}'
                break
            walked = step
        rays.append(dict(direction=name, walkable=walked, height_change=height, drop=drop, blocker=blocker))
        if span is not None:
            rays[-1]['floor_span'] = span

    offsets = range(-SLICE_RADIUS, SLICE_RADIUS + 1)
    layers = {name: [''.join(cell(xx, dy, zz) for xx in offsets) for zz in offsets]
              for dy, name in enumerate(LAYERS, start=-1)}
    # As SpatialSense.java names each 'X' cell next to the Body; the offline world knows no collision boxes,
    # so the plants it reads as not solid stand for the blocks without one.
    others = {f'{dx},{dy},{dz}': {'block': block.name.removeprefix('minecraft:'), 'passable': block.fluid is None}
              for dy in range(-1, len(LAYERS) - 1) for dx in (-1, 0, 1) for dz in (-1, 0, 1)
              if cell(dx, dy, dz) == 'X' and (block := world.loaded_block(x + dx, y + dy, z + dz)) is not None}
    return {'rays': rays, 'slices': layers, 'others': others}


def combined(world: World, pos: dict, yaw: float) -> str:
    return render_surroundings(combined_scan(world, pos), compass_heading(yaw))


REPRESENTATIONS: dict[str, Callable[[World,dict,float],str]]={
'none':lambda world,pos,yaw: 'NO SURROUNDINGS GIVEN; facing='+_facing(yaw),'topdown':topdown,'slices':slices,'lidar':lidar,'salience':salience,'combined':combined}


def _nearest(world: World, pos: dict, kind: str, radius: int=48) -> dict | None:
    x,y,z=_xyz(pos); found=None
    # Search sampled columns; any qualifying fluid/block is exact at its sampled coordinate.
    for dx in range(-radius,radius+1,2):
        for dz in range(-radius,radius+1,2):
            for yy in range(y-16,y+17):
                b=world.block(x+dx,yy,z+dz)
                match=(kind=='water' and b.fluid=='water' and b.fluid_source) or (kind=='water_any' and b.fluid=='water') or (kind=='lava' and b.fluid=='lava') or (kind=='tree' and ('log' in b.name or 'wood' in b.name)) or (kind=='built' and b.player_built)
                if match:
                    dist=math.sqrt(dx*dx+dz*dz+(yy-y)**2)
                    if found is None or dist<found['distance']:
                        found={'x':x+dx,'y':yy,'z':z+dz,'distance':dist,'direction':direction(dx,dz),'block':b.name,'source':b.fluid_source}
    return found


def _walkable(world: World, x: int, y: int, z: int) -> bool:
    below=world.block(x,y-1,z)
    return below.solid and world.block(x,y,z).air and world.block(x,y+1,z).air


def questions(world: World, pos: dict, yaw: float) -> list[dict]:
    x,y,z=_xyz(pos); facing=_facing(yaw)
    water=_nearest(world,pos,'water'); any_water=_nearest(world,pos,'water_any'); lava=_nearest(world,pos,'lava')
    tree=_nearest(world,pos,'tree'); built=_nearest(world,pos,'built')
    answers=[
        {'id':'nearest_water_source','question':'What is the nearest water source direction and distance in blocks?','answer':water},
        {'id':'water_state','question':'Is the nearest water block a source or flowing?','answer':('source' if any_water['source'] else 'flowing') if any_water else None},
        {'id':'nearest_lava','question':'What is the nearest lava direction and distance in blocks?','answer':lava},
    ]
    for name,dx,dz in (('N',0,-1),('E',1,0),('S',0,1),('W',-1,0)):
        ok=True
        for n in range(1,6):
            xx,zz=x+dx*n,z+dz*n
            if not _walkable(world,xx,y,zz): ok=False; break
            # No single vertical fall exceeding 3 blocks along the route.
            if n>1 and abs(world.surface(xx,zz)[0]-world.surface(xx-dx,zz-dz)[0])>3: ok=False; break
        answers.append({'id':f'walk_{name}','question':f'Can I walk {name} for five blocks with no wall and no drop over 3 blocks?','answer':ok})
    dx,dz={'N':(0,-1),'NE':(1,-1),'E':(1,0),'SE':(1,1),'S':(0,1),'SW':(-1,1),'W':(-1,0),'NW':(-1,-1)}[facing]
    drop=0
    for n in range(1,5):
        if world.block(x+dx*n,y-1,z+dz*n).air:
            drop=next((d for d in range(1,33) if world.block(x+dx*n,y-1-d,z+dz*n).solid),32); break
    roof=not world.block(x,y+2,z).air
    answers += [
        {'id':'forward_drop','question':f'How deep is the drop if I step forward ({facing})?','answer':drop},
        {'id':'enclosed_roof','question':'Am I enclosed under a roof?','answer':roof},
        {'id':'nearest_tree','question':'What is the nearest tree/log direction and distance?','answer':tree},
        {'id':'nearest_built','question':'What is the nearest player-built block direction and distance?','answer':built},
    ]
    # Portal interior test: 4 wide x 5 high directly ahead, all air/portal.
    clear=True
    for d in range(1,5):
        for side in (-1,0,1,2):
            for h in range(0,5):
                xx=x+dx*d+(-dz)*side; zz=z+dz*d+dx*side
                b=world.block(xx,y+h,zz)
                if not (b.air or 'nether_portal' in b.name): clear=False
    grounds=[]
    for ox in range(-8,9):
        for oz in range(-8,9):
            s=world.surface(x+ox,z+oz)
            if s: grounds.append(s[0])
    answers += [
        {'id':'portal_interior_clear','question':'Is the 4x5 area in front a clear portal interior?','answer':clear},
        {'id':'ground_extremes','question':'What are the highest and lowest ground heights within 8 blocks?','answer':{'highest':max(grounds) if grounds else None,'lowest':min(grounds) if grounds else None}},
    ]
    return answers


def render(world: World, pos: dict, name: str) -> str:
    return REPRESENTATIONS[name](world,pos,float(pos.get('yaw',0)))
