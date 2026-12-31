from __future__ import annotations

import gzip
import json
import math
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator


class NBTError(ValueError):
    pass


class _NBT:
    def __init__(self, data: bytes):
        self.data, self.i = data, 0

    def take(self, n: int) -> bytes:
        if n < 0 or self.i + n > len(self.data):
            raise NBTError("truncated NBT")
        b = self.data[self.i:self.i+n]
        self.i += n
        return b

    def unpack(self, fmt: str) -> Any:
        return struct.unpack(fmt, self.take(struct.calcsize(fmt)))[0]

    def string(self) -> str:
        return self.take(self.unpack('>H')).decode('utf8')

    def payload(self, kind: int) -> Any:
        if kind == 1: return self.unpack('>b')
        if kind == 2: return self.unpack('>h')
        if kind == 3: return self.unpack('>i')
        if kind == 4: return self.unpack('>q')
        if kind == 5: return self.unpack('>f')
        if kind == 6: return self.unpack('>d')
        if kind == 7: return self.take(self.unpack('>i'))
        if kind == 8: return self.string()
        if kind == 9:
            item, n = self.unpack('>B'), self.unpack('>i')
            return [self.payload(item) for _ in range(n)]
        if kind == 10:
            result = {}
            while True:
                child = self.unpack('>B')
                if child == 0: return result
                name = self.string()
                result[name] = self.payload(child)
        if kind == 11:
            return [self.unpack('>i') for _ in range(self.unpack('>i'))]
        if kind == 12:
            return [self.unpack('>q') for _ in range(self.unpack('>i'))]
        raise NBTError(f"unsupported tag {kind}")

    def root(self) -> dict[str, Any]:
        kind = self.unpack('>B')
        if kind != 10: raise NBTError("root is not a compound")
        self.string()
        return self.payload(kind)


def read_nbt(data: bytes) -> dict[str, Any]:
    """Decode a complete uncompressed NBT compound, including all standard tags."""
    return _NBT(data).root()


def _unpack_indices(words: list[int], count: int, palette_size: int) -> list[int]:
    # Post-1.16 block states use values packed across longs without crossing a word.
    bits = max(4, (palette_size - 1).bit_length())
    per_long = 64 // bits
    mask = (1 << bits) - 1
    out = []
    for n in range(count):
        wi, slot = divmod(n, per_long)
        shift = slot * bits
        out.append((words[wi] >> shift) & mask if wi < len(words) else 0)
    return out


def _property_map(state: dict[str, Any]) -> dict[str, str]:
    props = state.get('Properties', {})
    return {str(k): str(v) for k, v in props.items()} if isinstance(props, dict) else {}


@dataclass(frozen=True)
class Block:
    name: str
    properties: dict[str, str]

    @property
    def fluid(self) -> str | None:
        if self.name.endswith((':water', ':lava')):
            return self.name.rsplit(':', 1)[1]
        return None

    @property
    def fluid_source(self) -> bool | None:
        if not self.fluid: return None
        return self.properties.get('level', '0') == '0'

    @property
    def air(self) -> bool:
        return self.name in ('minecraft:air', 'minecraft:cave_air', 'minecraft:void_air')

    @property
    def solid(self) -> bool:
        return not self.air and self.fluid is None and not self.name.endswith(('_torch', '_grass', '_flower', '_vine', '_sapling', 'fern'))

    @property
    def player_built(self) -> bool:
        name = self.name.removeprefix('minecraft:')
        return any(x in name for x in ('crafting_table', 'furnace', 'chest', 'planks', 'cobblestone_wall', 'nether_portal', 'obsidian', 'barrel', 'door', 'glass'))

    @property
    def group(self) -> str:
        n = self.name.removeprefix('minecraft:')
        if self.fluid: return f"{self.fluid}_{'src' if self.fluid_source else 'flow'}"
        if self.air: return 'air'
        if self.player_built: return 'built'
        if n in ('stone', 'deepslate', 'netherrack', 'andesite', 'dirt', 'grass_block', 'sand', 'gravel', 'bedrock', 'tuff'): return 'ground'
        if 'log' in n or 'wood' in n: return 'wood'
        if n.endswith('_leaves'): return 'leaves'
        return n[:8]


AIR = Block('minecraft:air', {})


