"""python -m tools.arena.training --help"""

import argparse
import copy
import fcntl
import json
import shutil
import traceback
from pathlib import Path

from .cases import FAMILIES, batch
from .live import trial


def plan(path, source, seed, count, families, *, snapshots=None):
    if len(set(families)) != len(families):
        raise ValueError("Repeated family")
    if snapshots is not None and source != "history":
        raise ValueError("--snapshots only applies to history")
    cases = list(batch(source, seed, count, families, snapshots=snapshots))
    if not cases:
        raise ValueError("No registered historical source for these families")
    with path.open("x") as f:
        json.dump(
            {
                "version": 1,
                "source": source,
                "seed": seed,
                "count": count,
                "families": families,
                "cases": cases,
            },
            f,
            ensure_ascii=False,
            indent=2,
        )


def run(args):
    if args.plan.is_dir():
        resolved = json.loads((args.plan / "resolved.json").read_text())
        pack = {"version": 1, "cases": [resolved]}
    else:
        pack = json.loads(args.plan.read_text())
    if pack["version"] != 1 or not 0 <= args.lane <= 31 or args.seconds <= 0:
        raise ValueError("Invalid lane, plan or timebox")
    if not Path("BASE").is_file():
        raise RuntimeError(
            "Use a separate checkout per lane with BASE identifying its runtime"
        )
    args.output.mkdir(parents=True, exist_ok=True)
    history = {
        x.split("=", 1)[0]: Path(x.split("=", 1)[1]).resolve() for x in args.world
    }
    worker, workers = map(int, args.shard.split("/"))
    if not 0 <= worker < workers:
        raise ValueError("Use 0/2 and 1/2 for two workers")
    failures = []
    with (
        Path(".training.lock").open("a") as lock,
        Path(f"/tmp/minebot-six-{args.lane}.lock").open("a") as port,
    ):
        for fd in (lock, port):
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for i, c in enumerate(pack["cases"]):
            if i % workers != worker:
                continue
            if (args.output / "STOP").exists():
                break
            if shutil.disk_usage(args.output).free < 2 * 1024**3:
                raise RuntimeError("Archive nearly full")
            destination = args.output / f"{i:04d}-{c['family']}-{c['seed']}"
            if destination.exists():
                raise FileExistsError(destination)
            print("case", destination, flush=True)
            src = (
                args.plan / "initial-world"
                if args.plan.is_dir()
                else history[str(c["history"])]
                if "history" in c
                else None
            )
            try:
                trial(
                    copy.deepcopy(c),
                    destination,
                    args.lane,
                    args.template,
                    args.seconds,
                    src,
                    args.stage,
                    replay=args.plan.is_dir(),
                )
            except Exception:  # noqa: BLE001 - retain bad fixtures and fail the batch after all trials
                traceback.print_exc()
                failures.append(str(destination))
    if failures:
        raise SystemExit(f"Invalid attempts retained: {failures}")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(required=True)
    p = sub.add_parser("plan")
    p.add_argument("path", type=Path)
    p.add_argument(
        "--source",
        choices=["classic", "random", "holdout", "natural", "history", "incident"],
        required=True,
    )
    p.add_argument("--seed", type=int, required=True)
    p.add_argument("--count", type=int, default=1, help="cases per family")
    p.add_argument("--families", nargs="+", choices=FAMILIES, default=list(FAMILIES))
    p.add_argument("--snapshots", type=Path, help="JSON by family with seed and spawn for each history world")
    p.set_defaults(func=lambda a: plan(a.path, a.source, a.seed, a.count, a.families,
                                      snapshots=json.loads(a.snapshots.read_text()) if a.snapshots else None))
    p = sub.add_parser("run")
    p.add_argument("plan", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--lane", type=int, required=True)
    p.add_argument("--shard", default="0/1")
    p.add_argument("--template", type=Path, required=True)
    p.add_argument("--world", action="append", default=[], metavar="SCENARIO=PATH")
    p.add_argument("--seconds", type=int, required=True)
    p.add_argument(
        "--stage", action="store_true", help="construct and verify, no client or model"
    )
    p.set_defaults(func=run)
    from .review import options

    options(sub)
    args = cli.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
