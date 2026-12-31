"""Replay recorded Agent model inputs through the code that builds them, and measure each request.

Usage: python tools/levers/ctx_replay.py CAPTURE.jsonl[.gz] [--chat-route] [--threshold 128000] [--per-request]

CAPTURE is a model-input capture (minebot/app/model_input_capture.py): one request per line, as the
model was handed it. From it the replay recovers the stored conversation (each history item once, in
order), the Skills mounted at each request and each request's live context, then builds every request
again with this checkout's code:

* each wake fact in the history (a HARNESS_FACT line whose payload is JSON) is said again by the code
  that says it (brain/plain_facts.py fact_message, ladder_view.notices_message); a checkout without
  fact_message says it as the JSON its producers wrote;
* each tool result is read through tool_output_seen, as the runner's model-input filter reads it;
* the live context's TASK_ARTIFACT and BACKGROUND_WORK lines are rendered again by the compiler and
  agent_facts; BACKGROUND_WORK's reflex experiences go through BodyLoop.experiences_since with the time
  the request that first carried the newest REFLEX_RESULT was made as the time facts were last heard;
* the history goes through ConversationCompactor.view; each summary it asks for is the run's own, in
  the order the run wrote them, and lands at the first request --summary-s seconds (by the requests'
  recorded times) after the one that asked for it: a summary takes the model a while to write;
* with --chat-route, the Chat Completions route's input filter is applied when this checkout has one.

Per request it prints the total characters (system prompt + tools + input), characters by part, and the
first item that differs from the previous request. The summary gives the mean, the requests whose
prefix up to the previous CURRENT_CONTEXT was repeated, and the share of characters that repeat the
previous request's prefix (what a prefix cache can hit).
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import dataclasses
import gzip
import json
import re
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from minebot.app import chat_usage, ladder_view  # noqa: E402
from minebot.app.agent_facts import background_work_line  # noqa: E402
from minebot.app.context_compaction import SUMMARY_HEADER, ConversationCompactor  # noqa: E402
from minebot.app.prompt_cache import is_current_context_item  # noqa: E402
from minebot.brain import context_compiler  # noqa: E402
from minebot.brain.context import HARNESS_FACT_PREFIX, SKILL_MOUNTED_PREFIX, SKILL_UNMOUNTED_PREFIX  # noqa: E402

from minebot.app.body_loop import BodyLoop  # noqa: E402

try:
    from minebot.brain.plain_facts import fact_message, tool_output_seen  # noqa: E402
except ImportError:
    def fact_message(label: str, payload: object) -> str:
        return f"{label}: " + json.dumps(payload, ensure_ascii=False, sort_keys=True)

    def tool_output_seen(item: dict) -> dict:
        return item

# Characters of a sent request per provider input token, measured on the captured runs (3.62-3.69).
CHARS_PER_TOKEN = 3.65
CC_HEADER = "CURRENT_CONTEXT:\n"
FACT_LINE = re.compile(r"([A-Z][A-Z_]+)( \([^)]*\))?: (.*)\Z", re.S)


def _content(item: dict) -> str:
    content = item.get("content")
    if isinstance(content, list):
        return " ".join(part.get("text", "") for part in content if isinstance(part, dict))
    return content if isinstance(content, str) else ""


def part_of(item: dict) -> str:
    kind = item.get("type")
    if kind == "reasoning":
        return "reasoning"
    if kind in ("function_call", "function_call_output"):
        return "tool_calls"
    if is_current_context_item(item):
        return "current_context"
    text = _content(item)
    if item.get("role") == "assistant":
        return "agent_said"
    if text.startswith(SUMMARY_HEADER):
        return "summary"
    if text.startswith(SKILL_MOUNTED_PREFIX):
        return "skills"
    if HARNESS_FACT_PREFIX in text:
        return "harness_fact"
    return "user_other"


def _dump(item: object) -> str:
    return json.dumps(item, ensure_ascii=False, sort_keys=True, default=str)


def say_again(line: str) -> str:
    """One HARNESS_FACT line said by this checkout's code; a line whose payload is not whole JSON stays."""
    match = FACT_LINE.match(line[len(HARNESS_FACT_PREFIX):])
    if not match:
        return line
    label, _count, rest = match.groups()
    try:
        payload = json.loads(rest)
    except ValueError:
        return line
    if label == "NOTICES" and isinstance(payload, list):
        return HARNESS_FACT_PREFIX + ladder_view.notices_message(list(reversed(payload)))
    return HARNESS_FACT_PREFIX + fact_message(label, payload)