class World:
    """Lazy MCA reader. Supports zlib/gzip chunk payloads and modern block_states."""
    def __init__(self, root: str | Path, dimension: str):
        self.root = Path(root)
        self.dimension = dimension
        dim_path = 'overworld' if dimension in ('overworld', 'minecraft:overworld') else dimension.rsplit('/', 1)[-1]
        self.region_dir = self.root / 'dimensions' / 'minecraft' / dim_path / 'region'
        if not self.region_dir.exists():
            self.region_dir = self.root / 'region'
        if not self.region_dir.is_dir():
            # An absent world would read as all air and score every question against empty truths.
            raise FileNotFoundError(f'no region directory for {dimension} under {self.root}')
        self._chunks: dict[tuple[int, int], dict[str, Any] | None] = {}
        self._sections: dict[tuple[int, int, int], tuple[list[Block], list[int]] | None] = {}

    @property
    def name(self) -> str:
        return self.root.name

    def _region_chunk(self, cx: int, cz: int) -> dict[str, Any] | None:
        rx, rz = cx // 32, cz // 32
        path = self.region_dir / f'r.{rx}.{rz}.mca'
        if not path.exists(): return None
        data = path.read_bytes()
        index = (cx % 32) + (cz % 32) * 32
        loc = struct.unpack_from('>I', data, index * 4)[0]
        sector, sectors = loc >> 8, loc & 255
        if not sector or not sectors: return None
        off = sector * 4096
        length = struct.unpack_from('>I', data, off)[0]
        payload = data[off+5:off+4+length]
        compression = data[off+4]
        raw = zlib.decompress(payload) if compression == 2 else gzip.decompress(payload) if compression == 1 else payload if compression == 3 else None
        if raw is None: raise NBTError(f'unsupported chunk compression {compression}')
        nbt = read_nbt(raw)
        return nbt.get('Level', nbt)

    def _chunk(self, cx: int, cz: int) -> dict[str, Any] | None:
        key = cx, cz
        if key not in self._chunks:
            self._chunks[key] = self._region_chunk(cx, cz)
        return self._chunks[key]

    def _section(self, cx: int, sy: int, cz: int) -> tuple[list[Block], list[int]] | None:
        key = cx, sy, cz
        if key in self._sections: return self._sections[key]
        chunk = self._chunk(cx, cz)
        if chunk is None:
            self._sections[key] = None; return None
        sections = chunk.get('sections', chunk.get('Sections', []))
        for sec in sections:
            if int(sec.get('Y', 0)) != sy: continue
            states = sec.get('block_states', sec.get('BlockStates', {}))
            palette = states.get('palette', states.get('Palette', []))
            blocks = [Block(str(p.get('Name', 'minecraft:air')), _property_map(p)) for p in palette]
            if not blocks: blocks = [AIR]
            packed = states.get('data', states.get('BlockStates', []))
            indexes = _unpack_indices(packed, 4096, len(blocks)) if packed else [0] * 4096
            result = blocks, indexes
            self._sections[key] = result
            return result
        self._sections[key] = None
        return None

    def loaded_block(self, x: int, y: int, z: int) -> Block | None:
        """A missing chunk is unknown. Empty sections in saved chunks are air."""
        if self._chunk(x // 16, z // 16) is None:
            return None
        return self.block(x, y, z)

    def block(self, x: int, y: int, z: int) -> Block:
        section = self._section(x // 16, y // 16, z // 16)
        if not section: return AIR
        palette, indexes = section
        i = (y & 15) * 256 + (z & 15) * 16 + (x & 15)
        p = indexes[i]
        return palette[p] if p < len(palette) else AIR

    def column(self, x: int, z: int, ymin: int = -64, ymax: int = 319) -> Iterator[tuple[int, Block]]:
        for y in range(ymax, ymin - 1, -1):
            b = self.block(x, y, z)
            if not b.air:
                yield y, b

    def surface(self, x: int, z: int) -> tuple[int, Block] | None:
        for y, b in self.column(x, z):
            if b.solid and self.block(x, y+1, z).air and self.block(x, y+2, z).air:
                return y, b
        return None

    def chunks(self) -> Iterator[tuple[int, int]]:
        for path in self.region_dir.glob('r.*.*.mca'):
            _, rx, rz = path.stem.split('.')
            data = path.read_bytes()[:4096]
            for i in range(1024):
                if struct.unpack_from('>I', data, 4*i)[0]:
                    yield int(rx)*32 + i%32, int(rz)*32 + i//32


def direction(dx: float, dz: float) -> str:
    names = ('S', 'SE', 'E', 'NE', 'N', 'NW', 'W', 'SW')
    return names[round((math.degrees(math.atan2(dx, dz)) % 360) / 45) % 8]


def load_positions(path: str | Path | None = None) -> list[dict[str, Any]]:
    path = Path(path) if path else Path(__file__).with_name('positions.json')
    return json.loads(path.read_text())
