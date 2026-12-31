"""Stream bucket receipts with physical line numbers. Run: python -m tools.levers.bucket_invariants RUN ..."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from minebot.body.use import bucket_exchange, bucket_intent, bucket_rejection
from tools.levers import run_files
from tools.levers.idle import event_name


def rows(path):
    with run_files.open_text(run_files.trace(path)) as stream:
        for line, text in enumerate(stream, 1):
            event = event_name(text)
            if event == 'bucket_probe' or (event == 'tool_raw_result' and 'use_on_block' in text):
                yield line, json.loads(text)


def check(events):
    warnings, failures = [], []
    probes = {}
    previous = None
    attempts = missing = samples = 0
    for line, row in events:
        call = row.get('tool_call_id')
        if row.get('event') == 'bucket_probe':
            samples += 1
            if call:
                probes[call] = row
            before = row.get('pre_use') or row
            denied = row.get('candidate') is False or bucket_rejection(before, row.get('requested'))
            if denied and (row.get('use_sent') or row.get('clicked')):
                failures.append(dict(code='negative_use', line=line))
            if row.get('clicked') and (row.get('first_hit') != row.get('target')
                                       or bucket_rejection(row, row.get('requested'))):
                failures.append(dict(code='invalid_click', line=line))
            if row.get('reason') == 'completed' and not bucket_exchange(
                    row.get('requested', ''), row.get('watched_item_deltas') or {}):
                failures.append(dict(code='false_completion', line=line))
            continue
        if row.get('event') != 'tool_raw_result' or row.get('tool') != 'use_on_block':
            continue
        args = row.get('arguments') or {}
        fluid = bucket_intent(args.get('item'), args.get('required_watched_item_deltas'))
        if not fluid:
            continue
        attempts += 1
        result = row.get('raw_result') or {}
        metrics = result.get('metrics') or {}
        probe = probes.pop(call, None) or metrics.get('bucket_probe') or {}
        use = (metrics.get('use') or {}).get('metrics') or {}
        if probe.get('candidate') is False and 'use' in metrics and not probe.get('use_sent'):
            failures.append(dict(code='negative_use', line=line))
        if (result.get('success') or result.get('reason') == 'completed') and not bucket_exchange(
                fluid, metrics.get('watched_item_deltas') or {}):
            failures.append(dict(code='false_completion', line=line))

        # Only consecutive explicit pickup receipts count. Historical clients
        # have no ray; their use terminal carries the actual feet and dimension.
        dimension = probe.get('dimension') or use.get('dimension')
        stand = probe.get('stand') or use.get('position')
        target = probe.get('target') or args.get('pos')
        before = metrics.get('target_before')
        missed = result.get('reason') == 'item_change_missing'
        missing += int(missed)
        if not (missed and dimension and stand and target and before):
            previous = None
            continue
        key = dict(dimension=dimension, target=target, stand=stand, before=before, requested=fluid)
        if previous and previous[1] == key:
            warnings.append(dict(code='repeat_item_change_missing', first=previous[0], line=line, **key))
        previous = line, key
    return dict(attempts=attempts, missing=missing, probes=samples, warnings=warnings, failures=failures)


if __name__ == '__main__':
    failed = False
    for path in sys.argv[1:]:
        report = check(rows(Path(path)))
        failed |= bool(report['failures'])
        print(json.dumps({'run': path, **report}, ensure_ascii=False))
    sys.exit(int(failed))
