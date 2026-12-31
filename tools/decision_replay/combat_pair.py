"""Compare recorded and rebuilt combat decisions, with a paired option-order reversal.

Run from the checkout with python -m tools.decision_replay.combat_pair TRACE FIRST:LAST ...
Print one JSON record per matched frame. A single forced choice is not a model answer.
"""
import argparse
import asyncio
import copy
import json
from pathlib import Path

from minebot.app.decision_client import DecisionClient, settle_single_options
from minebot.app.trace_facts import read_trace
from tools.decision_replay.common import complete_answers, frame_choice
from tools.decision_replay.recompile import compile_frame


async def compare(path: Path, windows: list[tuple[int, int]]):
    client = DecisionClient(timeout_s=10)
    try:
        with path.open("rb") as source:
            rows = read_trace(line for line in source if b'"frame_facts"' in line or b'"call_supervision_request"' in line)
            for row in rows:
                if row.get("event") != "call_supervision_request" or not row.get("compiler_input"):
                    continue
                seq = row["seq"]
                if not any(start <= seq <= end for start, end in windows):
                    continue
                old = settle_single_options(row["request"])[1]
                if not old or not old["questions"].keys() & {"act", "encounter"}:
                    continue
                new = compile_frame(row)
                result = dict(seq=seq, tool=row["tool"])
                if not new or old["questions"].keys() != new["questions"].keys():
                    print(json.dumps(dict(result, excluded="question_set_changed")))
                    continue
                for version, payload in (("old", old), ("new", new)):
                    for order in ("normal", "reverse"):
                        request = copy.deepcopy(payload)
                        if order == "reverse":
                            for question in request["questions"].values():
                                question["criteria"] = dict(reversed(question["criteria"].items()))
                        reply = await client.ask(request)
                        if not complete_answers(request, reply.raw):
                            raise RuntimeError((seq, version, order, "incomplete answer"))
                        result[f"{version}_{order}"] = frame_choice(request, reply.raw["answers"])
                print(json.dumps(result), flush=True)
    finally:
        await client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    parser.add_argument("windows", nargs="+", metavar="FIRST:LAST")
    args = parser.parse_args()
    asyncio.run(compare(args.trace, [tuple(map(int, pair.split(":"))) for pair in args.windows]))
