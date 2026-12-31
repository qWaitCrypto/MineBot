"""Storing and taking by the Agent's own storage plan.

``store_items`` puts what the Agent does not keep into the containers its plan says hold it, at home
or at an outpost; what no planned container holds stays on the Body and is reported. ``take_items``
takes items from the containers the Body's own record says hold them. Both move items with
``ContainerTransactions.transfer_item``, so every move is checked slot by slot, and both work on
chest, trapped_chest and barrel only, as ``transfer_container_item`` does. Neither decides what to
keep or where a kind of item belongs. The Agent supplies a list of kinds to keep in full
or a minimum carried quantity per item, and the storage plan.
"""

from __future__ import annotations

import fnmatch
import math
from typing import Any, Callable, Iterable, Mapping

from minebot.game.navigation import NAVIGATION_INTERRUPTED
from minebot.body.container import (
    BODY_SLOT_PAGE_SIZE,
    DEFAULT_CONTAINER_TYPES,
    ContainerTransactions,
    _perception_failure,
    _read_paged,
)
from minebot.body.interaction_support import InteractionNavigator, ensure_interaction_range
from minebot.contract import Body, Position, ToolResult
from minebot.body.capacity import bag_sample, check_capacity, net_slots

DOUBLE_CHEST_SLOTS = 54
# The walk to a container: a start, and half a second a block (a walk over rough ground).
APPROACH_BASE_S = 20.0
APPROACH_S_PER_BLOCK = 0.5
# Within the tool's own 300 s, with time left to move the items.
APPROACH_MOST_S = 240.0


def matches(item: str, patterns: Iterable[str]) -> bool:
    """An item id against ids or patterns such as ``*_log``; ``minecraft:`` is ignored on both sides."""
    name = item.removeprefix("minecraft:")
    return any(fnmatch.fnmatchcase(name, str(pattern).removeprefix("minecraft:")) for pattern in patterns)


def _dimension(value: Any) -> str:
    text = str(value or "").strip().lower()
    if not text:
        return "minecraft:overworld"
    if ":" in text:
        return text
    return "minecraft:" + {"nether": "the_nether", "end": "the_end"}.get(text, text)


def _cell(value: Any) -> Position | None:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return None
    try:
        return tuple(int(math.floor(float(axis))) for axis in value)  # type: ignore[return-value]
    except (TypeError, ValueError):
        return None


