"""Ask the server what the ledger's containers hold, for notes_check's ledger vs server.

Usage: python -m tools.levers.chest_end RUN_DIR [--host H --port P --password W]

Reads the containers the world record counted (RUN_DIR/life/*.world.jsonl), forceloads the chunk of each,
asks "data get block X Y Z Items" in its dimension, and writes the answers to RUN_DIR/chest-end.txt, one line
each: "data get block X Y Z Items -> ANSWER". The chunks are released again afterwards. Run it at the end of a
run, while the server is still up.
"""
from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Mapping
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from minebot.app.world_record import WorldRecord  # noqa: E402
from minebot.game.rcon import RconClient, RconConfig  # noqa: E402


def ledger_containers(run: Path) -> list[tuple[str, list[int]]]:
    """(dimension, pos) of each container the world record holds a count for."""
    found = sorted((run / "life").glob("*.world.jsonl"))
    if not found:
        return []
    places = WorldRecord(found[0]).snapshot().get("places") or ()
    return [(str(place.get("dimension") or "minecraft:overworld"), [int(value) for value in place["pos"]])
            for place in places if isinstance(place.get("items"), Mapping) and not place.get("gone")]


def lines(rcon: RconClient, containers: list[tuple[str, list[int]]]) -> list[str]:
    out = []
    for dimension, (x, y, z) in containers:
        where = f"execute in {dimension} run "
        rcon.command(f"{where}forceload add {x} {z}")
        try:
            answer = rcon.command(f"{where}data get block {x} {y} {z} Items")
        finally:
            rcon.command(f"{where}forceload remove {x} {z}")
        out.append(f"data get block {x} {y} {z} Items -> {' '.join(answer.split())}")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run", type=Path)
    parser.add_argument("--host", default=os.environ.get("MINEBOT_RCON_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("MINEBOT_RCON_PORT", "25576")))
    parser.add_argument("--password", default=os.environ.get("MINEBOT_RCON_PASSWORD", "test"))
    args = parser.parse_args(argv)
    containers = ledger_containers(args.run)
    with RconClient(RconConfig(host=args.host, port=args.port, password=args.password, timeout_s=5,
                               reconnect_attempts=0)) as rcon:
        text = lines(rcon, containers)
    (args.run / "chest-end.txt").write_text("".join(line + "\n" for line in text), encoding="utf-8")
    print(f"{len(text)} containers -> {args.run / 'chest-end.txt'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
