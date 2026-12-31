"""Check multi-source melee questions and rapid reversals. Run: python -m tools.levers.engage RUN ..."""
from __future__ import annotations

import argparse
import json
from collections import deque
from pathlib import Path

from minebot.app import act_frame
from minebot.app import reflex_question as rq
from minebot.app.trace_facts import TraceFactsReader
from minebot.contract import exposure
from tools.levers import run_files


KINDS = {'engage_entity': 'E', 'move_away': 'M'}
STOPPED = {'preempted', 'cancel_requested', 'cancelled', 'canceled'}


def events(run):
    reader = TraceFactsReader()
    with run_files.open_text(run_files.trace(run)) as lines:
        for number, line in enumerate(lines, 1):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get('event') in {
                'frame_facts', 'call_supervision_request', 'body_action_started', 'tool_raw_result',
                'work_record', 'body_call_retargeted', 'reflex_death', 'runtime_scope',
            }:
                event = reader.decode(row)
                if event:
                    yield number, event


def question(row):
    compiled = row.get('compiler_input') or {}
    execution = (row.get('frame_input') or {}).get('execution') or {}
    facts = compiled.get('facts') or execution.get('facts') or {}
    context = compiled.get('decision_context') or {}
    if context.get('tool_result') is not None and context.get('body_state'):
        facts = context['body_state']
    cell = exposure.here(facts)
    if cell is None or len(cell.within(2)) < 2:
        return None
    request = row.get('request') or {}
    questions = request.get('questions') or {}
    if 'act' in questions:
        # The act request: a fight offered says each mob's hit and blows to kill in its threat lines, as the facts
        # give them (act_frame); no Agent rule is an option.
        if 'melee' not in (questions['act'].get('criteria') or {}):
            return None
        said = {key: (request.get('state') or {}).get(key) for key in ('threats', 'blocked')}
        built = act_frame.frame(facts, {}).request['state']
        return [] if said == {key: built.get(key) for key in said} else ['missing_or_inconsistent_exchange']
    options = {k: v for name in ('p', 'q') for k, v in (questions.get(name, {}).get('criteria') or {}).items()}
    rules = {k for k in options if k.startswith(rq.RULE_PREFIX)}
    fighting = ('engage' in options or
                (row.get('tool') == 'engage_entity' and options.keys() & {'keep_going', 'keep_fighting', 'repeat'}) or
                any((rule.get('call') or {}).get('tool') == 'engage_entity'
                    for i, rule in enumerate(rq.agent_rules(facts), 1) if f'rule_{i}' in rules))
    bare = [k for k in rules if not str(options[k] or '').strip() or str(options[k]).strip() == k]
    if not fighting and not bare:
        return None
    problems = []
    if fighting and (request.get('state') or {}).get('exchange') != rq.exchange_words(facts):
        problems.append('missing_or_inconsistent_exchange')
    if bare:
        problems.append('bare_rule')
    return problems


def unchanged(samples):
    """Only fresh, comparable observations can prove a round trip had no visible benefit."""
    if any(not s or not isinstance(s.get('snapshot_seq'), int) or not s.get('target')
           or not s['target'].get('id') or s['target'].get('health') is None
           or any(s.get(k) is None for k in ('health', 'position', 'sources', 'visible', 'escape'))
           or any(src.get('earliest_s') is None for src in s['sources']) for s in samples):
        return False
    if not samples[0]['snapshot_seq'] < samples[1]['snapshot_seq'] < samples[2]['snapshot_seq']:
        return False
    # Age and the action itself necessarily differ. Compare the same candidate on M as on E.
    keys = ('sources', 'visible', 'target', 'health', 'health_before', 'position', 'armour', 'weapon', 'offhand',
            'escape', 'shelter', 'drops_beside', 'fall')
    return all(a.get(k) == b.get(k) for a, b in zip(samples, samples[1:]) for k in keys)


def check(numbered):
    report = {'coverage': 0, 'warnings': [], 'failures': []}
    starts = deque(maxlen=3)
    triples, stops, evidence, changed = [], {}, {}, set()
    for line, event in numbered:
        kind = event['event']
        call = event.get('tool_call_id')
        if kind == 'call_supervision_request':
            problems = question(event)
            if problems is not None:
                report['coverage'] += 1
                if problems:
                    report['failures'].append(dict(line=line, problems=problems))
        elif kind in ('runtime_scope', 'reflex_death'):
            starts.clear()
        elif kind == 'work_record':
            sample = (event.get('record') or {}).get('switch_evidence')
            if sample and sample.get('tool_call_id'):
                evidence[sample['tool_call_id']] = sample
        elif kind == 'body_call_retargeted':
            changed.add(call)
        elif kind == 'tool_raw_result':
            result = event.get('raw_result') or {}
            if not isinstance(result, dict) or result.get('reason') not in STOPPED or result.get('success'):
                continue
            stops[call] = line
            metrics = result.get('metrics') or {}
            if any(metrics.get(k) for k in ('moved_blocks', 'damage_dealt', 'killed', 'kills')):
                changed.add(call)
        elif kind == 'body_action_started':
            action = KINDS.get(event.get('tool'))
            if not action or not call or not isinstance(event.get('ts'), (int, float)):
                starts.clear()
                continue
            if (event.get('switch_evidence') or {}).get('tool_call_id') == call:
                evidence[call] = event['switch_evidence']
            starts.append((action, call, line, event['ts']))
            sequence = ''.join(start[0] for start in starts)
            if sequence in ('EME', 'MEM') and 0 <= starts[-1][3] - starts[0][3] <= 6:
                triples.append((sequence, list(starts)))

    # A result can arrive after the replacement, even after the third start.
    for sequence, triple in triples:
        ids = [start[1] for start in triple]
        if len(set(ids)) != 3 or not all(i in stops for i in ids[:2]):
            continue
        item = dict(sequence=sequence, starts=[s[2] for s in triple], stops=[stops[i] for i in ids[:2]],
                    seconds=round(triple[2][3] - triple[0][3], 3), tool_call_ids=ids)
        report['warnings'].append(item)
        samples = [evidence.get(i) for i in ids]
        if (not changed.intersection(ids[:2]) and unchanged(samples)
                and all(KINDS.get(s.get('tool')) == action for s, action in zip(samples, sequence))):
            report['failures'].append(dict(item, problems=['unchanged_reversal']))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runs', nargs='+', type=Path)
    status = 0
    for run in parser.parse_args().runs:
        report = check(events(run))
        if report['failures']:
            status = 1
        elif not report['coverage']:
            status = status or 2
            report['inconclusive'] = 'No multi-source melee questions. Replay tests/unit/test_engage_facts.py.'
        print(json.dumps({'run': str(run), **report}))
    return status


if __name__ == '__main__':
    raise SystemExit(main())
