"""Air loss to protective claim, reflex action or Agent wake.

Slim samples lack reliable health: measure oxygen only, not damage. As in
ROUND1, the first response is a proxy and need not be caused by air loss.
"""
from bisect import bisect_left

from tools.levers import waterfall


def measure(rows):
    onsets, responses = [], []
    previous = None
    for row in rows:
        name, ts = row["event"], row["ts"]
        if name == "body_progress" and row.get("oxygen") is not None:
            oxygen = row["oxygen"]
            if previous is not None and previous >= 300 > oxygen and (not onsets or ts - onsets[-1] > 10):
                onsets.append(ts)
            previous = oxygen
        elif (name == "body_control" and row.get("op") == "claim" and waterfall.protection(row)
              or name == "body_action_started" and str(row.get("tool_call_id")).startswith("reflex-")
              or name == "agent_wake"):
            responses.append(ts)
    responses.sort()
    delays = []
    for ts in onsets:
        i = bisect_left(responses, ts)
        if i < len(responses) and responses[i] - ts < 15:
            delays.append(responses[i] - ts)
    summary = waterfall.pct(delays)
    if summary:
        summary.pop("sum_min")
    missed = len(onsets) - len(delays)
    return dict(onsets={"air": len(onsets)} if onsets else {}, responded={"air": summary} if summary else {},
                no_response_15s={"air": missed} if missed else {})


if __name__ == "__main__":
    waterfall.cli(measure, __doc__)
