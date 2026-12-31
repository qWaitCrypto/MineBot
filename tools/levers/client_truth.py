"""Client activity from progress samples. Stillness alone does not mean idle:
crafting and smelting need not move the client (see waterfall.STATIONARY).
"""
from collections import Counter
from math import dist

from tools.levers import waterfall


def measure(rows):
    kinds = Counter()
    total = action = moved = either = samples = 0
    prev = None
    for row in rows:
        if row["event"] != "body_progress":
            continue
        if prev is not None:
            dt = max(0, min(row["ts"] - prev["ts"], 5))
            active = bool(prev.get("action_id") or prev.get("any_process_active"))
            a, b = prev.get("pos"), row.get("pos")
            motion = bool(a and b and dist(a, b) > 0.3)
            total += dt
            action += dt * active
            moved += dt * motion
            either += dt * (active or motion)
            if active:
                kinds[prev.get("action_kind") or "process"] += dt
            samples += 1
        prev = row

    def share(seconds):
        return round(100 * seconds / (total or 1), 1)

    return dict(samples=samples, minutes=round(total / 60, 1), client_action_pct=share(action),
                moved_pct=share(moved), action_or_moved_pct=share(either),
                keys_example=sorted(set(prev) - {"_line"})[:60] if prev else None,
                action_kinds_min={k: round(v / 60, 1) for k, v in kinds.most_common(12)})


if __name__ == "__main__":
    waterfall.cli(measure, __doc__)
