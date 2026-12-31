"""Bounded record of client-observed block search volumes plus persistent exploration coverage."""
from collections import deque
from copy import deepcopy
from threading import Lock
import time

from minebot.contract import ToolResult


MAX_SCAN_TYPES = 32
MAX_UNLOADED_CHUNKS = 128
MAX_SCAN_ROWS = 32


def _bound_scan(row):
    """Bound evidence size without changing its meaning; truncation stays explicit."""
    if not isinstance(row, dict):
        return None
    out = deepcopy(row)
    types = out.get('block_types')
    if isinstance(types, list) and len(types) > MAX_SCAN_TYPES:
        out['block_types'] = types[:MAX_SCAN_TYPES]
        out['block_types_truncated'] = True
    gaps = out.get('unloaded_chunks')
    if isinstance(gaps, list) and len(gaps) > MAX_UNLOADED_CHUNKS:
        out['unloaded_chunks'] = gaps[:MAX_UNLOADED_CHUNKS]
        out['unloaded_chunks_truncated'] = True
    return out


class SearchHistory:
    def __init__(self, coverage=None, scans=None, persist_scans=None):
        self._rows = deque(maxlen=256)
        self._coverage = coverage or (lambda _dimension: {})
        self._scans = scans or (lambda _dimension=None: [])
        self._persist_scans = persist_scans
        self._lock = Lock()

    def remember(self, result: ToolResult) -> ToolResult:
        rows = (result.metrics or {}).get('coverage') or []
        bounded = [_bound_scan(row) for row in rows[:MAX_SCAN_ROWS]]
        bounded = [row for row in bounded if row is not None]
        with self._lock:
            self._rows.extend(bounded)
        if callable(self._persist_scans) and bounded:
            self._persist_scans(bounded)
        return result

    def query(self, params):
        dimension = params.get('dimension')
        kind = str(params.get('block_type') or '').removeprefix('minecraft:')
        pos = params.get('pos')
        offset = max(0, int(params.get('offset', 0)))
        limit = min(8, max(1, int(params.get('limit', 4))))
        view = str(params.get('view') or 'scans').lower()
        if view not in {'scans', 'coverage'}:
            return ToolResult(False, 'invalid_view', False, metrics={'error': "view must be 'scans' or 'coverage'"})
        with self._lock:
            rows = list(reversed(self._rows))
        persistent = self._scans(dimension) if callable(self._scans) else []
        seen = set()
        merged = []
        for row in [*rows, *reversed(persistent or [])]:
            key = (row.get('dimension'), tuple(row.get('min') or ()), tuple(row.get('max') or ()),
                   tuple(row.get('block_types') or ()), row.get('block_type'))
            if key in seen:
                continue
            seen.add(key)
            merged.append(row)
        rows = merged
        selected = []
        for row in rows:
            if dimension and row.get('dimension') != dimension:
                continue
            if kind:
                kinds = row.get('block_types') or [row.get('block_type')]
                if kind not in {str(item).removeprefix('minecraft:') for item in kinds if item}:
                    continue
            if pos is not None:
                if not all(lo <= p <= hi for lo, p, hi in zip(row['min'], pos, row['max'], strict=True)):
                    continue
                if [pos[0] // 16, pos[2] // 16] in row['unloaded_chunks']:
                    continue
            selected.append(row)
        if view == 'coverage':
            dimensions = [dimension] if dimension else sorted({row.get('dimension') for row in rows if row.get('dimension')})
            reports = []
            for dim in dimensions:
                dim_rows = [row for row in selected if row.get('dimension') == dim]
                cells = self._coverage(dim)
                cell_rows = [{'cell': [int(cell[0]), int(cell[1])], 'age_s': max(0, int(time.time() - seen))}
                             for cell, seen in sorted(cells.items())
                             if pos is None or [int(pos[0]) // 16, int(pos[2]) // 16] == [int(cell[0]), int(cell[1])]]
                bounds = None
                unloaded = sorted({tuple(chunk) for row in dim_rows for chunk in row.get('unloaded_chunks', [])
                                   if isinstance(chunk, (list, tuple)) and len(chunk) == 2})
                for row in dim_rows:
                    lo, hi = row.get('min'), row.get('max')
                    if isinstance(lo, list) and isinstance(hi, list) and len(lo) == 3 and len(hi) == 3:
                        if bounds is None:
                            bounds = (list(lo), list(hi))
                        else:
                            bounds = ([min(bounds[0][i], lo[i]) for i in range(3)],
                                      [max(bounds[1][i], hi[i]) for i in range(3)])
                reports.append({'dimension': dim, 'scan_count': len(dim_rows), 'bounds': bounds,
                                'complete': bool(dim_rows) and all(row.get('complete') is True for row in dim_rows),
                                'unloaded_chunks': [list(chunk) for chunk in unloaded],
                                'explored_cells': cell_rows[:limit], 'explored_count': len(cell_rows),
                                'more': len(cell_rows) > limit})
            return ToolResult(True, 'search_history', False, metrics={'view': view, 'coverage': reports,
                                                                        'count': len(reports), 'more': False})
        return ToolResult(True, 'search_history', False, metrics={
            'view': view, 'scans': deepcopy(selected[offset:offset + limit]), 'count': len(selected),
            'more': offset + limit < len(selected)})
