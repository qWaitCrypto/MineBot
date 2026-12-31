"""Exposure facts as the Body states them, for tests of what reads them."""
from __future__ import annotations

from typing import Any


def source(id: str = "zombie-1", name: str = "Zombie", way: str = "melee", earliest: float | None = 3.0,
           health: float = 3.0, via: str = "walk", **extra: Any) -> dict[str, Any]:
    return {"id": id, "name": name, "way": way, "earliest_s": earliest, "health": health, "via": via, **extra}


def creeper(earliest: float | None = 1.2, health: float = 14.0, id: str = "creeper-1", **extra: Any) -> dict[str, Any]:
    return source(id, "Creeper", "blast", earliest, health, "line", **extra)


def cell(sources: list[dict[str, Any]], at: tuple[int, int, int] = (0, 64, 0), horizon: float = 10.0) -> dict[str, Any]:
    times = [s["earliest_s"] for s in sources if s.get("earliest_s") is not None]
    return {"cell": list(at), "sources": sources, "earliest_s": min(times) if times else None,
            "health_in_horizon": sum(s["health"] for s in sources if s.get("earliest_s") is not None),
            "horizon_s": horizon}


def facts(here: dict[str, Any] | None = None, sealed: dict[str, Any] | None = None, path: dict[str, Any] | None = None,
          age: int = 2, **more: Any) -> dict[str, Any]:
    """Body facts carrying exposure of this age (game ticks)."""
    return {"exposure_here": here, "exposure_sealed_here": sealed, "exposure_path": path,
            "exposure_cost": {"age_ticks": age, "tick": 100, "ms": 1.0}, **more}
