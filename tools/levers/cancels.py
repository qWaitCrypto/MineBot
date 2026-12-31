"""Attribute cancelled call time to nearby stops. Reused IDs are paired in start order.

Prefer a supervision stop for that call over a coincident controller change.
This five-second lookback is attribution by proximity, not proof of causation.
"""
from collections import Counter

from tools.levers import waterfall


def measure(rows):
    stops = []
    for row in rows:
        name, ts = row["event"], row["ts"]
        if name == "call_supervision_stop_requested":
            stops.append((ts, row.get("tool_call_id"), "supervision:" + str(row.get("reason"))))
        elif name == "execution_cancel_started":
            stops.append((ts, None, "cancel:" + str(row.get("reason"))))
        elif name == "body_control" and row.get("op") == "claim":
            stops.append((ts, None, "claim:{}:{}".format(row.get("holder"), row.get("cause"))))
        elif name == "body_taken_by_agent":
            stops.append((ts, None, "taken_by_agent"))
        elif name == "body_program_finished" and "replaced" in str(row.get("end_reason")):
            stops.append((ts, None, "program_replaced"))

    duration, count, tools, counts = Counter(), Counter(), Counter(), Counter()
    for call in waterfall.pair_calls(rows):
        if not call.finished or not any(s in str(call.reason) for s in ("cancel", "stopped")):
            continue
        cause = None
        for ts, cid, why in reversed(stops):
            if ts > call.end + 0.05:
                continue
            if ts < max(call.start, call.end - 5):
                break
            if cid == call.cid:
                cause = why
                break
            if cid is None and cause is None:
                cause = why
        cause = cause or "unknown"
        duration[cause] += call.end - call.start
        count[cause] += 1
        tools[cause, call.tool] += call.end - call.start
        counts[cause, call.tool] += 1
    return dict(cancelled_call_min=round(sum(duration.values()) / 60, 1),
                by_cause=[(k, count[k], round(v / 60, 1)) for k, v in duration.most_common(12)],
                by_cause_tool=[(k, counts[k], round(v / 60, 2)) for k, v in tools.most_common(15)])


if __name__ == "__main__":
    waterfall.cli(measure, __doc__)
