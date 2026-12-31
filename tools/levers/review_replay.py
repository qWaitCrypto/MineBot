"""Replay selected historical Agent turns with a trailing whole-situation review.

This is an offline experiment: it reuses ctx_replay's captured-request recovery,
keeps the captured prefix intact, and appends only a review question plus a
fact ledger before calling the configured primary model.
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import gzip
import json
import math
import re
import time
from pathlib import Path
from typing import Any

from tools.levers import ctx_replay
from agents.tool import FunctionTool
from minebot.app.config import provider_registry_from_env
from minebot.app.review_trigger import ReviewHistory, review_prompt
from minebot.contract.sleep import sleep_window




def _event_rows(path: Path):
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8", errors="replace") as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                yield row


def _minute(ts: float, start: float) -> float:
    return (ts - start) / 60.0


def _writes_from_calls(events: list[dict[str, Any]]) -> bool:
    """Traces older than the life_project_written event say project writes only as tool calls."""
    return not any(e.get("event") == "life_project_written" for e in events)


# Not in a trace's body_state, so a replayed ledger cannot say them; the live one does.
NOT_IN_TRACE = ["known_places", "inventory.slots_used", "uses_left", "worn"]


def build_ledger(trace: Path, target: float) -> tuple[dict[str, Any], dict[str, Any]]:
    """The ledger and the prompt's opening detail at target minutes, from the same ReviewHistory as the live run."""
    events = [e for e in _event_rows(trace) if isinstance(e.get("ts"), (int, float))]
    if not events:
        return {"minute": target, "evidence": "no trace events"}, {}
    history = ReviewHistory(project_writes_from_tool_calls=_writes_from_calls(events))
    start = float(events[0]["ts"])
    now = start + target * 60
    state: dict[str, Any] = {}
    for event in events:
        if float(event["ts"]) > now:
            break
        history.observe(event)
        if event.get("event") == "body_state" and isinstance(event.get("inventory_counts"), dict):
            state = event
    ledger = history.ledger(now, view=state, projects=None, places={})
    ledger["minute"] = target
    ledger["position"] = state.get("pos") or state.get("position")
    ledger["not_in_trace"] = NOT_IN_TRACE
    detail = dict(history._stall(now) or {})
    detail["moment"] = "program_wait" if any(now - s >= 20 for s in history.waits.values()) else None
    return ledger, detail


def pick_requests(capture: Path, targets: list[float], trace: Path) -> list[dict[str, Any]]:
    opener = gzip.open if str(capture).endswith(".gz") else open
    rows: list[dict[str, Any]] = []
    with opener(capture, "rt", encoding="utf-8", errors="replace") as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                rows.append(row)
    if not rows:
        raise RuntimeError("capture contains no requests")
    start = min(float(r.get("ts", 0)) for r in rows)
    chosen = []
    tools = None
    for row in rows:
        if row.get("tools") is not None:
            tools = row["tools"]
        minute = (float(row.get("ts", 0)) - start) / 60.0
        for target in targets:
            if minute <= target:
                chosen.append({"target": target, "request_minute": minute, "row": row, "tools": row.get("tools") or tools})
    # The loop above appends each target repeatedly. Keep the latest request before each target.
    result = []
    for target in targets:
        candidates = [x for x in chosen if x["target"] == target]
        if candidates:
            result.append(candidates[-1])
    return result


def _chat_tools(raw: Any) -> list[Any]:
    if not isinstance(raw, list):
        return []
    result = []
    async def invoke(_context, _arguments):
        return "offline replay tool call; no body is attached"
    for tool in raw:
        if not isinstance(tool, dict):
            continue
        function = tool.get("function") if isinstance(tool.get("function"), dict) else tool
        name = function.get("name")
        if not name:
            continue
        result.append(FunctionTool(name=name, description=str(function.get("description") or ""),
                                   params_json_schema=function.get("parameters") or {"type": "object", "properties": {}},
                                   on_invoke_tool=invoke, strict_json_schema=False))
    return result


def _text(response: Any) -> str:
    out: list[str] = []
    for item in getattr(response, "output", None) or []:
        for part in getattr(item, "content", None) or []:
            value = getattr(part, "text", None)
            if isinstance(value, str):
                out.append(value)
    return "\n".join(out)


