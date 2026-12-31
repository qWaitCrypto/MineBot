"""python tools/levers/causal.py RUN [--json]

Join explicit edges only. 'answers' means the program was issued with this notification
in its turn's input, not that the model intended to solve it. Latency is from posting
to submission (enqueue for queued programs), not to acquiring the Body. A terminal next
is consumed only by an explicit start of that target; a pause by its own handoff.
Rates measure observed completeness through the end of the trace, not success rates.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import Any

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.levers import idle, run_files

NOTICES = {'need_wake', 'need_event', 'notification', 'notice_queued', 'reflex_fact_queued',
           'heartbeat_queued', 'player_wait_expired'}
SUBMISSIONS = {'body_program_started', 'body_program_queued', 'body_program_rejected'}
EVENTS = NOTICES | SUBMISSIONS | {'agent_wake', 'notification_read', 'body_program_finished',
                                  'work_record', 'life_project_started'}


def _delay(start, end):
    if isinstance(start, (float, int)) and isinstance(end, (float, int)) and end >= start:
        return round(end - start, 6)
    return None


def _coverage(expected, observed, unknown):
    complete = len(expected & observed)
    return dict(complete=complete, total=len(expected), unknown=unknown,
                rate=complete / len(expected) if expected else None)


def analyze(rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    notices, seen = [], set()
    reads, submissions, results = {}, {}, {}
    targets, starts, pauses, resumes = set(), set(), set(), set()
    unknown_next = unknown_pause = 0
    for row in rows:
        name, ts = row.get('event'), row.get('ts')
        session = row.get('session_id')
        if name in NOTICES:
            # This intent routes the wake only; the individual events are read from the log.
            if name == 'reflex_fact_queued' and row.get('kind') == 'need_deviation':
                continue
            nid = row.get('notification_id')
            key = session, nid
            if nid and key in seen:
                continue
            seen.add(key)
            notices.append((key, ts, dict(notification_id=nid, event=name, seq=row.get('seq'),
                                          kind=row.get('kind') or row.get('status'), need=row.get('need'))))
        elif name in ('agent_wake', 'notification_read') and row.get('turn_id'):
            for nid in row.get('caused_by' if name == 'agent_wake' else 'answers') or ():
                reads.setdefault((session, nid), (row['turn_id'], ts))
        elif name in SUBMISSIONS:
            pid = row.get('program_id')
            if name == 'body_program_started' and row.get('successor_of') and pid:
                starts.add((session, row['successor_of'], pid))
            if row.get('caused_by') and row.get('answers'):
                # Queue and start carry the same frozen origin, even across turns.
                key = (session, pid or (row['caused_by'], row.get('tool_call_id')))
                if name == 'body_program_queued' or key not in submissions:
                    submissions[key] = row
        elif name == 'body_program_finished' and row.get('program_id'):
            results[session, row['program_id']] = row
        elif name == 'life_project_started' and row.get('successor_of'):
            starts.add((session, row['successor_of'], row.get('project')))
        elif name == 'work_record':
            record = row.get('record') or {}
            transition, rid = row.get('transition'), row.get('record_id')
            if transition == 'terminal':
                target = (record.get('continuation') or {}).get('next_id')
                if target:
                    if rid:
                        targets.add((session, rid, target))
                    else:
                        unknown_next += 1
            elif transition == 'interrupted':
                if row.get('suspension_id') and rid:
                    pauses.add((session, rid, row['suspension_id']))
                else:
                    unknown_pause += 1
            elif transition == 'handoff' and row.get('resumed_from') and rid:
                resumes.add((session, rid, row['resumed_from']))
                if row.get('successor_of'):
                    for target in ('resume:' + rid, record.get('parent_goal_id')):
                        starts.add((session, row['successor_of'], target))

    answers = defaultdict(list)
    for key, row in submissions.items():
        for nid in row['answers']:
            answers[key[0], nid, row['caused_by']].append((row, results.get(key, {})))
    output = []
    for key, posted, notice in notices:
        turn, delivered = reads.get(key, (None, None))
        programs = []
        for row, end in answers.get((*key, turn), ()):
            rejected = row['event'] == 'body_program_rejected'
            programs.append(dict(program_id=row.get('program_id'), tool_call_id=row.get('tool_call_id'),
                                 response_s=_delay(posted, row.get('ts')), record_id=end.get('record_id'),
                                 status='rejected' if rejected else end.get('status'),
                                 reason=row.get('reason') if rejected else end.get('end_reason'),
                                 execution_result=end.get('execution_result'), goal_result=end.get('goal_result'),
                                 goal_verdict=end.get('goal_verdict')))
        output.append(dict(**notice, turn_id=turn, delivery_s=_delay(posted, delivered),
                           response_s=min((p['response_s'] for p in programs if p['response_s'] is not None), default=None),
                           programs=programs if turn else None))
    return dict(notifications=output, continuations=dict(
        next=_coverage(targets, starts, unknown_next), resume=_coverage(pauses, resumes, unknown_pause)))


def render(report):
    def seconds(value):
        return 'unknown' if value is None else f'{value:.3f}s'

    print(f"notifications: {len(report['notifications'])}")
    for notice in report['notifications']:
        label = notice['notification_id'] or f"{notice['event']}#{notice['seq']}"
        programs = notice['programs']
        results = 'unknown' if programs is None else ', '.join(
            f"{p['program_id'] or p['tool_call_id']}:{p['status'] or 'unknown'}"
            f" ({p['goal_verdict'] or p['reason'] or 'unknown'})" for p in programs) or 'none observed'
        print(f"{label} {notice['kind'] or notice['event']} turn={notice['turn_id'] or 'unknown'} "
              f"delivery={seconds(notice['delivery_s'])} response={seconds(notice['response_s'])} programs={results}")
    for kind, count in report['continuations'].items():
        rate = 'unknown' if count['rate'] is None else f"{count['rate']:.1%}"
        print(f"{kind}: {count['complete']}/{count['total']} ({rate}), unknown={count['unknown']}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path)
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    report = analyze(idle.read_events(run_files.trace(args.run), EVENTS))
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        render(report)


if __name__ == '__main__':
    main()
