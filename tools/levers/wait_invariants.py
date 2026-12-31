"""python -m tools.levers.wait_invariants RUN [RUN ...]

N4 smoke evidence. Lines are physical decompressed lines. Alternatives are
those observed in the frame preceding registration, not proof they stay safe.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from minebot.app import ledger
from minebot.app.trace_facts import TraceFactsReader
from tools.levers import run_files, transitions, waste
from tools.levers.idle import intersect, merge


def events(path, registrations):
    reader = TraceFactsReader()
    wanted = {'frame_facts', 'call_supervision_request', 'body_program_started', 'body_program_step',
              'tool_raw_result', 'life_project_finished'}
    with run_files.open_text(path) as stream:
        for line, text in enumerate(stream, 1):
            if line not in registrations and transitions.event_name(text) not in wanted:
                continue
            try:
                row = reader.decode(json.loads(text))
            except ValueError:
                yield line, {'event': 'missing_frame'}
                continue
            if row:
                yield line, row


def check(run: Path) -> dict:
    path = run_files.trace(run)
    body = waste.scan(path)
    idle = body.idle()
    waits = {w.line: w for w in body.waits}
    alerts, unknown, measured = [], [], []
    projects, failed, previous, withdrawals = {}, {}, {}, {}
    pending = {}
    sheltered = set()
    frame, facts = None, {}
    eligible = []
    for line, row in events(path, waits):
        name = row['event']
        pid = row.get('program_id')
        if name in ('call_supervision_request', 'missing_frame'):
            frame, facts = line, (row.get('compiler_input') or {}).get('facts') or {}
        elif name == 'body_program_started':
            project = projects[pid] = row.get('project')
            if project and project in previous:
                first, cause, material, fuel, baseline = previous.pop(project)
                if baseline and baseline == ledger.furnace_reading(facts, material, fuel):
                    alerts.append(dict(code='same_cause_dispatch', line=line, first=first,
                                       project=project, cause=cause, frame=frame))
        elif name == 'life_project_finished':
            project = row.get('project')
            if project in pending:
                first, cause, material, slots = pending.pop(project)
                baseline = ledger.furnace_reading(row, material)
                if baseline:
                    baseline['slots'] = slots
                    previous[project] = first, cause, material, '', baseline
        elif name == 'body_program_step':
            sheltered.discard(pid)
            if row['tool'] == 'shelter_in_place' and (row['ok'] or row.get('reason', '').startswith('already_sealed')):
                sheltered.add(pid)
            if row['tool'] == 'smelt_item':
                if row['ok']:
                    failed.pop(pid, None)
                else:
                    failed[pid] = line, row.get('reason')
        elif name == 'tool_raw_result':
            tool, args, raw = row.get('tool'), row.get('arguments') or {}, row.get('raw_result') or {}
            if not isinstance(raw, dict):
                continue
            pid = row.get('program_id') or str(row.get('tool_call_id')).removeprefix('plan-').rsplit('-', 1)[0]
            project = projects.get(pid)
            if tool == 'smelt_item':
                if raw.get('success'):
                    failed.pop(pid, None)
                    previous.pop(project, None)
                    pending.pop(project, None)
                else:
                    failed[pid] = line, raw.get('reason')
            elif tool == 'craft_item' and str(args.get('item')).removeprefix('minecraft:') == 'furnace':
                if not raw.get('success'):
                    failed[pid] = line, raw.get('reason')
            stop = ledger.furnace_stop(tool, args, raw)
            if not stop:
                continue
            cause, material = stop
            fuel = (args.get('fuel_item') or '').removeprefix('minecraft:')
            if tool == 'clear_furnace':
                key = (facts.get('dimension'), tuple(args.get('pos') or ()), material)
                if key in withdrawals:
                    alerts.append(dict(code='repeat_unfinished_all', line=line, first=withdrawals[key],
                                       project=project, material=material))
                withdrawals[key] = line
                if project:
                    metrics = raw.get('metrics') or {}
                    slots = {str(f['pos']): f['slots'] for f in facts.get('known_furnaces') or ()}
                    pos = metrics.get('furnace_pos') or args.get('pos')
                    if pos and 'furnace_after' in metrics:
                        slots[str(pos)] = metrics['furnace_after']
                    pending[project] = line, cause, material, slots
            elif project:
                previous.setdefault(project, (line, cause, material, fuel, ledger.furnace_reading(facts, material, fuel)))
        elif line in waits:
            w = waits[line]
            spans = intersect(w.spans, idle)
            seconds = sum(b-a for a, b in spans)
            measured.append(dict(line=line, mode=w.mode, seconds=round(seconds, 3), unresolved=w.unresolved))
            if w.pid in failed:
                first, cause = failed[w.pid]
                alerts.append(dict(code='wait_after_failed_load', line=line, first=first, cause=cause))
            if w.mode != 'hold':
                continue
            if not isinstance(facts.get('needs'), list):
                unknown.append(line)
                continue
            owner = projects.get(w.pid) or (row.get('record') or {}).get('parent_goal_id')
            other = [n['id'] for n in facts['needs'] if ledger.workable(n) and n['id'] != owner]
            if not other or w.pid in sheltered or facts.get('protection'):
                continue
            eligible.extend(spans)
            window = merge(eligible)
            # A rolling maximum occurs at a right endpoint of a contributing span.
            rolling = max((waste._overlap(window, [(b-120, b)]) for _, b in spans), default=0)
            if max(seconds, rolling) > 60:
                alerts.append(dict(code='hold_with_work', line=line, frame=frame, other=other,
                                   seconds=round(max(seconds, rolling), 3)))
    return dict(alerts=alerts, unknown=unknown, waits=measured)


if __name__ == '__main__':
    for run in sys.argv[1:]:
        print(json.dumps(dict(run=run, **check(Path(run))), ensure_ascii=False))
