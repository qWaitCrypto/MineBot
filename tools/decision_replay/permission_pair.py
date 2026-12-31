"""Single-variable combat replay on decision_request rows. Only permission and option order change."""
import argparse
import asyncio
import copy
import gzip
import json
import random
from pathlib import Path

from minebot.app.decision_client import DecisionClient
from tools.decision_replay.common import complete_answers, digest

ORIGINAL = "The Agent prefers to disengage. Self-defence is allowed."


def treatment(payload, arm, reverse, target):
    request = copy.deepcopy(payload)
    state = request["state"]
    if arm == "B":
        del state["permission"]
    elif arm == "C":
        state["permission"] = (f"The Agent allows fighting {target} for the current task. "
                               "For other threats the Agent prefers to disengage. Self-defence is allowed.")
    if reverse:
        for question in request["questions"].values():
            question["criteria"] = dict(reversed(question["criteria"].items()))
    return request


async def compare(source, output, target, until=None):
    client = DecisionClient(timeout_s=12)
    seen = set()
    if output.exists():
        for line in output.read_text().splitlines():
            row = json.loads(line)
            if "choice" in row:
                seen.add((row["seq"], row["hash"], row["model"]))
    try:
        with (gzip.open(source, "rt") if source.suffix == ".gz" else source.open()) as inp, output.open("a") as out:
            for line in inp:
                row = json.loads(line)
                if until is not None and row["seq"] > until:
                    break
                if row.get("event", "decision_request") != "decision_request":
                    continue
                payload = row["payload"]
                state = payload["state"]
                if state.get("permission") != ORIGINAL or target not in state.get("threats", ""):
                    continue
                key = next((k for k in ("act", "encounter") if k in payload["questions"]), None)
                if not key or len(payload["questions"][key]["criteria"]) < 2:
                    continue
                variants = [(arm, rev) for arm in "ABC" for rev in (False, True)]
                random.Random(row["seq"]).shuffle(variants)
                for arm, rev in variants:
                    req = treatment(payload, arm, rev, target)
                    h = digest(req)
                    if (row["seq"], h, client.model) in seen:
                        continue
                    reply = await client.ask(req)
                    raw = reply.raw or {}
                    record = dict(seq=row["seq"], arm=arm, reverse=rev, hash=h, model=raw.get("model"))
                    if complete_answers(req, raw):
                        ans = raw["answers"][key]
                        record.update(choice=ans["choice"], probabilities=ans.get("probabilities"))
                    else:
                        record.update(error="incomplete")
                    print(json.dumps(record), file=out, flush=True)
                    if record.get("error") or (client.model and record["model"] != client.model):
                        raise RuntimeError(record)
    finally:
        await client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--target", default="Blaze")
    parser.add_argument("--until", type=int, help="Last recorded sequence number to include")
    args = parser.parse_args()
    asyncio.run(compare(args.source, args.output, args.target, args.until))