def fact_item(item: dict) -> dict:
    text = item.get("content")
    if not isinstance(text, str) or HARNESS_FACT_PREFIX not in text:
        return item
    lines, out = text.split("\n"), []
    # A fact's JSON never holds a raw newline; a line that does not start a fact continues the one before.
    for line in lines:
        if line.startswith(HARNESS_FACT_PREFIX) or not out:
            out.append(line)
        else:
            out[-1] += "\n" + line
    return {**item, "content": "\n".join(say_again(line) if line.startswith(HARNESS_FACT_PREFIX) else line
                                         for line in out)}


EXPERIENCE_TIME = re.compile(r"^At ([^,]*), ")


def experiences_again(work: dict, heard: float) -> dict:
    texts = work.get("reflex_experiences")
    since = getattr(BodyLoop, "experiences_since", None)
    if not isinstance(texts, list) or since is None:
        return work
    times = []
    for text in texts:
        match = EXPERIENCE_TIME.match(str(text))
        try:
            times.append(datetime.fromisoformat(match.group(1)).timestamp() if match else heard + 1)
        except ValueError:
            times.append(heard + 1)
    kept = since(SimpleNamespace(recent_experiences=list(texts), experience_times=times), heard)
    shown = {key: value for key, value in work.items() if key != "reflex_experiences"}
    return {**shown, "reflex_experiences": kept} if kept else shown


def live_context_again(item: dict, now: float, heard: float) -> dict:
    body = _content(item)[len(CC_HEADER):]
    goal = next((line[len("GOAL: "):] for line in body.split("\n") if line.startswith("GOAL: ")), "")
    fields = {field.name for field in dataclasses.fields(context_compiler.ContextFacts)}
    lines = []
    for line in body.split("\n"):
        try:
            if line.startswith("TASK_ARTIFACT: "):
                values = {"goal_text": goal, "turn": 0, "language": "", "include_goal": bool(goal),
                          "task_artifact": json.loads(line[len("TASK_ARTIFACT: "):]), "now": now}
                facts = context_compiler.ContextFacts(**{k: v for k, v in values.items() if k in fields})
                line = context_compiler._render_task_artifact(facts) or ""
            elif line.startswith("BACKGROUND_WORK: "):
                work = experiences_again(json.loads(line[len("BACKGROUND_WORK: "):]), heard)
                line = background_work_line(work, body) if work else ""
        except ValueError:
            pass
        if line:
            lines.append(line)
    return {**item, "content": CC_HEADER + "\n".join(lines)}


@dataclasses.dataclass
class Request:
    ts: float
    system: str
    tools_chars: int
    history_end: int
    mounted: list[str]
    live: dict | None
    heard: float


