"""Space in the main bag, from one sample. An absent slot list is not a full bag."""
from __future__ import annotations

from collections import Counter
from dataclasses import replace
from math import ceil, floor
from typing import Mapping

from minebot.contract import InventorySlot
from minebot.contract.execution import current_tool_observation


def report(event, **facts):
    observation = current_tool_observation()
    if observation:
        observation[1]({'inventory_event': event, 'facts': facts})


def main_slots(sample):
    return [InventorySlot.from_payload(row) for row in sample.data.get('slots', ())
            if 0 <= row['slot'] < 36]


def bag_sample(sample):
    slots = main_slots(sample)
    totals = Counter()
    for slot in slots:
        if slot.item and not slot.empty:
            totals[slot.item.removeprefix('minecraft:')] += slot.count
    complete = (sample.ok and sample.complete and sample.data.get('inventory_complete') is not False
                and len({s.slot for s in slots}) == len(slots) == 36)
    return {'snapshot_seq': sample.data.get('snapshot_seq'), 'complete': complete, 'items': dict(totals),
            'free_slots': sum(s.empty for s in slots) if complete else None}


def net_slots(before, after):
    if before['complete'] and after['complete']:
        return after['free_slots'] - before['free_slots']
    return None


def after_inputs(slots, consumed):
    """Only a stack consumed in full releases a slot."""
    out = []
    for s in slots:
        left = s.count - consumed.get(s.slot, 0)
        out.append(s if s.empty else replace(s, count=left) if left > 0 else InventorySlot(s.slot, None, 0, True))
    return out


def capacity(slots, needed, *, snapshot_seq=None, consumed=None, limits=None, complete=True):
    slots = after_inputs([s for s in slots if 0 <= s.slot < 36], consumed or {})
    known = complete and len({s.slot for s in slots}) == len(slots) == 36
    free = sum(s.empty for s in slots)
    missing = 0
    fit = {}
    for item, count in needed.items():
        matches = [s for s in slots if not s.empty and s.item and s.item.removeprefix('minecraft:') == item]
        limit = (limits or {}).get(item) or next((s.max_stack for s in matches), 64)
        space = sum(max(0, s.max_stack - s.count) for s in matches if s.stack_raw in (None, '', '{}'))
        required = ceil(max(0, count - space) / limit)
        used = min(free, required)
        fit[item] = min(count, space + limit * used) if known else None
        free -= used
        missing += required - used
    check = dict(snapshot_seq=snapshot_seq, needed=dict(needed), fit_by_item=fit,
                 fits=not missing if known else None, missing_slots=missing if known else None)
    report('capacity_checked', **check)
    return check


def check_capacity(body, needed: Mapping[str, int], *, consumed=None):
    from minebot.body.container import _read_paged
    sample = _read_paged(body, 'inventory', {}, page_size=46)
    return capacity(main_slots(sample), needed, snapshot_seq=sample.data.get('snapshot_seq'),
                    consumed=consumed, complete=bag_sample(sample)['complete'])


def revisit_discard(receipt, position, counts):
    if tuple(map(floor, receipt['origin'])) != tuple(map(floor, position)):
        return None
    item = receipt['item'].removeprefix('minecraft:')
    gain = counts.get(item, 0) - receipt['bag_after']['items'].get(item, 0)
    return {'same_kind_gain': max(0, gain), 'identity': 'unknown'}


def discard_after_walk(visits, facts, dimension, position):
    """Compare the same 36 slots after leaving the throw lanes. No item attribution."""
    from math import dist
    if facts.get('stale') or facts.get('missing') or facts.get('inventory_complete') is not True:
        return None
    used = facts.get('inventory_slots_used')
    if isinstance(used, (tuple, list)):
        used = used[0] if len(used) == 2 and used[1] == 36 else None
    if type(used) is not int or not 0 <= used <= 36:
        return None
    pending = [v for v in visits if not v.get('walk_checked') and v.get('bag_before')
               and v['bag_before'].get('complete') and str(v['dimension']).removeprefix('minecraft:') == dimension]
    # A lane can carry drops three blocks, with one more block of pickup reach.
    if not pending or dist(position, pending[-1]['origin']) <= 4:
        return None
    for visit in pending:
        visit['walk_checked'] = True
    before = pending[0]['bag_before']['free_slots']
    free = 36 - used
    return dict(before=before, after_throw=pending[-1]['bag_after']['free_slots'], after_walk=free,
                net_free_slots=free - before, position=list(position),
                calls=list(dict.fromkeys(v['tool_call_id'] for v in pending)))
