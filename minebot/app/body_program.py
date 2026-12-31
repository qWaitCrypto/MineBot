"""Body programs: the Agent hands the Body a Python program for a whole job instead of one call per turn.

The code is parsed into a whitelisted subset of Python and walked by an async
interpreter. Body functions are the model-visible tools; every call goes
through a ProgramHost, which the live system backs with the ladder step path
(reflex_tools) and tests back with a fake.
"""

from __future__ import annotations

import ast
import asyncio
import copy
import difflib
import enum
import functools
import heapq
import itertools
import json
import math
import operator
import time
from collections import Counter, defaultdict
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from itertools import groupby
from typing import Any, Callable, Protocol

from jsonschema import Draft202012Validator

from minebot.app import commit_next, guards, name_params, program_space, projection
from minebot.app.program_space import Position
from minebot.contract.block_products import cell_holds, wanted_block
from minebot.contract.messages import SAMPLE_FIELDS
from minebot.contract.places import HURTING_BLOCKS
from minebot.contract import game_names
from minebot.contract.item_names import game_item_name, is_item, near_items
from minebot.spatial_sense import ways_out

DEFAULT_TIMEOUT_S = 600.0
MAX_TIMEOUT_S = 1800.0
MAX_BODY_STEPS = 200
MAX_READS = 1000
# Allow several simple filters over one full read. Evaluation, time, read and action caps still apply.
MAX_LOOP_ITERATIONS = 4 * program_space.MAX_CELLS
MAX_NODES = 200_000
MAX_SEQUENCE = 100_000
MAX_CODE_CHARS = 12_000
MAX_CODE_NODES = 4000
# Past this many bits an int costs real time to compute on, and the event loop waits.
MAX_INT_BITS = 4096
_TOO_LARGE = "a number this large is not allowed"
SUMMARY_STEPS = 12
MAX_REPORTS = 40
REPORT_VALUE_CHARS = 300
REPORT_FIELDS = 20
REPORTS_CHARS = 4000
# The end-of-program read for the ways-out lines; a slow client leaves them out rather than delay the end.
WAYS_OUT_READ_S = 2.0
REASON_CHARS = 160
# Bound a tight loop of identical unproductive calls. A wait, new ground,
# a measured change or a different explanation breaks the run.
SAME_FAILURE_RUN = 3
EXCEPTION_NAMES = ("Interrupted", "ProgramError", "Exception")