def recover(rows: list[dict]) -> tuple[list[dict], list[Request], list[tuple[str, int]], list[str]]:
    """The stored conversation, each request's place in it, the run's summaries in order with the request
    each first appeared in, and the notes restored at the start."""
    raw: list[dict] = []
    seen: dict[str, int] = {}
    requests: list[Request] = []
    summaries: list[tuple[str, int]] = []
    restored: list[str] = []
    tools_chars = 0
    heard = 0.0
    for index, row in enumerate(rows):
        if "tools" in row:
            tools_chars = len(_dump(row["tools"]))
        items = list(row["input"]) if isinstance(row["input"], list) else [{"role": "user", "content": row["input"]}]
        live = items.pop() if items and is_current_context_item(items[-1]) else None
        tops = [i for i, item in enumerate(items) if part_of(item) == "summary"]
        for i in tops:
            text = _content(items[i])[len(SUMMARY_HEADER) + 1:]
            if index == 0:
                restored.append(text)
            elif text not in restored and all(text != known for known, _ in summaries):
                summaries.append((text, index))
        start = tops[-1] + 1 if tops else 0
        while start < len(items) and part_of(items[start]) == "skills" and (tops or start == 0):
            start += 1
        for item in items[start:]:
            key = _dump(item)
            if key not in seen:
                seen[key] = len(raw)
                raw.append(item)
                if "REFLEX_RESULT" in _content(item):
                    heard = float(row.get("ts") or 0)
        mounted: dict[str, str] = {}
        for item in raw:
            text = _content(item)
            if text.startswith(SKILL_MOUNTED_PREFIX):
                mounted[text.split()[1]] = text
            elif text.startswith(SKILL_UNMOUNTED_PREFIX):
                mounted.pop(text[len(SKILL_UNMOUNTED_PREFIX):].split(":")[0].split()[0], None)
        for item in items[:start]:
            text = _content(item)
            if text.startswith(SKILL_MOUNTED_PREFIX):
                mounted.setdefault(text.split()[1], text)
        requests.append(Request(float(row.get("ts") or 0), row.get("system_prompt") or "", tools_chars,
                                len(raw), list(mounted.values()), live, heard))
    return raw, requests, summaries, restored


async def replay(rows: list[dict], *, threshold: int, chat_route: bool, summary_s: float) -> list[dict]:
    raw, requests, summaries, restored = recover(rows)
    said = [tool_output_seen(fact_item(item)) for item in raw]
    queue = collections.deque(summaries)
    last = [summaries[-1][0] if summaries else "(summary)"]
    reached = [asyncio.Event() for _ in range(len(requests) + 1)]
    now = [0]

    asked = [0]

    async def summarize(_previous: str, _transcript: str) -> str:
        asked[0] += 1
        if queue:
            last[0], _landed = queue.popleft()
        else:
            # More compactions than the run wrote summaries: the last one again, told apart.
            last[0] = f"{summaries[-1][0] if summaries else '(summary)'}" + "\n" + f"(replay summary {asked[0]})"
        due = requests[now[0]].ts + summary_s
        await reached[next((index for index in range(now[0] + 1, len(requests))
                            if requests[index].ts >= due), len(requests))].wait()
        return last[0]

    mounted: list[str] = []
    compactor = ConversationCompactor(summarize=summarize, threshold_tokens=threshold,
                                      mounted_skills=lambda: list(mounted))
    if restored:
        with tempfile.TemporaryDirectory() as folder:
            notes = Path(folder) / "notes.json"
            notes.write_text(json.dumps({"summaries": restored}), encoding="utf-8")
            compactor.attach_notes(notes)
    # The route's filter under the name this checkout gives it; a checkout without one sends the input as built.
    route_filter = next((getattr(chat_usage, name) for name in ("without_thinking", "current_turn_thinking")
                         if hasattr(chat_usage, name)), None) if chat_route else None
    out, previous = [], None
    for index, request in enumerate(requests):
        now[0] = index
        reached[index].set()
        for _ in range(3):
            await asyncio.sleep(0)  # a summary due by now lands before this request
        mounted[:] = request.mounted
        live = live_context_again(request.live, request.ts, request.heard) if request.live else None
        static = len(request.system) + request.tools_chars
        view = await compactor.view(said[:request.history_end], static_chars=static,
                                    live_chars=len(_content(live)) if live else 0)
        sent = [*view, live] if live else list(view)
        if route_filter is not None:
            sent = route_filter(sent)
        keys = [_dump(item) for item in sent]
        parts = collections.Counter({"system": len(request.system), "tools": request.tools_chars})
        for item, key in zip(sent, keys):
            parts[part_of(item)] += len(key)
        total = sum(parts.values())
        compactor.note_usage(int(total / CHARS_PER_TOKEN))
        heads = tuple(_content(item) for item in sent if part_of(item) == "summary")
        row = {"total": total, "parts": dict(parts), "items": len(sent), "summaries": heads}
        if previous is not None:
            same = 0
            for ours, theirs in zip(keys, previous["keys"]):
                if ours != theirs:
                    break
                same += 1
            static_same = request.system == previous["system"] and request.tools_chars == previous["tools"]
            row["first_difference"] = same
            row["previous_items"] = len(previous["keys"])
            # The previous request ends with its CURRENT_CONTEXT, replaced every time.
            row["prefix_kept"] = static_same and same >= len(previous["keys"]) - (1 if previous["live"] else 0)
            row["compaction"] = heads != previous["row"]["summaries"]
            row["was"] = part_of(previous["sent"][same]) if same < len(previous["sent"]) else "-"
            row["now"] = part_of(sent[same]) if same < len(sent) else "-"
            row["repeated_chars"] = (static if static_same else 0) + sum(len(key) for key in keys[:same])
        previous = {"keys": keys, "sent": sent, "system": request.system, "tools": request.tools_chars,
                    "live": live is not None, "row": row}
        out.append(row)
    reached[-1].set()
    await compactor.settle()
    return out


