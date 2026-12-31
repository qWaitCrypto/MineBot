"""What the game makes a creature able to do, as its entity fact says.

The numbers are the Java mechanism table's (Mobs), each from the game's own
goals and attributes; this module only reads them off the fact and holds no
game number of its own.
"""

from collections.abc import Mapping
from typing import Any

from minebot.body.combat_facts import fuse_ticks


def _read(mob: Mapping[str, Any], key: str) -> object:
    """One field of the creature's fact."""
    return mob.get(key)


def _number(value: object) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def melee_reach(mob: Mapping[str, Any]) -> float:
    """Centre to centre, how near its blow lands on the Body (strikes_within); 0 if it does not strike."""
    return _number(_read(mob, "strikes_within"))


def within_blow(mob: Mapping[str, Any]) -> bool:
    """The mob has sight and the Body is inside its reach. No claim its next blow is charged."""
    reach = melee_reach(mob)
    if reach <= 0 or mob.get("eye_to_body_clear", mob.get("in_sight")) is False:
        return False
    if isinstance(mob.get("melee_contact"), bool):
        return mob["melee_contact"]
    # nearest_dist measures the Body's reach into the hitbox. The other
    # direction uses positions. A dual-mode contact boundary is strict.
    d2 = mob.get("dist2")
    if not isinstance(d2, (float, int)):
        d = mob.get("dist", mob.get("distance"))
        if not isinstance(d, (float, int)) or d < 0:
            return False
        d2 = d * d
    return 0 <= d2 < reach * reach if shoots(mob) else 0 <= d2 <= reach * reach


def shoots(mob: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Its shooting (range, every_s, needs_sight, hurt, volley), or None."""
    value = _read(mob, "shoots")
    return value if isinstance(value, Mapping) else None


def blast(mob: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Its blast (swells_within, stops_beyond, fuse_left_s, power, hurts_within, needs_sight), or None."""
    value = _read(mob, "blast")
    return value if isinstance(value, Mapping) else None


def reach(mob: Mapping[str, Any]) -> float:
    """How far from it any of its attacks reaches now: its blow, its shots,
    its blast or its area attack, the farthest of them."""
    shot, boom = shoots(mob), blast(mob)
    return max(melee_reach(mob), _number(shot.get("range")) if shot else 0.0,
               _number(boom.get("hurts_within")) if boom else 0.0, _number(_read(mob, "area_within")))


def dodge_reach(mob: Mapping[str, Any]) -> float:
    """A push can throw the player even when no direct damage is due."""
    return max(reach(mob), _number(_read(mob, "pushes_within")))


def comes_to_hurt(mob: Mapping[str, Any]) -> bool:
    """It hurts the Body by coming to it: it strikes in melee or blows itself up beside it."""
    return melee_reach(mob) > 0.0 or blast(mob) is not None



def body_blow(mob: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The Body's own blow on it with what it holds (body_blow: hurt, every_s, blows_to_kill, kill_s, and when the
    weapon breaks before it dies weapon_breaks_after and bare_hand_hurt), or None."""
    value = _read(mob, "body_blow")
    return value if isinstance(value, Mapping) else None


def _blow_number(mob: Mapping[str, Any], key: str) -> float | None:
    blow = body_blow(mob)
    value = blow.get(key) if blow else None
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else None


def blows_to_kill(mob: Mapping[str, Any]) -> int | None:
    """How many blows the Body's weapon, then its bare hand once the weapon breaks, kill it with, when the Body says."""
    value = _blow_number(mob, "blows_to_kill")
    return int(value) if value is not None else None


def kill_s(mob: Mapping[str, Any]) -> float | None:
    """How many seconds those blows take at the recharge of what the Body holds, when the Body says."""
    return _blow_number(mob, "kill_s")


def blow_with_item(mob: Mapping[str, Any], item: str | None) -> Mapping[str, Any] | None:
    by_item = _read(mob, "blow_by_item")
    blow = by_item.get("bare_hand" if item is None else item.removeprefix("minecraft:")) if isinstance(by_item, Mapping) else None
    return blow if isinstance(blow, Mapping) else None


def kill_s_with(mob: Mapping[str, Any], item: str | None) -> float | None:
    """The same recharge estimate for the item the call draws, not necessarily the selected one."""
    return kill_s({"body_blow": blow_with_item(mob, item)})


def blows_with(mob: Mapping[str, Any], item: str | None) -> int | None:
    """How many blows the Body kills it with holding this item (None: the bare hand), as the Body counts them for each
    weapon it carries (blow_by_item); None when the Body does not say."""
    return blows_to_kill({"body_blow": blow_with_item(mob, item)})


def weapon_breaks_after(mob: Mapping[str, Any]) -> int | None:
    """After which blow the weapon breaks, when that comes before the creature dies."""
    value = _blow_number(mob, "weapon_breaks_after")
    return int(value) if value is not None else None


def bare_hand_hurt(mob: Mapping[str, Any]) -> float | None:
    """What a bare-handed blow takes from it, after armour, when the weapon breaks before it dies."""
    return _blow_number(mob, "bare_hand_hurt")


__all__ = ["blow_with_item", "bare_hand_hurt", "blast", "blows_to_kill", "blows_with", "body_blow", "comes_to_hurt",
           "fuse_ticks", "kill_s", "kill_s_with", "melee_reach", "reach", "shoots", "weapon_breaks_after", "within_blow"]