class Interrupted(Exception):
    """Decision or protection ended the running step; the program may catch it and go on."""

    def __init__(self, reason: str, by: str | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.by = by


class ProgramError(Exception):
    """A mistake in the program (bad argument, unknown name, a type error) at a line."""

    def __init__(self, message: str, line: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.reason = message
        self.line = line


class ContactLost(Exception):
    """The physical condition needed to complete a held wait ended."""


class FactUnknown(ProgramError):
    """A fact the Body did not report in this sample: not known now, which a later sample may change."""


class _Budget(BaseException):
    """A budget ran out. Not an Exception, so no handler in the program catches it."""

    def __init__(self, what: str) -> None:
        super().__init__(what)
        self.what = what


class RecoveryRequired(BaseException):
    """The runtime says the Body needs recovery. Not an Exception: no handler or finally in the program runs,
    and the program ends there."""

    def __init__(self, reason: str, facts: Mapping[str, Any] | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.facts = dict(facts or {})


class _Flow(BaseException):
    pass


class _Break(_Flow):
    pass


class _Continue(_Flow):
    pass


class MethodHandoff(_Flow):
    """Return the whole method to its author, even from inside a program function."""


class _Return(_Flow):
    def __init__(self, value: Any = None) -> None:
        self.value = value


@dataclass(frozen=True)
class _UserFunction:
    node: ast.FunctionDef
    defaults: tuple[Any, ...]


TRAVEL_STEPS = frozenset({"move_to", "explore_for", "swim"})


@dataclass(frozen=True)
class StepMotion:
    dimension: str
    start: tuple[float, ...]
    end: tuple[float, ...]


def step_motion(before: Mapping[str, Any], after: Mapping[str, Any]) -> StepMotion | None:
    """Two observed endpoints, never the target or an estimate of the path walked."""
    dim = before.get("dimension")
    if not dim or dim != after.get("dimension"):
        return None
    for sample in (before, after):
        pos = sample.get("position")
        if (sample.get("missing") or sample.get("stale") or not isinstance(pos, (tuple, list))
                or len(pos) != 3 or not all(type(v) in (int, float) and math.isfinite(v) for v in pos)):
            return None
    return StepMotion(dim, tuple(before["position"]), tuple(after["position"]))


class _GameId(str):
    """Mark registry values for comparisons. Plain text, e.g. player notes, stays literal."""


def _block_ids(row):
    if isinstance(row, dict) and isinstance(row.get("type"), str):
        return _BlockFields(row, type=_GameId(row["type"]))
    return row


class _AliasedFields(dict):
    """Keep the original keys for iteration and JSON, accept either spelling on lookup."""
    def __getitem__(self, key):
        return super().__getitem__(self._key(key))

    def __contains__(self, key):
        return super().__contains__(self._key(key))

    def get(self, key, default=None):
        return super().get(self._key(key), default)


def _registry_key(container, key):
    if not isinstance(key, str) or dict.__contains__(container, key):
        return key
    return key.removeprefix("minecraft:") if ":" in key else "minecraft:" + key


class _RegistryFields(_AliasedFields):
    _key = _registry_key


class _ObservationRow(_AliasedFields):
    """Only public fields of observations support attribute lookup."""

    def _key(self, key):
        if key in ("pos", "position") and not dict.__contains__(self, key):
            return "pos" if key == "position" else "position"
        return key


def _with_block(points, block):
    """Assign a material to measured sites, including a shelter's open_cells."""
    if not isinstance(points, (list, tuple)) or len(points) > program_space.MAX_CELLS:
        raise ProgramError("with_block needs a list of at most 8192 points")
    if not isinstance(block, str) or not block.strip():
        raise ProgramError("with_block needs a block name")
    return [_ObservationRow(pos=list(program_space.block_pos(p)), block=block) for p in points]


def _design_cell(cell):
    # A diff row is a reusable target. Its "now" belongs to the old observation.
    if (isinstance(cell, Mapping) and "wanted" in cell and "pos" in cell
            and set(cell) <= {"pos", "wanted", "now"}):
        return {"pos": cell["pos"], "block": cell["wanted"]}
    return cell


def _design_rows(cells, label):
    if isinstance(cells, Mapping):
        cells = [cells]
    if not isinstance(cells, (list, tuple)) or len(cells) > program_space.MAX_CELLS:
        raise ProgramError(f"{label} needs a list of at most 8192 build_cells targets")
    for i, cell in enumerate(cells):
        cell = _design_cell(cell)
        # A measured row aliases .block to .type for reading. Only an explicit
        # material (or converted diff) represents the caller's desired state.
        if isinstance(cell, _BlockFields) and "block" not in cell.keys():
            raise ProgramError(f"{label} cells[{i}] is an observation. Use with_block([cell], material).")
        pos = cell.get("pos") if isinstance(cell, Mapping) else None
        if (not isinstance(pos, (list, tuple)) or len(pos) != 3 or any(type(x) is not int for x in pos)
                or not isinstance(cell.get("block"), str) or not cell["block"].strip()):
            raise ProgramError(f"{label} cells[{i}] needs pos=[x,y,z] integers and block name")
        yield pos, cell


def _pattern(origin, rows, legend, plane="xy", order=None):
    return [_ObservationRow(cell) for cell in program_space.pattern(origin, rows, legend, plane, order)]


class _Alignment(_ObservationRow):
    """Keep the original drawing available without repeating it in reports."""

    def __init__(self, targets, **fields):
        super().__init__(fields)
        self.targets = targets


class _BlockFields(_ObservationRow):
    """Expose the block name under either spelling without changing the wire format."""

    def _key(self, key):
        return "type" if key == "block" and not dict.__contains__(self, key) else super()._key(key)


class _CandidateFields(_AliasedFields):
    _aliases = {"matches": "candidates"}

    def _key(self, key):
        return key if dict.__contains__(self, key) else self._aliases.get(key, key)


class _EntityFields(_CandidateFields):
    # Older reports used entities_sample for long lists. Programs always
    # get the observed rows, independent of the report's display budget.
    _aliases = {"matches": "entities", "entities_sample": "entities"}


class _ScanFields(_CandidateFields):
    """Read the scan through either public spelling, serialize the sample once."""
    _aliases = {"matches": "blocks", "count": "matched_cells"}


def _index_key(container, key):
    """Use a drawing's list coordinates on a sampled map. Leave ordinary dictionaries alone."""
    if isinstance(container, _BlockTypes) and isinstance(key, list):
        return tuple(key)
    if isinstance(key, _GameId) and isinstance(container, dict):
        alias = _registry_key(container, key)
        if dict.__contains__(container, alias):
            return alias
    return key


def _id_compare(op, left, right):
    if op in (ast.Eq, ast.NotEq) and isinstance(left, str) and isinstance(right, str):
        if isinstance(left, _GameId) or isinstance(right, _GameId):
            return _COMPARE[op](left.removeprefix("minecraft:"), right.removeprefix("minecraft:"))
    if op in (ast.In, ast.NotIn) and isinstance(left, _GameId) and isinstance(right, (dict, list, tuple, set, frozenset)):
        bare = left.removeprefix("minecraft:")
        found = bare in right or (":" not in bare and "minecraft:" + bare in right)
        return found if op is ast.In else not found
    if op in (ast.In, ast.NotIn) and isinstance(right, _BlockTypes):
        left = _index_key(right, left)
    return _COMPARE[op](left, right)


class _BlockTypes(dict):
    """Ordinary coordinate index with the coverage of its source read."""
    __slots__ = ("_coverage", "_sources")

    def grouped(self):
        # A program can edit its coordinate index. A replacement does not
        # inherit the source observation for the original material.
        return _RegistryFields(projection.sampled_types(
            (kind, pos, self._sources.get(pos) == kind) for pos, kind in self.items()
        ))


class _Layers(_ObservationRow):
    """Identity of one survey, kept off the wire and out of program fields."""
    def __init__(self, view, sample):
        super().__init__(view)
        self._sample = sample

    def preview(self, budget):
        """Only an oversized single plane needs row paging. Never cut a legend or row."""
        layers, rows, legend = (self.get(k) for k in ("layers", "rows", "legend"))
        if not (isinstance(layers, dict) and len(layers) == 1 and isinstance(rows, dict)
                and len(rows) == 1 and isinstance(legend, dict)):
            return None
        height, lines = next(iter(layers.items()))
        axis, coords = next(iter(rows.items()))
        if not (isinstance(lines, list) and isinstance(coords, list) and len(lines) == len(coords)
                and all(isinstance(line, str) for line in lines)):
            return None
        best = None
        low, high = 1, len(lines) - 1
        while low <= high:
            n = (low + high) // 2
            used = set("".join(lines[:n]))
            page = dict(self, rows={axis: coords[:n]}, layers={height: lines[:n]},
                        legend={k: v for k, v in legend.items() if k in used},
                        next_row=n, total_rows=len(lines))
            if _size(page) <= budget:
                best, low = page, n + 1
            else:
                high = n - 1
        return best or {"unavailable": "One map row and its legend exceed the report budget. Report a narrower section."}

    def join(self, later):
        """Reports can be edited by the program. Only factor out identical metadata."""
        if not isinstance(later, _Layers) or self._sample is not later._sample:
            return None
        if self.keys() != later.keys() or self.keys() & {"next_y", "unavailable"}:
            return None
        if any(not isinstance(m.get(k), dict) for m in (self, later) for k in ("layers", "legend")):
            return None
        if any(self[k] != later[k] for k in self if k not in ("layers", "legend")):
            return None
        if any(self["layers"][y] != later["layers"][y] for y in self["layers"].keys() & later["layers"].keys()):
            return None
        if any(later["legend"].get(k, v) != v for k, v in self["legend"].items()):
            return None
        return _Layers(dict(self, layers={**self["layers"], **later["layers"]},
                            legend={**self["legend"], **later["legend"]}), self._sample)


def _drop_summary(drops: Mapping) -> dict:
    return {k: drops[k] for k in ("taken", "left", "pickup_reason", "remaining_candidates") if k in drops}


@dataclass
class Result:
    """What a Body function or read returns: truthy on success; a failure does not raise."""

    ok: bool
    reason: str = ""
    got: Any = None
    can_retry: bool = False
    next: str | None = None
    tool: str = ""
    truncated: bool = False
    repeat: int = 0
    # What the Body's own samples show changed across the step: inventory deltas and blocks moved.
    changed: dict[str, Any] = field(default_factory=dict)
    failure: dict[str, Any] = field(default_factory=dict)
    handle: str | None = None
    # Bound by the program host. Keep the dispatch identity out of normal summaries.
    call_id: str | None = None
    dimension: str | None = None
    received_ms: float | None = None
    _motion: StepMotion | None = None
    _bag_measured: bool = False
    _target_cell: tuple[int, int, int] | None = None
    _read: bool = False
    _targets: list[dict] | None = None

    @property
    def success(self) -> bool:
        """Same flag as the tool payload and the truth value of this receipt."""
        return self.ok

    @property
    def failed(self) -> bool:
        """The inverse of ok, useful in a short recovery branch."""
        return not self.ok

    @property
    def retryable(self) -> bool:
        """Whether the Body says retrying may be meaningful."""
        return self.can_retry

    @property
    def complete(self) -> bool | None:
        """Completeness of the measurement, independent of the receipt's transport."""
        value = self.got.get("complete") if isinstance(self.got, Mapping) else None
        return value if isinstance(value, bool) else None

    @property
    def unread(self) -> int | None:
        """Unknown cells in the visited part of a sample, when counted."""
        value = self.got.get("unread") if isinstance(self.got, Mapping) else None
        if self.tool == "read_area":
            if isinstance(value, list):
                return len(value)
            if isinstance(value, Mapping):
                value = value.get("count")
        return value if type(value) is int and value >= 0 else None

    @property
    def matches(self) -> list[Any]:
        """The tool-declared candidate list; never reinterpret an unrelated field."""
        if not isinstance(self.got, Mapping):
            return []
        if self.tool == "explore_for":
            return [self.target] if isinstance(self.target, Mapping) else []
        keys = {"scan": ("blocks",), "read_nearby_entities": ("entities",)}.get(self.tool, ("candidates", "matches"))
        for key in keys:
            value = self.got.get(key)
            if isinstance(value, list):
                return value
        return []

    @functools.cached_property
    def columns(self) -> dict[tuple[int, int], bool]:
        """Known scan answers by X,Z. An absent key means the column is undecided."""
        if self.ok and self.tool == "scan" and isinstance(self.got, Mapping) and (view := self.got.get("column_map")):
            x, _, z = view["start"]
            return {(x + i, z + j): c == "#" for j, row in enumerate(view["rows"])
                    for i, c in enumerate(row) if c in "#."}
        return {}

    @functools.cached_property
    def block_types(self) -> dict[tuple[int, int, int], str]:
        """Index only observed cells of this read. A missing key can never stand for air."""
        cells = self._cells
        # A raw box is serialized lowest layer first. Keep that protocol and
        # explicit list order intact. Iterate the coordinate index from here.
        eye = self.got.get("sample_eye") if self.tool == "read_blocks" and isinstance(self.got, Mapping) else None
        order = cells.keys()
        if (isinstance(eye, (list, tuple)) and len(eye) == 3
                and all(type(v) in (int, float) and math.isfinite(v) for v in eye)):
            x, y, z = eye
            order = sorted(order, key=lambda p: (p[0]+.5-x)**2 + (p[1]+.5-y)**2 + (p[2]+.5-z)**2)
        index = _BlockTypes((pos, _GameId(cells[pos]["type"].removeprefix("minecraft:"))) for pos in order)
        index._sources = {pos: kind for pos, kind in index.items() if cells[pos].get("fluid_source") is True}
        index._coverage = {"ok": self.ok, "reason": self.reason, "complete": self.complete,
                           "unread": self.unread, "truncated": self.truncated}
        return index

    def _returned(self):
        """Length of the public sample, including partial reads. Not the world total."""
        key = {"read_blocks": "blocks", "scan": "blocks", "search_for_block": "candidates",
               "read_nearby_entities": "entities"}.get(self.tool)
        rows = self.got.get(key) if key and isinstance(self.got, Mapping) else None
        return len(rows) if isinstance(rows, list) else None

    def _block_rows(self):
        """Only observed block samples. A search describes its returned candidates, never the whole box."""
        if not self.ok or not isinstance(self.got, Mapping):
            return None
        if self.tool == "read_block" and "data" in self.got:
            return [self.got["data"]]
        if self.tool == "search_for_block":
            return self.got.get("candidates")
        if self.tool in ("read_blocks", "scan", "read_area", "read_nearby_blocks"):
            return self.got.get("blocks")
        return None

    def _type_index_available(self, key):
        return key == "by_type" and self._block_rows() is not None and key not in self.got

    def map(self, y: int | str | None = None, end_y: int | None = None, step: int = 1, *,
            lo: int | None = None, hi: int | None = None) -> dict[str, Any]:
        """Horizontal layers of this sample, inclusive. Keep complete rows and their legend together."""
        if y in ("y", "xz") and end_y is None:
            y = None  # horizontal slices of the whole observation
        if (lo is not None and y is not None) or (hi is not None and end_y is not None):
            raise ProgramError("r.map: use y or lo, end_y or hi once each")
        if type(step) is not int or step == 0:
            raise ProgramError("r.map: step must be a nonzero integer")
        y = y if lo is None else lo
        end_y = end_y if hi is None else hi
        if any(v is not None and type(v) is not int for v in (y, end_y)):
            raise ProgramError("r.map(y, end_y) takes integer block heights")
        if not self.ok:
            details = self.got if isinstance(self.got, Mapping) else {}
            return {"unavailable": self.reason, **({"next": self.next} if self.next else {}),
                    **{k: details[k] for k in ("requested", "capacity", "max_cells", "size") if k in details}}
        view = self.got.get("block_map") if isinstance(self.got, Mapping) else None
        if not view or view.get("layer_axis") != "y":
            if self.truncated:
                return {"unavailable": "Read truncated. Request only the needed Y layers (up to 8192 cells).",
                        "complete": self.complete, "unread": self.unread, "truncated": True}
            return {"unavailable": "Use read_blocks on a smaller box or inspect r.cell(pos)."}
        layers = view["layers"]
        low = y if y is not None else int(next(iter(layers)))
        high = end_y if end_y is not None else (y if y is not None else int(next(reversed(layers))))
        if low > high:
            low, high = high, low
        out = {k: v for k, v in view.items() if k not in ("legend", "layers")}
        out.update(layers={}, legend={})
        # Reserve room for the report envelope and a continuation. No new world read.
        left = REPORTS_CHARS - 160 - _size(out)
        start, stop = (high, low) if step < 0 else (low, high)
        for height in sorted(layers, key=int, reverse=step < 0):
            rows = layers[height]
            if not low <= int(height) <= high or (int(height) - start) % step:
                continue
            used = set("".join(rows)) - out["legend"].keys()
            extra = {k: v for k, v in view["legend"].items() if k in used}
            left -= _size({height: rows}) + _size(extra)
            # The program can use a whole plane even if it needs several
            # report rows. Only the report channel limits its visible prefix.
            if left < 0 and out["layers"]:
                out.update(next_y=int(height), end_y=stop)
                if step != 1:
                    out["step"] = step
                break
            out["layers"][height] = rows
            out["legend"].update(extra)
        if not out["layers"]:
            out["unavailable"] = f"No sampled layer at the requested height. Sampled Y bounds {min(map(int, layers))}..{max(map(int, layers))}."
        return _Layers(copy.deepcopy(out), self._survey_id)

    @functools.cached_property
    def _survey_id(self):
        return object()

    def align(self, rows, legend, plane=None):
        """Locate a partial drawing by translations of observed material, never by empty space."""
        votes = Counter()
        budget = 16 * program_space.MAX_CELLS
        by_kind = defaultdict(list)
        for pos, row in self._cells.items():
            by_kind[row["type"]].append(pos)
        axes = ("xy", "yz", "xz") if plane is None else (plane,)
        if isinstance(plane, str) and plane.lower() == "vertical":
            axes = ("xy", "yz")
        for axis in axes:
            design = program_space.pattern([0, 0, 0], rows, legend, axis)
            offsets = defaultdict(list)
            for cell in design:
                wanted = wanted_block(cell["block"])
                if wanted != "air":
                    offsets[wanted].append(cell["pos"])
            if not offsets:
                raise ProgramError("r.align needs at least one non-air block in the pattern")
            for wanted, sites in offsets.items():
                for kind, positions in by_kind.items():
                    match = cell_holds(kind, None, wanted)
                    budget -= 1 + (len(sites) * len(positions) if match else 0)
                    if budget < 0:
                        raise ProgramError("r.align: narrow the sample, drawing or plane")
                    if not match:
                        continue
                    for x, y, z in positions:
                        for dx, dy, dz in sites:
                            votes[axis.lower(), x-dx, y-dy, z-dz] += 1
        if not votes:
            return None
        best = max(votes.values())
        winners = [key for key, count in votes.items() if count == best]
        axis, x, y, z = min(winners)
        origin = [x, y, z]
        targets = _pattern(origin, rows, legend, axis)
        return _Alignment(targets, origin=origin, plane=axis, matched=best, ties=len(winners),
                          diff=self.diff(targets))

    def diff(self, cells):
        """Compare build_cells targets with this snapshot, without scheduling work."""
        changes = []
        for pos, cell in _design_rows(cells, "r.diff"):
            wanted = wanted_block(cell["block"])
            row = self._cells.get(tuple(pos))
            if row and cell_holds(row["type"], row.get("state"), wanted):
                continue
            actual = _GameId(row["type"].removeprefix("minecraft:")) if row else None
            changes.append(_ObservationRow(pos=list(pos), wanted=wanted, now=actual))
        return changes

    def slice(self, plane: str, at: int) -> dict[str, Any]:
        """Reorient a single sampled plane. Preserve the survey's symbols and sparse coordinates."""
        if not isinstance(plane, str) or plane.lower() not in ("xy", "yz", "xz") or type(at) is not int:
            raise ProgramError('Use r.slice("xy", z), r.slice("yz", x) or r.slice("xz", y).')
        plane = plane.lower()
        view = self.got.get("block_map") if isinstance(self.got, Mapping) else None
        if plane == "xz" or not self.ok or not view or view.get("layer_axis") != "y":
            return self.map(at)
        xs, zs = view["columns"]["x"], view["rows"]["z"]
        fixed, coords, col, columns = ("z", zs, "x", xs) if plane == "xy" else ("x", xs, "z", zs)
        if at not in coords:
            return {"unavailable": f"No sample at {fixed}={at}. {plane} fixes {fixed} (bounds {min(coords)}..{max(coords)}). "
                                   "For horizontal layers use r.map(y) or r.map(low_y, high_y)."}
        index = coords.index(at)
        heights = sorted(map(int, view["layers"]), reverse=True)
        lines = []
        for y in heights:
            rows = view["layers"][str(y)]
            lines.append(rows[index] if plane == "xy" else "".join(row[index] for row in rows))
        used = set("".join(lines))
        out = {k: v for k, v in view.items() if k not in ("rows", "columns", "layers", "legend")}
        out.update(layer_axis=fixed, rows={"y": heights}, columns={col: columns}, layers={str(at): lines},
                   legend={k: v for k, v in view["legend"].items() if k in used})
        return _Layers(copy.deepcopy(out), self._survey_id)

    def floor_map(self, y: int) -> dict[str, Any]:
        """Nearest sampled floor with two clear cells. Geometry alone cannot certify a path."""
        if type(y) is not int:
            raise ProgramError("r.floor_map(y) takes an integer feet height")
        layout = self.got.get("block_map") if isinstance(self.got, Mapping) else None
        if not self.ok or not layout or layout.get("layer_axis") != "y":
            return self.map(y)
        return projection.floor_map(layout, self._cells, y, REPORTS_CHARS - 160)

    def cell(self, pos: Any) -> dict[str, Any] | None:
        """Look up one measured cell of this result. This never issues another read."""
        row = self._cells.get(program_space.block_pos(pos))
        return _block_ids(copy.deepcopy(row))

    @functools.cached_property
    def _cells(self) -> dict[tuple[int, int, int], dict[str, Any]]:
        return self._block_index(self._block_rows(), grouped=self.tool in ("read_area", "read_nearby_blocks"))

    @staticmethod
    def _block_index(blocks: Any, *, grouped: bool) -> dict[tuple[int, int, int], dict[str, Any]]:
        cells = {}
        for block in blocks or ():
            if not isinstance(block, Mapping) or block.get("observed") is False:
                continue
            kind = block.get("type")
            if not isinstance(kind, str) or not kind:
                continue
            if grouped:
                positions = block.get("positions") or block.get("positions_sample") or ()
                state = {k: v for k, v in block.items() if k not in ("positions", "positions_sample", "count")}
            else:
                positions = [block.get("pos", tuple(block.get(k) for k in "xyz"))]
                state = block
            for pos in positions:
                if isinstance(pos, (list, tuple)) and len(pos) == 3 and all(type(v) is int for v in pos):
                    cells[tuple(pos)] = dict(state, x=pos[0], y=pos[1], z=pos[2]) if grouped or "pos" in block else block
        return cells

    @classmethod
    def from_read(cls, tool: str, shown: Any, raw: Any) -> "Result":
        result = cls.from_payload(tool, shown)
        if not result.ok and result.reason == "perception_failed" and isinstance(raw, Mapping):
            metrics = raw.get("metrics")
            error = metrics.get("error") if isinstance(metrics, Mapping) else None
            # Only carry the capability code across the projection boundary, never transport text.
            if (isinstance(error, str) and error.startswith("capability_unavailable:")
                    and all(code.isidentifier() for code in error.split(":"))):
                result.failure["error"] = error[:REASON_CHARS]
        if isinstance(result.got, dict) and tool in {"read_block", "read_blocks", "read_area", "scan"}:
            data = dict(result.got)
            if isinstance(data.get("data"), dict):
                data["data"] = _block_ids(data["data"])
            if isinstance(data.get("blocks"), list):
                data["blocks"] = [_block_ids(block) for block in data["blocks"]]
            result.got = _ScanFields(_block_ids(data)) if tool == "scan" else _block_ids(data)
        if result.ok and isinstance(result.got, Mapping) and tool in ("read_state", "read_inventory", "read_container"):
            data = dict(result.got)
            for key in ("counts", "inventory_counts"):
                if isinstance(data.get(key), dict):
                    data[key] = _RegistryFields(data[key])
            if tool == "read_state":
                # Older receipts added "counts" twice. Never infer completeness from map size.
                if "inventory_counts_counts_complete" in data:
                    data.setdefault("inventory_counts_complete", data["inventory_counts_counts_complete"])
                for name, other in (("pos", "position"), ("position", "pos"), ("time", "time_of_day")):
                    if other in data:
                        data.setdefault(name, data[other])
                for name in ("position", "pos"):
                    point = data.get(name)
                    if (isinstance(point, (list, tuple)) and len(point) == 3
                            and all(type(v) in (int, float) for v in point)):
                        data[name] = Position(point)
                if (cell := _feet_cell(data.get("position"))) is not None:
                    data.setdefault("block_pos", cell)
                for name in ("selected_item", "offhand_item"):
                    if isinstance(data.get(name), str):
                        data[name] = _GameId(data[name])
            result.got = data
        # The receipt may sample large groups. Seed the program's cached
        # index from the same read, without a second world query.
        if tool == "read_blocks" and result.ok and isinstance(result.got, dict):
            blocks = result.got.get("blocks")
            if isinstance(blocks, list) and "block_map" not in result.got:
                view = projection.sampled_map(blocks, for_program=True)
                if view:
                    if result.truncated:
                        view["truncated"] = True
                    result.got = {**result.got, "block_map": view}
        # A root observation contains the archived result before the text projection
        # samples its lists. Only recover the ordered design, never stale hold flags.
        if tool == "read_tool_observation" and result.ok and isinstance(raw, Mapping):
            page = raw.get("metrics")
            if (isinstance(page, Mapping) and page.get("tool") == "build_cells"
                    and page.get("path") == [] and isinstance(page.get("value"), Mapping)):
                source = page["value"].get("metrics")
                rows = source.get("cells") if isinstance(source, Mapping) else None
                if (isinstance(rows, list) and 0 < len(rows) <= program_space.MAX_CELLS
                        and all(isinstance(row, Mapping) and isinstance(row.get("pos"), (list, tuple))
                                and len(row["pos"]) == 3 and all(type(v) is int for v in row["pos"])
                                and isinstance(row.get("wanted"), str) and row["wanted"] for row in rows)):
                    result._targets = [_ObservationRow(pos=list(row["pos"]), block=row["wanted"]) for row in rows]
        if tool == "read_area" and result.ok and isinstance(raw, Mapping) and raw.get("success") is True:
            metrics = raw.get("metrics")
            if isinstance(metrics, Mapping) and isinstance(metrics.get("blocks"), list):
                result._cells = cls._block_index(metrics["blocks"], grouped=False)
        return result

    @property
    def targets(self):
        if self._targets is None:
            raise ProgramError("No design here. Use read_tool_observation(handle) on a build_cells receipt without a path.")
        return self._targets

    @property
    def target(self) -> Any:
        key = "match" if self.tool == "explore_for" else "target"
        return self.got.get(key) if isinstance(self.got, Mapping) else None

    @property
    def coverage(self) -> Any:
        key = "explore" if self.tool == "explore_for" else "coverage"
        coverage = self.got.get(key) if isinstance(self.got, Mapping) else None
        # No sampled rows. The result's ok/reason still distinguishes a failed scan.
        return [] if self.tool == "search_for_block" and coverage is None else coverage

    @property
    def position(self) -> Any:
        """The declared target position, not the Body's eventual/final position."""
        target = self.target
        if isinstance(self.got, Mapping):
            if self.tool in {"smelt_item", "clear_furnace"}:
                return self.got.get("furnace_pos")
            if self.tool == "place_here":
                return self.got.get("position", target) if self.ok else None
        if isinstance(target, Mapping) and target.get('pos') is not None:
            return target.get('pos')
        if isinstance(self.got, Mapping):
            return self.got.get('position')
        return None

    @property
    def final_position(self) -> Any:
        """The Body's final position when a tool explicitly reports one."""
        return self.got.get('final_pos') if isinstance(self.got, Mapping) else None

    def _map_field(self, key):
        return (self.tool == "read_blocks" and key in ("legend", "layers")
                and isinstance(self.got, Mapping) and key not in self.got
                and isinstance(self.got.get("block_map"), Mapping) and key in self.got["block_map"])

    def _field_key(self, key):
        if (self.tool == "read_state" and key in ("inventory", "counts") and isinstance(self.got, Mapping)
                and self.got.get("inventory_complete") is True and self.got.get("inventory_counts_complete") is True
                and key not in self.got):
            return "inventory_counts"
        if self.tool == "read_blocks" and key == "cells" and isinstance(self.got, Mapping) and key not in self.got:
            return "blocks"
        return key

    def get(self, key: str, default: Any = None) -> Any:
        """Read a projected field without exposing private dispatch metadata."""
        if key == "returned" and (n := self._returned()) is not None:
            return n
        if self._type_index_available(key):
            return self.block_types.grouped()
        if self._map_field(key):
            return self.got["block_map"][key]
        if key in _RECEIPT_KEYS:
            return getattr(self, key)
        if key in _SITE_KEYS and (site := getattr(self, key)) is not None:
            return site
        if key == "handle" and self.handle and not (isinstance(self.got, Mapping) and "handle" in self.got):
            return self.handle
        key = self._field_key(key)
        # A missing sample must not become an empty inventory or clear terrain.
        # An optional action detail, however, may be absent precisely on failure.
        if self._read and (not isinstance(self.got, Mapping)
                           or (key not in self.got and (not self.ok or self.truncated))):
            raise ProgramError(f"{self.tool} did not return {key}: {self.reason}")
        return self.got.get(key, default) if isinstance(self.got, Mapping) else default

    def __contains__(self, key: object) -> bool:
        """Membership tests the returned fields, including explicit null and zero."""
        return (isinstance(key, str) and not key.startswith("_")
                and (key in _RECEIPT_KEYS or (key in _SITE_KEYS and getattr(self, key) is not None)
                     or (key == "handle" and self.handle is not None) or self._type_index_available(key) or self._map_field(key)
                     or (key == "returned" and self._returned() is not None)
                     or isinstance(self.got, Mapping) and self._field_key(key) in self.got))

    def __getitem__(self, key: str) -> Any:
        if not isinstance(key, str) or key.startswith("_"):
            raise ProgramError("Use a public result field name")
        return _attribute(self, key)

    def __bool__(self) -> bool:
        return self.ok

    @classmethod
    def from_payload(cls, tool: str, payload: Any) -> "Result":
        """From the projected tool result the model reads (success, reason, summary, canRetry, nextSuggestion)."""
        if not isinstance(payload, Mapping):
            return cls(False, "no_result", tool=tool)
        summary = payload.get("summary")
        truncated = payload.get("truncated") is True or (
            isinstance(summary, Mapping) and summary.get("truncated") is True)
        metrics = payload.get("metrics") if isinstance(payload.get("metrics"), Mapping) else {}
        reason = str(payload.get("reason") or "")
        # Refused: how often the call failed here. Sent as the Agent's new decision: what happened here before.
        repeat = (metrics.get("repeat") if reason.startswith("same_as_before")
                  else (metrics.get("same_as_before") or {}).get("count", 0))
        failure = dict(payload["failure"]) if isinstance(payload.get("failure"), Mapping) else {}
        # The wire omits duplicate failure facts already in the summary. The program's
        # compact report and last failed step do not carry that full summary.
        if not failure and payload.get("success") is False and isinstance(summary, dict):
            failure = projection.blocking_facts(summary)
        if isinstance(summary, Mapping) and tool in ("clear_area", "build_structure"):
            receipt = summary.get("receipt")
            if isinstance(receipt, Mapping):
                summary = {**summary, **{k: receipt[k] for k in ("changed_cells", "outcomes") if k in receipt}}
        if isinstance(summary, dict) and tool in ("read_nearby_entities", "search_for_block"):
            fields = _EntityFields if tool == "read_nearby_entities" else _CandidateFields
            key = fields._aliases["matches"]
            if isinstance(summary.get(key), list):
                summary = fields(summary)
                summary[key] = [_ObservationRow(row) if isinstance(row, dict) else row for row in summary[key]]
        return cls(ok=payload.get("success") is True, reason=reason,
                   got=summary, can_retry=bool(payload.get("canRetry")),
                   next=payload.get("nextSuggestion"), tool=tool, truncated=truncated,
                   failure=failure,
                   handle=payload.get('observationHandle'),
                   repeat=repeat if isinstance(repeat, int) else 0)

    def report(self) -> dict[str, Any]:
        """Expand explicit reports, leaving program data and ledger fingerprints intact."""
        row = self.compact()
        # All actions have the same evidence channel, including partial effects on failure.
        if not self._read:
            if self.changed:
                row["changed"] = self.changed
            if self.final_position is not None:
                row["final_position"] = self.final_position
        if not self.ok:
            row["can_retry"] = self.can_retry
            if self.next:
                row["next"] = self.next
        if not isinstance(self.got, Mapping):
            return row
        if "until" in self.got and ("until_met" in row or "escape_verified" in row):
            row["until"] = self.got["until"]
        if self.tool == "build_cells" and "outcomes" in self.got:
            row["outcomes"] = self.got["outcomes"]
        if self.tool in {"place_here", "smelt_item", "clear_furnace"}:
            if self.tool == "place_here":
                if self.position is not None:
                    row["position"] = self.position
                fields = ("block_type", "purpose")
            else:
                fields = ("furnace_pos", "furnace_type", "furnace_after", "seconds_to_finish", "moved_count",
                          "take", "search_radius", "fuel_item", "needed", "available", "remaining",
                          "furnaces", "furnace_count", "remembered_positions", "transfer_check")
            row.update({k: self.got[k] for k in fields if k in self.got})
            return row
        if self.tool == "read_container" and "counts" in self.got:
            row.update({k: self.got[k] for k in ("pos", "counts", "fits_if_taken_alone", "complete", "total_slots") if k in self.got})
            return row
        if self.tool == "shelter_in_place":
            row.update({k: self.got[k] for k in ("blocks_placed", "open_cells", "blocked_cells", "port_closed")
                        if k in self.got})
            return row
        if self.tool == "transfer_container_item":
            row.update({k: self.got[k] for k in ("container_pos", "item", "direction", "requested_count",
                        "moved_count", "remaining_count", "verified", "bag_count", "container_count", "more_fit_now") if k in self.got})
            return row
        if self.tool == "read_area":
            row.update({k: self.got[k] for k in ("unread", "positions_complete", "detail_path") if k in self.got})
            if not row.get("block_map") and "blocks" in self.got:
                row["blocks"] = self.got["blocks"]
            return row
        if self.tool in {"mine_block_collect", "collect_resource"}:
            fields = ("target", "block_type", "mined_count", "mined_positions", "collected_total", "deltas",
                      "adjacent_ore_at_break",
                      "item", "target_count", "before_count", "after_count", "collected_delta", "remaining_count",
                      "resume_hint", "avoided_targets", "other_gains", "observed_drop", "block_contact", "cast")
            row.update({key: self.got[key] for key in fields if key in self.got})
            if self.handle:
                row["handle"] = self.handle
            return row
        if self.tool == "explore_for":
            if isinstance(self.coverage, Mapping):
                row["explore"] = {k: v for k, v in self.coverage.items()
                                  if k not in ("match", "seen_cells", "blocked_cells")}
            if self.handle:
                row["handle"] = self.handle
            return row
        if self.tool == "search_for_block":
            for key in ("target", "total_matches", "budget_exhausted", "coverage", "coverage_truncated", "variants_not_searched",
                        "uncertainty", "searched_from", "search_radius", "y_radius", "error"):
                if key in self.got:
                    row[key] = self.got[key]
            if isinstance(self.got.get("candidates"), list):
                row["returned"] = self._returned()
                row["candidates"] = self.matches[:8]
                if row["returned"] > len(row["candidates"]):
                    row["truncated"] = True
            if self.handle:
                row["handle"] = self.handle
            return row
        if self.tool == "read_tool_observation":
            # Preserve paging, source completeness and the actual requested value.
            # Only expose the public projection. The usual report budget applies.
            for key, value in self.got.items():
                if key in {"tool", "reason", "success"}:
                    row[f"source_{key}"] = value
                elif key not in row:
                    row[key] = value
            return row
        if self.tool == "use_item" and isinstance(throw := self.got.get("thrown_entity"), Mapping):
            # Body's fact already includes the crossing uncertainty and retrieval when observed.
            fields = ("throw_position", "last_position", "dropped_position", "ended", "fact")
            row["thrown_entity"] = {k: throw[k] for k in fields if k in throw}
            if self.handle:
                row["handle"] = self.handle
            return row
        if self.tool == "read_nearby_entities" and isinstance(entities := self.got.get("entities"), list):
            row.update({k: self.got[k] for k in ("entities_complete", "complete", "coverage", *SAMPLE_FIELDS) if k in self.got})
            row["returned"] = self._returned()
            if self.handle:
                row["handle"] = self.handle
            row.update(projection.entity_report(entities))
            return row
        if self.tool not in {"read_blocks", "scan"}:
            # Other explicit reads carry the public observation, never raw execution metadata.
            if self._read:
                row.update({k: v for k, v in self.got.items() if k not in row})
                if self.tool == "read_state" and "pos" in row and row.get("position") == row["pos"]:
                    row.pop("position", None)
                    if row.get("block_pos") == _feet_cell(row["pos"]):
                        row.pop("block_pos", None)
                if self.tool == "read_state" and "time_of_day" in row and row.get("time") == row["time_of_day"]:
                    row.pop("time", None)
                if self.handle:
                    row["handle"] = self.handle
            return row
        blocks = self.got.get("blocks")
        if not isinstance(blocks, list):
            return row
        row.update({k: self.got[k] for k in ("complete", "visited", "unread", "sampled_at_ms",
                                             "expect", "entities", "entities_complete", "entities_not_read") if k in self.got})
        row["returned"] = self._returned()
        if self.handle:
            row["handle"] = self.handle
        if self.tool == "scan" and "matched_cells" in self.got:
            row["matched_cells"] = self.got["matched_cells"]
            if columns := self.got.get("column_map"):
                if projection.encoded_chars(columns) <= 2700 and (not self.got.get("complete") or len(blocks) > 8):
                    row["column_map"] = {**columns, "key": "+Z rows, +X columns. # any match, . none, ? unknown."}
                    return row
        view = projection.sampled_map(blocks) if self.tool == "read_blocks" else None
        if view:
            row["block_map"] = view
        elif len(blocks) <= 512 and projection.encoded_chars(blocks) <= 2400:
            row["matches" if self.tool == "scan" else "blocks"] = blocks
        elif self.tool == "read_blocks":
            row.update(projection.block_examples(blocks))
            layout = self.got.get("block_map")
            if layout:
                levels = layout["layers"]
                row["map_note"] = (f"Y {next(iter(levels))}..{next(reversed(levels))}. "
                                   "report(r.floor_map(y)) for headroom or r.map(first_y,last_y) for layers. Full data in block_map.")
            else:
                row["map_note"] = "Map unavailable for this sample. Use r.cell(pos) or read a smaller box."
        else:
            row["preview"] = ("Use r.columns.get((x,z)) or scan a smaller box for a map."
                              if self.tool == "scan" and self.got.get("column_map")
                              else "See r.got['blocks'] for the returned cells.")
        return row

    def compact(self) -> dict[str, Any]:
        row = {"tool": self.tool, "ok": self.ok, "reason": self.reason, "truncated": self.truncated}
        if isinstance(self.got, Mapping):
            for field_name in ("skipped_use", "block_contact", "block_at_target", "observed_drop", "source_count", "broke_owned", "below_floor", "footing_change", "cleared_for_arrival", "cleared_en_route", "liquid_replaced",
                               "portal_arrival", "floor_spans", "arrival_verified", "escape_verified", "fall", "landing_sample",
                               "until_met", "health_in_within_s", "exposure_unknown", "still_reached_by",
                               "short_of_floor", "distance_unknown", "separation_unconfirmed"):
                if field_name in self.got:
                    row[field_name] = self.got[field_name]
            if self.tool in {"clear_area", "build_structure"}:
                row.update({k: self.got[k] for k in ("changed_cells", "outcomes") if k in self.got})
            if self.tool in {"go_to_surface", "swim"}:
                row.update({k: self.got[k] for k in ("afloat", "pillar_up", "shore", "shore_blocks", "in_water", "on_ground",
                                                      "terrain_access", "dry_stand") if k in self.got})
            if self.tool == "pillar_up":
                row.update({k: self.got[k] for k in ("blocks_requested", "blocks_placed", "foundation_needed",
                                                      "blocks_raised", "position") if k in self.got})
            if self.tool == "watch_entity":
                row.update({k: self.got[k] for k in ("target", "first_target", "latest_target", "samples",
                                                       "distance_change", "aggressive", "in_sight") if k in self.got})
            if self.tool == "engage_entity":
                # A sweep can change targets. Observed deaths and subsequent
                # pickup are distinct from the inventory delta of the whole action.
                row.update({k: self.got[k] for k in ("attacks", "kills", "deaths_by_type", "last_kill_pos")
                            if self.got.get(k) is not None})
                if not self.ok:
                    row.update({k: self.got[k] for k in ("target_id", "target_last_pos", "target_distance", "max_range", "short_by",
                                                         "blocks_to_break", "allow_break", "sight_blocked_by",
                                                         "strike_state", "unreachable_ticks")
                                if self.got.get(k) is not None})
                if isinstance(drops := self.got.get("drops"), Mapping):
                    row["drops"] = _drop_summary(drops)
            if self.tool == "explore_for" and self.target is not None:
                row["match"] = self.target
            if self.tool == "read_area":
                row.update({k: self.got[k] for k in ("start", "end", "complete", "read_at", "expect", "block_map",
                                                      "requested_cells", "max_cells") if k in self.got})
        if self.failure:
            row['failure'] = self.failure
        if self.handle and (self.tool == "read_area" or not self.ok or self.truncated):
            row['handle'] = self.handle
        return row


# Facts every sample carries; one a sample lacks is not known now rather than a name the program got wrong.
_NUMBER_FACTS = frozenset(("health", "food", "time", "slots_used"))


class Facts:
    """The Body's latest facts as a program reads them: facts.health, facts.inventory, facts.count('coal').
    facts.edible is the food table (food.py), the same in every sample."""

    __slots__ = ("data", "unknown_item_ids", "_run")

    def __init__(self, data: Mapping[str, Any], unknown_item_ids: dict[str, list[str]] | None = None,
                 *, run: ProgramRun | None = None) -> None:
        self.data = dict(data)
        self.unknown_item_ids = unknown_item_ids
        self._run = run

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return self._read(name)

    def _read(self, name: str) -> Any:
        if name == "edible":
            from minebot.body.food import edible

            return edible()
        value = self._value(name)
        if name not in self.data and name not in _NUMBER_FACTS | {"light"}:
            raise ProgramError(f"facts.{name} is not known now")
        if value is None or name in _NUMBER_FACTS and (not isinstance(value, (int, float)) or isinstance(value, bool)):
            raise FactUnknown(f"facts.{name} is not known now")
        if name == "light" and not isinstance(value, Mapping):
            raise FactUnknown("facts.light is not known now")
        return value

    def get(self, name: str, default: Any = None) -> Any:
        value = self._value(name)
        return default if value is None else value

    def _value(self, name: str) -> Any:
        value = self.data.get(name)
        if name in ("selected_item", "offhand_item", "standing_on") and isinstance(value, str):
            return _GameId(value)
        if name == "standing_on" and isinstance(value, (list, tuple)) and len(value) == 3:
            value = Position(value)
        # Reading food or inventory alone does not rebind an old world's
        # coordinates. A program can locate itself again after a crossing.
        if (self._run is not None and value is not None and name in ("dimension", "position", "block_pos", "standing_on")
                and self.data.get("dimension") and not self.data.get("stale") and not self.data.get("missing")):
            self._run.coordinate_dimension = self.data["dimension"]
        return value

    def furnace_ready(self, pos: Any) -> bool:
        """Estimated batch readiness from the same record as the ladder, never proof of pickup."""
        cell = list(program_space.block_pos(pos))
        for furnace in self.known_furnaces:
            if furnace.get("pos") == cell:
                if furnace.get("ready_in_s") is None or furnace.get("done_by_now") is None:
                    break
                ready = guards.furnace_ready(furnace)
                if ready and self._run is not None and self.data.get("dimension"):
                    self._run.ready_furnace = (self.data["dimension"], tuple(cell))
                return ready
        raise FactUnknown(f"furnace readiness at {cell} is not known now")

    def count(self, item: str) -> int:
        name = _item_name(item)
        if name in guards.CATEGORIES:
            return guards.counted_items(name, self._read("inventory"))
        normalized = game_item_name(name).removeprefix("minecraft:")
        if not is_item(normalized) and self.unknown_item_ids is not None:
            self.unknown_item_ids.setdefault(normalized, near_items(str(item)))
        return int(self._read("inventory").get(normalized, 0))

    def __repr__(self) -> str:
        return f"facts({json.dumps(self.data, default=str)[:400]})"


def _item_name(name: Any) -> str:
    return str(name).strip().lower().removeprefix("minecraft:")


# The same contact and breathing readings as the reflex frame. A missing
# value stays unknown, including when a goal is checked on a later sample.
_CONTACT_FACTS = ("oxygen", "air_left_s", "way_up_s", "in_water", "in_lava", "head_in_liquid",
                  "on_ground", "standing_on", "inside_portal", "water_mobility", "offhand_item", "last_shot", "inventory_usable")


def _program_exposure(raw):
    """Keep the native totals and the same evidence grade Decision uses."""
    from minebot.contract.exposure import parse_cell
    sample = copy.deepcopy(raw)
    cell = parse_cell(sample)
    if cell is not None:
        sample["sources"] = [_ObservationRow(row, estimated=source.estimated)
                             for row, source in zip(sample["sources"], cell.sources)]
    return sample


def _feet_cell(position):
    if (isinstance(position, (list, tuple)) and len(position) == 3
            and all(type(c) in (int, float) and math.isfinite(c) for c in position)):
        return program_space.block_pos(position)
    return None


def program_facts(view: Mapping[str, Any], *, measure: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The basic facts a program reads, from one Body fact view."""
    from minebot.app.reflex_question import _inventory, entity_sample, transfer_capacity
    counts = _inventory(view)
    complete = view.get("inventory_complete")
    if view.get("inventory_includes_selected") is False:
        complete = False
    inventory = None
    if complete is not False and isinstance(counts, Mapping):
        inventory = {_item_name(name): int(count) for name, count in counts.items()
                     if isinstance(count, (int, float)) and not isinstance(count, bool)}
        if len(inventory) != len(counts):
            inventory = None
    position = view.get("position", view.get("pos"))
    from minebot.app import ledger
    from minebot.app.fact_view import program_records
    from minebot.body.combat_facts import entity_record

    sky = guards.evaluate({"open_sky": True}, view)
    entities = entity_sample(view)
    if entities is not None:
        entities = [_ObservationRow(entity_record(item)) for item in entities]

    return {
        "inventory": _RegistryFields(inventory) if inventory is not None else None,
        "fuel_capacity": (guards.fuel_capacity(view.get("fuel_surplus", inventory), None)
                          if inventory is not None else None),
        "gaps": ledger.item_gaps(measure, view),
        "inventory_complete": complete,
        "slots_used": view.get("inventory_slots_used"),
        "transfer_capacity": transfer_capacity(view),
        **program_records(view),
        "block_pos": _feet_cell(position),
        "position": (Position(position) if isinstance(position, (list, tuple)) and len(position) == 3
                     else list(position) if isinstance(position, (list, tuple)) else position),
        "dimension": view.get("dimension"),
        "health": view.get("health"),
        "food": view.get("food"),
        "time": view.get("time"),
        "light": view.get("light"),
        "selected_item": view.get("selected_item"),
        "surface": view.get("surface"),
        "open_sky": None if sky == guards.UNKNOWN else sky == guards.HOLDS,
        # What the Body wears, whether it burns, who is near and which liquids it saw: the same keys Decision reads.
        "armor": copy.deepcopy(view.get("armor")),
        "on_fire": view.get("on_fire"),
        **{key: copy.deepcopy(view.get(key)) for key in _CONTACT_FACTS},
        **({"inside_portal": None} if view.get("stale") or view.get("missing") else {}),
        "entities": entities,
        "water_seen": copy.deepcopy(view.get("water_seen")),
        "lava_seen": copy.deepcopy(view.get("lava_seen")),
        # The objective danger where the Body stands, the one reading protection and Decision judge by: what can
        # reach it within its horizon (exposure), and the place harming it.
        "shelter": copy.deepcopy(view.get("shelter")),
        "exposure_here": _program_exposure(view.get("exposure_here")),
        "exposure_sealed_here": _program_exposure(view.get("exposure_sealed_here")),
        "hurt_here": copy.deepcopy(view.get("hurt_here")),
        **{key: view[key] for key in ("type", "blocks", "surroundings", "source", *SAMPLE_FIELDS) if key in view},
    }


PROGRAM_FACT_FIELDS = frozenset((
    "inventory", "fuel_capacity", "gaps", "slots_used", "transfer_capacity", "position", "block_pos", "dimension", "health", "food", "time", "light",
    "selected_item", "surface", "open_sky", "type", "blocks", "surroundings", "source", "known_furnaces", "own_beds", "armor",
    "on_fire", "entities", "water_seen", "lava_seen", "shelter", "exposure_here", "exposure_sealed_here", "hurt_here", "edible", *_CONTACT_FACTS, *SAMPLE_FIELDS,
))
PROGRAM_FACT_METHODS = frozenset(("count", "get", "furnace_ready"))


@dataclass(frozen=True)
class ProgramSyntaxError:
    line: int
    col: int
    message: str

    def to_payload(self) -> dict[str, Any]:
        return {"line": self.line, "col": self.col, "message": self.message}


@dataclass(frozen=True)
class Program:
    code: str
    tree: ast.Module


class ProgramStatus(str, enum.Enum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    CANCELLED = "cancelled"
    BUDGET = "budget"


BLOCKED_INTERACTIONS = {
    "obstructed", "bucket_obstructed", "bucket_ray_missed", "line_of_sight_obstructed",
    "no_support_face", "placement_support_missing", "placement_face_obstructed",
    "placement_top_above_eyes", "swim_route_not_found", "no_route_found",
}


@dataclass(frozen=True)
class StepRecord:
    tool: str
    ok: bool
    reason: str
    line: int
    seconds: float
    detail: dict[str, Any] = field(default_factory=dict)
    motion: StepMotion | None = None
    dimension: str | None = None
    inventory_delta: dict[str, int] | None = None


def _failure_summary(step: StepRecord) -> dict[str, Any]:
    """Keep the first obstacle visible even after a chain of dependent failures."""
    row = {"tool": step.tool, "line": step.line, "reason": step.reason}
    for key in ("next", "failure", "handle", "target_cell", "collected"):
        if key in step.detail:
            row[key] = _fit_report(step.detail[key], REPORT_VALUE_CHARS)
    return row


def _failure_location(failed: StepRecord, recent: list[StepRecord]) -> tuple[str, bool]:
    target = failed.detail.get("target_cell")
    if target is None:
        return "", False
    if not failed.motion or failed.motion.dimension != failed.dimension:
        return f" at {target}", False
    feet = list(map(math.floor, failed.motion.end))
    location = f" at {target}, feet {feet}"
    if failed is not recent[0]:
        return location, False

    # Short preflight failures may finish between supervision frames. Only flag
    # crossing standing reach after a blockage, never a sweep of empty cells alone.
    from minebot.brain.registry import mobility_of
    span = []
    for step in recent:
        motion = step.motion
        if (step.ok or step.inventory_delta != {} or "target_cell" not in step.detail
                or mobility_of(step.tool) != "approach"
                or not motion or motion.dimension != failed.dimension
                or any(list(map(math.floor, p)) != feet for p in (motion.start, motion.end))):
            break
        span.append(step)
    if len(span) > 1 and any(s.reason in BLOCKED_INTERACTIONS for s in span):
        from minebot.body.interaction_support import INTERACTION_RANGE, block_reach
        if (block_reach(failed.motion.end, target) > INTERACTION_RANGE
                and all(block_reach(s.motion.end, s.detail["target_cell"]) <= INTERACTION_RANGE
                        for s in span[1:])):
            return f". Targets {span[-1].detail['target_cell']} → {target}, feet sampled in {feet}", True
    return location, False


def _cut_box(line: int, params: dict, result: Result) -> str:
    """BlockBatch visits ascending Y,Z,X. Unread counts only cells already visited."""
    low, high = zip(*(sorted(pair) for pair in zip(params["start"], params["end"])))
    layer = (high[0] - low[0] + 1) * (high[2] - low[2] + 1)
    count = layer * (high[1] - low[1] + 1)
    returned = len(result.got["blocks"])
    whole, part = divmod(returned, layer)
    first = low[1] + whole
    edge = f"Y={first} partial" if part else f"Y={first} not reached"
    fit = program_space.MAX_CELLS // layer
    retry = f"up to {fit} Y layers per box at this XZ size" if fit else "reduce XZ area"
    return (f"Line {line}: read_blocks returned {returned}/{count} cells from Y={low[1]}, {edge}. "
            f"Missing cells are unknown even if unread=0. For the cell limit use {retry}.")


def _short_walk_chain(steps: list[StepRecord]) -> bool:
    """Only suggest batching when five observed adjacent walks actually advanced."""
    if len(steps) < 5:
        return False
    legs = steps[-5:]
    previous = None
    for step in legs:
        motion = step.motion
        if (step.tool != "move_to" or not step.ok or step.reason != "arrived" or not motion
                or step.line != legs[0].line or step.inventory_delta != {}
                or step.detail.keys() & {"cleared_for_arrival", "cleared_en_route", "footing_change"}):
            return False
        start, end = (tuple(map(math.floor, point)) for point in (motion.start, motion.end))
        if previous is not None and (start != previous or motion.dimension != legs[0].motion.dimension):
            return False
        if abs(end[1] - start[1]) > 1 or abs(end[0] - start[0]) + abs(end[2] - start[2]) != 1:
            return False
        previous = end
    return math.dist(legs[0].motion.start[::2], legs[-1].motion.end[::2]) >= 3.5


def _shooting_report(steps: list[StepRecord]) -> str:
    """A later walk or a successful shot can push the obstruction out of the listed steps."""
    attempts = [s for s in steps if s.tool == "ranged_attack"]
    blocked = [i for i, s in enumerate(attempts) if s.reason == "no_clear_shot"]
    if not blocked:
        return ""
    released = [i for i, s in enumerate(attempts) if s.reason == "arrow_released"]
    calls = "call" if len(attempts) == 1 else "calls"
    text = f"{len(attempts)} ranged {calls}, {len(blocked)} blocked before firing, {len(released)} released."
    if note := attempts[blocked[-1]].detail.get("blocked_line"):
        text += f" {note}"
        if released and released[-1] > blocked[-1]:
            text += " A later shot was released."
    return text


class InvalidArguments(ProgramError):
    """A tool call cannot be dispatched with the arguments the program supplied."""


class ReferenceDoesNotHold(ProgramError):
    """An argument reference names nothing on the facts now: the call is not one the Body can make."""


def _unknown_item_line(name: str, near: list[str]) -> str:
    """What a program's end says of a name facts.count() was asked for that is no item id: it read 0, and 0 of a
    thing that does not exist is not 'none held'."""
    return f"unknown item ids counted as 0: {name} (near: {', '.join(near) if near else 'none'})"


def owns_call(program_id: str, call_id: str) -> bool:
    """Reads have a program id directly. A Body write also has the plan transport prefix."""
    return call_id.removeprefix("plan-").startswith(program_id + "-")


@dataclass
class ProgramRun:
    program_id: str
    code: str
    intent: str
    timeout_s: float = DEFAULT_TIMEOUT_S
    status: ProgramStatus = ProgramStatus.QUEUED
    end_reason: str | None = None
    end_line: int | None = None
    reports: list[dict[str, Any]] = field(default_factory=list)
    steps: list[StepRecord] = field(default_factory=list)
    body_claimed: bool = False
    reads: int = 0
    failed_reads: list[dict[str, Any]] = field(default_factory=list)
    seconds: float = 0.0
    reports_dropped: int = 0
    _report_units: int = field(default=0, init=False, repr=False)
    # Set when a step ended in RecoveryRequired: {reason, facts}.
    recovery: dict[str, Any] | None = None
    invalid_arguments: bool = False
    # The line running now, and what happened to its steps that the program did not see: protection took a step
    # and handed it back ({line, said}, the newest kept; notes_total counts them all).
    line: int = 0
    started_at: float | None = None
    active_tool: str | None = None
    # Same monotonic clock as the model's STATE. Polling reads never advance it.
    progress_at: float | None = None
    last_read: str | None = None
    interrupted_tool: str | None = None
    notes: list[dict[str, Any]] = field(default_factory=list)
    notes_total: int = 0
    requested_arguments: dict[str, Any] = field(default_factory=dict)
    effective_arguments: dict[str, Any] = field(default_factory=dict)
    # Consecutive failures or identical, unproductive search hits.
    same_stall: tuple[str, str, int] | None = None
    # Seconds its waits with meanwhile='hold' kept every other item off the Body.
    held_waiting_s: float = 0.0
    # After a failed Body step: what the cells around where the program left the Body hold (spatial_sense.ways_out).
    ways_out: list[str] = field(default_factory=list)
    unknown_item_ids: dict[str, list[str]] = field(default_factory=dict)
    # int() of a negative non-whole number, by line: it cuts toward zero, the block a point is in is its floor.
    truncated_ints: list[tuple[int, float]] = field(default_factory=list)
    empty_ranges: dict[int, str] = field(default_factory=dict)
    last_cut_box: str | None = None
    coordinate_dimension: str | None = None
    # A positive observation is useful through admission of the next step only.
    ready_furnace: tuple[str, tuple[int, ...]] | None = None
    # Known at admission, even if the program finds no target and dispatches nothing.
    can_act: bool = False
    # A composite action can find a real obstruction before it issues its first Body step.
    blocked_before_step: dict[str, Any] | None = None
    handoff: str | None = None
    # Only messages received while this program was already on the books.
    followups: tuple[str, ...] = field(default=(), repr=False)

    returned_failure: str | None = None

    def recent_successes(self) -> str:
        recent = [f"{step.tool} ({step.reason[:80] or 'ok'})" for step in self.steps if step.ok][-3:]
        if self.last_read:
            recent.append(self.last_read)
        return ", ".join(recent)

    @property
    def failed_attempt(self) -> str | None:
        """The author returned a failed action, or no attempted action succeeded."""
        if self.status is not ProgramStatus.COMPLETED:
            return None
        if self.returned_failure:
            return self.returned_failure
        if not any(step.ok for step in self.steps):
            if self.blocked_before_step:
                return self.blocked_before_step["reason"]
            if self.steps:
                return self.steps[-1].reason or "step_failed"
        return None

    @property
    def first_line(self) -> str:
        return next((line.strip() for line in self.code.splitlines()
                     if line.strip() and not line.strip().startswith("#")), "")

    def append_report(self, entry: dict[str, Any]) -> None:
        """Keep the original calls for wait cursors. Short positional rows share storage,
        while structured records still have the same bound of MAX_REPORTS."""
        self.reports.append(entry)
        self._report_units += _report_cost(entry)
        while self._report_units > REPORTS_CHARS:
            self._report_units -= _report_cost(self.reports.pop(0))
            self.reports_dropped += 1

    def _target_feedback(self) -> str:
        """Report equal outcomes across cells without assuming an identical cause."""
        targets = set()
        last = None
        for step in reversed(self.steps[-6:]):
            if not step.dimension or step.inventory_delta:
                break
            if step.ok and step.tool in {"move_to", "swim", "go_ashore"} and step.inventory_delta == {}:
                if step.dimension != self.steps[-1].dimension:
                    break
                continue
            cell = step.detail.get("target_cell")
            if step.ok or not cell or step.dimension != self.steps[-1].dimension:
                break
            if last and (step.tool, step.reason) != (last.tool, last.reason):
                break
            last = step
            targets.add(tuple(cell))
        if len(targets) > 1:
            return f"{last.tool}: {last.reason[:48]} across {len(targets)} distinct targets. "
        return ""

    def stage(self, *, budget: int = 640) -> dict[str, Any]:
        """Recent execution evidence only. Never infer a goal verdict from control flow.
        Keep short reports verbatim (including negatives), and say when rows
        are missing. The first dependency can precede the last two reports.
        """
        steps = self.steps[-3:]
        evidence: dict[str, Any] = {}
        if steps:
            if repeated := self._target_feedback():
                evidence["across_targets"] = repeated.strip()
            evidence["steps"] = [f"{s.tool} {'ok' if s.ok else 'failed'}: {s.reason[:60]}" for s in steps]
            effects = []
            for i, step in enumerate(steps, 1):
                effect: dict[str, Any] = {"step": i}
                motion = step.motion
                if motion and motion.start != motion.end:
                    effect.update({"dimension": motion.dimension, "from": motion.start, "to": motion.end})
                delta = step.inventory_delta
                if delta is not None:
                    effect["inventory_delta"] = dict(list(delta.items())[:6])
                    if len(delta) > 6:
                        effect["more_items"] = len(delta) - 6
                if len(effect) > 1:
                    effects.append(effect)
            if effects:
                evidence["effects"] = effects
            if len(self.steps) > len(steps):
                evidence["earlier_steps"] = len(self.steps) - len(steps)
        reports = tuple(self.reports)
        if reports:
            kept = {}
            # Alternate newest and oldest first, then restore execution order.
            size = len(reports)
            for n in range(size):
                index = size - 1 - n // 2 if n % 2 == 0 else n // 2
                entry = reports[index]
                cost = len(json.dumps(entry, ensure_ascii=False, separators=(",", ":"), default=str)) + 1
                if cost <= budget:
                    kept[index] = entry
                    budget -= cost
                if budget < 12 or len(kept) >= 8:
                    break
            if kept:
                evidence["reports"] = [kept[k] for k in sorted(kept)]
            omitted = self.reports_dropped + size - len(kept)
            if omitted:
                evidence["reports_omitted"] = omitted
                # Give a bounded preview even if no complete row fits.
                if not kept:
                    evidence["latest_excerpt"] = json.dumps(
                        reports[-1], ensure_ascii=False, default=str)[:max(0, budget - 1)] + "…"
        return evidence

    def recent_work(self, *, tool: str | None = None, line: int | None = None) -> dict[str, Any]:
        """A bounded account of this method, including successful recovery after a failure."""
        if not self.steps or not (dimension := self.steps[-1].dimension):
            return {}
        recent = []
        for step in reversed(self.steps[-6:]):
            if step.dimension != dimension:
                break
            recent.append(step)
        last_failure = next((step for step in recent if not step.ok), None)
        if last_failure is None:
            return {}
        rows = []
        for step in reversed(recent):
            target = f" at {step.detail['target_cell']}" if "target_cell" in step.detail else ""
            if match := step.detail.get("match"):
                target = f" saw {match.get('name')} at {match.get('pos')}"
            elif search := step.detail.get("search"):
                if "cells_new" in search and "cells_seen" in search:
                    target = f" saw {search['cells_new']} new of {search['cells_seen']} cells"
            rows.append(f"L{step.line} {step.tool}{target} {'ok' if step.ok else 'failed'} {step.reason[:42]}"
                        + step.detail.get("mining_observation", ""))
        changes: dict[str, int] = {}
        for step in recent:
            if step.inventory_delta is not None:
                for item, count in step.inventory_delta.items():
                    changes[item] = changes.get(item, 0) + count
        nonzero = [f"{item} {count:+}" for item, count in changes.items() if count]
        delta = ", ".join(nonzero[:4]) + (", …" if len(nonzero) > 4 else "")
        if any(step.inventory_delta is None for step in recent):
            delta = f"partial ({delta})" if delta else "unknown"
        inventory = f"Bag change across {len(recent)} steps: {delta or 'none'}."
        # A loop may prepare each attempt with a successful, very short
        # step. Keep that evidence, and distinguish it from the last result
        # of the operation being attempted now.
        previous = next((s for s in recent if s.line == line and s.tool == tool), None)
        retry = previous is not None and not previous.ok and recent[0].ok
        note = f"The last attempt on this line (L{line}) failed. " if retry else ""
        failed = previous if retry else last_failure
        location, drift = _failure_location(failed, recent)
        pattern = self._target_feedback()
        return {"dimension": dimension, "last_failed": not recent[0].ok,
                **({"target_drift": True} if drift else {}),
                **({"retry_after_failure": True} if retry else {}),
                "previous_step": rows[-1].partition("; arguments.")[0],
                "text": f"{pattern}{note}{inventory} " + ". ".join(rows),
                "brief": f"{pattern}{dimension.removeprefix('minecraft:')}, L{failed.line} {failed.tool} failed "
                         f"{failed.reason[:42]}{failed.detail.get('mining_observation', '')}{location}. {inventory}"}

    def recent_travel(self) -> dict[str, Any]:
        """Report the effects of several steps together. Returning can be the purpose of a trip."""
        steps = []
        for step in reversed(self.steps[-6:]):
            motion = step.motion
            if not motion or (steps and (motion.dimension != steps[-1].motion.dimension
                                         or motion.end != steps[-1].motion.start)):
                break
            steps.append(step)
        travel = [step.motion for step in steps if step.tool in TRAVEL_STEPS]
        if len(travel) < 2:
            return {}
        # The newest leg brought the Body closer to the preceding leg's origin. This
        # fact can warrant a question even on safe ground. It does not say why it returned.
        newest, previous = travel[:2]
        origin = previous.start[::2]
        back = (steps[0].tool in TRAVEL_STEPS
                and math.dist(origin, newest.end[::2]) < math.dist(origin, newest.start[::2]))
        steps.reverse()
        first, last = steps[0].motion, steps[-1].motion
        lengths = sum(math.dist(s.motion.start[::2], s.motion.end[::2]) for s in steps)
        net = math.dist(first.start[::2], last.end[::2])
        seconds = sum(s.seconds for s in steps)
        # Arriving can change the site. Summarize confirmed edits from this
        # continuous window only. Count events, not cells still held today.
        edits = Counter()
        for step in steps:
            for change in step.detail.get("cleared_for_arrival", ()):
                if block := change.get("before"):
                    edits[f"broke {block}"] += 1
            if route := step.detail.get("cleared_en_route"):
                edits["blocks broken en route"] += route["observed"]
            support = step.detail.get("footing_change")
            if support and (block := support.get("after")):
                edits[f"placed {block} underfoot"] += 1
        tail = steps[-2:] if edits else steps[-4:]
        ends = " ".join(f"{s.tool} {s.reason[:36]} → {list(s.motion.end)}." for s in tail)
        if edits:
            changes = ", ".join(f"{kind} ×{n}" for kind, n in edits.most_common(4))
            ends = f"Movement effects: {changes}{', …' if len(edits) > 4 else ''}. {ends}"
        text = (f"{len(steps)} steps, {seconds:.0f}s. Start {list(first.start)}, end {list(last.end)}. "
                f"Horizontal offsets total {lengths:.0f} blocks, net {net:.0f}. {ends}")
        return {"dimension": last.dimension, "text": text, "moved_back": back}

    def summary(self, reports_said: int = 0) -> dict[str, Any]:
        """The compact end the Agent reads: no per-step payloads. The first reports_said reports reached the
        Agent already (a wait's answer): they are counted, not said again."""
        out: dict[str, Any] = {"program_id": self.program_id, "status": self.status.value,
                               "end_reason": self.end_reason, "end_line": self.end_line}
        if self.interrupted_tool:
            out["interrupted_tool"] = self.interrupted_tool
        lines = self.code.splitlines()
        if self.end_line and 0 < self.end_line <= len(lines):
            out["end_code"] = lines[self.end_line - 1].strip()[:120]
        # The newest reports that fit in REPORTS_CHARS; the older ones are counted.
        start = max(0, reports_said - self.reports_dropped)
        dropped = max(0, self.reports_dropped - reports_said)
        reports = []
        left = REPORTS_CHARS
        # A loop can report a whole map one row at a time. Only fold neighbours
        # from the same source line, after slicing away previously delivered rows.
        compact = len(self.reports) - start > MAX_REPORTS or _size(self.reports[start:]) > left
        # A label that only repeats the following layer height carries
        # no extra evidence. Work on the undelivered suffix, never the cursor.
        pending = []
        reserve = 0
        for entry in self.reports[start:]:
            page = entry.get("said")
            if isinstance(page, dict) and (isinstance(page, _Layers) or "block_map" in page):
                # Keep space for the map and for the program's own conclusion.
                reserve = min(REPORTS_CHARS - 3 * REPORT_VALUE_CHARS, reserve + _size(entry) + 2)
            if isinstance(page, _Layers) and isinstance(page.get("layers"), dict):
                if pending and len(page["layers"]) == 1 and pending[-1].keys() == {"line", "said"}:
                    y = next(iter(page["layers"]))
                    label = pending[-1]["said"]
                    if (isinstance(label, str) and label.lower().strip() in (f"y {y}", f"y={y}", f"--- y={y}")):
                        pending.pop()
            pending.append(entry)
        joining = None
        for index in range(len(pending) - 1, -1, -1):
            entry = pending[index]
            # Share coordinates and symbols only across layers of the same
            # read, after applying the wait cursor. Never crop a row or legend.
            layer = entry.get("said")
            if isinstance(layer, _Layers) and entry.keys() == {"line", "said"}:
                tail = reports[-1] if reports else {}
                later = tail.get("said")
                if (reports and pending[index + 1].keys() == entry.keys()
                        and (merged := layer.join(later)) is not None):
                    combined = {"line": entry["line"], "said": merged}
                    if entry["line"] != tail["line"] or "lines" in tail:
                        combined["lines"] = [entry["line"], *tail.get("lines", [tail["line"]])]
                    cost = _size(combined) - _size(tail)
                    if cost <= left:
                        reports[-1] = combined
                        left -= cost
                        continue
                if _size(entry) + 2 > left:
                    dropped += index + 1
                    out["omitted_y"] = [y for e in pending[:index+1]
                                        if isinstance((page := e.get("said")), _Layers)
                                        and page._sample is layer._sample and isinstance(page.get("layers"), dict)
                                        for y in page["layers"]][:MAX_REPORTS]
                    break
                reserve = 0
            elif isinstance(layer, dict) and "block_map" in layer:
                reserve = 0
            elif reserve and _size(entry) + 2 > left - reserve and left - reserve > REPORT_VALUE_CHARS:
                entry = _fit_report(entry, left - reserve - 2)
            row = _report_row(entry) if compact else None
            if row and row == joining and entry["line"] == reports[-1]["line"]:
                # A newline costs the two JSON string quotes. For positional rows
                # keep the values typed, paying for a separator and one outer list.
                last = reports[-1]
                cost = _size(entry["said"])
                if row == "values":
                    cost += 2 if "rows" in last else 4
                if cost > left:
                    dropped += index + 1
                    break
                if row == "values":
                    tail = last["rows"] if "rows" in last else [last["said"]]
                    reports[-1] = {"line": entry["line"], "rows": [entry["said"], *tail]}
                else:
                    reports[-1] = {**entry, "said": entry["said"] + "\n" + last["said"]}
                left -= cost
                continue
            joining = row
            if _size(entry) + 2 > left:
                joining = None
                # A short conclusion after a large report should not evict it.
                if left < REPORT_VALUE_CHARS:
                    dropped += index + 1
                    break
                entry = _fit_report(entry, left - 2)
            reports.append(entry)
            left -= _size(entry) + 2
        reports.reverse()
        if reports:
            out["reports"] = reports
        if dropped:
            out["reports_dropped"] = dropped
        if reports_said:
            out["reports_said_before"] = reports_said
        if self.handoff:
            out["handoff"] = self.handoff
        if self.failed_reads:
            out["failed_reads"] = self.failed_reads[-SUMMARY_STEPS:]
        if self.blocked_before_step:
            out["blocked_before_step"] = self.blocked_before_step
        if self.held_waiting_s >= 1:
            out["held"] = (f"held the Body {round(self.held_waiting_s)} s waiting (meanwhile='hold'); "
                           "no other work had the Body for that time")
        shown = self.steps[-SUMMARY_STEPS:]
        out["steps"] = [{"tool": step.tool, "ok": step.ok, "reason": step.reason, "line": step.line}
                        for step in shown]
        first_failure = next((step for step in self.steps if not step.ok), None)
        if first_failure is not None and not any(step is first_failure for step in shown):
            out["first_failure"] = _failure_summary(first_failure)
        for row, step in zip(out["steps"], shown):
            if step is first_failure:
                row.update(_failure_summary(step))
            if step.detail.get("collected"):
                row["collected"] = step.detail["collected"]
            elif not step.ok and step.inventory_delta:
                row["inventory_delta"] = _fit_report(step.inventory_delta, REPORT_VALUE_CHARS)
            for key in ("discard", "worksite", "match"):
                if key in step.detail:
                    row[key] = step.detail[key]
        # A click can replace a source. An accepted state can skip a click
        # entirely. Keep the latest evidence of each unless already reported.
        for key in ("block_contact", "skipped_use"):
            latest = True
            for row, step in reversed(list(zip(out["steps"], shown))):
                evidence = step.detail.get(key)
                if not evidence:
                    continue
                # A scoop supersedes the water reading but not the changes beside it.
                adjacent = evidence.get("adjacent_changes") if key == "block_contact" else None
                if not latest and not adjacent:
                    continue
                if not any(isinstance(value, dict) and (value == evidence or value.get(key) == evidence)
                           for report in reports for value in report.values()):
                    if latest:
                        row[key] = ({k: evidence[k] for k in ("before", "after") if k in evidence}
                                    if key == "block_contact" else evidence)
                    if adjacent:
                        row["adjacent_changes"] = adjacent
                latest = False
        # A later scoop can hide a source replacement in the latest contact.
        for row, step in reversed(list(zip(out["steps"], shown))):
            contact = step.detail.get("block_contact")
            if step.tool != "use_on_block" or not isinstance(contact, dict):
                continue
            before, after = contact.get("before"), contact.get("after")
            if (isinstance(before, dict) and isinstance(after, dict)
                    and before.get("block") == "lava" and before.get("source") is True
                    and before.get("pos") and before["pos"] == after.get("pos")
                    and after.get("block") == "water" and after.get("source") is True):
                row["fluid_change"] = (
                    f"Water replaced the lava source at {before['pos']}. "
                    "The pour left water there. To form obsidian, keep the source "
                    "at observe_pos and set pos to a different open cell above or beside it.")
                break
        # Earlier breaks can describe ore that a later step already removed.
        if shown and shown[-1].ok and (ore := shown[-1].detail.get("adjacent_ore_at_break")):
            if not any(isinstance(r.get("said"), dict) and r["said"].get("adjacent_ore_at_break") == ore
                       for r in self.reports):
                out["steps"][-1]["adjacent_ore_at_break"] = ore
        for key in ("drops", "dive_budget", "search", "footing_change", "cleared_for_arrival",
                    "cleared_en_route", "liquid_replaced"):
            for row, step in reversed(list(zip(out["steps"], shown))):
                if key in step.detail:
                    row[key] = step.detail[key]
                    break
        for index in reversed(range(len(shown))):
            if not shown[index].ok:
                out['steps'][index].update({k: copy.deepcopy(v) for k, v in shown[index].detail.items()
                                             if k not in ("blocked_line", "block_contact", "skipped_use")})
                # Consecutive calls can have the same failure code but
                # different causes. Keep a contrasting hint on its own step.
                last = shown[index]
                first = None
                for i in range(index - 1, -1, -1):
                    prior = shown[i]
                    if prior.ok or (prior.tool, prior.line, prior.reason) != (last.tool, last.line, last.reason):
                        break
                    if prior.detail.get("next") and prior.detail["next"] != last.detail.get("next"):
                        first = i
                if first is not None:
                    for key in ("target_cell", "next"):
                        if key in shown[first].detail:
                            out["steps"][first][key] = copy.deepcopy(shown[first].detail[key])
                break
        ok = sum(1 for step in self.steps if step.ok)
        out["counts"] = {"steps": len(self.steps), "ok": ok, "failed": len(self.steps) - ok, "reads": self.reads}
        if len(self.steps) > len(shown):
            out["counts"]["steps_not_listed"] = len(self.steps) - len(shown)
        if shooting := _shooting_report(self.steps):
            out["shooting"] = shooting
        if travel := self.recent_travel():
            out["travel"] = travel["text"]
        if _short_walk_chain(self.steps):
            out["travel_hint"] = ("Five adjacent moves. For travel, try one farther move_to with radius=2, "
                                  "walk_only=True, max_fall=1. Keep radius=0 for exact footing.")
        if self.unknown_item_ids:
            # Not a key ending in _ids: the Agent's message leaves those out as record ids (plain_facts.RECORD_SUFFIXES).
            out["unknown_names"] = [_unknown_item_line(name, near) for name, near in self.unknown_item_ids.items()]
        if self.last_cut_box:
            out["last_cut_box"] = self.last_cut_box
        if self.empty_ranges:
            out["empty_ranges"] = list(self.empty_ranges.values())
        if self.truncated_ints:
            out["int_toward_zero"] = [
                f"line {line}: int({f'{value:.2f}' if round(value, 2) == value else value}) is {int(value)}. "
                f"block_pos floors to the containing block ({math.floor(value)}). "
                "Use facts.block_pos for your feet or block_pos(point) for another point."
                for line, value in self.truncated_ints]
        out["body_claimed"] = self.body_claimed
        if self.requested_arguments:
            out["effective_arguments"] = _argument_summary(self.effective_arguments)
            if self.requested_arguments != self.effective_arguments:
                out["requested_arguments"] = _argument_summary(self.requested_arguments)
        if self.ways_out:
            out["ways_out"] = self.ways_out
        out["seconds"] = round(self.seconds, 1)
        return out


class ProgramHost(Protocol):
    """All a program touches: Body steps (raise Interrupted), reads, facts and a clock."""

    drawings: dict

    async def body_step(self, tool: str, args: dict[str, Any], line: int) -> Result: ...

    async def read(self, tool: str, args: dict[str, Any]) -> Result: ...

    async def facts(self) -> Mapping[str, Any]: ...

    async def judge_goal(self, reason: str) -> None: ...

    def now(self) -> float: ...


@dataclass(frozen=True)
class FunctionSpec:
    name: str
    params: tuple[str, ...]
    required: frozenset[str]
    body: bool
    description: str
    schema: Mapping[str, Any]

    @property
    def binding_params(self) -> frozenset[str]:
        # Compatibility names are part of the contract in both admission and execution.
        aliases = {"timeout_s"} if "timeout_s" not in self.params else set()
        return frozenset(self.params) | aliases | ({"intent"} if self.body else set())

    def signature(self) -> str:
        """Names and defaults, with the values a parameter takes where its schema fixes them (an enum, a list of
        positions, an object's keys), so a program is written right the first time."""
        properties = self.schema.get("properties") or {}
        parts = []
        for name in self.params:
            prop = properties.get(name) or {}
            shape = _shape(prop)
            part = f"{name}: {shape}" if shape else name
            if name not in self.required:
                default = prop.get("default")
                part += f"{' = ' if shape else '='}{json.dumps(default) if default is not None else 'None'}"
            parts.append(part)
        return f"{self.name}({', '.join(parts)})"


def _shape(prop: Mapping[str, Any]) -> str | None:
    """The values a parameter's schema allows when its type alone does not say them, or None."""
    if isinstance(prop.get("enum"), list):
        return "|".join(str(value) for value in prop["enum"])
    items = prop.get("items")
    kinds = prop.get("type")
    values = prop.get("additionalProperties")
    if (isinstance(kinds, list) and "array" in kinds and "object" in kinds and
            isinstance(items, Mapping) and items.get("type") == "string" and
            isinstance(values, Mapping) and values.get("type") == "integer"):
        return "[ids] or {id: count}"
    if prop.get("type") == "array" and isinstance(items, Mapping):
        inner = _shape(items)
        if not inner and items.get("type") == "string":
            return "list[str]"
        if items.get("type") == "array" and inner is None and items.get("minItems") == items.get("maxItems") == 3:
            inner = "[x,y,z]"
        return f"[{inner},...]" if inner else None
    keys = prop.get("properties")
    if prop.get("type") == "object" and isinstance(keys, Mapping) and keys:
        return "{" + ",".join(str(key) for key in keys) + "}"
    return None


def _schema_error(spec: FunctionSpec, error: Any) -> str:
    """A schema refusal said with what the parameter takes: the allowed keys, values or shape, never cut short."""
    path = list(error.absolute_path)
    where = ".".join(str(part) for part in path) or "arguments"
    said = (f"{len(error.instance)} items, maximum {error.validator_value}"
            if error.validator == "maxItems" else error.message)
    if len(said) > 200:
        # A long argument can otherwise crowd the actual reason out of every receipt.
        said = said[:75] + " ... " + said[-120:]
        if error.validator == "type":
            want = error.validator_value
            said = f"expected {' or '.join(want) if isinstance(want, list) else want}, got {type(error.instance).__name__}"
    if spec.name == "move_away" and path == ["until"] and isinstance(error.instance, Mapping) and "health" in error.instance:
        said += ". until limits incoming damage over time. Check facts.health separately"
    if error.validator == "additionalProperties" and isinstance(error.schema.get("properties"), Mapping):
        said += "; allowed keys: " + ", ".join(str(key) for key in error.schema["properties"])
    elif error.validator == "enum":
        said = f"{error.instance!r} is not one of " + "|".join(str(value) for value in error.validator_value)
    else:
        prop = (spec.schema.get("properties") or {}).get(path[0]) if path else None
        shape = _shape(prop) if isinstance(prop, Mapping) else None
        if shape:
            said += f"; {path[0]} takes {shape}"
    return f"{spec.name} {where}: {said}; parameters: {spec.signature()}"


_CARDINAL = program_space.CARDINAL
_PASSAGE = FunctionSpec(
    "open_passage", ("direction", "length", "timeout_s"), frozenset({"direction", "length"}), True,
    "Clear a straight two-high passage from the next cell and walk to its end, requiring a continuous solid floor. "
    "Length is 1–128 blocks at your feet level. Checks the whole floor first, then uses clear_area and move_to. "
    "Returns the blocked floor position or the failing step. A failed walk can leave the passage open.",
    {"type": "object", "properties": {"direction": {"type": "string", "enum": list(_CARDINAL)},
        "length": {"type": "integer", "minimum": 1, "maximum": 128},
        "timeout_s": {"type": "number", "exclusiveMinimum": 0, "maximum": 300, "default": 120}}})


def program_functions(registry: Any) -> dict[str, FunctionSpec]:
    """Every tool a program may call (registry.program_names), by name, in registration order."""
    out: dict[str, FunctionSpec] = {}
    for name in registry.program_names():
        tool = registry.get(name)
        schema = tool.input_schema if isinstance(tool.input_schema, Mapping) else {}
        properties = schema.get("properties") if isinstance(schema.get("properties"), Mapping) else {}
        params = tuple(str(key) for key in properties if key not in ("intent", "need"))
        required = frozenset(str(key) for key in schema.get("required") or () if key in params)
        out[name] = FunctionSpec(name, params, required, bool(tool.sidecar.can_mutate_body),
                                 str(tool.description or ""), name_params.with_name_rules(name, schema))
    if {"read_blocks", "clear_area", "move_to"} <= out.keys():
        out.setdefault(_PASSAGE.name, _PASSAGE)
    return out


def _first_sentence(text: str, limit: int = 140) -> str:
    text = " ".join(text.split())
    end = text.find(". ")
    sentence = text if end < 0 else text[:end + 1]
    return sentence if len(sentence) <= limit else sentence[:limit - 3].rstrip() + "..."


def function_table(registry: Any) -> str:
    """One line per program-callable function: its signature and the first sentence of its description."""
    return table_of(program_functions(registry))


def table_of(functions: Mapping[str, FunctionSpec]) -> str:
    return "\n".join(f"{spec.signature()}{'' if spec.body else ' [read]'} - {_first_sentence(spec.description)}"
                     for spec in functions.values())


def describe(spec: FunctionSpec) -> str:
    """The full description and parameters of one function, as help(name) gives it."""
    properties = spec.schema.get("properties") or {}
    lines = [spec.signature() + (" - changes the Body" if spec.body else " - reads only"), spec.description]
    for name in spec.params:
        prop = properties.get(name) or {}
        kind = str(prop.get("type") or "any")
        if "enum" in prop:
            kind = f"{kind} in {json.dumps(prop['enum'])}"
        said = " ".join(str(prop.get("description") or "").split())[:200]
        lines.append(f"- {name}{' (required)' if name in spec.required else ''}: {kind}{'; ' + said if said else ''}")
    return "\n".join(lines)


def _with_notes(reason: Any, notes: str) -> str:
    text = str(reason or "")
    return f"{text}; {notes}" if text and notes else notes or text


def _contains_reference(value: Any) -> bool:
    if isinstance(value, Mapping):
        from minebot.app.guards import is_reference
        return is_reference(value) or any(_contains_reference(child) for child in value.values())
    if isinstance(value, (list, tuple)):
        return any(_contains_reference(child) for child in value)
    return False


def _argument_values(value: Any, path: str = "arguments"):
    if isinstance(value, Mapping):
        from minebot.app.guards import is_reference
        if is_reference(value):
            yield path, value
            return
        for key, child in value.items():
            yield from _argument_values(child, f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            yield from _argument_values(child, f"{path}[{index}]")


def _short_value(value: Any) -> str:
    try:
        return json.dumps(value, default=str, separators=(",", ":"))[:120]
    except (TypeError, ValueError):
        return str(value)[:120]


def _read_names(values: list[Any], rule: Any, path: str, notes: list[str], *, many: bool,
                most: int | None = None) -> list[Any]:
    """Game names read the way the game spells them (game_names.read_name); one with no reading is refused."""
    out: list[Any] = []
    for index, value in enumerate(values):
        if not isinstance(value, str):
            out.append(value)
            continue
        where = f"{path}.{index}" if many else path
        try:
            names, note = game_names.read_name(value, rule, many=many, most=most)
        except game_names.UnknownName as exc:
            raise InvalidArguments(f"{where} {exc}") from None
        if note:
            notes.append(f"{where} {note}")
        out.extend(name for name in names if name not in out)
    return out


def _cell_argument(tool, name, value):
    """Normalize shorthand identically in literal checks and runtime binding."""
    if tool == "read_nearby_entities" and name == "match" and isinstance(value, Mapping):
        if set(value) == {"type"} and isinstance(value["type"], str):
            return value["type"]
    if tool == "scan" and name == "condition" and isinstance(value, str) and value.strip():
        return {"type": value.strip()}
    if name in ("pos", "observe_pos", "farmland_pos", "start", "end"):
        return program_space.cell_point(value)
    if name == "cells" and tool in ("read_blocks", "build_cells"):
        if isinstance(value, Mapping):
            value = [value]
        if tool == "build_cells" and isinstance(value, list):
            return [_design_cell(c) for c in value]
    if name in ("protect_blocks", "stand_points", "away_from") or (tool == "read_blocks" and name == "cells"):
        if isinstance(value, list):
            return [program_space.cell_point(c) for c in value]
    return value


def _coerce_schema_value(value: Any, schema: Mapping[str, Any], path: str, notes: list[str]) -> Any:
    """Apply safe compatibility coercions and schema bounds before validation."""
    rule = name_params.rule_of(schema)
    if rule is not None and isinstance(value, str):
        value = _read_names([value], rule, path, notes, many=False)[0]
    item_rule = name_params.rule_of(schema.get("items")) if isinstance(schema.get("items"), Mapping) else None
    if item_rule is not None and isinstance(value, str):
        notes.append(f"{path} wrapped as [{value!r}]")
        value = [value]
    if item_rule is not None and isinstance(value, list):
        most = schema.get("maxItems")
        value = _read_names(value, item_rule, path, notes, many=True, most=most if isinstance(most, int) else None)
    key_rule = name_params.rule_of({name_params.KEY: schema.get("x-game-name-keys")})
    if key_rule is not None and isinstance(value, Mapping):
        read: dict[str, Any] = {}
        for key, amount in value.items():
            name = _read_names([key], key_rule, f"{path}.{key}", notes, many=False)[0] if isinstance(key, str) else key
            read[name] = read.get(name, 0) + amount if isinstance(amount, (int, float)) and name in read else amount
        value = read
    kind = schema.get("type")
    kinds = kind if isinstance(kind, list) else [kind]
    if "integer" in kinds and isinstance(value, float):
        original = value
        value = math.floor(value)
        notes.append(f"{path} {original:g} floored to {value}")
    if isinstance(value, (int, float)) and not isinstance(value, bool) and any(k in ("number", "integer") for k in kinds):
        original = value
        minimum = schema.get("minimum")
        maximum = schema.get("maximum")
        if isinstance(minimum, (int, float)) and value < minimum:
            if path.rsplit(".", 1)[-1] == "count":
                raise InvalidArguments(f"{path} requested {value:g}, below the minimum {minimum:g}; "
                                       "repair count to a positive quantity")
            value = minimum
        exclusive = schema.get("exclusiveMinimum")
        if isinstance(exclusive, (int, float)) and value <= exclusive:
            value = exclusive + (1 if "integer" in kinds else 0.001)
        if isinstance(maximum, (int, float)) and value > maximum:
            value = maximum
        if value != original:
            notes.append(f"{path} {original:g} clamped to {value:g}")
    if schema.get("type") == "array" and not isinstance(value, list):
        item_schema = schema.get("items") if isinstance(schema.get("items"), Mapping) else {}
        if item_schema.get("type") == "string" and isinstance(value, str):
            notes.append(f"{path} wrapped as [{value!r}]")
            value = [value]
        elif item_schema.get("type") == "string" and isinstance(value, Mapping):
            return value
    enum_values = schema.get("enum")
    if isinstance(value, str) and isinstance(enum_values, list):
        normalized = value.strip().lower().replace("_", "").replace("-", "").replace(" ", "")
        synonyms = schema.get("x-enum-synonyms")
        synonyms = synonyms if isinstance(synonyms, Mapping) else {}
        canonical = next((candidate for candidate in enum_values
                          if isinstance(candidate, str)
                          and candidate.lower().replace("_", "").replace("-", "").replace(" ", "") == normalized), None)
        if canonical is None:
            canonical = next((target for alias, target in synonyms.items()
                              if isinstance(alias, str) and isinstance(target, str)
                              and alias.lower().replace("_", "").replace("-", "").replace(" ", "") == normalized), None)
        if canonical is not None and canonical != value:
            notes.append(f"{path} {value!r} normalized to {canonical!r}")
            value = canonical
    if isinstance(list_value := value, list) and schema.get("items") is not None:
        item_schema = schema.get("items") if isinstance(schema.get("items"), Mapping) else {}
        return [_coerce_schema_value(item, item_schema, f"{path}.{index}", notes)
                for index, item in enumerate(list_value)]
    if isinstance(value, Mapping) and schema.get("properties"):
        properties = schema.get("properties")
        if isinstance(properties, Mapping):
            return {key: _coerce_schema_value(item, properties.get(key) or {}, f"{path}.{key}", notes)
                    for key, item in value.items()}
    return value


def _closest(name: str, names: Collection[str]) -> str:
    near = difflib.get_close_matches(name, list(names), n=3, cutoff=0.5)
    return f"; did you mean {', '.join(near)}?" if near else ""


# -- parsing ---------------------------------------------------------------

def validate_program(code: str, functions: Mapping[str, FunctionSpec],
                     fact_names: Collection[str] | None = None, *,
                     agent_tools: Collection[str] = ()) -> tuple[Program | None, list[ProgramSyntaxError]]:
    """Parse once and validate that exact AST for names and argument bindings."""
    parsed = parse_program(code, functions, agent_tools=agent_tools)
    if isinstance(parsed, ProgramSyntaxError):
        return None, [parsed]
    findings = preflight_parsed_program(parsed, functions, fact_names)
    return (None, findings) if findings else (parsed, [])


_ALLOWED = (
    ast.Module, ast.Expr, ast.Assign, ast.AugAssign, ast.If, ast.For, ast.While, ast.Break, ast.Continue,
    ast.Pass, ast.Try, ast.ExceptHandler, ast.Return, ast.FunctionDef, ast.Compare, ast.BoolOp, ast.BinOp, ast.UnaryOp,
    ast.IfExp, ast.Call, ast.Attribute, ast.Subscript, ast.Slice, ast.Name, ast.Constant, ast.List,
    ast.Tuple, ast.Dict, ast.Set, ast.JoinedStr, ast.FormattedValue, ast.Lambda, ast.arguments, ast.arg,
    ast.ListComp, ast.DictComp, ast.SetComp, ast.GeneratorExp, ast.comprehension, ast.keyword,
    ast.expr_context, ast.operator, ast.boolop, ast.unaryop, ast.cmpop,
)
_REFUSED_WORDS = {
    "Import": "allowed imports: math, time, json, collections, heapq and itertools",
    "ImportFrom": "allowed imports: math, time, json, collections, heapq and itertools",
    "FunctionDef": "def only allows plain helper functions with positional parameters and no decorators",
    "AsyncFunctionDef": "def is not allowed",
    "ClassDef": "class is not allowed",
    "With": "with is not allowed",
    "Raise": "raise is not allowed: report() what went wrong and return",
    "Delete": "del is not allowed",
    "Global": "global is not allowed",
    "Nonlocal": "nonlocal is not allowed",
    "Await": "await is not allowed: Body functions are called plainly",
    "Yield": "yield is not allowed",
    "YieldFrom": "yield is not allowed",
    "Starred": "*args is not allowed",
    "NamedExpr": ":= is not allowed",
}

HELPERS = ("drawing", "missing", "facts", "unmined", "until", "wait", "report", "print", "help", "budget", "judge_goal", "verify_effect", "handoff")


def preflight_program(code: str, functions: Mapping[str, FunctionSpec],
                      fact_names: Collection[str] | None = None) -> list[ProgramSyntaxError]:
    """Return every statically detectable issue before a program can claim the Body."""
    parsed = parse_program(code)
    if isinstance(parsed, ProgramSyntaxError):
        return [parsed]
    return preflight_parsed_program(parsed, functions, fact_names)


def preflight_parsed_program(parsed: Program, functions: Mapping[str, FunctionSpec],
                             fact_names: Collection[str] | None = None) -> list[ProgramSyntaxError]:
    """Validate bindings and names on the already parsed program tree."""
    known_facts = set(fact_names) if fact_names is not None else PROGRAM_FACT_FIELDS
    assigned = {node.id for node in ast.walk(parsed.tree)
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)}
    assigned.update(node.asname or node.name for node in ast.walk(parsed.tree) if isinstance(node, ast.alias))
    assigned.update(node.name for node in ast.walk(parsed.tree) if isinstance(node, ast.FunctionDef))
    findings: list[ProgramSyntaxError] = []
    for node in ast.walk(parsed.tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "facts":
            if node.attr not in known_facts and node.attr not in PROGRAM_FACT_METHODS:
                findings.append(ProgramSyntaxError(node.lineno, node.col_offset,
                    f"facts.{node.attr} is not a program fact{_closest(node.attr, known_facts | PROGRAM_FACT_METHODS)}"))
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        spec = functions.get(node.func.id)
        if spec is None:
            if node.func.id not in set(HELPERS) | set(SAFE_BUILTINS) | {"Interrupted", "ProgramError", *assigned}:
                findings.append(ProgramSyntaxError(node.lineno, node.col_offset,
                    f"unknown function {node.func.id}{_closest(node.func.id, set(functions) | set(HELPERS) | set(SAFE_BUILTINS))}"))
            continue
        positional = len(node.args)
        if positional > len(spec.params):
            findings.append(ProgramSyntaxError(node.lineno, node.col_offset,
                f"{spec.name} takes at most {len(spec.params)} positional arguments; {spec.signature()}"))
        supplied = set()
        duplicate = set()
        for keyword in node.keywords:
            name = keyword.arg
            if name is None:
                continue
            if name in supplied:
                duplicate.add(name)
            supplied.add(name)
            if name not in spec.binding_params:
                findings.append(ProgramSyntaxError(keyword.value.lineno, keyword.value.col_offset,
                    f"{spec.name} has no parameter {name}{_closest(name, spec.params)}; {spec.signature()}"))
        for name in sorted(duplicate):
            findings.append(ProgramSyntaxError(node.lineno, node.col_offset,
                f"{spec.name} got {name} twice; {spec.signature()}"))
        positional_names = set(spec.params[:positional])
        for name in sorted(positional_names & supplied):
            findings.append(ProgramSyntaxError(node.lineno, node.col_offset,
                f"{spec.name} got {name} twice; {spec.signature()}"))
        provided = positional_names | (supplied & set(spec.params))
        required = spec.required
        # Check conditional requirements only when the deciding argument is
        # known. The normal call validator checks computed values at execution.
        condition = spec.schema.get("if")
        if isinstance(condition, Mapping):
            supplied_nodes = {**dict(zip(spec.params, node.args)), **{kw.arg: kw.value for kw in node.keywords}}
            try:
                known = {name: ast.literal_eval(value) if name in condition.get("properties", {}) else None
                         for name, value in supplied_nodes.items()}
            except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
                pass
            else:
                branch = "then" if Draft202012Validator(condition).is_valid(known) else "else"
                required = required.union(spec.schema.get(branch, {}).get("required", ()))
        missing = sorted(required - provided)
        if missing:
            findings.append(ProgramSyntaxError(node.lineno, node.col_offset,
                f"{spec.name} needs {', '.join(missing)}; {spec.signature()}"))
        findings.extend(_literal_findings(spec, node))
    return sorted(findings, key=lambda issue: (issue.line, issue.col, issue.message))


def _literal_findings(spec: FunctionSpec, call: ast.Call) -> list[ProgramSyntaxError]:
    """Arguments written as constants go through the coercion and schema the call binds with (Interpreter._bind),
    so a value the call would refuse is refused before the program's first Body step, not at its line."""
    properties = spec.schema.get("properties") if isinstance(spec.schema.get("properties"), Mapping) else {}
    given = [*zip(spec.params, call.args), *((keyword.arg, keyword.value) for keyword in call.keywords)]
    findings = []
    for name, node in given:
        prop = properties.get(name)
        if name not in spec.params or not isinstance(prop, Mapping):
            continue
        try:
            value = _json_value(ast.literal_eval(node))
        except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
            continue
        if value is None or _contains_reference(value):
            continue
        try:
            value = _coerce_schema_value(_cell_argument(spec.name, name, value), prop, name, [])
        except InvalidArguments as exc:
            findings.append(ProgramSyntaxError(node.lineno, node.col_offset, f"{spec.name} {exc}"))
            continue
        error = next(iter(_validator(spec.schema, name).iter_errors({name: value})), None)
        if error is not None:
            findings.append(ProgramSyntaxError(node.lineno, node.col_offset, _schema_error(spec, error)))
    return findings


@functools.lru_cache(maxsize=512)
def _property_validator(name: str, schema_text: str) -> Draft202012Validator:
    schema = json.loads(schema_text)
    return Draft202012Validator({"type": "object", "properties": {name: schema["properties"][name]},
                                 **({"$defs": schema["$defs"]} if "$defs" in schema else {})})


def _validator(schema: Mapping[str, Any], name: str) -> Draft202012Validator:
    return _property_validator(name, json.dumps(schema, default=str))


def parse_program(code: str, functions: Collection[str] | None = None, *,
                  agent_tools: Collection[str] = ()) -> Program | ProgramSyntaxError:
    """The program, or the first reason it cannot run; nothing runs before this passes.

    Given the function names, a call to a name that is no function, helper,
    builtin or variable of the program is refused here too, with the closest names.
    """
    if not isinstance(code, str):
        code = str(code or "")
    code = code.replace("−", "-")
    if len(code) > MAX_CODE_CHARS:
        return ProgramSyntaxError(1, 0, f"a program longer than {MAX_CODE_CHARS} characters is not allowed: "
                                        "keep it short, and send the next part when this one ends")
    try:
        tree = ast.parse(code or "", mode="exec")
    except SyntaxError as exc:
        return ProgramSyntaxError(exc.lineno or 1, exc.offset or 0, exc.msg)
    if sum(1 for _ in ast.walk(tree)) > MAX_CODE_NODES:
        return ProgramSyntaxError(1, 0, f"a program of more than {MAX_CODE_NODES} syntax nodes is not allowed: "
                                        "keep it short, and send the next part when this one ends")
    assigned: set[str] = set()
    called: list[ast.Name] = []
    for node in ast.walk(tree):
        problem = _refusal(node)
        if problem is not None:
            return ProgramSyntaxError(getattr(node, "lineno", 1), getattr(node, "col_offset", 0), problem)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            assigned.add(node.id)
        elif isinstance(node, ast.alias):
            assigned.add(node.asname or node.name)
        elif isinstance(node, ast.FunctionDef):
            assigned.add(node.name)
        elif isinstance(node, ast.arg):
            assigned.add(node.arg)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            assigned.add(node.name)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            called.append(node.func)
    if functions is not None:
        known = set(functions) | set(HELPERS) | set(SAFE_BUILTINS) | assigned
        for name in called:
            if name.id not in known:
                if name.id in agent_tools:
                    return ProgramSyntaxError(name.lineno, name.col_offset,
                                              f"Call {name.id} directly as an Agent tool outside run_body_program.")
                return ProgramSyntaxError(name.lineno, name.col_offset,
                                          f"unknown function {name.id}{_closest(name.id, known)}")
    return Program(code, tree)


def _refusal(node: ast.AST) -> str | None:
    if ((isinstance(node, ast.Import) and all(a.name in _MODULES for a in node.names))
            or (isinstance(node, ast.ImportFrom) and not node.level and node.module in _EXPORTS
                and all(alias.name in _EXPORTS[node.module] for alias in node.names))):
        return "private alias" if any((a.asname or "").startswith("_") for a in node.names) else None
    if isinstance(node, ast.alias):
        return None
    if not isinstance(node, _ALLOWED):
        kind = type(node).__name__
        return _REFUSED_WORDS.get(kind, f"{kind} is not allowed in a program")
    if isinstance(node, ast.Name) and node.id != "_" and node.id.startswith("_"):
        return f"names starting with _ are not allowed ({node.id})"
    if isinstance(node, ast.Attribute) and node.attr.startswith("_"):
        return f"attributes starting with _ are not allowed (.{node.attr})"
    if isinstance(node, ast.arg) and node.arg.startswith("_"):
        return f"names starting with _ are not allowed ({node.arg})"
    if isinstance(node, (ast.Assign, ast.AugAssign)):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for target in targets:
            for part in ast.walk(target):
                if isinstance(part, ast.Attribute) and isinstance(part.ctx, ast.Store):
                    return "assigning to an attribute is not allowed: keep values in variables, lists or dicts"
    if isinstance(node, ast.FunctionDef) and (node.decorator_list or node.returns or node.type_comment
                                               or node.args.posonlyargs or node.args.vararg
                                               or node.args.kwonlyargs or node.args.kwarg
                                               or node.args.kw_defaults):
        return "def helpers take plain positional parameters only (no decorators or annotations)"
    if isinstance(node, ast.FunctionDef) and any(not isinstance(d, ast.Constant) for d in node.args.defaults):
        return "def defaults must be constants"
    if isinstance(node, ast.Lambda) and node.args.defaults:
        return "a lambda takes plain parameters only"
    if isinstance(node, ast.ExceptHandler) and node.type is not None:
        kinds = node.type.elts if isinstance(node.type, ast.Tuple) else [node.type]
        if not all(isinstance(kind, ast.Name) and kind.id in (*EXCEPTION_NAMES, "Exception") for kind in kinds):
            return "except names only Interrupted, ProgramError, or Exception (or nothing)"
    if isinstance(node, ast.ExceptHandler) and node.name and node.name.startswith("_"):
        return f"names starting with _ are not allowed ({node.name})"
    if isinstance(node, ast.keyword) and node.arg is None:
        return "**kwargs is not allowed"
    if isinstance(node, ast.Dict) and any(key is None for key in node.keys):
        return "** in a dict is not allowed"
    if isinstance(node, ast.arguments) and (node.posonlyargs or node.vararg or node.kwonlyargs
                                            or node.kwarg or node.kw_defaults):
        return "a lambda takes plain parameters only"
    if isinstance(node, ast.comprehension) and node.is_async:
        return "async comprehensions are not allowed"
    return None


# -- the interpreter ---------------------------------------------------------

_PROGRAM_HELP = {
    "missing": "missing(design, block=None) reads fresh differences in drawing order. Pass a drawing name, targets or one target. Unknown now=None. Rows work as pos, observe_pos or build_cells targets. Use c.above(), c.offset(dx=1) for adjacent points.",
    "with_block": "with_block(points, block) makes targets from coordinates or observations. Example: build_cells(cells=with_block(r.open_cells,'cobblestone')).",
    "drawing": "drawing('wall', cells) saves ordered pos/block targets in this session and dimension. drawing('wall') returns a copy, drawing() lists names. Read the world again for progress.",
    "unmined": ("for p in unmined(positions): mine_block_collect(p) skips cells already broken by this pass. "
                "A new scan starts fresh. group_limit=1 mines only the named block."),
    "facts": ("facts.health and facts.position read the current sample. facts() refreshes it. For an optional "
              "observation use facts.get('field'), which returns None when unknown."),
    "until": ("until(lambda: facts.health >= 18, timeout=60, every=1) checks fresh facts. "
              "Returns True if observed. meanwhile='free' lends the Body, 'hold' reserves it. Defaults to free except dimension waits after entering a portal."),
    "wait": ("wait(seconds, meanwhile='free') pauses this program. 'free' lends the Body to other work, "
             "'hold' reserves it. Use until to wake on an observed condition."),
    "report": ("report(value, name=value) sends observations back to the Agent. Share up to 4000 characters "
               "across all reports. Consecutive text rows from one line may arrive joined by newlines. "
               "Use report(r) for a read_blocks map, report(r.got) for specific results."),
    "print": "print(*values) sends one line of text in the same budget as report. Prefer report for structured data.",
    "help": "help('name') describes a tool or helper. help() lists the available Body tools.",
    "budget": "budget()['elapsed_s'] counts real seconds since program start, including waits. Also seconds_left, steps_left and loops_left.",
    "judge_goal": ("judge_goal(reason) requests a fresh check of the goal from observed facts. "
                   "Use handoff to end a method and return a finding to the Agent."),
    'handoff': 'handoff(reason) ends this program and returns the finding to the Agent. An attached need keeps its goal but waits for an edit before this method runs again.',
    'block_pos': 'block_pos(point) floors [x,y,z] or {x,y,z}. The result supports offset(dx=0,dy=0,dz=0), above(n=1), below(n=1), toward(direction,n=1), distance(other), direction_to(other) (displacement).',
    'neighbors': 'neighbors(point) returns north, south, east, west, above and below in world coordinates.',
    'line': 'line(start,end) lists up to 8192 cells crossed between block centres, including endpoints. Cells touched only at corners or edges are excluded.',
    'pattern': ('pattern(origin,rows,legend,plane="xy",order=None) returns build_cells targets. order="AB" lists A cells then B then the rest. Origin = minimum xyz. '
                'Vertical rows top down, right +X (xy) or +Z (yz). xz right +X down +Z. Spaces ignored unless mapped.\n'
                'Example: c=pattern(p,[" S ","SSS"],{"S":"stone"}). r=read_blocks(cells=c). '
                'report(r.diff(c)) lists only mismatches as pos,wanted,now (None if unknown). Recheck or build those rows directly. Types only. '
                'r.align(rows,legend,plane=None) locates the most matching non-air cells in this read, trying xy/yz/xz. plane="vertical" searches xy/yz. '
                'None if no match. For a fit a check a.plane, a.origin, a.matched, a.ties and a.diff. a.targets holds the aligned pattern for a fresh read.'),
    'box': 'box(start,end) lists up to 8192 cells of an inclusive cuboid in ascending Y,Z,X order.',
    'verify_effect': 'verify_effect(result, goal, timeout=0, every=1, dimension=None) evaluates a facts expression after the latest Body receipt. Returns status, available evidence and sample time. A positive timeout waits free. Confirmation applies only to the sampled condition.',
    'result': 'A Body call returns r.ok, r.failed, r.reason, r.retryable, r.matches, r.target, r.position, r.final_position and r.coverage. r.complete and r.unread are None when unmeasured. Read returned fields directly (read_state().health) or in r.got. Use r.handle for more evidence.',
}

_COLLECTIONS = ("Counter", "defaultdict")
_FACTORIES = {f.__name__: f for f in (int, float, str, dict, list, set, tuple, Counter)}
_MATH_NAMES = frozenset("pi e tau inf nan floor ceil trunc sqrt hypot dist sin cos tan asin acos atan atan2 degrees radians log log2 log10 exp fabs fmod copysign isclose isfinite isnan isinf".split())
_SORT_KEYS = frozenset(("str", "int", "float", "bool", "len", "abs", "round", "min", "max", "sum", "tuple"))

SAFE_BUILTINS: dict[str, Any] = {
    "block_pos": program_space.block_pos, "line": program_space.line, "box": program_space.box,
    "neighbors": program_space.neighbors, "pattern": _pattern, "with_block": _with_block,
    "len": len, "min": min, "max": max, "sum": sum, "abs": abs, "round": round, "range": range,
    "sorted": sorted, "reversed": reversed, "enumerate": enumerate, "zip": zip, "any": any, "all": all,
    "int": int, "float": float, "str": str, "bool": bool, "list": list, "dict": dict, "set": set,
    "next": next, "iter": lambda sequence: iter(sequence),
    "tuple": tuple, "isinstance": isinstance, "hasattr": hasattr, "getattr": getattr, "type": type,
    "chr": chr, "ord": ord,
}
_ATTRIBUTE_TYPES = (Result, Facts, Interrupted, ProgramError, dict, list, str, tuple, set, frozenset, int,
                    float, bool)
# str.format reaches attributes by name inside the format string.
_REFUSED_METHODS = frozenset({"format", "format_map"})
_BINARY = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow,
    ast.LShift: operator.lshift, ast.RShift: operator.rshift, ast.BitOr: operator.or_,
    ast.BitXor: operator.xor, ast.BitAnd: operator.and_, ast.MatMult: operator.matmul,
}
_UNARY = {ast.Not: operator.not_, ast.USub: operator.neg, ast.UAdd: operator.pos, ast.Invert: operator.invert}
_COMPARE = {
    ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt, ast.LtE: operator.le,
    ast.Gt: operator.gt, ast.GtE: operator.ge, ast.Is: operator.is_, ast.IsNot: operator.is_not,
    ast.In: lambda a, b: a in b, ast.NotIn: lambda a, b: a not in b,
}


@dataclass(frozen=True)
class _Ref:
    """A function name used as a value: a tool, a helper or a builtin."""

    kind: str
    name: str

    def __repr__(self) -> str:
        if self.kind in ("builtin", "type") and self.name in _VALUE_TYPES:
            return f"<class '{self.name}'>"
        return f"<function {self.name}>"


# Type inspection exposes inert names. Only existing builtins are callable.
_VALUE_TYPES = {t.__name__: t for t in (str, int, float, bool, list, dict, tuple, set, range,
                                        type(None), Position, Result, Facts)}
_TYPE_REFS = {t: _Ref("builtin" if name in SAFE_BUILTINS else "type", name) for name, t in _VALUE_TYPES.items()}


# Where a program's own function may go as a value; anywhere else it would reach Python as an internal object.
FUNCTION_VALUES = "a lambda or def function can be given only to until() (a lambda) and as key= of sorted(), min() and max(), or list.sort()"


def _function_name(function: Any) -> str:
    return function.node.name if isinstance(function, _UserFunction) else "a lambda"


@dataclass
class _Lambda:
    node: ast.Lambda
    scopes: list[dict[str, Any]]

    @property
    def arity(self) -> int:
        return len(self.node.args.args)

    def __call__(self, *_args: Any, **_kwargs: Any) -> Any:
        raise ProgramError(FUNCTION_VALUES)

    def __repr__(self) -> str:
        return "<lambda>"


Emit = Callable[..., None]


async def wait_for_condition(event: asyncio.Event, now: Callable, wait: dict, check, every) -> bool:
    """Wake on facts or deadline. A quiet event source still gets the declared recheck."""
    while True:
        event.clear()
        if check and await check():
            return True
        left = wait['deadline'] - now()
        if left <= 0:
            return check is None
        try:
            await asyncio.wait_for(event.wait(), min(left, every) if check else left)
        except TimeoutError:
            pass


class Interpreter:
    """Walks one parsed program against a ProgramHost, within its budgets."""

    def __init__(self, program: Program, run: ProgramRun, host: ProgramHost,
                 functions: Mapping[str, FunctionSpec], *, emit: Emit | None = None,
                 max_steps: int = MAX_BODY_STEPS, max_loops: int = MAX_LOOP_ITERATIONS,
                 max_nodes: int = MAX_NODES, max_reads: int = MAX_READS,
                 cursor: Callable[[int], None] | None = None) -> None:
        self.program = program
        self.cursor = cursor or (lambda line: None)
        self.run_record = run
        self.host = host
        self.functions = dict(functions)
        self.emit = emit or (lambda event, **payload: None)
        self.max_steps, self.max_loops, self.max_nodes, self.max_reads = max_steps, max_loops, max_nodes, max_reads
        self.env: dict[str, Any] = {}
        self.scopes: list[dict[str, Any]] = []
        self.line = 0
        self.loops = 0
        self.nodes = 0
        self._last_cursor_line: int | None = None
        self._last_cursor_at = 0.0
        self._facts: Facts | None = None
        self._last_body_call = None
        self._facts_version = None
        self._deadline = 0.0
        self._validators: dict[str, Draft202012Validator] = {}

    # -- the run --

    async def run(self) -> ProgramRun:
        run = self.run_record
        run.status = ProgramStatus.RUNNING
        started = run.started_at = self.host.now()
        self._deadline = started + run.timeout_s
        try:
            await self._block(self.program.tree.body)
            run.status, run.end_reason = ProgramStatus.COMPLETED, "completed"
        except MethodHandoff as exc:
            run.handoff = str(exc)
            run.status, run.end_reason = ProgramStatus.COMPLETED, "handoff"
        except _Return:
            run.status, run.end_reason = ProgramStatus.COMPLETED, "returned"
        except Interrupted as exc:
            run.status, run.end_reason = ProgramStatus.INTERRUPTED, exc.reason
        except ProgramError as exc:
            run.status, run.end_reason = ProgramStatus.FAILED, exc.message
            self.line = exc.line or self.line
            run.invalid_arguments = isinstance(exc, InvalidArguments)
        except _Budget as exc:
            run.status, run.end_reason = ProgramStatus.BUDGET, exc.what
            if any(isinstance(v, _BlockTypes) or (isinstance(v, Result) and v.tool == "read_blocks")
                   for v in self.env.values()):
                run.end_reason += ". For terrain use r.map(low_y, high_y) or r.floor_map(feet_y) without a cell loop."
        except RecoveryRequired as exc:
            run.status, run.end_reason = ProgramStatus.INTERRUPTED, f"body recovery required: {exc.reason}"
            run.recovery = {"reason": exc.reason, "facts": exc.facts}
        except asyncio.CancelledError:
            run.status = ProgramStatus.CANCELLED
            run.end_reason = run.end_reason or "cancelled"
            raise
        finally:
            run.end_line = self.line or None
            run.seconds = self.host.now() - started
        if any(not step.ok for step in run.steps):
            run.ways_out = await self._ways_out_now()
        return run

    async def _ways_out_now(self) -> list[str]:
        """The ways out of where the Body is now, said beside the failure so the refusal can be read on the map."""
        try:
            facts = await asyncio.wait_for(self.host.facts(), timeout=WAYS_OUT_READ_S)
        except Exception:
            # A failed sense read must not change how the program ended.
            return []
        return ways_out(facts.get("surroundings"), facts.get("surface"))

    async def _tick(self) -> None:
        self.nodes += 1
        if self.nodes > self.max_nodes:
            raise _Budget(f"evaluation budget of {self.max_nodes} interpreter steps spent")

        # A single expression (a comprehension or sort key) can span a whole survey.
        if self.nodes % 64 == 0:
            await asyncio.sleep(0)
            self._check_time()

    def _loop_tick(self) -> None:
        self.loops += 1
        if self.loops > self.max_loops:
            raise _Budget(f"line {self.line}: loop budget of {self.max_loops} iterations spent")

    def _remaining(self) -> float:
        return self._deadline - self.host.now()

    def _check_time(self) -> None:
        if self._remaining() <= 0:
            raise _Budget(f"time budget of {self.run_record.timeout_s:g} s spent")

    async def _bounded(self, awaitable: Any) -> Any:
        remaining = self._remaining()
        if remaining <= 0:
            if asyncio.iscoroutine(awaitable):
                awaitable.close()
            self._check_time()
        timer = asyncio.timeout(remaining)
        try:
            async with timer:
                return await awaitable
        except TimeoutError:
            if timer.expired():
                raise _Budget(f"time budget of {self.run_record.timeout_s:g} s spent") from None
            source = self.run_record.active_tool or "Body observation"
            raise ProgramError(f"{source} timed out waiting for a reply. Its effect is unknown.", self.line) from None

    # -- statements --

    async def _block(self, statements: list[ast.stmt]) -> None:
        for statement in statements:
            await self._stmt(statement)

    async def _stmt(self, stmt: ast.stmt) -> None:
        self.line = self.run_record.line = stmt.lineno
        await self._tick()
        self._check_time()
        now = self.host.now()
        if self.nodes <= 32 or (self.line != self._last_cursor_line and now - self._last_cursor_at >= 0.05):
            self.cursor(self.line)
            self._last_cursor_line = self.line
            self._last_cursor_at = now
        try:
            await self._exec(stmt)
        except (ProgramError, Interrupted):
            raise
        except Exception as exc:
            raise ProgramError(f"{type(exc).__name__}: {exc}", stmt.lineno) from None

    async def _exec(self, stmt: ast.stmt) -> None:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            # Never import host modules. Only the names accepted by _refusal bind here.
            for name in stmt.names:
                value = _EXPORTS[stmt.module][name.name] if isinstance(stmt, ast.ImportFrom) else _MODULES[name.name]
                (self.scopes[-1] if self.scopes else self.env)[name.asname or name.name] = value
        elif isinstance(stmt, ast.Expr):
            value = await self._eval(stmt.value)
            # Like interactive help(): show a bare help call, but let the
            # caller consume its return value when assigned or nested.
            if (isinstance(stmt.value, ast.Call) and isinstance(stmt.value.func, ast.Name)
                    and stmt.value.func.id == "help" and not self._bound("help")):
                self._report([value], {})
        elif isinstance(stmt, ast.Assign):
            value = await self._eval(stmt.value)
            for target in stmt.targets:
                await self._assign(target, value)
        elif isinstance(stmt, ast.AugAssign):
            await self._augassign(stmt)
        elif isinstance(stmt, ast.If):
            await self._block(stmt.body if await self._eval(stmt.test) else stmt.orelse)
        elif isinstance(stmt, ast.For):
            await self._for(stmt)
        elif isinstance(stmt, ast.While):
            await self._while(stmt)
        elif isinstance(stmt, ast.Break):
            raise _Break()
        elif isinstance(stmt, ast.Continue):
            raise _Continue()
        elif isinstance(stmt, ast.Return):
            value = None if stmt.value is None else await self._eval(stmt.value)
            if self.scopes:
                raise _Return(value)
            if stmt.value is not None:
                self._report([], {"returned": value})
                if isinstance(value, Result) and not value._read and value.failed:
                    self.run_record.returned_failure = value.reason or "step_failed"
            raise _Return()
        elif isinstance(stmt, ast.FunctionDef):
            self.env[stmt.name] = _UserFunction(stmt, tuple(d.value for d in stmt.args.defaults))
        elif isinstance(stmt, ast.Try):
            await self._try(stmt)
        elif not isinstance(stmt, ast.Pass):
            raise ProgramError(f"{type(stmt).__name__} is not allowed in a program", stmt.lineno)

    async def _for(self, stmt: ast.For) -> None:
        for item in iter(await self._eval(stmt.iter)):
            self._loop_tick()
            await self._assign(stmt.target, item)
            try:
                await self._block(stmt.body)
            except _Break:
                return
            except _Continue:
                continue
        await self._block(stmt.orelse)

    async def _while(self, stmt: ast.While) -> None:
        while await self._eval(stmt.test):
            self._loop_tick()
            try:
                await self._block(stmt.body)
            except _Break:
                return
            except _Continue:
                continue
        await self._block(stmt.orelse)

    async def _try(self, stmt: ast.Try) -> None:
        try:
            try:
                await self._block(stmt.body)
            except (Interrupted, ProgramError) as exc:
                handler = next((h for h in stmt.handlers if _handles(h, exc)), None)
                if handler is None:
                    raise
                if handler.name:
                    self.env[handler.name] = exc
                await self._block(handler.body)
            else:
                await self._block(stmt.orelse)
        except (_Budget, RecoveryRequired, asyncio.CancelledError):
            raise
        except BaseException:
            await self._block(stmt.finalbody)
            raise
        await self._block(stmt.finalbody)

    async def _assign(self, target: ast.expr, value: Any, scope: dict[str, Any] | None = None) -> None:
        if isinstance(target, ast.Name):
            (scope if scope is not None else (self.scopes[-1] if self.scopes else self.env))[target.id] = value
        elif isinstance(target, (ast.Tuple, ast.List)):
            values = list(value)
            if len(values) != len(target.elts):
                raise ProgramError(f"cannot unpack {len(values)} values into {len(target.elts)} names", self.line)
            for part, item in zip(target.elts, values):
                await self._assign(part, item, scope)
        elif isinstance(target, ast.Subscript):
            container = await self._eval(target.value)
            if not isinstance(container, (list, dict)):
                raise ProgramError("only lists and dicts can be changed by index", self.line)
            container[_index_key(container, await self._eval(target.slice))] = value
        else:
            raise ProgramError(f"cannot assign to {type(target).__name__}", self.line)

    async def _augassign(self, stmt: ast.AugAssign) -> None:
        value = await self._eval(stmt.value)
        target = stmt.target
        if isinstance(target, ast.Name):
            await self._assign(target, _binary(type(stmt.op), self._lookup(target.id), value))
        elif isinstance(target, ast.Subscript):
            container = await self._eval(target.value)
            if not isinstance(container, (list, dict)):
                raise ProgramError("only lists and dicts can be changed by index", self.line)
            key = _index_key(container, await self._eval(target.slice))
            container[key] = _binary(type(stmt.op), container[key], value)
        else:
            raise ProgramError(f"cannot assign to {type(target).__name__}", self.line)

    # -- expressions --

    async def _eval(self, node: ast.expr) -> Any:
        await self._tick()
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            if node.id in ("true", "True"):
                return True
            if node.id in ("false", "False"):
                return False
            if node.id in ("null", "None"):
                return None
            if node.id == "facts" and not self._bound(node.id):
                return await self._facts_now()
            return self._lookup(node.id)
        if isinstance(node, ast.Call):
            return await self._call(node)
        if isinstance(node, ast.Attribute):
            return _attribute(await self._eval(node.value), node.attr)
        if isinstance(node, ast.Subscript):
            container = await self._eval(node.value)
            key = _index_key(container, await self._eval(node.slice))
            try:
                return container[key]
            except KeyError as exc:
                if isinstance(container, dict) and "unavailable" in container:
                    raise KeyError(f"{exc}: {str(container['unavailable'])[:180]}") from None
                raise
        if isinstance(node, ast.Slice):
            return slice(*[None if part is None else await self._eval(part)
                           for part in (node.lower, node.upper, node.step)])
        if isinstance(node, ast.BinOp):
            return _binary(type(node.op), await self._eval(node.left), await self._eval(node.right))
        if isinstance(node, ast.UnaryOp):
            return _UNARY[type(node.op)](await self._eval(node.operand))
        if isinstance(node, ast.BoolOp):
            is_and = isinstance(node.op, ast.And)
            value: Any = None
            for part in node.values:
                value = await self._eval(part)
                if bool(value) != is_and:
                    return value
            return value
        if isinstance(node, ast.Compare):
            left = await self._eval(node.left)
            for op, right_node in zip(node.ops, node.comparators):
                right = await self._eval(right_node)
                if type(op) in (ast.Lt, ast.LtE, ast.Gt, ast.GtE) and (
                        isinstance(left, Mapping) and isinstance(right, (int, float))
                        and not isinstance(right, bool) or isinstance(right, Mapping)
                        and isinstance(left, (int, float)) and not isinstance(left, bool)):
                    raise ProgramError(_comparison_type_message(node, left, right,
                        TypeError("structured fact and number")), self.line)
                try:
                    matched = _id_compare(type(op), left, right)
                except TypeError as exc:
                    raise ProgramError(_comparison_type_message(node, left, right, exc), self.line) from None
                if not matched:
                    return False
                left = right
            return True
        if isinstance(node, ast.IfExp):
            return await self._eval(node.body if await self._eval(node.test) else node.orelse)
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            items = [await self._eval(part) for part in node.elts]
            return items if isinstance(node, ast.List) else tuple(items) if isinstance(node, ast.Tuple) else set(items)
        if isinstance(node, ast.Dict):
            return {await self._eval(key): await self._eval(value) for key, value in zip(node.keys, node.values)}
        if isinstance(node, ast.JoinedStr):
            return "".join([str(await self._eval(part)) for part in node.values])
        if isinstance(node, ast.FormattedValue):
            value = await self._eval(node.value)
            value = {115: str, 114: repr, 97: ascii}.get(node.conversion, lambda v: v)(value)
            spec = "" if node.format_spec is None else await self._eval(node.format_spec)
            return format(value, spec)
        if isinstance(node, ast.Lambda):
            return _Lambda(node, list(self.scopes))
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            items = await self._comprehension(node.generators, node.elt)
            return set(items) if isinstance(node, ast.SetComp) else items
        if isinstance(node, ast.DictComp):
            return dict(await self._comprehension(node.generators, node.key, node.value))
        raise ProgramError(f"{type(node).__name__} is not allowed in a program", self.line)

    async def _comprehension(self, generators: list[ast.comprehension], element: ast.expr,
                             value: ast.expr | None = None, *, first_from: Any = None,
                             match_truth: bool | None = None) -> list[Any]:
        out: list[Any] = []
        scope: dict[str, Any] = {}

        async def walk(index: int) -> None:
            if index == len(generators):
                item = await self._eval(element)
                if match_truth is not None and bool(item) != match_truth:
                    return
                out.append(item if value is None else (item, await self._eval(value)))
                return
            generator = generators[index]
            source = first_from if index == 0 and first_from is not None else await self._eval(generator.iter)
            for item in source:
                self._loop_tick()
                await self._assign(generator.target, item, scope)
                for condition in generator.ifs:
                    if not await self._eval(condition):
                        break
                else:
                    await walk(index + 1)
                    if first_from is not None and out:
                        return

        self.scopes.append(scope)
        try:
            await walk(0)
        finally:
            self.scopes.pop()
        return out

    def _bound(self, name: str) -> bool:
        return name in self.env or any(name in scope for scope in self.scopes)

    def _lookup(self, name: str) -> Any:
        for scope in reversed(self.scopes):
            if name in scope:
                return scope[name]
        if name in self.env:
            return self.env[name]
        if name in self.functions:
            return _Ref("tool", name)
        if name in HELPERS:
            return _Ref("helper", name)
        if name in SAFE_BUILTINS:
            return _TYPE_REFS.get(SAFE_BUILTINS[name]) or _Ref("builtin", name)
        if name == "Interrupted":
            return Interrupted
        if name == "ProgramError":
            return ProgramError
        # The same opaque handles as explicit imports. Locals and tool names win.
        if name in _MODULES:
            return _MODULES[name]
        known = list(self.env) + list(self.functions) + list(HELPERS) + list(SAFE_BUILTINS)
        raise ProgramError(f"name {name} is not defined{_closest(name, known)}", self.line)

    async def _call(self, node: ast.Call) -> Any:
        if isinstance(node.func, ast.Name) and node.func.id == "facts" and not self._bound("facts"):
            target: Any = _Ref("helper", "facts")
        elif (isinstance(node.func, ast.Attribute) and node.func.attr == "block_pos"
              and isinstance(node.func.value, ast.Name) and node.func.value.id == "facts" and not self._bound("facts")):
            # facts.block_pos is the current feet cell. With an explicit point,
            # share block_pos(point) without rebinding old coordinates to a new world.
            target = _Ref("builtin", "block_pos")
        else:
            target = await self._eval(node.func)
        # A generator can act in the world. Never run another action once
        # the consuming builtin knows its answer.
        if (isinstance(target, _Ref) and target.kind == "builtin" and target.name in ("next", "any", "all")
                and (len(node.args) == 1 or (target.name == "next" and len(node.args) == 2))
                and not node.keywords and isinstance(node.args[0], ast.GeneratorExp)):
            gen = node.args[0]
            source = iter(await self._eval(gen.generators[0].iter))
            if target.name != "next":
                truth = target.name == "any"
                found = await self._comprehension(gen.generators, gen.elt, first_from=source, match_truth=truth)
                return truth if found else not truth
            defaults = [await self._eval(arg) for arg in node.args[1:]]
            matches = await self._comprehension(gen.generators, gen.elt, first_from=source)
            return await self._builtin("next", [iter(matches), *defaults], {})
        args = [await self._eval(part) for part in node.args]
        kwargs = {keyword.arg: await self._eval(keyword.value) for keyword in node.keywords}
        if isinstance(target, _Ref):
            if target.kind == "collection":
                if target.name == "Counter":
                    return Counter(*args, **kwargs)
                if args and args[0] is not None:
                    factory = args[0]
                    if (not isinstance(factory, _Ref) or factory.kind not in ("builtin", "collection")
                            or factory.name not in _FACTORIES):
                        raise ProgramError("defaultdict needs a data constructor such as list, int or Counter", self.line)
                    args[0] = _FACTORIES[factory.name]
                return defaultdict(*args, **kwargs)
            # Trace calls that can hand control to the world, even through an alias.
            # Local list/dict operations only need the sampled statement cursor.
            if target.kind == "tool" or target.name in ("missing", "wait", "until", "verify_effect", "judge_goal", "handoff"):
                if self._last_cursor_line != self.line:
                    self.cursor(self.line)
                    self._last_cursor_line = self.line
                    self._last_cursor_at = self.host.now()
                self.emit("body_program_line", line=self.line)
            if target.kind == "tool":
                return await self._tool(self.functions[target.name], args, kwargs)
            if target.kind == "helper":
                return await getattr(self, f"_helper_{target.name}")(*args, **kwargs)
            if target.kind == "type":
                raise ProgramError(f"{target.name} is not a constructor in Body programs", self.line)
            return await self._builtin(target.name, args, kwargs)
        if isinstance(target, (_UserFunction, _Lambda)):
            if kwargs:
                raise ProgramError(f"{_function_name(target)} takes its arguments by position", self.line)
            return await self._apply(target, args)
        if target in (Interrupted, ProgramError):
            raise ProgramError(f"{target.__name__} can be caught, not made", self.line)
        if not callable(target):
            raise ProgramError(f"{type(target).__name__} is not a function", self.line)
        items = getattr(target, "__self__", None)
        if isinstance(items, dict) and args and target.__name__ in ("get", "pop", "setdefault"):
            args[0] = _index_key(items, args[0])
        # list.sort uses the same async key evaluator and loop budget as sorted().
        if (isinstance(items, list) and target.__name__ == "sort"
                and isinstance(kwargs.get("key"), (_Lambda, _UserFunction, _Ref))):
            if args or kwargs.keys() - {"key", "reverse"}:
                raise ProgramError("list.sort takes only key= and reverse=", self.line)
            items[:] = await self._builtin("sorted", [items], kwargs)
            return None
        if target not in _ITERATORS and target not in _EXPORTS["heapq"].values():
            return target(*args, **kwargs)
        key = kwargs.get("key")
        if isinstance(key, _Ref) and key.kind == "builtin" and key.name in _SORT_KEYS:
            kwargs = {**kwargs, "key": SAFE_BUILTINS[key.name]}
        if any(isinstance(value, (_Lambda, _UserFunction)) for value in [*args, *kwargs.values()]):
            raise ProgramError(FUNCTION_VALUES, self.line)
        if target in _ITERATORS:
            # Product/permutation allocate their index arrays before yielding a row.
            size = None
            if target is itertools.product:
                repeat = kwargs.get("repeat", 1)
                if isinstance(repeat, int):
                    size = repeat * max(1, len(args))
            elif target in (itertools.permutations, itertools.combinations,
                            itertools.combinations_with_replacement, itertools.batched):
                size = kwargs.get("r", kwargs.get("n", args[1] if len(args) > 1 else None))
            if isinstance(size, int) and size > MAX_SEQUENCE:
                raise _Budget("iterator row exceeds sequence budget")
            return _bounded_iterator(target(*args, **kwargs), self._loop_tick)
        return target(*args, **kwargs)

    async def _apply(self, function: _UserFunction | _Lambda, args: list[Any]) -> Any:
        """Call a program's own function, a def helper or a lambda, with positional arguments."""
        if isinstance(function, _Lambda):
            return await self._call_lambda(function, args)
        names = [arg.arg for arg in function.node.args.args]
        missing = len(names) - len(args)
        if 0 < missing <= len(function.defaults):
            args = [*args, *function.defaults[-missing:]]
        elif missing:
            raise ProgramError(f"{function.node.name} takes {len(names)} positional arguments", self.line)
        # The caller's line stays the line its results and errors are said at.
        saved_scopes, saved_line = self.scopes, self.line
        self.scopes = [dict(zip(names, args))]
        try:
            try:
                await self._block(function.node.body)
            except _Return as returned:
                return returned.value
            return None
        finally:
            self.scopes = saved_scopes
            self.line = self.run_record.line = saved_line

    async def _call_lambda(self, function: _Lambda, args: list[Any]) -> Any:
        names = [arg.arg for arg in function.node.args.args]
        if len(args) != len(names):
            raise ProgramError(f"the lambda takes {len(names)} arguments, given {len(args)}", self.line)
        saved = self.scopes
        self.scopes = [*function.scopes, dict(zip(names, args))]
        try:
            return await self._eval(function.node.body)
        finally:
            self.scopes = saved

    async def _builtin(self, name: str, args: list[Any], kwargs: dict[str, Any]) -> Any:
        # Registry names already present as strings. Keep their lookup aliases on str(id).
        if name == "str" and len(args) == 1 and not kwargs and isinstance(args[0], _GameId):
            return args[0]
        if name in ("isinstance", "hasattr", "getattr", "type"):
            if name == "type":
                if len(args) != 1 or kwargs:
                    raise ProgramError("type() takes one value", self.line)
                kind = type(args[0])
                if isinstance(args[0], dict):
                    kind = dict
                ref = _TYPE_REFS.get(str if kind is _GameId else kind)
                if ref is None:
                    raise ProgramError("type() expects a program value", self.line)
                return ref
            if name == "isinstance":
                def materialize(value: Any) -> Any:
                    if isinstance(value, tuple):
                        return tuple(materialize(part) for part in value)
                    if isinstance(value, _Ref) and value.kind in ("builtin", "type"):
                        return _VALUE_TYPES.get(value.name, value)
                    return value
                return isinstance(args[0], materialize(args[1]))
            values = args
            if name == "hasattr":
                try:
                    _attribute(values[0], str(values[1]))
                    return True
                except ProgramError:
                    return False
            default = args[2] if len(args) > 2 else kwargs.get("default")
            try:
                return _attribute(values[0], str(values[1]))
            except ProgramError:
                if len(args) > 2 or "default" in kwargs:
                    return default
                raise
        for value in [*args, *kwargs.values()]:
            if isinstance(value, range) and len(value) > MAX_SEQUENCE:
                raise ProgramError(f"a range of more than {MAX_SEQUENCE} items is too long", self.line)
        key = kwargs.get("key")
        if name in ("sorted", "min", "max") and isinstance(key, _Ref):
            if key.kind != "builtin" or key.name not in _SORT_KEYS:
                raise ProgramError("Use a numeric, string or length key, or a lambda", self.line)
            kwargs["key"] = SAFE_BUILTINS[key.name]
        if name in ("sorted", "min", "max") and isinstance(key, (_Lambda, _UserFunction)):
            items = list(args[0]) if len(args) == 1 else list(args)
            keys = []
            for item in items:
                self._loop_tick()
                keys.append(await self._apply(key, [item]))
            order = list(range(len(items)))
            if name == "sorted":
                order.sort(key=lambda index: keys[index], reverse=bool(kwargs.get("reverse")))
                return [items[index] for index in order]
            if not items:
                if "default" in kwargs:
                    return kwargs["default"]
                raise ProgramError(f"{name}() of an empty sequence", self.line)
            pick = min if name == "min" else max
            return items[pick(order, key=lambda index: keys[index])]
        if any(isinstance(value, (_Lambda, _UserFunction)) for value in [*args, *kwargs.values()]):
            raise ProgramError(FUNCTION_VALUES, self.line)
        if (name == "int" and len(args) == 1 and not kwargs and isinstance(args[0], float) and args[0] < 0
                and not args[0].is_integer() and len(self.run_record.truncated_ints) < 4):
            self.run_record.truncated_ints.append((self.line, args[0]))
        try:
            result = SAFE_BUILTINS[name](*args, **kwargs)
        except StopIteration:
            raise ProgramError("next() found no match; pass a default as the second argument", self.line) from None
        # Preserve Python's empty iteration. A direction mismatch is otherwise
        # indistinguishable from an empty world read built inside that loop.
        if name == "range" and len(args) >= 2 and not result and result.start != result.stop:
            notes = self.run_record.empty_ranges
            if self.line not in notes and len(notes) < 2:
                opposite = range(result.start, result.stop, -result.step)
                notes[self.line] = f"line {self.line}: {result} is empty. To go the other way use {opposite}."
        if isinstance(result, int) and result.bit_length() > MAX_INT_BITS:
            raise ProgramError(_TOO_LARGE, self.line)
        return result

    # -- Body functions and reads --

    async def _passage(self, params: dict[str, Any]) -> Result:
        # Compose ordinary program calls so cancellation, permissions, step
        # accounting and the individual construction receipts stay intact.
        deadline = self.host.now() + params.get("timeout_s", 120)
        origin = (await self._helper_facts()).get("block_pos")
        if not origin:
            return Result(False, "position_unknown", tool=_PASSAGE.name)
        length = int(params["length"])
        start = origin.toward(params["direction"])
        end = origin.toward(params["direction"], length)
        floor = program_space.line(start.below(), end.below())
        read = await self._tool(self.functions["read_blocks"], [], {"cells": floor})
        if not read:
            return read
        cells = {(b["x"], b["y"], b["z"]): b for b in (read.got or {}).get("blocks", [])}
        for pos in floor:
            block = cells.get(tuple(pos), {})
            kind = str(block.get("type", "")).removeprefix("minecraft:")
            if not kind or block.get("state") != "SOLID" or kind in HURTING_BLOCKS:
                return Result(False, "floor_blocked" if kind else "floor_unknown",
                              {"pos": pos, "block": block}, tool=_PASSAGE.name)
        for name, args in (("clear_area", {"start": start, "end": end.above()}),
                           ("move_to", {"pos": end, "radius": 0})):
            remaining = deadline - self.host.now()
            if remaining <= 0:
                return Result(False, "deadline_exceeded", {"step": name, "end": end}, tool=_PASSAGE.name)
            step = await self._tool(self.functions[name], [], {**args, "timeout_s": remaining, "intent": params.get("intent")})
            if not step:
                return step
        return Result(True, "arrived", {"end": end, "length": length}, tool=_PASSAGE.name,
                      call_id=step.call_id, received_ms=step.received_ms, dimension=step.dimension)

    async def _tool(self, spec: FunctionSpec, args: list[Any], kwargs: dict[str, Any]) -> Result:
        params, notes = await self._bind(spec, args, kwargs)
        if spec is _PASSAGE:
            run = self.run_record
            before = len(run.steps)
            result = await self._passage(params)
            if not result and len(run.steps) == before:
                blocked = {"tool": spec.name, "line": self.line, "reason": result.reason[:REASON_CHARS] or "step_failed"}
                if result.tool == spec.name and result.reason in ("floor_blocked", "floor_unknown"):
                    blocked.update(pos=list(result.got["pos"]), block=result.got["block"].get("type"))
                run.blocked_before_step = blocked
            return result
        self.run_record.effective_arguments = dict(params)
        self.run_record.requested_arguments = {
            **{name: _json_value(value) for name, value in zip(spec.params, args)},
            **{name: _json_value(value) for name, value in kwargs.items()},
        }
        run = self.run_record
        if not commit_next.writes_body(spec.name, spec.body, params):
            if run.reads >= self.max_reads:
                raise _Budget(f"read budget of {self.max_reads} reads spent")
            run.reads += 1
            started, result = self.host.now(), None
            run.active_tool = spec.name
            try:
                result = await self._bounded(self.host.read(spec.name, params))
                result._read = not spec.body
                if (spec.name == "read_blocks" and result.ok and result.truncated and "start" in params
                        and "end" in params and isinstance(result.got, Mapping)
                        and isinstance(result.got.get("blocks"), list)):
                    run.last_cut_box = _cut_box(self.line, params, result)
            finally:
                run.active_tool = None
                ok = bool(result)
                if ok:
                    run.last_read = spec.name
                reason = "read_interrupted" if result is None else str(result.reason or ("" if ok else "read_failed"))[:REASON_CHARS]
                evidence = {}
                if result is not None and reason == "perception_failed":
                    if result.failure.get("error"):
                        evidence["error"] = result.failure["error"]
                    if result.handle:
                        evidence["handle"] = result.handle
                self.emit("body_program_read", tool=spec.name, line=self.line, ok=ok, reason=reason,
                          seconds=round(self.host.now() - started, 2), **evidence)
            if not ok:
                failure = {"tool": spec.name, "line": self.line, "reason": reason, **evidence}
                # The program can handle a refusal and report only its reason. Keep the measured
                # request and capacity with that read so the next attempt can be sized in one pass.
                details = result.got if isinstance(result, Result) else None
                if isinstance(details, Mapping) and "requested_cells" in details and "max_cells" in details:
                    failure.update({k: details[k] for k in ("size", "requested_cells", "max_cells") if k in details})
                self.run_record.failed_reads.append(failure)
            if spec.name in commit_next.BODY_SETTINGS:
                if not ok:
                    run.blocked_before_step = dict(run.failed_reads[-1])
                elif run.blocked_before_step and run.blocked_before_step["tool"] == spec.name:
                    run.blocked_before_step = None
            return result
        if len(run.steps) >= self.max_steps:
            raise _Budget(f"Body step budget of {self.max_steps} steps spent")
        params.setdefault("intent", f"{run.intent} (program line {self.line})")
        started = self.host.now()
        run.active_tool = spec.name
        note_text = "; ".join(notes)
        self._last_body_call = None
        try:
            result = await self._bounded(self.host.body_step(spec.name, params, self.line))
            self._last_body_call = result.call_id
        except asyncio.CancelledError:
            # No outer receipt. A nested craft or withdrawal may already have landed.
            run.interrupted_tool = spec.name
            raise
        except Interrupted as exc:
            self._step(spec.name, False, _with_notes(f"interrupted: {exc.reason}", note_text), started)
            raise
        except RecoveryRequired as exc:
            self._step(spec.name, False, _with_notes(f"body recovery required: {exc.reason}", note_text), started)
            raise
        finally:
            run.active_tool = None
            self._facts = None
        if (result.reason == "premise_gone" and result.call_id is None
                and isinstance(result.got, Mapping) and result.got.get("dispatched") is False):
            # The program can branch on this result. No physical attempt or inventory credit.
            self._report([result.next], {})
            return result
        fact = result.got.get("deciding_fact") if isinstance(result.got, Mapping) and not result.ok else None
        self._step(spec.name, result.ok, _with_notes(fact or result.reason, note_text), started, result)
        self._count_same_stall(spec.name, params, result, fact)
        return result

    def _count_same_stall(self, tool: str, params: Mapping[str, Any], result: Result, fact: Any) -> None:
        run = self.run_record
        # A scope refusal is a visible program step, but no physical attempt.
        if isinstance(result.got, Mapping) and result.got.get("scope_block") and result.got.get("dispatched") is False:
            return
        coverage = result.coverage
        last = run.same_stall
        reason = str(fact or result.reason or "")
        blocked = not result.ok and result.reason in BLOCKED_INTERACTIONS
        progress = any(k != "moved" and v for k, v in result.changed.items())
        if (result.ok and tool in {"move_to", "swim", "go_ashore"} and not progress
                and last and last[0].startswith("blocked/")):
            # Positioning is preparation. Compare the stand at the next actual attempt.
            return
        hit = None
        if (tool == "explore_for" and result.ok and reason == "found" and isinstance(coverage, Mapping)
                and coverage.get("walked") == 0 and coverage.get("cells_new") == 0):
            target = result.target
            origin = _feet_cell(coverage.get("origin"))
            dimension = coverage.get("dimension") or result.dimension
            if (origin is not None and dimension and isinstance(target, Mapping)
                    and target.get("kind") == "entity" and target.get("id")):
                hit = (target["id"], dimension, origin, target.get("pos"))
        if ((result.ok and hit is None) or (progress if blocked else result.changed)
                or (isinstance(coverage, Mapping) and coverage.get("cells_new"))):
            run.same_stall = None
            return
        key = {k: _json_value(v) for k, v in params.items() if k != "intent"}
        if hit:
            key["stationary_match"] = hit
        if blocked:
            key.pop("timeout_s", None)
            motion = result._motion
            if motion:
                key["stand"] = (motion.dimension, tuple(math.floor(v) for v in motion.end))
            probe = result.failure.get("bucket_probe") or {}
            key["hit"] = (result.failure.get("blocking_pos"), result.failure.get("blocking_block"),
                          probe.get("first_hit"), probe.get("hit_block"))
        call = ("blocked/" if blocked else "") + tool + json.dumps(key, sort_keys=True, default=str)
        times = last[2] + 1 if last is not None and last[:2] == (call, reason) else 1
        run.same_stall = (call, reason, times)
        if times >= SAME_FAILURE_RUN:
            if hit:
                raise _Budget(f"explore_for found id={hit[0]} {times} times without moving or seeing new ground. "
                              "Add it to exclude_entity_ids or use move_to to change areas.")
            shown = ", ".join(f"{key}={_json_value(value)!r}" for key, value in params.items() if key != "intent")
            if blocked:
                raise _Budget(f"{tool}({shown[:120]}) blocked {times} times with {reason[:80]} "
                              "under the same conditions. Change the approach or clear the obstruction.")
            raise _Budget(f"{tool}({shown[:120]}) failed {times} times in a row with {reason[:80]}")

    def _step(self, tool: str, ok: bool, reason: str, started: float, result: Result | None = None) -> None:
        detail = {}
        if result is not None and result._target_cell is not None:
            detail["target_cell"] = list(result._target_cell)
        if tool == "mine_block_collect" and result is not None and isinstance(result.got, Mapping):
            # A previous break is historical evidence, never a substitute for
            # attempting the new action or for observing the block now.
            if adjacent := result.got.get("adjacent_ore_at_break"):
                detail["adjacent_ore_at_break"] = copy.deepcopy(adjacent)
            if mined := result.got.get("mined_positions"):
                detail["mined_positions"] = copy.deepcopy(mined)
            if result.reason == "nothing_to_break" and result.dimension and "target_cell" in detail:
                target = detail["target_cell"]
                if block := result.got.get("block_type"):
                    detail["mining_observation"] = f" (saw {str(block)[:48]})"
                prior = next((s for s in reversed(self.run_record.steps)
                              if s.dimension == result.dimension and target in s.detail.get("mined_positions", ())), None)
                if prior:
                    detail["mining_observation"] = f" (line {prior.line} already mined this cell)"
                    result.next = (f"Line {prior.line} already mined {target}. "
                                   "Skip positions listed in the earlier result's mined_positions.")
        if result is not None and isinstance(result.got, Mapping):
            if tool == "engage_entity" and isinstance(drops := result.got.get("drops"), Mapping):
                detail["drops"] = copy.deepcopy(_drop_summary(drops))
            if tool == "use_on_block" and isinstance(contact := result.got.get("block_contact"), dict) and contact.get("after"):
                detail["block_contact"] = copy.deepcopy(contact)
            for key in ("skipped_use", "footing_change", "cleared_for_arrival", "cleared_en_route", "liquid_replaced"):
                if result.got.get(key):
                    detail[key] = copy.deepcopy(result.got[key])
        if ok and tool in {"place_here", "smelt_item"} and result is not None and result.position is not None:
            # The Body chose this cell. The caller could not have recorded it in the arguments.
            detail["worksite"] = copy.deepcopy(result.position)
        if tool == "explore_for" and result is not None:
            # A match is an observation, not arrival. Even an exhausted search
            # may have uncovered useful terrain or met other creatures.
            if isinstance(result.target, Mapping):
                detail["match"] = copy.deepcopy(result.target)
            if isinstance(coverage := result.coverage, Mapping):
                search = {k: coverage[k] for k in ("origin", "dimension", "walked", "net", "cells_seen",
                                                   "cells_new", "biome_samples", "creature_samples")
                          if k in coverage}
                if not coverage.get("creature_samples") and coverage.get("creatures_seen"):
                    search["creatures_seen"] = coverage["creatures_seen"]
                if search:
                    detail["search"] = _fit_report(copy.deepcopy(search), 960)
        if tool == "swim" and result is not None and isinstance(result.got, Mapping):
            if isinstance(budget := result.got.get("dive_budget"), Mapping):
                detail["dive_budget"] = dict(budget)
        if tool in {"clear_area", "build_structure"} and result is not None and isinstance(result.got, Mapping):
            detail.update({k: copy.deepcopy(result.got[k]) for k in ("changed_cells", "outcomes") if k in result.got})
        if tool == "discard_item" and result is not None and isinstance(result.got, Mapping):
            detail["discard"] = {k: result.got[k] for k in ("requested_count", "dropped_count", "kept_away_count",
                                                              "net_free_slots", "window") if k in result.got}
        if not ok and result is not None:
            if tool == "collect_resource" and isinstance(result.got, Mapping):
                gain = result.got.get("collected_delta")
                if type(gain) is int and gain > 0:
                    detail["collected"] = {k: result.got[k] for k in (
                        "item", "collected_delta", "after_count", "target_count") if k in result.got}
            if reason == "line_of_sight_obstructed" and (cell := result.failure.get("blocking_pos")):
                block = result.failure.get("blocking_block", "block")
                detail["mining_observation"] = f" ({block} at {cell} obstructed sight)"
            if reason == "drop_not_recovered" and isinstance(result.got, Mapping):
                drop = result.got.get("observed_drop") or {}
                below = (result.got.get("block_contact") or {}).get("below") or {}
                if item := drop.get("item"):
                    floor = f", {below['block']} below" if below.get("block") else ""
                    last = drop.get("last_seen")
                    moved = f", last seen at {last}" if last else ""
                    detail["mining_observation"] = f" ({item} seen at break{floor}{moved})"
            if result.next:
                detail["next"] = str(result.next)[:REPORT_VALUE_CHARS]
            if isinstance(result.got, Mapping) and result.got.get("remembered_positions"):
                detail["remembered_positions"] = copy.deepcopy(result.got["remembered_positions"])
            if tool == "ranged_attack" and reason == "no_clear_shot" and isinstance(result.got, Mapping):
                from minebot.app.reflex_question import blocked_line
                if note := blocked_line(result.got):
                    detail["blocked_line"] = note
            if result.failure:
                detail['failure'] = copy.deepcopy(result.failure)
            if result.handle:
                detail['handle'] = result.handle
                if tool == "build_cells" and reason == "cells_not_held":
                    detail["design"] = "read_tool_observation(handle).targets keeps all original cells in order. Recheck after changing position or supports."
        record = StepRecord(tool, ok, str(reason or "")[:REASON_CHARS], self.line,
                            round(self.host.now() - started, 2), detail, result._motion if result is not None else None,
                            result.dimension if result is not None and "dimension" not in result.changed else None,
                            result.changed.get("inventory", {} if result._bag_measured else None) if result is not None else None)
        self.run_record.blocked_before_step = None
        self.run_record.steps.append(record)
        if ok:
            self.run_record.last_read = None
        # A sighting from the same spot is an observation. Starting another attempt
        # does not invalidate a replacement planned from that spot either.
        advanced = ok
        if result is not None:
            if tool == "explore_for" and isinstance(result.coverage, Mapping):
                advanced = bool(result.coverage.get("walked"))
            elif tool in TRAVEL_STEPS and isinstance(result.got, Mapping):
                route = result.got.get("route")
                if isinstance(route, Mapping) and route.get("displacement") == 0:
                    advanced = bool(result.got.get("cleared_for_arrival") or result.got.get("cleared_en_route"))
            advanced = advanced or bool(result.changed or detail.get("collected") or detail.get("changed_cells"))
        if advanced:
            self.run_record.progress_at = self.host.now()
        self.emit("body_program_step", tool=tool, ok=ok, reason=record.reason, line=record.line,
                  seconds=record.seconds, advanced=advanced)

    async def _bind(self, spec: FunctionSpec, args: list[Any], kwargs: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        valid = f"parameters: {spec.signature()}"
        if len(args) > len(spec.params):
            raise InvalidArguments(f"{spec.name} takes at most {len(spec.params)} positional arguments; {valid}",
                               self.line)
        params: dict[str, Any] = dict(zip(spec.params, args))
        intent = None
        notes: list[str] = []
        for name, value in kwargs.items():
            if name == "intent" and spec.body:
                intent = value
                continue
            if name not in spec.params:
                # Agents often carry a timeout or gaze hint from a neighboring
                # Body function.  These are harmless only when this function
                # has no corresponding control; all other misspellings remain
                # errors so a real mistake cannot disappear.
                if name == "timeout_s" and "timeout_s" not in spec.params:
                    notes.append("timeout_s ignored (this function has no timeout_s)")
                    continue
                if name == "look_down" and spec.name == "dig_up":
                    notes.append("look_down ignored (dig_up does not use gaze)")
                    continue
                raise InvalidArguments(f"{spec.name} has no parameter {name}{_closest(name, spec.params)}; {valid}",
                                       self.line)
            if name in params:
                raise InvalidArguments(f"{spec.name} got {name} twice; {valid}", self.line)
            params[name] = value
        params = {name: _json_value(value) for name, value in params.items() if value is not None}
        missing = sorted(spec.required - params.keys())
        if missing:
            raise InvalidArguments(f"{spec.name} needs {', '.join(missing)}; {valid}", self.line)
        params, bound_notes = await self._normalize_arguments(spec, params)
        notes.extend(bound_notes)
        validator = self._validators.get(spec.name)
        if validator is None:
            validator = self._validators[spec.name] = Draft202012Validator(dict(spec.schema))
        error = next(iter(validator.iter_errors(params)), None)
        if error is not None:
            raise InvalidArguments(_schema_error(spec, error), self.line)
        if isinstance(intent, str) and intent.strip():
            params["intent"] = intent.strip()[:500]
        return params, notes

    async def _normalize_arguments(self, spec: FunctionSpec, params: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        """Apply only lossless, bounded compatibility fixes before JSON-schema validation."""
        notes: list[str] = []
        facts: Mapping[str, Any] | None = None
        # Work-tree argument references are the canonical selector resolver;
        # programs use exactly the same guards.bind implementation.
        if any(_contains_reference(value) for value in params.values()):
            facts = await self._bounded(self.host.facts())
            from minebot.app.guards import DOES_NOT_HOLD, HOLDS, bind, is_reference, resolve_arguments, unbound_words
            for path, value in _argument_values(params):
                if not is_reference(value):
                    continue
                resolved, verdict = bind(value, facts)
                if verdict == HOLDS:
                    notes.append(f"{path} resolved to {_short_value(resolved)}")
                    if value.get("known_block") and value.get("ready") and facts.get("dimension"):
                        self.run_record.ready_furnace = (facts["dimension"], tuple(resolved))
                elif verdict == DOES_NOT_HOLD:
                    # Handed on as written, the schema would refuse the reference's shape and hide what is missing.
                    raise ReferenceDoesNotHold(f"{spec.name} reference_does_not_hold: {path.removeprefix('arguments.')}: "
                                               f"{unbound_words(value)}; nothing was sent", self.line)
            params, _ = resolve_arguments(params, facts)
        properties = spec.schema.get("properties") if isinstance(spec.schema.get("properties"), Mapping) else {}
        out: dict[str, Any] = {}
        for name, value in params.items():
            value = _cell_argument(spec.name, name, value)
            out[name] = _coerce_schema_value(value, properties.get(name) or {}, name, notes)
        return out, notes

    # -- helpers the program calls --

    async def _facts_now(self) -> Facts:
        version = getattr(self.host, "snapshot_version", None)
        if self._facts is None or version != self._facts_version:
            sample = await self._bounded(self.host.facts())
            data = program_facts(sample, measure=getattr(self.host, "measure", None))
            self._facts = Facts(data, self.run_record.unknown_item_ids, run=self.run_record)
            self._facts_version = version
        return self._facts

    async def _helper_missing(self, design, block=None):
        if isinstance(design, str):
            design = await self._helper_drawing(design)
        if block is not None and (not isinstance(block, str) or not block.strip()):
            raise ProgramError("missing needs a block name for the optional filter", self.line)
        wanted = wanted_block(block) if block is not None else None
        targets = [c for _, c in _design_rows(design, "missing")
                   if wanted is None or wanted_block(c["block"]) == wanted]
        if not targets:
            return []
        if "read_blocks" not in self.functions:
            raise ProgramError("missing requires read_blocks", self.line)
        sample = await self._tool(self.functions["read_blocks"], [], {"cells": targets})
        if not sample.ok:
            raise ProgramError(f"missing: read_blocks failed ({sample.reason})", self.line)
        return sample.diff(targets)

    async def _helper_drawing(self, name=None, cells=None):
        """Only geometry crosses program boundaries. Never retain observations or actions."""
        facts = (await self._facts_now()).data
        dimension = str(facts.get("dimension") or "").removeprefix("minecraft:")
        if not dimension or facts.get("missing") or facts.get("stale"):
            raise ProgramError("drawing needs a current dimension", self.line)
        store = self.host.drawings
        if name is None and cells is None:
            return [label for world, label in store if world == dimension]
        if not isinstance(name, str) or not name.strip() or len(name) > 80:
            raise ProgramError("drawing needs a name of 1 to 80 characters", self.line)
        key = (dimension, name)
        if cells is not None:
            design = tuple((tuple(pos), cell["block"]) for pos, cell in _design_rows(cells, "drawing"))
            if not design or any(len(block) > 256 for _, block in design):
                raise ProgramError("drawing needs targets with block names up to 256 characters", self.line)
            if len(design) + sum(len(v) for k, v in store.items() if k != key) > program_space.MAX_CELLS:
                raise ProgramError("drawing storage full (8192 cells). Reuse a drawing name.", self.line)
            store[key] = design
        if key not in store:
            raise ProgramError(f"No drawing {name!r} in {dimension}. List names with drawing().", self.line)
        self.run_record.coordinate_dimension = dimension
        return [_ObservationRow(pos=list(pos), block=block) for pos, block in store[key]]

    async def _helper_unmined(self, positions):
        """One pass over a survey. Skip only cells broken since this iterator was made."""
        if not isinstance(positions, (list, tuple)):
            raise ProgramError("unmined expects a list of block positions", self.line)
        dimension = (await self._facts_now()).data.get("dimension")
        steps = self.run_record.steps
        start = len(steps)

        def pending():
            cursor = start
            broken = set()
            for cell in positions:
                for step in steps[cursor:]:
                    if step.tool == "mine_block_collect" and dimension and step.dimension == dimension:
                        broken.update(tuple(p) for p in step.detail.get("mined_positions", ()))
                    else:
                        # A different action may have rebuilt the site or changed dimension.
                        broken.clear()
                cursor = len(steps)
                if not isinstance(cell, (list, tuple, Position)) or len(cell) != 3 or not all(
                        isinstance(v, int) for v in cell):
                    raise ProgramError("unmined expects [x, y, z] integer positions", self.line)
                if tuple(cell) not in broken:
                    yield cell

        return pending()

    async def _helper_facts(self) -> Facts:
        self._facts = None
        return await self._facts_now()

    async def _helper_until(self, condition: Any, timeout: float = 60.0, every: float = 1.0,
                            meanwhile: str = 'auto') -> bool:
        if not isinstance(condition, _Lambda):
            raise ProgramError("until() takes a lambda, e.g. until(lambda: facts.health >= 18, timeout=30)",
                               self.line)
        if condition.arity > 1:
            raise ProgramError("until()'s lambda takes no parameter, or one: the facts", self.line)
        # Finishing a step inside a portal only starts the physical crossing.
        # Keep explicit loans intact, including waits for unrelated world changes.
        steps = self.run_record.steps
        expr = condition.node.body
        names = {"facts", *(arg.arg for arg in condition.node.args.args)}
        def reads_dimension(node: ast.AST) -> bool:
            attr = node.func if isinstance(node, ast.Call) else node
            if not (isinstance(attr, ast.Attribute) and isinstance(attr.value, ast.Name) and attr.value.id in names):
                return False
            return attr.attr == "dimension" or (
                attr.attr == "get" and isinstance(node, ast.Call) and len(node.args) > 0
                and isinstance(node.args[0], ast.Constant) and node.args[0].value == "dimension")

        crossing = bool(steps and steps[-1].reason == "standing_in_portal"
                        and any(map(reads_dimension, ast.walk(expr))))
        origin = steps[-1].dimension if crossing else None
        if meanwhile == "auto":
            meanwhile = "hold" if crossing else "free"

        async def check() -> bool:
            nonlocal origin
            self._loop_tick()
            if await sample():
                return True
            if crossing and meanwhile == "hold" and self._facts is not None:
                data = self._facts.data
                # The dispatch cache may be empty. Actual contact in a known
                # dimension is enough to recognize losing it there later.
                if origin is None and data.get("inside_portal") is True:
                    origin = data.get("dimension")
                if data.get("inside_portal") is False and origin and data.get("dimension") == origin:
                    raise ContactLost
            return False

        async def sample() -> bool:
            self._facts = None
            args = [await self._facts_now()] if condition.arity == 1 else []
            try:
                return bool(await self._call_lambda(condition, args))
            except FactUnknown:
                # Not known in this sample is not false for good: the wait samples again until its deadline.
                return False

        text = ast.unparse(expr)
        try:
            met = await self._wait(text, float(timeout), meanwhile, check, max(0.2, float(every)), crossing=crossing)
        except ContactLost:
            self._report(["Left the portal before crossing. Recheck position and use move_to(through_portal=True)."], {})
            return False
        if not met or not getattr(self.host, "register_wait", None):
            return met
        # A satisfied wait may spend time getting the Body back. Re-read a
        # fact predicate before choosing the branch. Never replay user helpers,
        # tool calls or mutations, or start a second wait.
        if not any(isinstance(node, ast.Name) and node.id in names for node in ast.walk(expr)):
            return met
        for node in ast.walk(expr):
            if isinstance(node, ast.Call) and not (
                isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
                and node.func.value.id in names and node.func.attr in PROGRAM_FACT_METHODS
            ):
                return met
        try:
            if await sample():
                return True
        except LookupError:
            pass  # the entity or slot this predicate indexed has gone
        self.emit("body_program_wait_changed", line=self.line, condition=text)
        self._report([f"Wait met earlier, no longer confirmed on return: {text}"], {})
        return False

    async def _helper_verify_effect(self, result: Result, goal: str, timeout: float = 0,
                                    every: float = 1, dimension: str | None = None) -> dict[str, Any]:
        """Check the Agent's postcondition on one or more later samples. No causal claim."""
        if not isinstance(result, Result) or not isinstance(goal, str) or not 0 < len(goal) <= MAX_CODE_CHARS:
            raise ProgramError("verify_effect needs a Body Result and a goal string", self.line)
        if any(type(v) not in (int, float) or not math.isfinite(v) for v in (timeout, every)) or timeout < 0 or every <= 0:
            raise ProgramError("use timeout >= 0 and every > 0", self.line)
        if dimension is not None and (not isinstance(dimension, str) or not dimension):
            raise ProgramError("dimension takes a dimension id", self.line)
        try:
            parse_goal(goal)
        except (SyntaxError, ValueError) as exc:
            raise ProgramError(f"invalid effect condition: {exc}", self.line) from None
        expected = dimension or result.dimension
        if not result.call_id or result.received_ms is None or not expected:
            return {"status": "unknown", "reason": "receipt_unknown"}
        if result.call_id != self._last_body_call:
            return {"status": "unknown", "reason": "later_body_step", "call_id": result.call_id}
        latest = result.received_ms
        evidence: dict[str, Any] = {"status": "pending", "call_id": result.call_id}

        async def sample() -> bool:
            nonlocal latest
            self._loop_tick()
            if self.run_record.reads >= self.max_reads:
                raise _Budget(f"read budget of {self.max_reads} reads spent")
            self.run_record.reads += 1
            self._facts = None
            view = await self._bounded(self.host.facts())
            at = view.get('sampled_at_ms')
            if view.get('stale') or view.get('missing') or type(at) not in (float, int) or not math.isfinite(at) or at <= latest:
                if evidence['status'] == 'pending':
                    evidence['reason'] = 'no_fresh_sample'
                return False
            latest = at
            evidence.clear()
            evidence.update(call_id=result.call_id, received_ms=result.received_ms, sampled_at_ms=at,
                            dimension=view.get('dimension'))
            if view.get('dimension') != expected:
                evidence.update(status='unknown', reason='dimension_mismatch')
                return dimension is None and bool(view.get('dimension'))
            holds, observed = await check_goal(goal, view)
            evidence.update(status='confirmed' if holds else 'observed' if holds is False else 'unknown',
                            holds=holds, observed=_shown(observed))
            return holds is True

        if timeout:
            await self._wait(goal, timeout, 'free', sample, max(0.2, every))
        else:
            await sample()
        if timeout and evidence['status'] == 'pending':
            evidence['status'] = 'unknown'
        self.emit('body_program_effect', line=self.line, tool=result.tool, goal=goal, evidence=evidence)
        return evidence

    async def _helper_wait(self, seconds: float, meanwhile: str = 'free') -> None:
        if not isinstance(seconds, (int, float)) or seconds < 0:
            raise ProgramError("wait() takes a number of seconds, 0 or more", self.line)
        await self._wait('deadline', float(seconds), meanwhile)

    async def _wait(self, condition: str, seconds: float, meanwhile: str, check=None, every=None, *, crossing=False) -> bool:
        if meanwhile not in ('hold', 'free'):
            raise ProgramError("meanwhile is 'hold' or 'free'", self.line)
        wait = {'condition': condition, 'deadline': min(self.host.now() + seconds, self._deadline),
                'meanwhile': meanwhile}
        if crossing:
            wait['crossing'] = True
        register = getattr(self.host, 'register_wait', None)
        line = self.line
        began = self.host.now()
        try:
            if register is not None:
                result = await register(self.line, wait, check, every)
            else:
                result = await wait_for_condition(asyncio.Event(), self.host.now, wait, check, every)
            self._check_time()
            if seconds > 0:
                self.run_record.same_stall = None
            return result
        finally:
            if meanwhile == 'hold':
                self.run_record.held_waiting_s += max(0.0, self.host.now() - began)
            self._facts = None
            self.line = self.run_record.line = line
            self.cursor(line)

    async def _helper_judge_goal(self, reason: str) -> None:
        if not isinstance(reason, str) or not reason.strip():
            raise ProgramError("judge_goal() takes a reason based on the observed facts", self.line)
        await self._bounded(self.host.judge_goal(reason.strip()[:500]))

    async def _helper_handoff(self, reason: str) -> None:
        if not isinstance(reason, str) or not reason.strip():
            raise ProgramError("handoff() needs a brief observation to return to the Agent", self.line)
        raise MethodHandoff(reason.strip()[:500])

    async def _helper_report(self, *values: Any, **named: Any) -> None:
        self._report(list(values), named)

    async def _helper_print(self, *values: Any) -> None:
        # Flattening an observation makes it a single clipped scalar, losing
        # the middle of the map. Preserve its rows under the shared report budget.
        if any(isinstance(v, (Mapping, list, tuple, Result, Facts)) for v in values):
            self._report(list(values), {})
        else:
            self._report([" ".join(str(value) for value in values)], {})

    async def _helper_help(self, name: Any = None) -> str:
        if isinstance(name, _Ref):
            name = name.name
        if name is None:
            return table_of(self.functions)
        if str(name) in _PROGRAM_HELP:
            return _PROGRAM_HELP[str(name)]
        spec = self.functions.get(str(name))
        if spec is None:
            raise ProgramError(f"no function {name}{_closest(str(name), self.functions)}", self.line)
        return describe(spec)

    async def _helper_budget(self) -> dict[str, Any]:
        remaining = self._remaining()
        return {"elapsed_s": round(max(0.0, self.run_record.timeout_s - remaining), 1),
                "seconds_left": round(max(0.0, remaining), 1),
                "steps_left": self.max_steps - len(self.run_record.steps),
                "loops_left": self.max_loops - self.loops}

    def _report(self, values: list[Any], named: Mapping[str, Any]) -> None:
        if len(named) > REPORT_FIELDS:
            raise ProgramError(f"report() takes at most {REPORT_FIELDS} named values", self.line)
        run = self.run_record
        entry: dict[str, Any] = {"line": self.line}
        if values:
            shown = [_report_value(value) for value in values]
            entry["said"] = shown[0] if len(shown) == 1 else shown
        for name, value in named.items():
            entry[str(name)] = _report_value(value)
        # Leave room for the enclosing list. Even a single oversized report
        # must survive the end-of-program budget with its line and conclusion.
        run.append_report(_fit_report(entry, REPORTS_CHARS - 2))


def stock_goal(expression: str) -> dict[str, Any] | None:
    """Only a literal lower bound on a known item/category is a ledger stock measure."""
    match parse_goal(expression):
        case ast.Compare(
            left=ast.Call(func=ast.Attribute(value=ast.Name(id="facts"), attr="count"),
                          args=[ast.Constant(value=str(item))], keywords=[]),
            ops=[ast.GtE()], comparators=[ast.Constant(value=target)]
        ) if type(target) is int and target > 0:
            name = _item_name(item)
        case _:
            return None
    if name not in guards.CATEGORIES:
        name = game_item_name(name).removeprefix("minecraft:")
        if not is_item(name):
            return None
    return {"count": name, "target": target}


def parse_goal(expression: str) -> ast.expr:
    """A program fact expression with no statements, tools or program locals."""
    node = ast.parse(expression, mode="eval").body
    for part in ast.walk(node):
        message = _refusal(part)
        if message:
            raise ValueError(message)
        if isinstance(part, ast.Name) and part.id in set(HELPERS) - {"facts"}:
            raise ValueError(f"{part.id}() is not a goal fact")
        if isinstance(part, ast.Call) and isinstance(part.func, ast.Name) and part.func.id not in SAFE_BUILTINS:
            raise ValueError(f"{part.func.id}() is not a goal fact")
    return node


async def check_goal(expression: str, facts: Mapping[str, Any], *,
                     attempted: set[str] | None = None) -> tuple[bool | None, dict[str, Any]]:
    """Evaluate the same expression semantics as a program on a single fresh read. attempted, when given, is told
    every program fact the expression asked for, those that read unknown too (goal_read reads one again)."""
    node = parse_goal(expression)
    interpreter = Interpreter(Program("", ast.Module(body=[], type_ignores=[])), ProgramRun("", "", ""),
                              None, {}, max_nodes=MAX_NODES)
    observed: dict[str, Any] = {}

    class GoalFacts(Facts):
        def __getattr__(self, name: str) -> Any:
            if attempted is not None and not name.startswith("_"):
                attempted.add(name)
            value = super().__getattr__(name)
            observed[name] = _json_value(value)
            return value

        def get(self, name: str, default: Any = None) -> Any:
            return getattr(self, name)

        def count(self, item: str) -> int:
            if attempted is not None:
                attempted.add(f"inventory.{_item_name(item)}")
            value = super().count(item)
            observed[f"inventory.{_item_name(item)}"] = value
            return value

    interpreter._facts = GoalFacts(program_facts(facts))
    try:
        result = await interpreter._eval(node)
    except (ProgramError, _Budget, TypeError, ValueError, LookupError, ArithmeticError):
        return None, observed
    return (result if isinstance(result, bool) and observed else None), observed


def goal_read(view: Mapping[str, Any], name: str, unknown: Any = None) -> Any:
    """The value one program fact a goal asked for (check_goal's attempted) reads in this view; unknown when it is
    not known there."""
    facts = Facts(program_facts(dict(view)))
    try:
        if name.startswith("inventory."):
            return facts.count(name.removeprefix("inventory."))
        return _json_value(getattr(facts, name))
    except (ProgramError, TypeError, ValueError, LookupError, AttributeError):
        return unknown


def _handles(handler: ast.ExceptHandler, exc: BaseException) -> bool:
    if handler.type is None:
        return True
    kinds = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    names = {kind.id for kind in kinds if isinstance(kind, ast.Name)}
    return (isinstance(exc, Interrupted) and ("Interrupted" in names or "Exception" in names)) or (
        isinstance(exc, ProgramError) and ("ProgramError" in names or "Exception" in names))


_RECEIPT_KEYS = frozenset(("ok", "success", "failed", "reason", "got", "truncated", "can_retry", "retryable",
                            "next", "tool", "failure", "changed", "repeat"))
_SITE_KEYS = frozenset(("position", "target", "coverage", "final_position"))
RESULT_FIELDS = ("ok", "success", "failed", "reason", "got", "matches", "block_types", "cell", "map", "diff", "align", "slice", "floor_map", "columns", "complete", "unread",
                 "target", "coverage", "position", "final_position",
                 "can_retry", "retryable", "next", "tool", "truncated", "repeat", "changed", "failure", "handle", "get")


def _dump_data(value, *, ensure_ascii=True, sort_keys=False, indent=None, default=None):
    # Accept the built-in name without invoking a program callback.
    stringify = isinstance(default, _Ref) and default == _TYPE_REFS[str]
    if default is not None and not stringify:
        raise ProgramError("json.dumps supports only default=str")
    if indent is not None and (type(indent) is not int or not 0 <= indent <= 8):
        raise ProgramError("json indentation must be from 0 to 8")
    def public_result(obj):
        if isinstance(obj, Result):
            return obj.report()
        if stringify:
            return str(obj)
        raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")

    return json.dumps(value, ensure_ascii=ensure_ascii, sort_keys=sort_keys, indent=indent, default=public_result)


def _load_data(text):
    return json.loads(text)


# Both forms of import bind the same restricted values. Module handles are
# opaque so a program cannot change the shared table through a dict method.
_HEAPQ_NAMES = ("heapify", "heappush", "heappop", "heapreplace", "heappushpop", "nlargest", "nsmallest", "merge")
# Pure iterator builders only: functions that call a program-supplied function are left out.
_ITERTOOLS_NAMES = ("chain", "islice", "product", "combinations", "combinations_with_replacement",
                    "permutations", "groupby", "repeat", "zip_longest", "accumulate", "pairwise", "batched",
                    "compress", "count", "cycle")
_EXPORTS = {
    "json": {"dumps": _dump_data, "loads": _load_data},
    "time": {"sleep": _Ref("helper", "wait"), "monotonic": time.monotonic, "time": time.time},
    "collections": {name: _Ref("collection", name) for name in _COLLECTIONS},
    "math": {name: getattr(math, name) for name in _MATH_NAMES},
    "heapq": {name: getattr(heapq, name) for name in _HEAPQ_NAMES},
    "itertools": {name: getattr(itertools, name) for name in _ITERTOOLS_NAMES},
}
_MODULES = {name: object() for name in _EXPORTS}
_ITERATORS = (*_EXPORTS["itertools"].values(), heapq.merge)


def _bounded_iterator(source, tick):
    # Builtins such as list and sum consume iterators outside the AST loop.
    remaining = MAX_SEQUENCE
    for value in source:
        tick()
        # A short list of very wide product rows can exhaust memory before
        # the iteration limit. Count tuple slots as well as generator steps.
        remaining -= max(1, len(value)) if isinstance(value, tuple) else 1
        if remaining < 0:
            raise _Budget("iterator exceeds sequence budget")
        yield value


def _attribute(value: Any, name: str) -> Any:
    if type(value) is object:
        for module, handle in _MODULES.items():
            if value is handle:
                if name in _EXPORTS[module]:
                    return _EXPORTS[module][name]
                raise ProgramError(f"{module}.{name} is not available")
    if isinstance(value, defaultdict) and name == "default_factory":
        raise ProgramError("default_factory is not a program attribute")
    if not isinstance(value, _ATTRIBUTE_TYPES) or isinstance(value, type):
        raise ProgramError(f"{type(value).__name__} has no attributes a program can read")
    if isinstance(value, str) and name in _REFUSED_METHODS:
        raise ProgramError("str.format is not allowed: use an f-string")
    if isinstance(value, _ObservationRow) and not name.startswith("_") and not hasattr(dict, name) and name in value:
        return value[name]
    if isinstance(value, _ObservationRow) and name in ("above", "below", "offset", "toward", "distance", "direction_to"):
        if program_space.cell_point(value) is not value:
            return getattr(program_space.block_pos(value), name)
    if isinstance(value, Result) and value.tool == "read_tool_observation" and name == "targets":
        return value.targets
    if isinstance(value, Result) and name not in RESULT_FIELDS:
        # Attribute syntax is just a lookup in the same public sample as
        # r.got. Never fall through to Result internals or the current world.
        if name == "returned" and (n := value._returned()) is not None:
            return n
        if value._type_index_available(name) or value._map_field(name):
            return value.get(name)
        name = value._field_key(name)
        if not name.startswith("_") and isinstance(value.got, Mapping) and name in value.got:
            return value.got[name]
        if value.tool == "read_state" and name == "count":
            if "inventory" not in value:
                raise ProgramError("read_state.count needs complete inventory counts. Use read_inventory().")
            return Facts({"inventory": value["inventory"]}).count
        hint = (f"Use r.get('{name}', default) for an optional field or report(r) to see the result."
                if value.ok and not value.truncated and isinstance(value.got, Mapping)
                else "Use report(r) to see the result." + (f" {value.next}" if value.next else ""))
        raise ProgramError(f"{value.tool or 'Body'} did not return {name} ({value.reason}). {hint}")
    try:
        return getattr(value, name)
    except AttributeError:
        raise ProgramError(f"{type(value).__name__} has no attribute {name}; {_readable(value, name)}") from None


def _comparison_type_message(node: ast.Compare, left: Any, right: Any, exc: TypeError) -> str:
    """Explain shape mismatches using the field expression and numeric members, when present."""
    expression = ast.unparse(node.left)
    structured = left if isinstance(left, Mapping) else right if isinstance(right, Mapping) else None
    if structured is None:
        return f"{type(left).__name__} cannot be compared with {type(right).__name__}: {exc}"
    names = sorted(str(key) for key, value in structured.items()
                   if isinstance(value, (int, float)) and not isinstance(value, bool))
    fields = ", ".join(names[:8]) if names else "no numeric fields"
    shape = "{" + ", ".join(f"{key}: {type(value).__name__}" for key, value in list(structured.items())[:8]) + "}"
    return (f"{expression} is a structured fact with shape {shape}, not a number; "
            f"compare its numeric field ({fields}) instead")


def _readable(value: Any, name: str) -> str:
    """What a program can read on a value, for the error of an attribute it does not have."""
    if isinstance(value, Position):
        return "a position reads .x, .y, .z, .offset, .above, .below, .toward, .distance, .direction_to or [0], [1], [2]"
    if isinstance(value, dict):
        keys = [str(key) for key in value]
        shown = ", ".join(keys[:20]) + (f" and {len(keys) - 20} more" if len(keys) > 20 else "")
        return f"read a dict by key, value['{name}']{_closest(name, keys)}; its keys: {shown or 'none'}"
    if isinstance(value, list) and value and isinstance(value[0], str) and name in {"split", "splitlines"}:
        return "already a list of strings. Iterate the rows directly or use '\\n'.join(rows)"
    if isinstance(value, list) and value and isinstance(value[0], Mapping):
        keys = ", ".join(str(k)[:40] for k in list(value[0])[:10])
        return f"use rows[:3] or rows[-3:]. Report head and tail are previews. First row keys: {keys}"
    names = [each for each in dir(value) if not each.startswith("_") and each not in _REFUSED_METHODS]
    return f"it has {', '.join(names)}{_closest(name, names)}"


def _binary(op: type, left: Any, right: Any) -> Any:
    if op is ast.Pow and isinstance(right, (int, float)) and abs(right) > 1000:
        raise ProgramError("an exponent above 1000 is too large")
    if op is ast.Pow and isinstance(left, int) and isinstance(right, int) and right > 0 \
            and left.bit_length() * right > MAX_INT_BITS:
        raise ProgramError(_TOO_LARGE)
    if op is ast.LShift and isinstance(right, int) and right > 1000:
        raise ProgramError("a shift above 1000 is too large")
    if op is ast.LShift and isinstance(left, int) and isinstance(right, int) \
            and left.bit_length() + right > MAX_INT_BITS:
        raise ProgramError(_TOO_LARGE)
    if op is ast.Mult:
        for sequence, count in ((left, right), (right, left)):
            if isinstance(sequence, (str, list, tuple)) and isinstance(count, int) \
                    and len(sequence) * count > MAX_SEQUENCE:
                raise ProgramError(f"a sequence of more than {MAX_SEQUENCE} items is too long")
    result = _BINARY[op](left, right)
    if isinstance(result, int) and result.bit_length() > MAX_INT_BITS:
        raise ProgramError(_TOO_LARGE)
    return result


def _json_value(value: Any) -> Any:
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (Result, Facts, _Lambda, _UserFunction, _Ref)):
        raise ProgramError(f"a {type(value).__name__.strip('_')} cannot be a tool argument")
    return value


def _size(value: Any) -> int:
    return len(json.dumps(value, default=str))


def _report_row(entry: Mapping[str, Any]) -> str | None:
    if entry.keys() != {"line", "said"}:
        return None
    value = entry["said"]
    if isinstance(value, str) and "\n" not in value and "\r" not in value:
        return "text"
    # print(pos, block) carries a numeric triple after JSON snapshotting.
    # Treat it like print(x, y, z, block), keeping the position grouped.
    if isinstance(value, list) and all(
        not isinstance(v, (list, dict))
        or (isinstance(v, list) and len(v) == 3 and all(type(n) in (int, float) for n in v))
        for v in value
    ):
        return "values"
    return None


def _report_cost(entry: Mapping[str, Any]) -> int:
    unit = REPORTS_CHARS // MAX_REPORTS
    row = _report_row(entry)
    return min(unit, _size(entry["said"]) + (2 if row == "values" else 0)) if row else unit


def _report_value(value: Any) -> Any:
    """Snapshot now, before the program mutates a list or dictionary."""
    if isinstance(value, _BlockTypes) and hasattr(value, "_coverage"):
        # JSON objects cannot carry tuple keys. Include the actual measured
        # coverage even when the caller only prints the coordinate index.
        if len(value) > 64 and all(isinstance(b, str) and isinstance(pos, tuple) and len(pos) == 3
                                   for pos, b in value.items()):
            value = {"source_read": value._coverage, "indexed": len(value),
                     "by_type": value.grouped()}
        else:
            value = {"source_read": value._coverage, "cells": list(value.items())}
    if isinstance(value, Result):
        value = value.report()
    if isinstance(value, Facts):
        value = value.data
    if isinstance(value, (ProgramError, Interrupted)):
        value = f"{type(value).__name__}: {value}"
    if isinstance(value, str) and "\n" not in value and len(value) > REPORT_VALUE_CHARS:
        # Preserve the long-standing scalar limit and make the gap visible.
        marker = f" ...[{len(value)} chars total, middle omitted]... "
        keep = REPORT_VALUE_CHARS - len(marker)
        return value[:keep // 2] + marker + value[-(keep - keep // 2):]
    try:
        snapshot = json.loads(json.dumps(value, default=str))
        return _Layers(snapshot, value._sample) if isinstance(value, _Layers) else snapshot
    except (TypeError, ValueError, RecursionError):
        return _report_value(str(value))


class _ReportSlice(dict):
    """Distinguish our own preview from a dictionary supplied by the program."""


def _fit_report(value: Any, budget: int) -> Any:
    """Spend space on complete fields and rows before shortening a large sibling.
    Gaps use zero-based, exclusive-end slices in the original sequence."""
    if _size(value) <= budget:
        return value
    if isinstance(value, _Layers) and budget >= 128:
        page = value.preview(budget)
        if page is not None:
            return page
    if isinstance(value, str):
        if "\n" in value:
            return {"lines": _fit_report(value.splitlines(), budget - 11)}
        # Quotes, escapes and non-ASCII characters can cost several JSON bytes.
        keep = max(0, (budget - 90) // 2)
        while keep and _size([value[:keep], value[-keep:]]) > budget - 70:
            keep //= 2
        return {"head": value[:keep], "omitted_chars": [keep, len(value) - keep],
                "tail": value[len(value) - keep:]}
    if not isinstance(value, (dict, list)):
        return {"omitted": type(value).__name__}
    # A subsequent report can leave less room for this one. Widen an
    # existing gap instead of nesting a second preview inside the first.
    skipped = 0
    if isinstance(value, _ReportSlice):
        skipped = value["omitted_count"]
        if isinstance(value["head"], dict):
            value = {**value["head"], **value["tail"]}
        else:
            value = value["head"] + value["tail"]
    mapping = isinstance(value, dict)
    items = list(value.items()) if mapping else value
    # When there are only a few large fields (e.g. a coordinate dump beside
    # short rows), divide the remaining budget among those, preserving order.
    if not skipped and len(items) <= budget // 4:
        sizes = [_size(v) for v in value.values()] if mapping else [_size(v) for v in items]
        left = budget - (_size(value) - sum(sizes))
        fitted = value.copy()
        for i, index in enumerate(sorted(range(len(items)), key=sizes.__getitem__)):
            share = left // (len(items) - i)
            key = items[index][0] if mapping else index
            if sizes[index] > share:
                if share < 128:
                    break
                fitted[key] = _fit_report(value[key], share)
            left -= _size(fitted[key])
        else:
            return fitted

    # Keep whole entries at both ends. Never splice text into JSON or present
    # a partial collection as if it were complete.
    build = dict if mapping else list

    def preview(n: int) -> dict[str, Any]:
        a, b = (n + 1) // 2, len(items) - n // 2
        return _ReportSlice(head=build(items[:a]), omitted_slice=[a, b + skipped],
                            omitted_count=b + skipped - a, tail=build(items[b:]))

    low, high = 0, min(len(items), budget)
    while low < high:
        mid = (low + high + 1) // 2
        if _size(preview(mid)) <= budget:
            low = mid
        else:
            high = mid - 1
    return preview(low)


def receipt_for_agent(fact: dict[str, Any]) -> dict[str, Any]:
    """Keep the last call and actual changes to earlier calls. The work record
    retains every binding. Only identical neighbouring step summaries fold."""
    summary = fact.get("program")
    if not isinstance(summary, dict) or not fact.get("program_id"):
        return fact
    program = dict(summary)
    out = {**fact, "program": program}
    if "replacement" in fact:
        out = {"program_id": fact["program_id"], "replacement": fact["replacement"], **out}
    if steps := program.get("steps"):
        rows = []
        for step, run in groupby(steps):
            n = sum(1 for _ in run)
            rows.append({**step, "times": n} if n > 1 else step)
        program["steps"] = rows

    bindings = out.pop("argument_bindings", None)
    if not bindings:
        return out
    changes = []
    for index, binding in enumerate(bindings, 1):
        requested = dict(binding["requested"])
        effective = dict(binding["effective"])
        # The interpreter supplies the enclosing intent at each step. An
        # explicit override, including one applied by the host, still matters.
        intent = str(effective.get("intent", ""))
        prefix = f"{fact.get('intent')} (program line "
        if (requested.get("intent") is None and intent.startswith(prefix)
                and intent.endswith(")") and intent[len(prefix):-1].isdigit()):
            requested.pop("intent", None)
            effective.pop("intent")
        before = {k: v for k, v in requested.items() if k not in effective or v != effective[k]}
        after = {k: v for k, v in effective.items() if k not in requested or v != requested[k]}
        if before or after:
            changes.append({"call": index, "requested": _argument_summary(before), "effective": _argument_summary(after)})
    if changes:
        out["argument_changes"] = changes
    # Program state can end in a different call (a final read). Keep it if distinct.
    if out.get("requested_arguments") == binding["requested"]:
        out.pop("requested_arguments")
    if out.get("effective_arguments") == binding["effective"]:
        out["effective_arguments"] = _argument_summary(effective)
    for name in ("requested_arguments", "effective_arguments"):
        if name in program and program[name] in (binding["requested"], binding["effective"], out.get("effective_arguments")):
            program.pop(name)
    return out


def _argument_summary(arguments: dict[str, Any]) -> dict[str, Any]:
    """Only the receipt is compacted. The host and work record keep the arguments."""
    out = {}
    for name, value in arguments.items():
        if isinstance(value, list) and _size(value) > REPORT_VALUE_CHARS and all(
                isinstance(p, (list, tuple)) and len(p) == 3 and all(type(v) in (int, float) for v in p)
                for p in value):
            axes = list(zip(*value))
            out[name] = {"count": len(value), "min": list(map(min, axes)), "max": list(map(max, axes)),
                         "first": value[0], "last": value[-1]}
        else:
            out[name] = _fit_report(value, REPORT_VALUE_CHARS)
    return _fit_report(out, 800)


def _shown(value: Any) -> Any:
    """The smaller observation attached to a verification result."""
    return _fit_report(_report_value(value), REPORT_VALUE_CHARS)


__all__ = [
    "DEFAULT_TIMEOUT_S", "MAX_TIMEOUT_S", "Facts", "FunctionSpec", "Interpreter", "Position",
    "Interrupted", "Program", "ProgramError", "ProgramHost", "ProgramRun", "ProgramStatus",
    "ProgramSyntaxError", "RecoveryRequired", "Result", "StepRecord", "describe", "function_table", "parse_program",
    "program_facts", "program_functions", "preflight_program", "table_of", "PROGRAM_FACT_FIELDS",
    "PROGRAM_FACT_METHODS",
]
