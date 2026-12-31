"""Check live rescue arbitration and physical breathing progress, with physical trace line numbers."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

from minebot.app.reflex_question import air_rescue, needs_air
from minebot.app.trace_facts import TraceFactsReader
from tools.eval.common import LOG_TIME
from tools.levers import run_files


def events(path):
    reader = TraceFactsReader()
    with run_files.open_text(run_files.trace(path)) as stream:
        for line, text in enumerate(stream, 1):
            try:
                row = reader.decode(json.loads(text))
            except json.JSONDecodeError:
                continue
            if row:
                row['_line'] = line
                yield row


def check(rows):
    requests, pending, arguments = {}, {}, {}
    interruptions, stalls, unknown_route, drowned = [], [], [], []
    checked = depleted = 0
    anchor = last_plan = None
    reported = False

    def settle(call, terminal=False):
        nonlocal checked
        answer = pending.pop(call, None)
        if not answer or not answer['needed'] or not air_rescue(answer['tool'], arguments.get(call, {})):
            return
        if terminal and not answer['handoff'] and not answer['continued']:
            return
        checked += 1
        if answer['handoff'] or not answer['continued']:
            interruptions.append({'call': call, **answer})

    for index, row in enumerate(rows, 1):
        line = row.get('_line', index)
        event, call, tool = row.get('event'), row.get('tool_call_id'), row.get('tool')
        running = row.get('purpose') == 'running_frame'
        if event == 'call_supervision_request':
            execution = (row.get('frame_input') or {}).get('execution') or {}
            facts = execution.get('facts') or {}
            if running and tool in ('swim', 'go_to_surface'):
                requests[call] = (line, needs_air(facts))
                arguments[call] = (row.get('compiler_input') or {}).get('params') or {}
        elif event == 'call_supervision_result' and running and call in requests:
            settle(call)
            asked, needed = requests.pop(call)
            if row.get('choice') not in (None, 'unknown', 'keep_going'):
                pending[call] = dict(request=asked, answer=line, tool=tool, choice=row['choice'],
                                     needed=needed or bool(row.get('latest_needs_air')), continued=False, handoff=False)
        elif event == 'call_supervision_answer_discarded' and row.get('reason') == 'call_ended':
            pending.pop(call, None)
        elif event == 'tool_raw_result':
            raw = row.get('raw_result') or {}
            if row.get('arguments'):
                arguments[call] = row['arguments']
            if call in pending:
                cancelled = raw.get('reason') in {'cancel_requested', 'preempted', 'cancelled'}
                if cancelled or (raw.get('metrics') or {}).get('direct_call_handoff'):
                    pending[call]['handoff'] = line
                settle(call, terminal=not cancelled)
            requests.pop(call, None)
            arguments.pop(call, None)
            if raw.get('reason') in ('no_way_to_air', 'swim_surface_route_not_found'):
                anchor = None
        elif call in pending:
            answer = pending[call]
            if event == 'call_supervision_air_check':
                answer['needed'] |= bool(row.get('latest_needs_air'))
            elif event == 'body_call_continued' and row.get('by') == 'lethal_need' and row.get('need') == 'surface':
                answer['continued'] = row.get('choice', answer['choice']) == answer['choice']
            elif event == 'direct_call_handoff':
                answer['handoff'] = line

        if event == 'body_event' and row.get('name') == 'death':
            data = row.get('data') or {}
            if (data.get('hurt_source') or {}).get('damage_type') == 'minecraft:drown':
                drowned.append(line)
            anchor = last_plan = None
        if event == 'body_action_started' and air_rescue(tool, row.get('arguments') or {}):
            anchor = None
        if event == 'work_record_control' and row.get('layer') == 'instinct' and row.get('reason') == 'surface':
            anchor = None

        # Older progress frames lack head and route. Use their positions and clocks, never
        # the rounded/stale execution position; require a wet supervision sample in the window.
        if event == 'call_supervision_request' and anchor and not anchor['native']:
            if facts.get('head_in_liquid') is False or facts.get('in_lava'):
                anchor = None
            elif facts.get('head_in_liquid') and isinstance(facts.get('oxygen'), (int, float)) and facts['oxygen'] <= 0:
                anchor['evidence'] = line
                distance = (facts.get('water_mobility') or {}).get('air_way_blocks')
                if distance is not None:
                    if anchor['distance'] is not None and distance < anchor['distance']:
                        anchor = None
                    else:
                        anchor['distance'] = distance
        if event != 'body_progress':
            continue
        progress = row.get('air_progress') or {}
        wet, oxygen, pos = row.get('submerged'), row.get('oxygen'), row.get('pos')
        if (oxygen is None or oxygen > 0 or wet is False or row.get('health', 1) <= 0
                or progress.get('state') in ('opening', 'no_way_to_air')):
            anchor = last_plan = None
            reported = False
            continue
        if not pos or len(pos) != 3:
            continue
        now = row['sampled_at_ms'] / 1000 if row.get('sampled_at_ms') else row['ts']
        plan, distance = progress.get('replanned_at'), progress.get('remaining')
        if anchor and now < anchor['time']:
            continue
        depleted += 1
        if (not anchor or math.dist(anchor['pos'], pos) >= .3 or (plan is not None and plan != last_plan)
                or (distance is not None and anchor['distance'] is not None and distance < anchor['distance'])):
            anchor = dict(line=line, time=now, pos=pos, distance=distance, native=wet is True, evidence=None)
            reported = False
        last_plan = plan
        if not reported and now - anchor['time'] >= 2 and (anchor['native'] or anchor['evidence']):
            target = unknown_route if anchor['distance'] is None else stalls
            target.append(dict(start=anchor['line'], end=line, seconds=round(now - anchor['time'], 3),
                               pos=pos, remaining=anchor['distance'], legacy_frame=anchor['evidence']))
            reported = True
    for call in list(pending):
        settle(call)
    return dict(checked_answers=checked, depleted_samples=depleted, interruptions=interruptions,
                stalls=stalls, unknown_route=unknown_route, drown_deaths=drowned)


def server_drownings(path, player):
    session = run_files.trace(path).parent
    log = (session.parent if session.name == 'session' else session) / 'server.log'
    if not log.exists():
        return None
    with run_files.open_text(log) as lines:
        return [match[1] for text in lines if (match := LOG_TIME.match(text))
                and match[2].startswith(player + ' drowned')]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runs', nargs='+', type=Path)
    parser.add_argument('--server-player', default='EasyBot')
    args = parser.parse_args()
    failed = uncovered = False
    for path in args.runs:
        result = check(events(path))
        result['server_drownings'] = server_drownings(path, args.server_player)
        print(json.dumps({'run': str(path), **result}, ensure_ascii=False))
        failed |= bool(result['interruptions'] or result['stalls'])
        uncovered |= not result['checked_answers'] or not result['depleted_samples'] or bool(result['unknown_route'])
    return 1 if failed else 2 if uncovered else 0


if __name__ == '__main__':
    raise SystemExit(main())
