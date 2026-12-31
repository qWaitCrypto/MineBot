#!/usr/bin/env python3
"""Audit Body mutation entry points and classify recorded handoff intervals.

Usage:
  python tools/body_ownership_audit.py --root minebot
  python tools/body_ownership_audit.py --trace path/to/trace.jsonl
"""

from __future__ import annotations

import argparse
import ast
import json
from collections import Counter
from pathlib import Path

ENTRY_TERMS = (
    "run_tool", "cancel_active_execution", "reflex_action", "_handoff",
    "move_away", "engage_entity", "engageEntity", "interrupt", "claim",
)


def source_entries(root: Path) -> list[dict[str, object]]:
    rows = []
    for path in sorted(root.rglob("*.py")):
        try:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source)
        except (OSError, SyntaxError):
            continue
        lines = source.splitlines(keepends=True)
        functions = [n for n in ast.walk(tree)
                     if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            parts = lines[node.lineno - 1:node.end_lineno]
            parts[-1] = parts[-1].encode()[:node.end_col_offset].decode()
            parts[0] = parts[0].encode()[node.col_offset:].decode()
            text = "".join(parts)
            hits = [term for term in ENTRY_TERMS if term in text]
            if not hits:
                continue
            owner = next((fn for fn in functions if fn.lineno <= node.lineno <= getattr(fn, "end_lineno", fn.lineno)), None)
            rows.append({"file": str(path), "line": node.lineno,
                         "function": owner.name if owner else "<module>",
                         "call": text.strip().replace("\n", " ")[:240],
                         "signals": sorted(set(hits))})
    return rows


def trace_summary(path: Path) -> dict[str, object]:
    counts: Counter[str] = Counter()
    classifications: Counter[str] = Counter()
    transfers = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        event = str(row.get("event") or "")
        if event in {"body_handoff_settled", "body_arbitration_admitted", "body_arbitration_transfer", "body_arbitration_settled"}:
            counts[event] += 1
            classification = str(row.get("classification") or "unmeasured")
            classifications[classification] += 1
            transfers.append({"event": event, "transfer_id": row.get("transfer_id"),
                              "old_owner": row.get("old_holder", row.get("old_owner")), "new_owner": row.get("new_holder", row.get("new_owner")),
                              "stop_confirmed": row.get("stop_confirmed"),
                              "intervals_ms": row.get("intervals_ms"),
                              "classification": classification,
                              "continuation": row.get("continuation"),
                              "resume_result": row.get("resume_result")})
    return {"events": dict(counts), "classifications": dict(classifications), "transfers": transfers}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("minebot"))
    parser.add_argument("--trace", type=Path)
    args = parser.parse_args()
    result: dict[str, object] = {"mutation_entry_points": source_entries(args.root)}
    if args.trace:
        result["trace"] = trace_summary(args.trace)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
