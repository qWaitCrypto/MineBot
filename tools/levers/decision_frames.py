"""Replay recorded model inputs through this checkout and count what each request carries.

Usage (from the repository root, with the checkout's own Python):
    python tools/levers/decision_frames.py --cap cap-N.jsonl.gz --use use-N.jsonl.gz [--rows out.tsv]
    python tools/levers/decision_frames.py --use use-N.jsonl.gz --subq out.jsonl --key ~/key --sample 300

Agent part (--cap, rows of minebot/app/model_input_capture.py): each request passes through
chat_usage.without_thinking, what the chat route sends; printed per request are its characters by part
and the first item that differs from the request before it (where the provider's prefix cache stops).

Decision part (--use, the decision_request events of a run's trace): each recorded payload, then the same
payload as this checkout would word it, then both streams through this checkout's DecisionClient (recorded
answers, the recorded clock) to count the requests it would really send. The records hold the words, not
the facts they were written from, so the checkout's wording rules are applied to the words where it has them:
  - threats: creatures _bears_on_step does not tie to the step join the count (when the checkout has it);
  - finished_call: an ending of a call that cannot act on the Body is not said (when CallSupervisor takes
    acts_on_body); which calls those are comes from the checkout's tool sidecars.
--subq asks the hosted scorer the recorded and the reworded frame of a sample of frames whose words changed.
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import gzip
import inspect
import json
import os
import random
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from minebot.app import chat_usage, decision_client  # noqa: E402
from minebot.app import reflex_question as rq  # noqa: E402
from minebot.app.direct_call_supervision import CallSupervisor  # noqa: E402

SUBQ_URL = "https://api.subq.ai/v1/systemone"
SUBQ_MODEL = "subq-snap-1.3"


def _rows(path):
    with gzip.open(path, "rt") if str(path).endswith(".gz") else open(path) as handle:
        for line in handle:
            yield json.loads(line)


def _chars(value):
    return len(value) if isinstance(value, str) else len(json.dumps(value, ensure_ascii=False))


# ---- Agent ---------------------------------------------------------------------------------------------------

def _agent_part(item, names):
    kind = item.get("type")
    if kind == "reasoning":
        return "reasoning"
    if kind == "function_call":
        return "call"
    if kind == "function_call_output":
        return "output"
    content = item.get("content")
    if isinstance(content, list):
        content = " ".join(part.get("text", "") for part in content if isinstance(part, dict))
    if item.get("role") == "assistant":
        return "assistant"
    head = re.match(r"([A-Z_]{4,})", content or "")
    return "user:" + (head.group(1) if head else "free")


def agent_rows(path):
    tools, previous = None, None
    for index, row in enumerate(_rows(path)):
        if "tools" in row:
            tools = json.dumps(row["tools"], ensure_ascii=False, sort_keys=True)
        items = row["input"] if isinstance(row["input"], list) else []
        sent = chat_usage.without_thinking(items)
        names = {}
        serial = [("system", row.get("system_prompt") or ""), ("tools", tools or "")]
        serial += [(_agent_part(item, names), json.dumps(item, ensure_ascii=False, sort_keys=True)) for item in sent]
        parts = collections.Counter()
        for part, text in serial:
            parts[part] += len(text)
        first = None
        if previous is not None:
            at = next((i for i, (a, b) in enumerate(zip(previous, serial)) if a != b), min(len(previous), len(serial)))
            kept = sum(len(text) for _, text in serial[:at])
            first = {"at": at, "item": serial[at][0] if at < len(serial) else "appended only",
                     "was": previous[at][0] if at < len(previous) else "end", "kept_chars": kept}
        previous = serial
        yield {"request": index, "chars": sum(parts.values()), "parts": dict(parts), "first_diff": first}


# ---- Decision ------------------------------------------------------------------------------------------------

def _body_tools():
    """{tool: can act on the Body} for the Agent-side tools, from this checkout's sidecars; other tools act."""
    from minebot.brain.registry import ToolRegistry
    registry = ToolRegistry()

    class Anything:
        def __getattr__(self, name):
            return lambda *args, **kwargs: None

    loaders = []
    try:
        from minebot.app.reflex_tools import register_reflex_tools
        loaders.append(lambda: register_reflex_tools(registry, Anything()))
    except ImportError:
        pass
    try:
        from minebot.app.life_profile import register_life_tools
        loaders.append(lambda: register_life_tools(registry, Anything()))
    except ImportError:
        pass
    try:
        from minebot.app.wiki import register_wiki_tools
        loaders.append(lambda: register_wiki_tools(registry, Anything()))
    except ImportError:
        pass
    for load in loaders:
        try:
            load()
        except Exception as exc:  # a loader that needs more than a stub leaves its tools counted as Body calls
            print(f"note: tool loader failed: {type(exc).__name__}: {exc}", file=sys.stderr)
    names = list(registry.model_names()) + list(registry.program_names())
    return {name: registry.get(name).sidecar.can_mutate_body for name in names}


