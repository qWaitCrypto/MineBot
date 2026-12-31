"""Count contradicted completions once per work record, across all three terminal projections."""
import argparse
import json
from pathlib import Path

from tools.levers import idle, run_files


EVENTS = {'work_record', 'life_project_finished', 'body_program_finished'}


def rows(run):
    with run_files.open_text(run_files.trace(run)) as stream:
        for number, line in enumerate(stream, 1):
            if idle.event_name(line) in EVENTS:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                yield dict(row, line=number)


def violations(events):
    attempts = {}
    for i, row in enumerate(events):
        event = row.get('event')
        if event not in EVENTS or (event == 'work_record' and row.get('transition') != 'terminal'):
            continue
        record = row.get('record') or {}
        key = record.get('id') or row.get('work_record_id') or row.get('activity_id') or i
        attempt = attempts.setdefault(key, {'id': key, 'completed': {}, 'counterevidence': {}})
        line = row.get('line', i + 1)
        if 'completed' in (record.get('result'), row.get('goal_result'), row.get('outcome'), row.get('status')):
            attempt['completed'][event] = line
        facts = record.get('deciding_facts') or row.get('goal_facts') or {}
        gap = facts.get('gap')
        if row.get('goal_holds') is False or (isinstance(gap, (float, int)) and gap > 0) or (
                (record.get('goal') or {}).get('domain') == 'ledger_gap' and record.get('result') == 'completed'
                and (gap != 0 or record.get('verdict') != 'proven')):
            attempt['counterevidence'][event] = line
    return [a for a in attempts.values() if a['completed'] and a['counterevidence']]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runs', type=Path, nargs='+')
    parser.add_argument('--details', action='store_true')
    args = parser.parse_args()
    failed = False
    for run in args.runs:
        bad = violations(rows(run))
        projects = sum('life_project_finished' in a['completed'] for a in bad)
        print(f'{run}: {projects} project contradictions; {len(bad)} across all records', flush=True)
        failed |= bool(bad)
        if args.details:
            for row in bad:
                print(json.dumps(row))
    return int(failed)


if __name__ == '__main__':
    raise SystemExit(main())
