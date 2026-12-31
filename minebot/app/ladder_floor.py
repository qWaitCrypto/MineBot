"""Default and recovery work on the Agent's ladder.

The Body can mount default projects below the Agent's own items. Each item
describes its conditions in world facts. Decision checks them at each review.
Removing or retiring a default prevents it from being mounted again in the
same world. A completed default can become relevant again if its result is
lost. Death recovery has a separate entry point.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Mapping, Union

from minebot.app import guards
from minebot.app.life_profile import (BODY_OWNER, FLOOR_AUTHOR, LadderFull, LifeProfileError, body_item,
                                      normalize_project, project_from_template)

# Skill templates are mounted by the Agent with its own conditions.
# Explicit callers can still provide floor entries. Recovery is separate.
FloorEntry = Union[str, Mapping[str, Any]]
FLOOR_SETS: dict[str, dict[str, tuple[FloorEntry, ...]]] = {
    "autonomous": {}, "follow": {}, "standby": {},
}
PHASE_ORDER = ("day", "dusk", "night", "nether", "end")


def floor_entry(entry: FloorEntry) -> dict[str, Any]:
    """The item a floor entry puts on, before the template is read: {id, template} for a bare
    "<skill>/<item id>", or the entry's own fields over the template it names."""
    if isinstance(entry, str):
        return {"id": entry.split("/", 1)[1], "template": entry}
    return dict(entry)


def floor_items(relationship: str) -> tuple[FloorEntry, ...]:
    """Every default item of a relationship state, phase by phase."""
    sets = FLOOR_SETS.get(relationship) or {}
    return tuple(ref for phase in PHASE_ORDER for ref in sets.get(phase, ()))


FLOOR_ITEMS = floor_items("autonomous")
RELATIONSHIPS = tuple(FLOOR_SETS)
RECOVER_ID = "recover-drops"
# Expire the proposed job independently of the unknown time the area has been loaded.
RECOVERY_OFFER_S = 300.0
# Archive reasons after which an item may come back: it completed, or its last
# run ended without completing so long ago that the ladder made room (written
# "set_aside_room" in older logs).  Removal and "done" are the Agent's.
_MAY_RETURN = {"completed", "ended_room", "set_aside_room"}


def relationship_of(profile: Mapping[str, Any]) -> str:
    value = str((profile or {}).get("relationship") or "autonomous").split(":", 1)[0].strip().lower()
    return value if value in FLOOR_SETS else "autonomous"


def _floor_path(store: Any) -> Path:
    return Path(str(store.path) + ".floor.json")