SAYS_BOOKKEEPING = "acts_on_body" in inspect.signature(CallSupervisor.observe_call_result).parameters
BEARS = getattr(rq, "_bears_on_step", None)
BODY_TOOLS = _body_tools() if SAYS_BOOKKEEPING else {}

_COUNT = re.compile(r"^(\d+)( more)? hostile mobs? within (\d+) blocks(, all out of the Body's sight)?\.$")


def _mob_from_words(index, sentence):
    away = re.search(r"; (\d+) blocks away", sentence)
    if not away or ": " not in sentence:
        return None
    dist = float(away.group(1))
    return {"id": f"m{index}", "dist": dist, "pos": [dist, 0.0, 0.0],
            "in_sight": False if "out of the Body's sight" in sentence else True,
            "approaching": True if ("coming closer" in sentence or "moving toward the Body" in sentence) else None,
            "way": "with a way around them" in sentence}


def slim_threats(text):
    """The threats sentence as the checkout's _bears_on_step would leave it, from its recorded words."""
    if BEARS is None or "What the Body sees: " not in text:
        return text
    head, seen = text.split("What the Body sees: ", 1)
    sentences = re.split(r"(?<=\.) (?=[A-Z0-9])", seen)
    mobs, kept, counted, farthest, unseen = [], [], 0, 0.0, True
    ways_known = any("with a way around them" in s or s.startswith("Behind blocks with no way through") for s in sentences)
    for index, sentence in enumerate(sentences):
        mob = _mob_from_words(index, sentence)
        count = _COUNT.match(sentence)
        if mob is not None:
            mobs.append((sentence, mob))
        elif count:
            counted += int(count.group(1))
            farthest = max(farthest, float(count.group(3)))
            unseen = unseen and bool(count.group(4))
        else:
            kept.append(sentence)
    ways = {mob["id"] for _, mob in mobs if mob["way"]} if ways_known else None
    facts = {"position": [0.0, 0.0, 0.0]}
    said = []
    for sentence, mob in mobs:
        if BEARS(mob, facts, ways, set(), None):
            said.append(sentence)
        else:
            counted += 1
            farthest = max(farthest, mob["dist"])
            unseen = unseen and mob["in_sight"] is False
    if counted:
        said.append(f"{counted}{' more' if said else ''} hostile mob{'s' if counted > 1 else ''} within "
                    f"{farthest:.0f} blocks" + (", all out of the Body's sight." if unseen else "."))
    return head + "What the Body sees: " + " ".join(said + kept)


def _bookkeeping(sentence):
    tool = re.match(r"(\w+)\(", sentence or "")
    return bool(tool) and BODY_TOOLS.get(tool.group(1)) is False


def slim_payload(payload):
    """The recorded payload as this checkout would word it."""
    new = json.loads(json.dumps(payload))
    state = new.get("state") or {}
    if isinstance(state.get("threats"), str):
        state["threats"] = slim_threats(state["threats"])
    if SAYS_BOOKKEEPING:
        if _bookkeeping(state.get("finished_call")):
            # The ending said in its place would be the last Body call's; in a running frame that call ended before
            # the run (said nowhere), in an ended frame the judged call's own ending (original_call_result).
            original = state.pop("original_call_result", None)
            state.pop("finished_call")
            if original:
                state["finished_call"] = original
    return new


def _parts(payload):
    parts = collections.Counter()
    for key, value in (payload.get("state") or {}).items():
        parts["state." + key] += _chars(value) + len(key) + 6
    for name, question in (payload.get("questions") or {}).items():
        parts[name + ".instructions"] += _chars(question.get("instructions", ""))
        for option, text in (question.get("criteria") or {}).items():
            parts[name + ".options"] += _chars(text) + len(option) + 6
    return parts


def _kind(payload):
    return ",".join(sorted((payload.get("questions") or {}).keys()))


def decision_records(path):
    requests, answers = [], {}
    for row in _rows(path):
        if row.get("event") == "decision_request" and not row.get("cached"):
            requests.append(row)
        elif row.get("event") == "decision_response" and not row.get("cached"):
            answers[row["request_id"]] = row.get("response")
    return requests, answers


