"""What each status effect does to the Body, by the game's rules (MobEffect
subclasses and their attribute modifiers), said as a player reads the effect
icons: the effect, the time left, and what it does meanwhile."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any


def _every(ticks: int, level: int) -> str:
    """One tick of a periodic effect: its base interval halves with each level."""
    seconds = max(1, ticks >> (level - 1)) / 20
    return f"{seconds:g} second{'' if seconds == 1 else 's'}"


# Effect id (without "minecraft:") -> what it does at a level (amplifier + 1).
EFFECT_WORDS: dict[str, Callable[[int], str]] = {
    "poison": lambda n: f"it loses 1 health every {_every(25, n)}, down to 1 health; moving does not end the effect, and other harm can still kill it",
    "wither": lambda n: f"it loses 1 health every {_every(40, n)}, and this can kill; moving does not end the effect",
    "regeneration": lambda n: f"it heals 1 health every {_every(50, n)}",
    "slowness": lambda n: f"it walks {15 * n}% slower",
    "speed": lambda n: f"it walks {20 * n}% faster",
    "weakness": lambda n: f"its melee blows deal {4 * n} less",
    "strength": lambda n: f"its melee blows deal {3 * n} more",
    "resistance": lambda n: f"it takes {min(100, 20 * n)}% less damage",
    "fire_resistance": lambda n: "fire and lava do not hurt it",
    "mining_fatigue": lambda n: "it breaks blocks far slower",
    "haste": lambda n: f"it breaks blocks {20 * n}% faster",
    "hunger": lambda n: "its hunger drains faster",
    "blindness": lambda n: "it sees only a few blocks and cannot sprint",
    "darkness": lambda n: "its sight darkens in pulses",
    "nausea": lambda n: "its view wobbles",
    "levitation": lambda n: f"it floats up about {0.9 * n:g} blocks a second; when it ends the Body falls from there",
    "slow_falling": lambda n: "it falls slowly and takes no fall damage",
    "jump_boost": lambda n: f"it jumps higher and a fall hurts only from {3 + n} blocks",
    "absorption": lambda n: f"{4 * n} extra health is lost before its own",
    "health_boost": lambda n: f"its health can rise to {20 + 4 * n}",
    "water_breathing": lambda n: "its air does not run out under water",
    "conduit_power": lambda n: "its air does not run out under water and it breaks blocks faster there",
    "dolphins_grace": lambda n: "it swims faster",
    "night_vision": lambda n: "it sees in the dark",
    "invisibility": lambda n: "mobs notice it only close by",
    "glowing": lambda n: "it is seen through blocks",
    "saturation": lambda n: "its hunger fills",
    "instant_damage": lambda n: "it took its harm at once; this does not last",
    "instant_health": lambda n: "it healed at once; this does not last",
    "bad_omen": lambda n: "entering a village with it starts a raid",
    "raid_omen": lambda n: "a raid starts where the Body stands when it runs out",
    "trial_omen": lambda n: "trial spawners near it turn ominous",
    "hero_of_the_village": lambda n: "villagers trade with it for less",
    "oozing": lambda n: "slimes come out where it dies",
    "weaving": lambda n: "cobwebs spread where it dies",
    "wind_charged": lambda n: "a burst of wind comes out where it dies",
    "infested": lambda n: "silverfish can come out of it when hurt",
}

# The damage a periodic effect deals, and the effect that deals it.
EFFECT_DAMAGE = {"magic": "poison", "wither": "wither"}


def active_effects(raw: Any) -> list[tuple[str, int, int]]:
    """(id without "minecraft:", level, ticks left; -1 without end) for each readable effect."""
    found = []
    for effect in raw if isinstance(raw, list) else ():
        if isinstance(effect, Mapping) and isinstance(effect.get("id"), str):
            amplifier, ticks = effect.get("amplifier"), effect.get("duration")
            found.append((effect["id"].removeprefix("minecraft:"),
                          (amplifier if isinstance(amplifier, int) else 0) + 1,
                          ticks if isinstance(ticks, int) else -1))
    return found


def periodic_damage_words(raw: Any, health: object) -> str:
    """Ticks count down. Do not round the final partial interval up to a hit."""
    words = []
    for name, level, ticks in active_effects(raw):
        if name not in ("wither", "poison") or ticks == 0:
            continue
        period = max(1, (40 if name == "wither" else 25) >> (level - 1))
        if ticks < 0:
            words.append(f"{name}: duration unknown.")
            continue
        hits = ticks // period
        note = f"{name}: {ticks / 20:g}s left, up to {hits} more base damage"
        if name == "poison":
            note += " (cannot kill alone)"
        elif hits and isinstance(health, (int, float)):
            note += f" ({max(0., health - hits):.2f} HP if all land without recovery or mitigation)"
        words.append(note + ".")
    return " ".join(words)


def effect_words(raw: Any) -> list[str]:
    """Each active effect as "poison 2, 18 seconds left: what it does"."""
    words = []
    for name, level, ticks in active_effects(raw):
        said = name.replace("_", " ") + (f" {level}" if level > 1 else "")
        left = "with no end" if ticks < 0 else f"{ticks // 20} second{'' if ticks // 20 == 1 else 's'} left"
        does = EFFECT_WORDS.get(name)
        words.append(f"{said}, {left}" + (f": {does(level)}" if does else ""))
    return words


def has_effect(raw: Any, name: str) -> bool:
    return any(found == name for found, _, _ in active_effects(raw))


def resists_fire(resistant: object, effects: Any) -> bool:
    return resistant is True or has_effect(effects, "fire_resistance")


def burning_words(active: object, ticks: object, resistant: object, effects: Any) -> str:
    """The remaining burn and its health cost (vanilla Entity.baseTick)."""
    if active is not True:
        return ""
    left = f" about {max(0, int(ticks)) / 20:g} seconds" if isinstance(ticks, (int, float)) else ""
    immune = resists_fire(resistant, effects)
    consequence = ", but fire resistance stops the damage" if immune else ": it loses 1 health every second while it burns"
    if not immune:
        consequence += (f" (up to {int(ticks) // 20} more base damage at this duration)"
                        if left and ticks > 0 else " (remaining duration unknown)")
    return f"on fire{left}{consequence}"