def _calls(response: Any) -> list[dict[str, Any]]:
    result = []
    for item in getattr(response, "output", None) or []:
        name = getattr(item, "name", None)
        args = getattr(item, "arguments", None)
        if name:
            result.append({"name": name, "arguments": args})
    for choice in getattr(response, "choices", None) or []:
        message = getattr(choice, "message", None)
        for call in getattr(message, "tool_calls", None) or []:
            fn = getattr(call, "function", None)
            name = getattr(fn, "name", None)
            args = getattr(fn, "arguments", None)
            if name:
                result.append({"name": name, "arguments": args})
    return result


async def run(args: argparse.Namespace) -> None:
    requests = pick_requests(Path(args.capture), args.minutes, Path(args.trace))
    registry = provider_registry_from_env()
    model = registry.resolve(registry.default)
    settings = registry.model_settings_for(registry.default)
    from agents.models.interface import ModelTracing
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    with open(args.output, "a", encoding="utf-8") as out:
        for request in requests:
            ledger, detail = build_ledger(Path(args.trace), request["target"])
            original = request["row"]
            original_input = list(original.get("input") or [])
            prompt = review_prompt(detail, ledger)
            sent = [*original_input, {"role": "user", "content": prompt}]
            for sample in range(args.samples):
                # Captures may contain hosted-tool definitions from a Responses route;
                # the configured replay provider can be Chat Completions, which rejects
                # those definitions. The review experiment needs only the text answer.
                response = await model.get_response(original.get("system_prompt") or "", sent, settings,
                                                    _chat_tools(request.get("tools")), None, [], ModelTracing.DISABLED,
                                                    previous_response_id=None, conversation_id=None, prompt=None)
                out.write(json.dumps({"minute": request["target"], "request_minute": request["request_minute"],
                                      "sample": sample, "ledger": ledger, "text": _text(response),
                                      "tool_calls": _calls(response)}, ensure_ascii=False) + "\n")
                out.flush()
    await registry.aclose()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("capture", nargs="?")
    parser.add_argument("trace", nargs="?")
    parser.add_argument("output", nargs="?")
    parser.add_argument("--minutes", nargs="+", type=float, default=[400, 458, 465, 30, 265])
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument("--triggers", help="trace-only mode; emit due reviews every five seconds")
    args = parser.parse_args()
    if args.triggers:
        emit_triggers(Path(args.triggers))
    else:
        asyncio.run(run(args))


def emit_triggers(trace: Path) -> None:
    """Feed the whole trace to ReviewHistory, ask due every five seconds, and count each hit as a review."""
    timed = [r for r in _event_rows(trace) if isinstance(r.get("ts"), (int, float))]
    if not timed:
        return
    history = ReviewHistory(project_writes_from_tool_calls=_writes_from_calls(timed))
    start = float(timed[0]["ts"])
    agent_waiting = False
    index = 0
    print("minute\ttrigger\tmoment\tdetail\tledger_chars\thealth\tfood\tprotection_or_encounter")
    for ts in range(int(start), int(timed[-1]["ts"]) + 1, 5):
        while index < len(timed) and float(timed[index]["ts"]) <= ts:
            event = timed[index]
            index += 1
            history.observe(event)
            if event.get("event") == "agent_end":
                agent_waiting = True
            elif event.get("event") == "agent_start":
                agent_waiting = False
        state = history.states[-1] if history.states else {}
        window = sleep_window(state)
        trigger = history.due(ts, sleep_window_open=bool(window.get("open") or window.get("sleeping")),
                              agent_waiting=agent_waiting)
        if trigger:
            detail = dict(history.due_detail)
            ledger = history.ledger(ts, view=state, projects=None, places={})
            said = {k: v for k, v in detail.items() if k not in ("cause", "moment")}
            print(f"{(ts - start) / 60:.2f}\t{trigger}\t{detail.get('moment')}\t{json.dumps(said, ensure_ascii=False)}\t"
                  f"{len(json.dumps(ledger, ensure_ascii=False))}\t{state.get('health')}\t{state.get('food')}\t"
                  f"{bool(history.protection or history.encounters)}")
            history.mark_review_started(ts)


if __name__ == "__main__":
    main()