def sent_through_client(stream):
    """How many of these (ts, payload, recorded answer) the checkout's DecisionClient sends to the scorer."""
    clock = [0.0]
    original = decision_client.time.monotonic
    decision_client.time.monotonic = lambda: clock[0]
    posted = []

    class Recorded:
        answer = None

        async def post(self, url, json):
            posted.append(1)
            import httpx
            return httpx.Response(200, request=httpx.Request("POST", url), json=self.answer or {})

        async def aclose(self):
            return None

    async def run():
        transport = Recorded()
        client = decision_client.DecisionClient(client=transport)
        for ts, payload, answer in stream:
            clock[0] = ts
            transport.answer = answer
            await client.ask(payload)
        await client.close()

    try:
        asyncio.run(run())
    finally:
        decision_client.time.monotonic = original
    return len(posted)


def decision_report(path, rows_out=None):
    requests, answers = decision_records(path)
    totals = {"recorded": collections.Counter(), "checkout": collections.Counter()}
    by_kind = collections.defaultdict(lambda: [0, 0, 0])
    changed = collections.Counter()
    streams = {"recorded": [], "checkout": []}
    for row in requests:
        old = row["payload"]
        new = slim_payload(old)
        kind = _kind(old)
        a, b = _chars(old), _chars(new)
        by_kind[kind][0] += 1
        by_kind[kind][1] += a
        by_kind[kind][2] += b
        totals["recorded"].update(_parts(old))
        totals["checkout"].update(_parts(new))
        if new != old:
            changed[kind] += 1
        answer = answers.get(row["request_id"])
        streams["recorded"].append((row["ts"], old, answer))
        streams["checkout"].append((row["ts"], new, answer))
        if rows_out is not None:
            rows_out.write(f"decision\t{row['request_id']}\t{kind}\t{a}\t{b}\t"
                           + json.dumps(dict(_parts(new)), sort_keys=True) + "\n")
    n = len(requests)
    span = (requests[-1]["ts"] - requests[0]["ts"]) / 60 if n > 1 else 0
    out = [f"decision requests recorded (not recalled): {n} over {span:.0f} min",
           f"checkout wording rules: threats fold={'yes' if BEARS else 'no'}, "
           f"bookkeeping endings unsaid={'yes' if SAYS_BOOKKEEPING else 'no'}",
           "kind          n   avg chars recorded -> checkout   frames reworded"]
    for kind, (count, a, b) in sorted(by_kind.items(), key=lambda kv: -kv[1][0]):
        out.append(f"  {kind:<10}{count:>5}   {a / count:8.0f} -> {b / count:8.0f}   {changed[kind]:>6}")
    all_a = sum(v[1] for v in by_kind.values())
    all_b = sum(v[2] for v in by_kind.values())
    out.append(f"  all       {n:>5}   {all_a / n:8.0f} -> {all_b / n:8.0f}   {sum(changed.values()):>6}")
    out.append("chars per request by part (recorded -> checkout), largest first:")
    for part, value in totals["recorded"].most_common(16):
        out.append(f"  {part:<34}{value / n:7.0f} -> {totals['checkout'][part] / n:7.0f}  ({100 * value / all_a:4.1f}%)")
    for name, stream in streams.items():
        sent = sent_through_client(stream)
        kinds = collections.Counter(_kind(p) for _, p, _ in stream)
        out.append(f"sent to the scorer by this checkout's DecisionClient ({name} words): {sent} of {n} "
                   f"({sent / span:.1f}/min)" if span else f"sent: {sent}")
        intent = [(t, p, a) for t, p, a in stream if _kind(p) == "a"]
        out.append(f"  of them intent checks (a): {sent_through_client(intent)} of {kinds['a']}")
    rules = sum(1 for row in requests if _rules_said_twice(row["payload"]))
    out.append(f"frames where one Agent rule is said both in state.agent_rules and as an option: {rules} of {n}")
    return "\n".join(out)


def _rules_said_twice(payload):
    standing = (payload.get("state") or {}).get("agent_rules") or ""
    for question in (payload.get("questions") or {}).values():
        for key, text in (question.get("criteria") or {}).items():
            if key.startswith(rq.RULE_PREFIX):
                quoted = re.search(r"“when (.*?)”", text)
                if quoted and quoted.group(1) in standing:
                    return True
    return False


# ---- Scorer replay -------------------------------------------------------------------------------------------