def _read_state(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        value = {}
    if not isinstance(value, dict):
        value = {}
    return {"mounted": list(value.get("mounted") or []), "declined": list(value.get("declined") or []),
            "rejected": value.get("rejected") if isinstance(value.get("rejected"), dict) else {},
            "recover": value.get("recover") if isinstance(value.get("recover"), dict) else None}


def _write_state(path: Path, state: Mapping[str, Any], errors: list[str]) -> None:
    try:
        path.write_text(json.dumps(state), encoding="utf-8")
    except OSError as exc:
        errors.append(f"floor state: {exc}"[:200])


def _note(skill: str, relationship: str) -> str:
    return (f"A default job ({relationship}) from the Skill {skill}, put on by the Body so it keeps working while "
            "you plan; change it, put your own jobs above it, or remove it to keep it off in this world.")


def resume_body_items(store: Any, why: str) -> list[str]:
    """The Body's own items the Agent paused come back at dawn and at dusk.

    A pause is the Agent's word for now. Kept for good, the Body's defaults
    stayed off while the Agent thought about other things and the Body stood
    with only "stay" on its menu."""
    record = store.read()
    revision = int(record.get("revision") or 0)
    resumed: list[str] = []
    for item in (record.get("profile") or {}).get("projects") or []:
        if not (isinstance(item, Mapping) and body_item(item) and item.get("status") == "paused"):
            continue
        try:
            committed = store.update_project("upsert", {"id": item["id"], "status": "active"},
                                             expected_revision=revision, reason=why, author=FLOOR_AUTHOR)
        except LifeProfileError:
            continue
        revision = int(committed.get("revision") or revision)
        resumed.append(str(item["id"]))
    return resumed


def mount_floor(store: Any, items: tuple[FloorEntry, ...] | None = None, *, now: float | None = None,
                facts: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Put on the default items missing from the ladder; take off an expired recovery offer."""
    now = time.time() if now is None else now
    path = _floor_path(store)
    state = _read_state(path)
    record = store.read()
    revision = int(record.get("revision") or 0)
    profile = record.get("profile") or {}
    relationship = relationship_of(profile)
    if items is None:
        items = floor_items(relationship)
    on = {str(item.get("id")) for item in profile.get("projects") or [] if isinstance(item, Mapping)}
    archive = getattr(store, "_archive", {}) or {}
    newly_declined: list[str] = []
    put: list[str] = []
    removed: list[str] = []
    errors: list[str] = []
    rejected = []
    room = None
    changed = False
    for item_id in list(state["mounted"]):
        if item_id in on:
            continue
        why = (archive.get(item_id) or {}).get("why")
        if why not in _MAY_RETURN:
            # Gone without completing: the Agent removed it or marked it done.
            state["mounted"].remove(item_id)
            changed = True
            if item_id not in state["declined"]:
                state["declined"].append(item_id)
                newly_declined.append(item_id)
    recover = state.get("recover")
    if recover and now - float(recover.get("at") or 0) > RECOVERY_OFFER_S:
        state["recover"] = None
        changed = True
        if RECOVER_ID in on:
            try:
                committed = store.update_project("remove", {"id": RECOVER_ID}, expected_revision=revision,
                                                 reason="the five-minute recovery offer expired", author=FLOOR_AUTHOR)
                revision = int(committed.get("revision") or revision)
                removed.append(RECOVER_ID)
            except LifeProfileError as exc:
                errors.append(f"{RECOVER_ID}: {exc}"[:200])
    # Put on before the owner was written on the item: it is still the Body's.
    unmarked = [item for item in profile.get("projects") or [] if isinstance(item, Mapping)
                and (item.get("id") in state["mounted"] or (item.get("id") == RECOVER_ID and state.get("recover")))
                and not body_item(item)]
    for item in unmarked:
        try:
            committed = store.update_project("upsert", {"id": item["id"], "owner": BODY_OWNER},
                                             expected_revision=revision, reason="the Body's own default item",
                                             author=FLOOR_AUTHOR)
            revision = int(committed.get("revision") or revision)
        except LifeProfileError as exc:
            errors.append(f"{item['id']}: {exc}"[:200])
    for entry in items:
        given = floor_entry(entry)
        item_id, ref = str(given["id"]), str(given["template"])
        skill = ref.split("/", 1)[0]
        if item_id in on or item_id in state["declined"]:
            continue
        # Profile edits change the revision; a run ending only changes the log.
        previous = state["rejected"].get(item_id)
        if previous and previous["revision"] == revision and previous["entry"] == given:
            if not previous["full"]:
                continue
            if room is None:
                room = store.has_project_room(record)
            if not room:
                continue
        project = None
        try:
            project = project_from_template({**given, "note": _note(skill, relationship), "owner": BODY_OWNER})
            committed = store.update_project("upsert", project, expected_revision=revision,
                                             reason=f"default item ({relationship}): {ref}", author=FLOOR_AUTHOR)
        except LifeProfileError as exc:
            errors.append(f"{ref}: {exc}"[:200])
            full = isinstance(exc, LadderFull)
            state["rejected"][item_id] = {"revision": revision, "entry": given, "full": full}
            changed = True
            workable = None
            if full and facts is not None:
                from minebot.app import ledger

                candidate = normalize_project(project, profile)
                [need] = ledger.needs_view(facts, {"projects": [candidate]})
                workable = ledger.workable(need)
            rejected.append({"item_id": item_id, "template": ref, "revision": revision,
                             "reason": str(exc)[:200], "workable": workable})
            continue
        state["rejected"].pop(item_id, None)
        revision = int(committed.get("revision") or revision)
        put.append(item_id)
        if item_id not in state["mounted"]:
            state["mounted"].append(item_id)
        changed = True
    if changed:
        _write_state(path, state, errors)
    return {"put": put, "declined": newly_declined, "removed": removed, "errors": errors, "rejected": rejected}


def mount_recovery(store: Any, dimension: Any, position: Any, *, now: float | None = None) -> str | None:
    """After a death: the item that walks back to the death place and picks up what lies there."""
    now = time.time() if now is None else now
    try:
        x, y, z = (round(float(value)) for value in list(position)[:3])
    except (TypeError, ValueError, OverflowError):
        return None
    realm = guards.dimension_of({"dimension": dimension})
    if realm is None:
        return None
    in_realm = {"dimension": realm}
    condition = ({"all": [in_realm, {"daylight": ["day", "dusk", "night"]}]}
                 if realm == "overworld" else in_realm)
    where = f"({x}, {y}, {z}) in {dimension}"
    code = (f"if not move_to(pos={[x, y, z]}, radius=2, timeout_s=150, "
            f"intent='the Body stands within 2 blocks of ({x}, {y}, {z})'):\n"
            "    return\n"
            "found = pickup_items(radius=8, intent='the items lying within 8 blocks of the Body are in the inventory')\n"
            "handoff('Pickup: ' + str(found.reason) + '. Check what made it back and what remains.')")
    project = {"id": RECOVER_ID, "intent": f"the things the Body dropped when it died at {where} are back in the inventory",
               "when": (f"the trip to {where} is worth the risk, the approach is clear of hostiles and "
                        "there may still be items to recover"),
               "where": condition, "require_where": True,
               "program": {"code": code}, "owner": BODY_OWNER,
               "note": ("An offer for five minutes. Drops can disappear after about five minutes in a loaded "
                        "area. Remove this offer if the trip is not worthwhile.")}
    path = _floor_path(store)
    state = _read_state(path)
    revision = int(store.read().get("revision") or 0)
    try:
        store.update_project("upsert", project, expected_revision=revision,
                             reason=f"died at {where}", author=FLOOR_AUTHOR, before=None)
    except LifeProfileError:
        return None
    state["recover"] = {"at": now, "where": where}
    _write_state(path, state, [])
    return RECOVER_ID
