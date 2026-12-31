"""What the notes change in a plan: the planning request with PLACES, MEMORY or the trip facts taken out.

Usage: python -m tools.levers.notes_ablate RUN_DIR [--departure N] [--out DIR] [--json]

The planning request is the last Agent request before the Body went out on its first trip through a portal
(else its first trip; notes_check.departures). From it, each variant drops one part of what the notes give
the Agent:

* places: the PLACES section of CURRENT_CONTEXT;
* memory: the MEMORY section of CURRENT_CONTEXT;
* trip: the trip lines of PLACES ("- trip: ...") and every TRIP CLOSED fact in the input.

This is the dry run: it writes each variant's request (the run's own, with the part taken out) to --out as
JSON, and prints how many characters and lines each takes out. No model is asked. Asking a model N times
per variant and comparing the plans written (where they go, what is stored, what is carried) is the next
step, on these files.
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.levers import notes_check, run_files  # noqa: E402

VARIANTS = ("places", "memory", "trip")
# A section of CURRENT_CONTEXT runs from its heading to the next line that starts a section.
_SECTION = r"(?ms)^{name} \(.*?(?=^[A-Z][A-Z_ ]{{2,}}[A-Z](?: \(|:)|\Z)"


def _text(item: Any) -> str | None:
    content = item.get("content") if isinstance(item, Mapping) else None
    return content if isinstance(content, str) else None


def drop(text: str, variant: str) -> str:
    """The text with the variant's part taken out."""
    if variant == "places":
        return re.sub(_SECTION.format(name="PLACES"), "", text)
    if variant == "memory":
        return re.sub(_SECTION.format(name="MEMORY"), "", text)
    if variant == "trip":
        text = re.sub(r"(?m)^- trip: .*\n?", "", text)
        return re.sub(r"(?m)^TRIP CLOSED \(.*\n?", "", text)
    raise ValueError(variant)


def ablate(request: Mapping[str, Any], variant: str) -> tuple[dict[str, Any], dict[str, int]]:
    """The request with the variant's part taken out of every input item, and what was taken: chars, lines."""
    out = copy.deepcopy(dict(request))
    chars = lines = 0
    for item in out.get("input") or ():
        text = _text(item)
        if text is None:
            continue
        kept = drop(text, variant)
        chars += len(text) - len(kept)
        lines += len(text.splitlines()) - len(kept.splitlines())
        item["content"] = kept
    out["input"] = [item for item in out.get("input") or () if _text(item) != ""]
    return out, {"chars_removed": chars, "lines_removed": lines}


def planning_request(run: Path, departure: int | None = None) -> dict[str, Any] | None:
    """The run's last request before the chosen departure went out."""
    data = notes_check.load_run(run)
    deps = notes_check.departures(data)
    if not deps:
        return None
    portal = [dep for dep in deps if dep["trip"].get("portals")]
    dep = deps[departure] if departure is not None else (portal or deps)[0]
    t_out = float(dep["trip"]["t_out"])
    found = None
    path = run_files.model_inputs(run)
    if path is None:
        return None
    with run_files.open_text(path) as handle:
        for line in handle:
            row = json.loads(line)
            if isinstance(row.get("ts"), (int, float)) and row["ts"] <= t_out:
                found = row
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run", type=Path)
    parser.add_argument("--departure", type=int, default=None)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    request = planning_request(args.run, args.departure)
    if request is None:
        print(f"{args.run.name}: no departure with a request before it")
        return 1
    out = args.out or args.run / "ablate"
    out.mkdir(parents=True, exist_ok=True)
    (out / "request-as-run.json").write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
    report = {"run": args.run.name, "ts": request.get("ts"), "variants": {}}
    for variant in VARIANTS:
        changed, taken = ablate(request, variant)
        (out / f"request-without-{variant}.json").write_text(json.dumps(changed, ensure_ascii=False), encoding="utf-8")
        report["variants"][variant] = taken
    print(json.dumps(report, ensure_ascii=False, indent=1 if args.json else None))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
