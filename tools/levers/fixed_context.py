"""Replay recorded Agent requests through the code that builds their fixed part.

A capture (minebot/app/model_input_capture.py, one JSON line per Agent
request) holds the system prompt, the input items and the tools of every
request of a run.  This lever keeps each recorded input as it was and puts
in front of it the system prompt and tools this checkout builds, so two
commits can be compared on the same requests:

    python -m tools.levers.fixed_context CAP.jsonl[.gz] [...]          per request + summary
    python -m tools.levers.fixed_context --recorded CAP ...             the fixed part as recorded
    python -m tools.levers.fixed_context --validate CAP ...             recorded calls vs the schemas built here

Per request it prints total chars, chars by part and the first item that
differs from the previous request (prefix stability).  --validate checks
every recorded function_call against the tool schemas this checkout sends;
it exits 1 when a call the recorded schema accepted is refused now, or when
a tool's schema differs from the recorded one in more than its descriptions.
"""
from __future__ import annotations

import argparse
import collections
import gzip
import json
import re
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator
from unittest.mock import Mock

CC = "CURRENT_CONTEXT"


def build_fixed(language: str = "English") -> tuple[str, list[dict[str, Any]]]:
    """The system prompt and tools a live run of this checkout sends, built as the live session builds them."""
    from minebot.app.life_profile import LifeStore
    from minebot.app.memory import MemoryWorkspace
    from minebot.app.model_input_capture import _tools
    from minebot.app.observation_artifacts import PersistentToolObservationArchive
    from minebot.app.phase1_runtime import Phase1RuntimeConfig, build_phase1_agent_runtime
    from minebot.app.runtime_state import RuntimeScope, RuntimeStateStore
    from minebot.app.skills import SkillCatalog, SkillWorkspace
    from minebot.app.tasks import TaskWorkspace
    from minebot.app.wiki import WikiKnowledge
    from minebot.app.conversation import PersistentWindowedConversationSession

    tmp = Path(tempfile.mkdtemp(prefix="fixed-context-"))
    db = tmp / "state.db"
    store = RuntimeStateStore(str(db))
    scope = RuntimeScope("server", "world", "Bot1")
    store.register_scope(scope)
    tasks = TaskWorkspace(store, scope)
    body = Mock()
    body.bot_name = "Bot1"
    parts = build_phase1_agent_runtime(
        body=body, goal_text="live", model_provider=None, language=language,
        config=Phase1RuntimeConfig(
            body_provider="real_client",
            conversation_session=PersistentWindowedConversationSession(
                scope.conversation_session_id, str(db), archive_store=store, scope=scope),
            task_workspace=tasks,
            observation_archive=PersistentToolObservationArchive(store, scope),
            memory_workspace=MemoryWorkspace(store, scope),
            life_store=LifeStore(tmp / "life", scope),
            skill_workspace=SkillWorkspace(store, scope, SkillCatalog(), task_workspace=tasks),
            wiki_knowledge=WikiKnowledge(store),
        ))
    runtime = parts.runtime
    ctx = SimpleNamespace(context=SimpleNamespace(agent_context=parts.context))
    return runtime._instructions(ctx, runtime.agent), _tools(runtime.agent)


def language_of(system_prompt: str) -> str:
    """The speaking language a recorded system prompt names, so the rebuilt prompt names the same."""
    found = re.search(r"Use (\S+) for visible companion speech", system_prompt)
    return found.group(1) if found else "English"


def read_capture(path: str) -> Iterator[dict[str, Any]]:
    opener = gzip.open if path.endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


def _text(item: dict[str, Any]) -> str:
    content = item.get("content")
    if isinstance(content, list):
        return " ".join(part.get("text", "") for part in content if isinstance(part, dict))
    return content if isinstance(content, str) else ""


def item_kind(item: dict[str, Any]) -> str:
    kind = item.get("type")
    if kind in ("reasoning", "function_call", "function_call_output"):
        return kind
    if item.get("role") == "assistant":
        return "assistant_text"
    head = re.match(r"([A-Z_]{4,})", _text(item))
    return "user:" + (head.group(1) if head else "free")


def tools_text(tools: list[dict[str, Any]]) -> str:
    return json.dumps(tools, ensure_ascii=False)


