"""Plan the intermediate crafts one craft_item call makes on the way.

craft_item only uses what the inventory already holds. When a recipe lacks an
ingredient that itself can be crafted from the inventory (planks from logs,
sticks from planks, a crafting table from planks), the call makes it first.
Everything here follows the recipe data the Body reads from the game; no item
is special. The planner works on item counts only and returns the ordered
crafts plus, when it cannot finish, the most basic materials it is short of.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from math import ceil
from typing import Callable, Iterable

# Ingredients at depth 1..MAX may themselves be crafted; the target is depth 0.
# Log -> planks -> stick -> tool is depth 3 at the log, so three layers cover the
# common chains while bounding the search and any recipe cycle.
CRAFT_PREREQUISITE_MAX_DEPTH = 3
# Each recipe lookup is one Body read; bound the reads one call may spend.
CRAFT_PREREQUISITE_LOOKUP_BUDGET = 64


def normalize_item(value: object) -> str:
    text = str(value)
    if not text:
        return text
    return text if text.startswith("minecraft:") else f"minecraft:{text}"


@dataclass(frozen=True)
class RecipeInfo:
    variants: tuple  # tuple[CraftRecipeVariant, ...]
    max_stack: int = 64
    batch_limit: int = 64

    def excluding(self, keep: tuple[str, ...]) -> RecipeInfo | None:
        """Narrow ingredient alternatives without touching grid holes or bag slots."""
        if not keep:
            return self
        variants = []
        for variant in self.variants:
            groups = tuple(tuple(item for item in group if normalize_item(item) not in keep)
                           if group else group for group in variant.ingredient_groups)
            if all(not before or after for before, after in zip(variant.ingredient_groups, groups)):
                variants.append(replace(variant, ingredient_groups=groups))
        return replace(self, variants=tuple(variants)) if variants else None


@dataclass(frozen=True)
class PlannedCraft:
    item: str
    count: int
    crafts: int
    crafted_count: int
    recipe: RecipeInfo
    requires_table: bool


@dataclass
class _State:
    pool: dict[str, int]
    steps: list[PlannedCraft] = field(default_factory=list)
    taken: int = 0

    def copy(self) -> "_State":
        return _State(dict(self.pool), list(self.steps), self.taken)


@dataclass(frozen=True)
class PrerequisitePlan:
    ok: bool
    steps: tuple[PlannedCraft, ...] = ()
    missing: tuple[dict[str, object], ...] = ()

    @property
    def needs_table(self) -> bool:
        return any(step.requires_table for step in self.steps)


class RecipeBook:
    """Cached recipe lookups with a bounded number of Body reads."""

    def __init__(self, lookup: Callable[[str], RecipeInfo | None], *, budget: int = CRAFT_PREREQUISITE_LOOKUP_BUDGET):
        self._lookup = lookup
        self._cache: dict[str, RecipeInfo | None] = {}
        self.budget = budget
        self.lookups = 0
        self.exhausted = False

    def seed(self, item: str, info: RecipeInfo) -> None:
        self._cache[normalize_item(item)] = info

    def known_dependencies(self, items: Iterable[str]) -> Iterable[str]:
        """Shortages first, then their ingredients from this attempt. No new reads."""
        level = dict.fromkeys(normalize_item(item) for item in items)
        seen = set()
        for _ in range(CRAFT_PREREQUISITE_MAX_DEPTH + 1):
            if not level:
                return
            yield from level
            seen.update(level)
            level = dict.fromkeys(
                name for key in level if (recipe := self._cache.get(key))
                for variant in recipe.variants for group in variant.ingredient_groups
                for item in group if (name := normalize_item(item)) not in seen
            )

    def get(self, item: str) -> RecipeInfo | None:
        key = normalize_item(item)
        if key in self._cache:
            return self._cache[key]
        if self.lookups >= self.budget:
            self.exhausted = True
            return None
        self.lookups += 1
        try:
            info = self._lookup(key)
        except Exception:
            info = None
        self._cache[key] = info
        return info


def inventory_pool(entries: Iterable[tuple[str | None, int]]) -> dict[str, int]:
    pool: dict[str, int] = {}
    for item, count in entries:
        if item and count > 0:
            key = normalize_item(item)
            pool[key] = pool.get(key, 0) + int(count)
    return pool


class PrerequisitePlanner:
    def __init__(self, book: RecipeBook, *, max_depth: int = CRAFT_PREREQUISITE_MAX_DEPTH):
        self.book = book
        self.max_depth = max_depth

    def resolve(self, pool: dict[str, int], item: str, count: int, *, table_item: str | None = None) -> PrerequisitePlan:
        """Plan crafting count of item; with table_item, craft one of it first, for a table-free workspace."""
        state = _State({normalize_item(key): value for key, value in pool.items() if value > 0})
        missing: list[dict[str, object]] = []
        if table_item is not None:
            made, short, _progress, partial = self._make(state, normalize_item(table_item), 1, 1, (), table_ok=False)
            if made is None:
                # No known recipe at all names the table itself as missing.
                missing.extend(short or [{"any_of": [normalize_item(table_item)], "need": 1, "have": 0}])
                # What the table would take stays taken, so the item's own
                # shortage is counted after it.
                state = partial or state
            else:
                state = made
        made, short, _progress, _partial = self._make(state, normalize_item(item), count, 0, (), table_ok=True)
        if made is None:
            missing.extend(short or [{"any_of": [normalize_item(item)], "need": count, "have": 0}])
        if missing:
            return PrerequisitePlan(ok=False, missing=tuple(_merge_missing(missing)))
        return PrerequisitePlan(ok=True, steps=tuple(made.steps))

    def _make(
        self, state: _State, item: str, count: int, depth: int, chain: tuple[str, ...], *, table_ok: bool,
    ) -> tuple[_State | None, list[dict[str, object]], bool, _State | None]:
        """Craft count more of item from the pool.

        Returns (new state | None, shortages, progress, partial state): on
        failure the partial state is the closest variant's takes.
        """
        info = self.book.get(item)
        if info is None:
            return None, [], False, None
        variants = [variant for variant in info.variants if table_ok or not variant.requires_table]
        variants.sort(key=lambda variant: (variant.requires_table, variant.width * variant.height))
        best: tuple[bool, int, list[dict[str, object]], _State] | None = None
        for variant in variants:
            crafts = ceil(count / variant.output_count)
            trial = state.copy()
            taken_before = trial.taken
            shortages: list[dict[str, object]] = []
            # One need per distinct ingredient group (three plank cells of a
            # pickaxe are one need of 3); narrow groups first, as the slot
            # allocator does, so a wide group does not take what a narrow one needs.
            needs: dict[tuple[str, ...], int] = {}
            for group in variant.ingredient_groups:
                if group:
                    key = tuple(normalize_item(option) for option in group)
                    needs[key] = needs.get(key, 0) + crafts
            drawn_by_group: dict[tuple[str, ...], set[str]] = {}
            for key in sorted(needs, key=len):
                trial, short, drawn = self._need_group(
                    trial, key, needs[key], depth + 1, chain + (item,), table_ok=table_ok)
                shortages.extend(short)
                drawn_by_group[key] = drawn
            restricted: list[tuple[str, ...] | None] = []
            for group in variant.ingredient_groups:
                if not group:
                    restricted.append(group)
                    continue
                drawn = drawn_by_group[tuple(normalize_item(option) for option in group)]
                restricted.append(tuple(option for option in group if normalize_item(option) in drawn) or group)
            if not shortages:
                crafted = crafts * variant.output_count
                trial.pool[item] = trial.pool.get(item, 0) + crafted - count
                trial.steps.append(PlannedCraft(
                    item=item,
                    count=count,
                    crafts=crafts,
                    crafted_count=crafted,
                    recipe=replace(info, variants=(replace(variant, ingredient_groups=tuple(restricted)),)),
                    requires_table=bool(variant.requires_table),
                ))
                return trial, [], True, None
            progress = trial.taken > taken_before
            score = (not progress, sum(int(entry["need"]) - int(entry["have"]) for entry in shortages), shortages, trial)
            if best is None or score[:2] < best[:2]:
                best = score
        if best is None:
            return None, [], False, None
        return None, best[2], not best[0], best[3]

    def _need_group(
        self, state: _State, group: tuple[str, ...], need: int, depth: int, chain: tuple[str, ...], *, table_ok: bool,
    ) -> tuple[_State, list[dict[str, object]], set[str]]:
        """Take need items of any option of group; craft the rest. Returns (state, shortages, options drawn)."""
        state = state.copy()
        drawn: set[str] = set()
        remaining = need
        for option in sorted((option for option in group if state.pool.get(option, 0) > 0),
                             key=lambda option: -state.pool[option]):
            taken = min(state.pool[option], remaining)
            if taken <= 0:
                continue
            state.pool[option] -= taken
            state.taken += taken
            remaining -= taken
            drawn.add(option)
            if remaining == 0:
                return state, [], drawn
        have = need - remaining
        shortage = {"any_of": list(group), "need": need, "have": have}
        if depth > self.max_depth or not any(value > 0 for value in state.pool.values()):
            return state, [shortage], drawn
        candidates = [option for option in dict.fromkeys(group) if option not in chain]
        # Options whose own recipe is directly fed by the pool come first, so a
        # wide group (every plank kind) does not spend the lookup budget on
        # kinds the inventory has nothing for.
        direct = [option for option in candidates if self._directly_fed(state, option, table_ok)]
        ordered = direct + [option for option in candidates if option not in direct]
        best: tuple[bool, int, list[dict[str, object]]] | None = None
        for option in ordered:
            made, short, progress, _partial = self._make(state, option, remaining, depth, chain, table_ok=table_ok)
            if made is not None:
                return made, [], drawn | {option}
            if progress and short:
                score = (False, sum(int(entry["need"]) - int(entry["have"]) for entry in short), short)
                if best is None or score[:2] < best[:2]:
                    best = score
        if best is not None:
            return state, best[2], drawn
        return state, [shortage], drawn

    def _directly_fed(self, state: _State, item: str, table_ok: bool) -> bool:
        info = self.book.get(item)
        if info is None:
            return False
        for variant in info.variants:
            if variant.requires_table and not table_ok:
                continue
            groups = [group for group in variant.ingredient_groups if group]
            if groups and all(any(state.pool.get(normalize_item(option), 0) > 0 for option in group) for group in groups):
                return True
        return False


def _merge_missing(entries: list[dict[str, object]]) -> list[dict[str, object]]:
    merged: dict[tuple[str, ...], dict[str, object]] = {}
    for entry in entries:
        key = tuple(entry["any_of"])
        if key in merged:
            merged[key]["need"] = int(merged[key]["need"]) + int(entry["need"])
            merged[key]["have"] = int(merged[key]["have"]) + int(entry["have"])
        else:
            merged[key] = {"any_of": list(key), "need": int(entry["need"]), "have": int(entry["have"])}
    return list(merged.values())