class StorageTransactions:
    """``store_items`` and ``take_items`` over the container transfer that verifies every slot."""

    def __init__(
        self,
        body: Body,
        container: ContainerTransactions,
        *,
        navigator: InteractionNavigator | None,
        profile: Callable[[], Mapping[str, Any] | None],
        places: Callable[[], Iterable[Mapping[str, Any]]],
        dimension: Callable[[], str | None],
    ) -> None:
        self.body = body
        self.container = container
        self.navigator = navigator
        self._profile = profile
        self._places = places
        self._dimension = dimension

    # -- the place ---------------------------------------------------------

    def _site(self, place: str | None) -> tuple[str, Mapping[str, Any]] | ToolResult:
        """Home, or the outpost named ``place``, in the dimension the Body is in."""
        try:
            profile = self._profile() or {}
        except Exception as exc:  # an unreadable profile is not an empty one
            return ToolResult(success=False, reason="life_profile_unreadable", can_retry=False,
                              metrics={"error": str(exc)[:300]})
        home = profile.get("home") if isinstance(profile.get("home"), Mapping) else None
        if place in (None, "", "home") or (home and place == home.get("name")):
            if home is None:
                return ToolResult(success=False, reason="no_home", can_retry=False,
                                  next_suggestion=(
                                      "For one container use transfer_container_item(pos=..., item=..., count=..., "
                                      "direction=...). Use container_to_bot to take, bot_to_container to store. "
                                      "For planned storage set a home with update_life or pass a named camp as place."
                                  ))
            site: tuple[str, Mapping[str, Any]] = ("home", home)
        else:
            outpost = next((row for row in profile.get("outposts") or ()
                            if isinstance(row, Mapping) and row.get("name") == place), None)
            if outpost is None:
                names = [row.get("name") for row in profile.get("outposts") or () if isinstance(row, Mapping)]
                return ToolResult(success=False, reason="place_not_found", can_retry=False,
                                  metrics={"place": place, "camps": names})
            site = (str(place), outpost)
        here = self._dimension()
        there = _dimension(site[1].get("dimension"))
        # A Body that does not report its dimension is taken at its word, as by every other tool.
        if here is not None and _dimension(here) != there:
            return ToolResult(success=False, reason="place_in_another_dimension", can_retry=False,
                              metrics={"place": site[0], "place_dimension": there, "body_dimension": _dimension(here)})
        return site

    # -- store -------------------------------------------------------------

    def store_spare(self, stack, timeout_s):
        """Local make_room substep: never navigate or take an adjacent protected stack."""
        profile = self._profile() or {}
        state = self.body.get_state()
        dimension = _dimension(state.dimension)
        known = {_cell(box['pos']) for box in self._places() if not box.get('gone')
                 and _dimension(box.get('dimension')) == dimension
                 and str(box.get('block')).removeprefix('minecraft:') in DEFAULT_CONTAINER_TYPES}
        left, moves = stack.count, []
        for site in [profile.get('home'), *(profile.get('outposts') or ())]:
            if not site or _dimension(site.get('dimension')) != dimension:
                continue
            for row in site.get('storage', ()):
                pos = _cell(row['pos'])
                if pos not in known or not matches(stack.item, row['holds']):
                    continue
                approach = ensure_interaction_range(self.body, None, pos, timeout_s=timeout_s,
                    missing_reason='out_of_reach', failure_prefix='container_navigation_failed',
                    no_stand_reason='container_no_stand_point')
                if isinstance(approach, ToolResult):
                    continue
                result = self.container.transfer_item(pos, item=stack.item, count=left, source_slot=stack.slot,
                    direction='bot_to_container', total_slots=DOUBLE_CHEST_SLOTS, timeout_s=timeout_s)
                moves.append(result.to_payload())
                left -= int((result.metrics or {}).get('moved_count') or 0)
                if not left or result.reason not in ('partial', 'destination_full'):
                    return moves
        return moves

    def store_items(self, *, keep: Iterable[str] | Mapping[str, int], only: Iterable[str] | None = None,
                    place: str | None = None, timeout_s: float = 2.0,
                    approach_timeout_s: float | None = None, free_slots: int | None = None) -> ToolResult:
        site = self._site(place)
        if isinstance(site, ToolResult):
            return site
        name, spot = site
        observed = {_cell(box['pos']): box for box in self._places()
                    if _dimension(box.get('dimension')) == _dimension(spot.get('dimension'))
                    and str(box.get('block')).removeprefix('minecraft:') in DEFAULT_CONTAINER_TYPES}
        anchor = _cell(spot.get('pos'))
        rows = []
        for row in spot.get('storage') or ():
            pos = _cell(row.get('pos'))
            if pos and (pos != anchor or pos in observed) and not observed.get(pos, {}).get('gone'):
                rows.append(row)
        inventory = _read_paged(self.body, 'inventory', {}, page_size=BODY_SLOT_PAGE_SIZE)
        failed = _perception_failure(inventory)
        if failed:
            return failed
        before = bag_sample(inventory)
        if free_slots is not None and before['complete'] and before['free_slots'] >= free_slots:
            return ToolResult(True, 'room_enough', False, metrics={'net_free_slots': 0, 'bag_after': before})
        carried = before['items']
        reserve: dict[str, int] = {}
        if isinstance(keep, Mapping):
            for key, amount in keep.items():
                item = key.strip().lower().removeprefix("minecraft:")
                reserve[item] = reserve.get(item, 0) + int(amount)
            keep = ()
        keep = [key.strip().lower() for key in keep or ()]
        only = [key.strip().lower() for key in only or ()]
        wanted = {item: count - reserve.get(item, 0) for item, count in carried.items()
                  if count > reserve.get(item, 0) and not matches(item, keep) and (not only or matches(item, only))}
        remaining = dict(wanted)
        reasons = {}
        settlements = []
        stored: list[dict[str, object]] = []
        containers: list[dict[str, object]] = []
        stopped = False
        for row in rows:
            pos = _cell(row['pos'])
            batch = {item: n for item, n in remaining.items() if n and matches(item, row['holds'])}
            if not batch:
                continue
            moved = self._move(pos, batch, 'bot_to_container', timeout_s=timeout_s,
                               approach_timeout_s=approach_timeout_s, free_slots=free_slots, reserve=reserve)
            stored += moved["done"]
            for done in moved['done']:
                remaining[done['item']] -= done['count']
            reasons.update({r['item']: r for r in moved['short']})
            containers += moved["containers"]
            settlements += moved['settlements']
            if moved['stop']:
                stopped = True
                break
        enough = bool(free_slots and settlements and settlements[-1]['complete'] and
                      settlements[-1]['bag_after']['free_slots'] >= free_slots)
        not_stored = [reasons.get(item, {'item': item, 'count': n, 'why': 'room_enough' if enough else
                      'batch_stopped' if stopped and any(matches(item, row['holds']) for row in rows) else
                      f"no container in the {name}'s storage plan holds it"}) for item, n in remaining.items() if n]
        planned = {_cell(r['pos']) for r in rows}
        candidates = [{'pos': list(p), 'authorized': p in planned, 'complete': box.get('complete'),
                       'slots': box.get('container_slots'), 'last_seen': box.get('t'),
                       'distance': round(math.dist(self.body.get_state().pos, p), 1)}
                      for p, box in observed.items() if not box.get('gone')]
        return self._result('store', name, stored, not_stored, containers, settlements=settlements,
                            candidates=candidates, enough=enough, asked=sum(wanted.values()),
                            kept=sorted(set(carried) - set(wanted)))

    # -- take --------------------------------------------------------------

    def take_items(self, *, items: Mapping[str, int], place: str | None = None, timeout_s: float = 2.0,
                   approach_timeout_s: float | None = None) -> ToolResult:
        site = self._site(place)
        if isinstance(site, ToolResult):
            return site
        name, spot = site
        check = check_capacity(self.body, {k.removeprefix('minecraft:'): int(v) for k, v in items.items()})
        if check['fits'] is False:
            return ToolResult(False, 'inventory_full', False,
                              next_suggestion='The batch needs more space; store stacks or take a smaller batch.',
                              metrics=check)
        here = _dimension(spot.get("dimension"))
        cells = {_cell(row.get("pos")) for row in spot.get("storage") or () if isinstance(row, Mapping)}
        area = spot.get("area") if isinstance(spot.get("area"), Mapping) else None
        known = [place_row for place_row in self._places()
                 if _dimension(place_row.get("dimension")) == here and not place_row.get("gone")
                 and str(place_row.get("block") or "").removeprefix("minecraft:") in DEFAULT_CONTAINER_TYPES
                 and isinstance(place_row.get("items"), Mapping)
                 and (_cell(place_row.get("pos")) in cells or _inside(area, place_row.get("pos")))]
        taken: list[dict[str, object]] = []
        settlements = []
        short: list[dict[str, object]] = []
        containers: list[dict[str, object]] = []
        stopped = None
        for item, count in items.items():
            item = str(item).removeprefix("minecraft:")
            need = int(count)
            if stopped:
                short.append({"item": item, "count": need, "why": stopped})
                continue
            holders = sorted((row for row in known if int(row["items"].get(item) or 0) > 0),
                             key=lambda row: -int(row["items"].get(item) or 0))
            for row in holders:
                if need <= 0:
                    break
                moved = self._move(_cell(row["pos"]), {item: min(need, int(row["items"][item]))},  # type: ignore[arg-type]
                                   "container_to_bot", timeout_s=timeout_s, approach_timeout_s=approach_timeout_s)
                got = sum(int(done["count"]) for done in moved["done"])
                need -= got
                taken += moved["done"]
                containers += moved["containers"]
                settlements += moved['settlements']
                if moved['stop']:
                    stopped = moved['short'][-1]['why'] if moved['short'] else 'batch_stopped'
                    break
            if need > 0:
                why = stopped or ("the Body's record knows no container here holding it" if not holders
                       else "the containers that held it gave less")
                short.append({"item": item, "count": need, "why": why})
        return self._result("take", name, taken, short, containers, settlements=settlements,
                            asked=sum(int(v) for v in items.values()))

    # -- shared ------------------------------------------------------------

    def _move(self, pos: Position, counts: Mapping[str, int], direction: str, *, timeout_s: float,
              approach_timeout_s: float | None, free_slots=None,
              reserve: Mapping[str, int] | None = None) -> dict[str, Any]:
        out = {'done': [], 'short': [], 'containers': [], 'settlements': [], 'stop': False}
        if approach_timeout_s is None:
            # As long as the walk takes: a chest at home is often a long way off.
            here = self.body.get_state().pos
            approach_timeout_s = min(APPROACH_MOST_S, APPROACH_BASE_S + APPROACH_S_PER_BLOCK
                                     * math.dist(here, (pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5)))
        approach = ensure_interaction_range(
            self.body, self.navigator, pos, timeout_s=approach_timeout_s,
            missing_reason="container_navigation_missing", failure_prefix="container_navigation_failed",
            no_stand_reason="container_no_stand_point")
        if isinstance(approach, ToolResult):
            out["stop"] = approach.reason in NAVIGATION_INTERRUPTED
            out["short"] = [{"item": item, "count": count, "pos": list(pos), "why": approach.reason}
                            for item, count in counts.items()]
            return out
        for item, count in counts.items():
            floor = (reserve or {}).get(item, 0)
            result = self.container.transfer_item(pos, item=item, count=count, direction=direction,
                                                  total_slots=DOUBLE_CHEST_SLOTS, timeout_s=timeout_s,
                                                  **({"min_carried": floor} if floor else {}))
            metrics = result.metrics or {}
            out['settlements'].extend(metrics.get('settlements', ()))
            moved = int(metrics.get("moved_count") or 0)
            if moved > 0:
                out["done"].append({"item": item, "count": moved, "pos": list(pos)})
            if moved < count:
                why = 'destroyed' if result.reason == 'container_wrong_type' else result.reason
                out["short"].append({"item": item, "count": count - moved, "pos": list(pos), "why": why})
            if "container_items" in metrics:
                # The world record reads these keys from each entry of ``containers``.
                out["containers"].append({"container_pos": list(pos), "container_type": metrics.get("container_type"),
                                          "container_items": metrics["container_items"],
                                          'container_slots': metrics.get('container_slots'),
                                          "container_complete": metrics.get("container_complete")})
            if (result.reason in NAVIGATION_INTERRUPTED or result.reason == 'transfer_unverified'
                    or result.reason.startswith('container_transfer_failed')):
                out['stop'] = True
                break
            if free_slots is not None and out['settlements']:
                last = out['settlements'][-1]
                if last['complete'] and last['bag_after']['free_slots'] >= free_slots:
                    out['stop'] = True
                    break
            if result.reason in ('container_wrong_type', 'unloaded'):
                break
        return out

    @staticmethod
    def _result(kind: str, place: str, done: list[dict[str, object]], short: list[dict[str, object]],
                containers: list[dict[str, object]], *, asked: int,
                settlements: list, kept: list[str] | None = None, candidates=None, enough=False) -> ToolResult:
        moved = sum(int(row["count"]) for row in done)
        # The last read of each container is what it holds now.
        latest = {tuple(row["container_pos"]): row for row in containers}
        metrics: dict[str, object] = {"place": place, "containers": list(latest.values()),
                                      "stored" if kind == "store" else "taken": done,
                                      "not_stored" if kind == "store" else "short": short}
        if kept is not None:
            metrics["kept"] = kept
            metrics['candidates'] = candidates
        metrics['settlements'] = settlements
        metrics['net_free_slots'] = net_slots(settlements[0]['bag_before'], settlements[-1]['bag_after']) if settlements else None
        if any(not s['complete'] for s in settlements):
            return ToolResult(False, 'transfer_unverified', False, metrics=metrics)
        for row in short:
            if row['why'] in NAVIGATION_INTERRUPTED:
                return ToolResult(False, row['why'], False, metrics=metrics)
        if enough:
            return ToolResult(True, 'room_enough', False, metrics=metrics)
        if asked and moved >= asked:
            return ToolResult(success=True, reason="completed", can_retry=False, metrics=metrics)
        reason = ("nothing_to_store" if kind == "store" and not asked else
                  f"{'stored' if kind == 'store' else 'took'}_none" if moved == 0 else
                  f"{'stored' if kind == 'store' else 'took'}_part")
        return ToolResult(success=kind == "store" and not asked, reason=reason, can_retry=False, metrics=metrics)


def _inside(area: Mapping[str, Any] | None, pos: Any) -> bool:
    cell = _cell(pos)
    if not area or cell is None:
        return False
    start, end = _cell(area.get("from")), _cell(area.get("to"))
    if start is None or end is None:
        return False
    return all(min(a, b) <= value <= max(a, b) for a, b, value in zip(start, end, cell))
