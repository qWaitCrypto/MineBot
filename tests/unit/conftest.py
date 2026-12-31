"""Unit-test fixtures written before the entity fact carried the mechanism
table's fields (strikes_within, shoots, blast, area_within): a creature named
by its type or name gets what tests/fixtures/mob_facts.json (copied from the
Java table, Mobs) says for that kind, unless the fixture says otherwise. Its
pace (moves_at) is left to each fixture: several say a mob with no pace on
purpose."""

import json
from pathlib import Path

import pytest

from minebot.body import mob_facts

# The first frame a BodyLoop builds reads the posture, whose skill defaults import the
# skill catalog (and with it the tasks, projection and brain modules) on first use. Tests that
# give the monitor half a second would be timing that cold import, several hundred ms where
# bytecode is not written, instead of the monitor. Import it here, before any test runs.
import minebot.app.body_loop  # noqa: E402,F401
import minebot.app.skills  # noqa: E402,F401

_TABLE = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "mob_facts.json").read_text())
JAVA_MOBS = _TABLE["mobs"]
_PERCHED = {5, 6, 7}


def _kind(mob):
    raw = str(mob.get("type") or mob.get("name") or "")
    return raw.lower().removeprefix("minecraft:").replace(" ", "_")


@pytest.fixture(autouse=True)
def _java_mechanism_table(monkeypatch):
    plain = mob_facts._read

    def read(mob, key):
        value = plain(mob, key)
        if value is not None:
            return value
        kind = _kind(mob)
        if kind == "ender_dragon":
            phase = mob.get("phase_id")
            if phase in _PERCHED:
                return _TABLE["perched_dragon_area_within"] if key == "area_within" else None
            # Mobs.shots only reports this attack during STRAFE_PLAYER.
            if phase != 1 and key == "shoots":
                return None
        return JAVA_MOBS.get(kind, {}).get(key)

    monkeypatch.setattr(mob_facts, "_read", read)