def _ask(payload, key):
    import urllib.request
    questions = {k: v for k, v in payload["questions"].items() if len(v.get("criteria") or {}) >= 2}
    body = json.dumps({**payload, "questions": questions, "model": SUBQ_MODEL}).encode()
    request = urllib.request.Request(SUBQ_URL, data=body, headers={
        "Content-Type": "application/json", "Authorization": "Bearer " + key})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read())


def subq_replay(path, out_path, key_path, sample, seed, repeat):
    import concurrent.futures
    import time
    key = Path(key_path).expanduser().read_text().strip()
    requests, _ = decision_records(path)
    pairs = [(row, slim_payload(row["payload"])) for row in requests]
    pairs = [(row, new) for row, new in pairs if new != row["payload"]]
    rng = random.Random(seed)
    danger = [p for p in pairs if "d" in p[0]["payload"]["questions"]]
    other = [p for p in pairs if "d" not in p[0]["payload"]["questions"]]
    picked = rng.sample(danger, min(len(danger), max(sample // 2, 100)))
    by_kind = collections.defaultdict(list)
    for p in other:
        by_kind[_kind(p[0]["payload"])].append(p)
    rest = sample - len(picked)
    for kind, items in sorted(by_kind.items()):
        picked += rng.sample(items, min(len(items), max(rest // max(len(by_kind), 1), 1)))
    jobs = [(row, which, payload) for row, new in picked for which, payload in (("old", row["payload"]), ("new", new))]
    jobs += [(row, "old-again", row["payload"]) for row, _ in picked[:repeat]]

    def run(job):
        row, which, payload = job
        for attempt in range(3):
            try:
                answer = _ask(payload, key)
                return {"request_id": row["request_id"], "kind": _kind(payload), "which": which,
                        "answers": {name: {"choice": a.get("choice"), "probabilities": a.get("probabilities")}
                                    for name, a in (answer.get("answers") or {}).items()}}
            except Exception as exc:
                error = f"{type(exc).__name__}"
                time.sleep(1 + attempt)
        return {"request_id": row["request_id"], "which": which, "error": error}

    with open(out_path, "w") as out, concurrent.futures.ThreadPoolExecutor(3) as pool:
        for result in pool.map(run, jobs):
            out.write(json.dumps(result) + "\n")
    return len(jobs)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cap", action="append", default=[])
    parser.add_argument("--use", action="append", default=[])
    parser.add_argument("--rows", help="write one line per request here")
    parser.add_argument("--subq", help="ask the scorer old and new frames; answers written here")
    parser.add_argument("--key", default=os.environ.get("MINEBOT_DECISION_API_KEY_FILE"))
    parser.add_argument("--sample", type=int, default=320)
    parser.add_argument("--repeat", type=int, default=60, help="recorded frames asked twice (the scorer's own noise)")
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()
    rows_out = open(args.rows, "w") if args.rows else None
    if args.subq:
        if not args.key or not args.use:
            parser.error("--subq needs --use and --key or MINEBOT_DECISION_API_KEY_FILE")
        print("asked", subq_replay(args.use[0], args.subq, args.key, args.sample, args.seed, args.repeat))
        return
    for path in args.cap:
        rows = list(agent_rows(path))
        n = len(rows)
        parts = collections.Counter()
        firsts = collections.Counter()
        for row in rows:
            parts.update(row["parts"])
            if row["first_diff"]:
                firsts[row["first_diff"]["item"] + " <- was " + row["first_diff"]["was"]] += 1
            if rows_out is not None:
                rows_out.write(f"agent\t{row['request']}\t{row['chars']}\t{json.dumps(row['first_diff'])}\t"
                               + json.dumps(row["parts"], sort_keys=True) + "\n")
        total = sum(parts.values())
        print(f"{path}: {n} Agent requests, avg {total / n:.0f} chars")
        for part, value in parts.most_common(12):
            print(f"  {part:<28}{value / n:9.0f}  {100 * value / total:4.1f}%")
        kept = [row["first_diff"]["kept_chars"] / row["chars"] for row in rows if row["first_diff"]]
        print(f"  prefix kept from the request before: mean {100 * sum(kept) / len(kept):.1f}% of chars "
              f"(n={len(kept)})")
        print("  first differing item <- what stood there before (count):")
        for key, count in firsts.most_common(8):
            print(f"    {count:5d}  {key}")
    for path in args.use:
        print(path)
        print(decision_report(path, rows_out))


if __name__ == "__main__":
    main()
