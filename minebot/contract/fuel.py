"""One burn table in normal furnace seconds, ordered by default spending preference."""
from math import ceil

# Crimson and warped wood can be crafted but do not burn.
_WOOD = ("oak", "spruce", "birch", "jungle", "acacia", "dark_oak", "mangrove", "cherry", "pale_oak")
# Vanilla 26.1.2 FuelValues. A furnace fuel slot holds just one of these.
WOODEN_TOOLS = tuple(f"wooden_{tool}" for tool in ("shovel", "sword", "spear", "hoe", "axe", "pickaxe"))
SINGLE_SLOT_FUELS = frozenset((*WOODEN_TOOLS, "lava_bucket"))
FUEL_BURN_SECONDS = {
    "coal": 80.0,
    "charcoal": 80.0,
    "coal_block": 800.0,
    **{f"{wood}_planks": 15.0 for wood in (*_WOOD, "bamboo")},
    "stick": 5.0,
    "bamboo": 2.5,
    "dried_kelp_block": 200.0,
    **{f"{wood}_log": 15.0 for wood in _WOOD},
    "bamboo_block": 15.0,
    "blaze_rod": 120.0,
    "lava_bucket": 1000.0,
    **dict.fromkeys(WOODEN_TOOLS, 10.0),
}
FUEL_SELECTION_ORDER = tuple(FUEL_BURN_SECONDS)
# Also tools or progression ingredients. Keep them in physical capacity and
# allow explicit use, without converting them implicitly in a generic load.
EXPLICIT_FUELS = SINGLE_SLOT_FUELS | {"blaze_rod"}


def select_fuel(counts: dict[str, int], seconds_needed: float, *, automatic: bool = False) -> tuple[str, int] | None:
    if seconds_needed <= 0:
        return None
    normalized_counts = _normalize_counts(counts)
    for fuel in FUEL_SELECTION_ORDER:
        if automatic and fuel in EXPLICIT_FUELS:
            continue
        seconds_per_item = FUEL_BURN_SECONDS[fuel]
        required_count = max(1, ceil(seconds_needed / seconds_per_item))
        if required_count > 1 and fuel in SINGLE_SLOT_FUELS:
            continue
        if normalized_counts.get(fuel, 0) >= required_count:
            return (fuel, required_count)
    return None


def _normalize_counts(counts: dict[str, int]) -> dict[str, int]:
    normalized: dict[str, int] = {}
    for raw_item, raw_count in counts.items():
        try:
            count = int(raw_count or 0)
        except (TypeError, ValueError):
            continue
        if count <= 0:
            continue
        item = str(raw_item).removeprefix("minecraft:").strip().lower()
        normalized[item] = normalized.get(item, 0) + count
    return normalized
