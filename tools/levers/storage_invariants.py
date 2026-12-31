"""Replay storage evidence, with physical (decompressed) line numbers.

python -m tools.levers.storage_invariants RUN [RUN ...]
Historical traces have no settlement protocol: report observations separately
from violations. A first full destination is evidence, not a failed invariant.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import json
from pathlib import Path
import sys

from tools.levers import run_files
from tools.levers.idle import event_name
from minebot.body.storage import matches


NAMES = {'capacity_checked', 'world_edit', 'container_observed', 'storage_bound', 'body_state',
         'body_action_started', 'tool_raw_result', 'work_record', 'storage_settled', 'discard_settled',
         'discard_revisited', 'dropDone'}
NO_ROOM = {'inventory_full', 'bot_inventory_full', 'smelt_output_no_space', 'craft_output_no_space'}
BAD_BOX = {'container_wrong_type', 'destination_full', 'destroyed', 'unloaded'}


def rows(path):
    with run_files.open_text(run_files.trace(path)) as stream:
        for line, text in enumerate(stream, 1):
            if event_name(text) in NAMES:
                yield line, json.loads(text)


def check(events):
    failures, evidence = [], defaultdict(list)
    dimension, position, inventory = 'overworld', None, None
    checks, by_call, observed, blocked, placements, drops = {}, {}, {}, {}, {}, {}
    starts, settlements, last_moves, resumed = {}, defaultdict(list), {}, set()
    discards, expected, bound, empty = set(), {}, {}, {}
    available, pending_drops = {}, {}
    modern, previous = False, None

    def fail(code, **detail):
        failures.append(dict(line=line, code=code, **detail))

    def retry(pos, reason):
        if not pos or reason not in BAD_BOX:
            return
        key = dimension, tuple(pos)
        if blocked.get(key) == line:
            return
        evidence[reason].append(line)
        if key in blocked:
            fail('unrefreshed_retry', first=blocked[key], pos=pos, reason=reason)
        blocked[key] = line

    def discard(item, pos, metrics):
        if not pos or not item:
            return
        key = dimension, tuple(int(v // 1) for v in pos), item
        lane = metrics.get('thrown_toward')
        if key in drops and drops[key][0] == lane:
            fail('repeat_drop', first=drops[key][1], item=item, pos=pos)
        if metrics.get('picked_back_up'):
            drops[key] = lane, line
        else:
            drops.pop(key, None)

    for line, row in events:
        event = row.get('event')
        tool, call, rid = row.get('tool'), row.get('tool_call_id'), row.get('record_id')
        seq = row.get('snapshot_seq')
        key = (str(row.get('dimension') or dimension).removeprefix('minecraft:'), tuple(row.get('pos') or ()))
        if event == 'body_state':
            dimension = key[0]
            position = row.get('position') or row.get('pos') or position
            counts = row.get('inventory_counts')
            if isinstance(counts, dict):
                inventory = tuple(sorted(counts.items()))
        elif event == 'capacity_checked':
            modern = True
            checks[rid, tool] = row
            by_call[call] = row
        elif event == 'body_action_started':
            starts[call] = (line, rid)
            prior = checks.get((rid, tool), {})
            fit = prior.get('fit_by_item') or {}
            if seq is not None and seq == prior.get('snapshot_seq') and fit and all(n == 0 for n in fit.values()):
                fail('same_sample_retry', tool=tool, snapshot_seq=seq)
        elif event == 'world_edit':
            if str(row.get('after')).removeprefix('minecraft:') in ('chest', 'trapped_chest', 'barrel'):
                placements[key] = line
                evidence['placement'].append(line)
            observed.pop(key, None)
            blocked.pop(key, None)
            bound.pop(key, None)
            available.pop(key, None)
        elif event == 'container_observed':
            modern = True
            placements.pop(key, None)
            observed[key] = row.get('status') == 'observed' and row.get('complete') is True
            available[key] = observed[key] and (row.get('empty_slots') or 0) > 0
            if observed[key]:
                blocked.pop(key, None)
        elif event == 'storage_bound':
            if not observed.get(key):
                fail('unproven_binding', pos=key[1])
            else:
                bound[key] = row.get('holds')
        elif event == 'storage_settled':
            modern = True
            settlements[call].append(row)
            item, moved = row['item'], row['moved']
            move_key = rid, item, row['direction']
            if rid in resumed and move_key in last_moves and row['requested'] > last_moves[move_key]:
                fail('resume_excess', record_id=rid, item=item)
            resumed.discard(rid)
            last_moves[move_key] = row['remaining']
            if row.get('complete'):
                sign = 1 if row['direction'] == 'bot_to_container' else -1
                before, after = row['bag_before'], row['bag_after']
                if (before['items'].get(item, 0) - after['items'].get(item, 0) != sign * moved
                        or row['box_after'].get(item, 0) - row['box_before'].get(item, 0) != sign * moved
                        or moved + row['remaining'] != row['requested']):
                    fail('quantity_mismatch', item=item)
                if row.get('net_free_slots') is not None and (
                        after['free_slots'] - before['free_slots'] != row['net_free_slots']):
                    fail('slot_mismatch')
            if rid:
                expected[rid] = row
        elif event == 'work_record':
            record = row.get('record') or {}
            rid = record.get('id')
            if row.get('transition') == 'handoff' or row.get('resumed'):
                resumed.add(rid)
            if rid in expected and row.get('transition') in ('storage', 'terminal'):
                receipt = expected.pop(rid)
                if (record.get('storage') or {}).get('moved') != receipt['moved']:
                    fail('lost_partial', record_id=rid)
        elif event == 'discard_settled':
            modern = True
            discards.add(call)
            pending_drops.pop(call, None)
            if row.get('room_made') and (row.get('net_free_slots') or 0) <= 0:
                fail('false_room')
            discard(row.get('item'), row.get('origin'), row)
        elif event == 'discard_revisited':
            if row.get('same_kind_gain'):
                evidence['same_kind_gain'].append(line)
            if row.get('identity') != 'unknown':
                fail('unproven_identity')
        elif event == 'dropDone' and not row.get('target_entity_id'):
            if call not in discards:
                pending_drops[call] = line
        elif event == 'tool_raw_result':
            raw, args = row.get('raw_result') or {}, row.get('arguments') or {}
            if not isinstance(raw, dict):
                continue
            m, reason = raw.get('metrics') or {}, raw.get('reason')
            start, owner = starts.pop(call, (line, rid))
            check_row = by_call.pop(call, {})
            if reason in NO_ROOM:
                evidence[reason].append(start)
                if previous and inventory is not None and previous[:2] == (reason, inventory):
                    fail('unchanged_inventory', first=previous[2], start=start, reason=reason)
                previous = reason, inventory, start
                fit = check_row.get('fit_by_item', {})
                if reason == 'inventory_full' and len(fit) == 1 and any((n or 0) > 0 for n in fit.values()):
                    fail('rejected_merge')
            if tool == 'read_container' and raw.get('success'):
                blocked.pop((dimension, tuple(args.get('pos') or ())), None)
            retry(m.get('container_pos') or args.get('pos'), reason)
            for miss in m.get('not_stored') or ():
                retry(miss.get('pos'), miss.get('why'))
            if tool == 'store_items' and not m.get('stored') and m.get('not_stored'):
                evidence['empty_store'].append(line)
                for box in m.get('candidates') or ():
                    cell = dimension, tuple(box['pos'])
                    fits = available.get(cell) and any(matches(miss.get('item', ''), bound.get(cell, ()))
                                                       for miss in m['not_stored'])
                    if box.get('authorized') and (box.get('fits') or fits):
                        if cell in empty:
                            fail('unused_alternative', first=empty[cell])
                        empty[cell] = line
            moves = settlements.pop(call, [])
            if modern and not moves and (m.get('stored') or m.get('taken') or
                    (tool == 'transfer_container_item' and m.get('moved_count'))):
                fail('missing_storage_settlement')
            if moves and tool in ('store_items', 'take_items', 'transfer_container_item'):
                amount = sum(s['moved'] for s in moves)
                reported = m.get('moved_count', sum(r['count'] for k in ('stored', 'taken') for r in m.get(k, ())))
                if amount != reported:
                    fail('lost_partial', moved=amount, reported=reported)
                if raw.get('success') and any(not s['complete'] or (s['moved'] and
                        (s.get('snapshot_seq') is None or s['snapshot_seq'] == s['bag_before'].get('snapshot_seq')))
                        for s in moves):
                    fail('unproven_completion')
            if tool == 'discard_item' and not args.get('toward_entity_id') and not m.get('target_entity_id'):
                if m.get('picked_back_up'):
                    evidence['return'].append(line)
                if call not in discards and m.get('dropped_count'):
                    discard(m.get('item'), position, m)
                    if modern:
                        fail('missing_discard_settlement')
            if modern and call not in discards:
                # A recipe may free space once. A collection or fight can do it several times.
                room = m.get('made_room')
                receipts = room if isinstance(room, list) else (room,)
                if m.get('thrown') or any((r.get('metrics') or {}).get('thrown')
                                          for r in receipts if isinstance(r, dict)):
                    fail('missing_discard_settlement')
    for line in pending_drops.values():
        fail('missing_discard_settlement')
    if modern:
        for key, line in placements.items():
            fail('missing_observation', pos=key[1])
    return {'failures': failures, 'counts': dict(Counter(f['code'] for f in failures)), 'evidence': dict(evidence)}


if __name__ == '__main__':
    failed = False
    for path in sys.argv[1:]:
        report = check(rows(Path(path)))
        failed |= bool(report['failures'])
        print(json.dumps({'run': path, **report}, ensure_ascii=False))
    sys.exit(int(failed))