def report(rows: list[dict], *, per_request: bool) -> str:
    lines = []
    if per_request:
        lines.append("req   total  reasoning   facts  live_ctx  skills  first_diff  was->now  kept  compaction")
        for index, row in enumerate(rows):
            parts = row["parts"]
            lines.append(
                f"{index:4d} {row['total']:7d} {parts.get('reasoning', 0):9d} {parts.get('harness_fact', 0):7d} "
                f"{parts.get('current_context', 0):8d} {parts.get('skills', 0):7d} "
                f"{row.get('first_difference', '-'):>5}/{row.get('previous_items', '-'):<5} "
                f"{row.get('was', '-')}->{row.get('now', '-')} {row.get('prefix_kept', '-')!s:5} "
                f"{row.get('compaction', '-')}")
    count = len(rows)
    total = sum(row["total"] for row in rows)
    parts = collections.Counter()
    for row in rows:
        parts.update(row["parts"])
    later = rows[1:]
    between = [row for row in later if not row["compaction"]]
    kept = [row for row in between if row["prefix_kept"]]
    repeated = sum(row["repeated_chars"] for row in later)
    lines.append(f"requests {count}  mean chars {total / max(count, 1):.0f}  compactions "
                 f"{sum(1 for row in later if row['compaction'])}")
    lines.append(f"prefix up to the previous CURRENT_CONTEXT repeated: {len(kept)}/{len(between)} requests "
                 "between compactions")
    share = repeated / max(sum(row["total"] for row in later), 1)
    lines.append(f"chars repeating the previous request's prefix: {share:.3f}")
    for name, chars in parts.most_common():
        lines.append(f"  {name:16s} {chars / max(count, 1):9.0f}  {100 * chars / max(total, 1):5.1f}%")
    broken = collections.Counter(f"{row['was']}->{row['now']}" for row in between if not row["prefix_kept"])
    if broken:
        lines.append("prefix broken between compactions at: " + ", ".join(f"{k} x{v}" for k, v in broken.most_common()))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("capture")
    parser.add_argument("--chat-route", action="store_true", help="apply the Chat Completions route's input filter")
    parser.add_argument("--threshold", type=int, default=128_000)
    parser.add_argument("--summary-s", type=float, default=60.0, help="how long a summary takes to write")
    parser.add_argument("--per-request", action="store_true")
    args = parser.parse_args(argv)
    opener = gzip.open if args.capture.endswith(".gz") else open
    with opener(args.capture, "rt", encoding="utf-8") as handle:
        rows = [json.loads(line) for line in handle if line.strip()]
    result = asyncio.run(replay(rows, threshold=args.threshold, chat_route=args.chat_route,
                                summary_s=args.summary_s))
    print(report(result, per_request=args.per_request))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