def replay(paths: list[str], recorded: bool, out=sys.stdout) -> dict[str, Any]:
    built: dict[str, tuple[str, list[dict[str, Any]]]] = {}
    summary: dict[str, Any] = {}
    for path in paths:
        prev: list[tuple[str, str]] | None = None
        totals: collections.Counter[str] = collections.Counter()
        first_diff: collections.Counter[str] = collections.Counter()
        tools: list[dict[str, Any]] = []
        n = 0
        print(f"# {path}  ({'recorded' if recorded else 'built here'} fixed part)", file=out)
        print("req\ttotal\tsystem\ttools\tinput\tfirst_diff", file=out)
        for row in read_capture(path):
            if "tools" in row:
                tools = row["tools"]
            system, tool_list = row.get("system_prompt") or "", tools
            if not recorded:
                language = language_of(system)
                if language not in built:
                    built[language] = build_fixed(language)
                system, tool_list = built[language]
            items = row["input"] if isinstance(row.get("input"), list) else []
            seq = [("system", system), ("tools", tools_text(tool_list))]
            seq += [(item_kind(it), json.dumps(it, ensure_ascii=False, sort_keys=True)) for it in items]
            chars: collections.Counter[str] = collections.Counter()
            for kind, text in seq:
                chars[kind] += len(text)
            total = sum(chars.values())
            if prev is None:
                diff = "first"
            else:
                j = 0
                while j < min(len(prev), len(seq)) and prev[j] == seq[j]:
                    j += 1
                if j == len(seq) == len(prev):
                    diff = "none"
                elif j == len(prev):
                    diff = "appended"
                else:
                    diff = (seq[j][0] if j < len(seq) else "end") + " <- " + prev[j][0]
            first_diff[diff] += 1
            totals.update(chars)
            totals["total"] += total
            n += 1
            print(f"{n}\t{total}\t{chars['system']}\t{chars['tools']}\t{total - chars['system'] - chars['tools']}\t{diff}", file=out)
            prev = seq
        avg = {k: round(v / max(n, 1)) for k, v in totals.most_common()}
        summary[path] = {"requests": n, "avg_chars": avg, "first_diff": dict(first_diff.most_common())}
        print(f"## {path} requests={n}", file=out)
        print("avg chars by part: " + json.dumps(avg), file=out)
        print("first differing item (count): " + json.dumps(dict(first_diff.most_common())), file=out)
    return summary


def _strip_descriptions(schema: Any) -> Any:
    if isinstance(schema, dict):
        return {k: _strip_descriptions(v) for k, v in schema.items()
                if not (k == "description" and isinstance(v, str))}
    if isinstance(schema, list):
        return [_strip_descriptions(v) for v in schema]
    return schema


def validate(paths: list[str], out=sys.stdout) -> int:
    from jsonschema import Draft202012Validator

    _, new_tools = build_fixed()  # the schemas do not depend on the language
    new = {t["name"]: t for t in new_tools}
    bad = 0
    old: dict[str, dict[str, Any]] = {}
    for path in paths:
        counts: collections.Counter[str] = collections.Counter()
        seen: set[str] = set()
        for row in read_capture(path):
            if "tools" in row:
                old = {t["name"]: t for t in row["tools"]}
                for name, tool in old.items():
                    if name not in new:
                        print(f"MISSING tool {name}", file=out)
                        bad += 1
                    elif _strip_descriptions(tool["parameters"]) != _strip_descriptions(new[name]["parameters"]):
                        print(f"SCHEMA differs beyond descriptions: {name}", file=out)
                        bad += 1
            for item in row.get("input") or []:
                if not isinstance(item, dict) or item.get("type") != "function_call":
                    continue
                key = item.get("call_id") or item.get("id")
                if key in seen:
                    continue
                seen.add(key)
                name = item.get("name")
                if name not in old:
                    counts["not_a_listed_tool"] += 1
                    continue
                try:
                    args = json.loads(item.get("arguments") or "{}")
                except ValueError:
                    counts["unparseable_arguments"] += 1
                    continue
                was_ok = Draft202012Validator(old[name]["parameters"]).is_valid(args)
                now_ok = name in new and Draft202012Validator(new[name]["parameters"]).is_valid(args)
                counts[f"recorded={'ok' if was_ok else 'refused'} now={'ok' if now_ok else 'refused'}"] += 1
                if was_ok and not now_ok:
                    bad += 1
                    print(f"REFUSED NOW {name} {item.get('arguments')[:200]}", file=out)
        print(f"{path} distinct calls: {json.dumps(dict(counts.most_common()))}", file=out)
    print(f"validate bad={bad}", file=out)
    return 1 if bad else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("captures", nargs="+")
    parser.add_argument("--recorded", action="store_true", help="use the recorded system prompt and tools")
    parser.add_argument("--validate", action="store_true", help="check recorded calls against the schemas built here")
    parser.add_argument("--summary", action="store_true", help="print only the summary lines")
    args = parser.parse_args(argv)
    if args.validate:
        return validate(args.captures)
    if args.summary:
        import io
        buffer = io.StringIO()
        replay(args.captures, args.recorded, out=buffer)
        print("\n".join(line for line in buffer.getvalue().splitlines() if line.startswith(("#", "avg", "first"))))
        return 0
    replay(args.captures, args.recorded)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
