"""The need ledger: what each need lacks, where the nearest known source is, whether it can be
worked on now, and how it was last tried.

A need is an item of the plan ladder in the Agent's life profile (or one of the Body's own
default items): what it says, the condition it fits under, its how (a program), and,
when the Agent writes them, a measure (what to count and the target) and a pace. The
program writes its own part of each need apart from the Agent's (state), and only counts:
have, target and gap are arithmetic over the Body's facts and the world it remembers. A need
with a measure closes when its count reaches the target and opens again when it falls short;
whether a run met the need is Decision's, read against the need's own words. Which need to work on is Decision's too, read from each need's gap and its last tries;
the Agent's order is the order the needs are said in.

Every reader takes the needs from needs_view: the frame (fact_view.with_needs), the options
(reflex_question.ladder_options), and the deviations the wake channel reads (ledger_deviations).
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping

from minebot.app import guards
from minebot.app import life_profile
from minebot.app import wake_channel
from minebot.contract.food import FOOD
from minebot.contract.block_products import BLOCK_PRODUCTS
from minebot.contract.drops import MAX_PICKUP_RADIUS, drop_samples, dropped_items
from minebot.contract.messages import sample_metadata

# The option key of a need; project_<id>, its earlier name, is still taken when chosen.
NEED_PREFIX = "need_"
ITEM_PREFIXES = (NEED_PREFIX, "project_")
# The deviations of the ledger the wake channel reads; the wake
# channel names them, with Decision calling the Agent during its own call.
DEVIATION_KINDS = wake_channel.DEVIATIONS
# Ends that are no try on the need: the Agent took the Body over (yielded) or paused the run itself.
NOT_TRIES = ("yielded", "paused")
# How many needs a nothing-workable fact names with why.
NAMED_NEEDS = 4
# The kept view's answer to steps_in_hand.
STEPS_IN_HAND = "steps_in_hand"
# The kept view's record of the needs in hand when running_low was last said.
LOW_SAID = "low_said"
# The low-water mark: the Agent's turn takes up to about a minute from its wake to its first write on the
# ledger (the 75th percentile on long runs). Work known to end sooner runs out before the next needs land.
LOW_WATER_S = 60.0

_STATE_WORDS = {
    "invalid_program": "Its program could not run with the arguments it supplied.",
    "running": "It runs now.",
    "suspended": "Suspended. No resume offer now.",
    "stopping": "Stopping. The last action may still be in flight.",
    "unsettled": "Open attempt. Current activity unconfirmed.",
    "stalled": "Its last run stalled, and nothing its conditions read has changed since.",
    "failed": "Its last run did not complete, and nothing its conditions read has changed since it ended.",
    "put_down": "It was put down, and starting it now would be the attempt its last run ended on.",
    "completed": "Its last run completed.",
    "stopped_by_agent": "The Agent stopped its last run itself; it waits until the Agent changes it.",
    "ran_once": "It was made from one call, and that call's run has ended.",
}


def attempt_state(logged: str, live: Mapping[str, Any] | None,
                  method_revision: int | None) -> tuple[str, Any]:
    """Join only the current method. Missing live evidence never grants a new start."""
    if live and (live.get("method_revision") is None or live["method_revision"] == method_revision):
        status = live["status"]
        if status == "suspended":
            return status, live.get("resume_after")
        return ("stopping" if status == "stopping" else "running"), None
    return ("unsettled" if logged == "running" else logged), None


def need_key(need_id: Any) -> str:
    """The option a need is offered under."""
    return f"{NEED_PREFIX}{need_id}"


def chosen_need(choice: Any) -> str | None:
    """The need an option names (need_<id>, or project_<id> as before), or None."""
    text = str(choice or "")
    for prefix in ITEM_PREFIXES:
        if text.startswith(prefix) and len(text) > len(prefix):
            return text[len(prefix):]
    return None


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _dimension(value: Any) -> str | None:
    from minebot.app.world_record import dimension_id

    return dimension_id(value)


def _point(value: Any) -> tuple[float, float, float] | None:
    if isinstance(value, (list, tuple)) and len(value) == 3 and all(_number(part) for part in value):
        return float(value[0]), float(value[1]), float(value[2])
    return None


def _live(entries: Iterable[Any], kind: str) -> list[Mapping[str, Any]]:
    return [entry for entry in entries or () if isinstance(entry, Mapping) and entry.get("kind") == kind
            and not entry.get("gone")]


def storage_totals(entries: Iterable[Any]) -> dict[str, Any]:
    """The inventory evidence of this sample, before the nearby-place display is shortened."""
    items: dict[str, int] = {}
    complete = True
    for entry in _live(entries, "container"):
        if not isinstance(entry.get("items"), Mapping):
            continue
        complete &= entry.get("complete") is not False
        for key, count in entry["items"].items():
            if isinstance(count, int) and not isinstance(count, bool) and count > 0:
                items[key] = items.get(key, 0) + count
    return {"items": items, "complete": complete}


def measure_reading(measure: Any, facts: Mapping[str, Any],
                    entries: Iterable[Any] = ()) -> dict[str, Any] | None:
    """have, target and gap of a need's measure on these facts; None when the facts do not
    say what it counts. An item is counted in the inventory, and in the containers the
    world record remembers holding it when the measure includes the stored ones; a fact
    (life_profile.MEASURED_FACTS) is the number the Body's facts say (y: the height it
    stands at); with a box, the blocks of that kind standing in the box as the Body last
    read it (measured_boxes). The gap is how many the count is short of the target."""
    if isinstance(measure, Mapping) and isinstance(measure.get("holds"), Mapping):
        # A state of the world as the done test: held is gap 0, not held gap 1, unknown no reading.
        verdict = guards.verdict(measure["holds"], facts)
        if verdict == guards.HOLDS:
            return {"have": 1, "target": 1, "gap": 0, "holds": True}
        if verdict == guards.DOES_NOT_HOLD:
            return {"have": 0, "target": 1, "gap": 1, "holds": False}
        return None
    if not isinstance(measure, Mapping) or not isinstance(measure.get("count"), str):
        return None
    target = measure.get("target")
    if not _number(target):
        return None
    name = measure["count"]
    reading: dict[str, Any] = {}
    if name in life_profile.MEASURED_FACTS:
        value = guards.height(facts) if name == "y" else facts.get(name)
        if not _number(value):
            return None
        have = value
    elif measure.get("box") is not None:
        read = _box_read(measure, facts)
        if read is None or (read.get("unread") and not read.get("blocks")):
            return None
        if props := measure.get("properties"):
            result = next((r for r in read.get("filtered", ())
                           if r["count"] == name and r["properties"] == props), None)
            if result is None or result["unknown"] or read.get("unread"):
                return None
            have = result["have"]
        else:
            have = guards.counted_items(name, read["blocks"])
        if read.get("unread"):
            reading["whole"] = False
    else:
        found = guards.item_count(name, facts)
        if found is None:
            return None
        have, whole = found
        if not whole:
            reading["whole"] = False
        if measure.get("include_stored"):
            stock = facts.get("storage_totals")
            if not isinstance(stock, Mapping):
                stock = storage_totals(entries)
            stored = guards.counted_items(name, stock["items"])
            if not stock["complete"]:
                reading["whole"] = False
                reading["storage_partial"] = True
            reading["stored"] = stored
            have += stored
    return {"have": have, "target": target, "gap": max(0, target - have), **reading}


def box_cells(box: Any) -> list[tuple[int, int, int]]:
    """Every cell of a box, both corners inside."""
    low, high = box
    return [(x, y, z) for y in range(low[1], high[1] + 1) for z in range(low[2], high[2] + 1)
            for x in range(low[0], high[0] + 1)]


def boxes_to_read(facts: Mapping[str, Any], profile: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    """The boxes the needs' measures count blocks in, each once, that lie in the dimension
    the Body is in. Only an explicit end check needs to read a paused item's box."""
    background = profile is None
    if profile is None:
        profile = facts.get("life_profile") if isinstance(facts.get("life_profile"), Mapping) else {}
    here = _dimension(facts.get("dimension"))
    out: list[dict[str, Any]] = []
    for project in profile.get("projects") or ():
        if not isinstance(project, Mapping) or (background and project.get("status") == "paused"):
            continue
        measure = project.get("measure")
        if not isinstance(measure, Mapping) or measure.get("box") is None:
            continue
        where = _dimension(measure.get("dimension")) or here
        if where is None or where != here:
            continue
        corners = [list(corner) for corner in measure["box"]]
        box = next((b for b in out if b["box"] == corners), None)
        if box is None:
            box = {"box": corners, "dimension": where}
            out.append(box)
        if props := measure.get("properties"):
            query = {"count": measure["count"], "properties": props}
            if query not in box.setdefault("filters", []):
                box["filters"].append(query)
    return out


def box_reading(box: Mapping[str, Any], cells: Iterable[Any]) -> dict[str, Any]:
    """One read of a box (boxes_to_read) as the measures count it: how many cells hold each
    block, and how many could not be read."""
    blocks: dict[str, int] = {}
    filtered = [dict(query, have=0, unknown=False) for query in box.get("filters", ())]
    read = 0
    sample = None
    same_sample = True
    for cell in cells:
        kind = cell.get("type") if isinstance(cell, Mapping) else None
        if not isinstance(kind, str) or cell.get("state") == "UNKNOWN":
            continue
        capture = sample_metadata(cell)
        if sample is None:
            sample = capture
        elif capture != sample:
            same_sample = False
        read += 1
        name = kind.removeprefix("minecraft:")
        blocks[name] = blocks.get(name, 0) + 1
        for result in filtered:
            if not guards.counted_items(result["count"], {name: 1}):
                continue
            props, wanted = cell.get("properties"), result["properties"]
            if not isinstance(props, Mapping) or any(props.get(k) is None for k in wanted):
                result["unknown"] = True
            elif all(str(props[k]).lower() == v for k, v in wanted.items()):
                result["have"] += 1
    return {"box": [list(corner) for corner in box["box"]], "dimension": box["dimension"], "blocks": blocks,
            **({"filtered": filtered} if filtered else {}),
            "unread": len(box_cells(box["box"])) - read, **({"sample": sample} if sample and same_sample else {})}


def box_sample(measure: Mapping[str, Any], facts: Mapping[str, Any]) -> Mapping[str, Any]:
    """Capture metadata when the box counts come from a single world snapshot."""
    return (_box_read(measure, facts) or {}).get("sample") or {}


def item_gaps(measure: Any, facts: Mapping[str, Any], reading: Mapping[str, Any] | None = None) -> dict[str, int]:
    """How many more of each required item would meet this measure on this sample.

    Zero means sufficient. Unknown amounts, optional inputs and goals about the world are absent.
    """
    if not isinstance(measure, Mapping) or facts.get("stale") or facts.get("missing"):
        return {}
    if "holds" in measure:
        return guards.required_item_gaps(measure["holds"], facts)
    name = measure.get("count")
    if not name or name in life_profile.MEASURED_FACTS or measure.get("box") is not None:
        return {}
    if reading is None:
        reading = measure_reading(measure, facts, facts.get("remembered") or ())
    if not reading or reading.get("whole") is False or not math.isfinite(reading["gap"]):
        return {}
    return {name.removeprefix("minecraft:"): math.ceil(reading["gap"])}


def _box_read(measure: Mapping[str, Any], facts: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The Body's read of a measure's box in this frame (measured_boxes), or None."""
    box = [list(corner) for corner in measure["box"]]
    where = _dimension(measure.get("dimension")) or _dimension(facts.get("dimension"))
    for read in facts.get("measured_boxes") or ():
        if (isinstance(read, Mapping) and read.get("box") == box and isinstance(read.get("blocks"), Mapping)
                and _dimension(read.get("dimension")) == where):
            return read
    return None


# A possible product is evidence about a source, never a count or an action.
_SOURCES = {item: (*data.get("hunt", ()), *data.get("harvest", ())) for item, data in FOOD.items()}
_SOURCES.update(feather=("chicken",), flint=("gravel",), string=("spider", "cave_spider", "cobweb"),
                leather=("cow", "mooshroom"), arrow=("skeleton",), bone=("skeleton",),
                blaze_rod=("blaze",), ender_pearl=("enderman",), gunpowder=("creeper", "ghast"))


def _supplies(what: str, item: str) -> bool:
    return what == item or item in BLOCK_PRODUCTS.get(what, ()) or what in _SOURCES.get(item, ())


def _current_sources(facts: Mapping[str, Any]) -> tuple[dict[str, int], dict[str, str], dict[str, int]]:
    """Kinds reported in this frame. A moving hostile need not become a permanent map entry."""
    from minebot.app.reflex_question import current_entities
    from minebot.app.world_record import sightings_in

    seen: dict[str, int] = {}
    for group, what, _pos, count in sightings_in(facts):
        if group in ("ore", "crop"):
            seen[what] = seen.get(what, 0) + count
    entities = current_entities(facts) or ()
    hidden: dict[str, int] = {}
    for entity in entities:
        kind = str(entity.get("entity_type") or entity.get("type") or "").removeprefix("minecraft:")
        if kind:
            seen[kind] = seen.get(kind, 0) + 1
            if entity.get("in_sight") is False:
                hidden[kind] = hidden.get(kind, 0) + 1
    drops = {} if facts.get("missing") or facts.get("stale") else dropped_items(entities, whole_minutes=True)
    return seen, drops, hidden


def nearest_source(measure: Any, facts: Mapping[str, Any], entries: Iterable[Any] = ()) -> dict[str, Any] | None:
    """The nearest place the Body's remembered world says the measured item is, in the
    dimension the Body is in: a container that held it when last seen, or an ore or
    creature it saw that gives it (the mined drop table, one source), with how many
    such places it knows (known). None when the measure counts no item or nothing
    remembered has it."""
    if (not isinstance(measure, Mapping) or not isinstance(measure.get("count"), str)
            or measure["count"] in life_profile.MEASURED_FACTS or measure.get("box") is not None):
        return None
    item = measure["count"]
    here = _point(facts.get("position", facts.get("pos")))
    dimension = _dimension(facts.get("dimension"))
    found: list[tuple[float, dict[str, Any]]] = []

    def add(entry: Mapping[str, Any], row: dict[str, Any]) -> None:
        where = _point(entry.get("pos"))
        if where is None or here is None:
            return
        if dimension is not None and entry.get("dimension") and _dimension(entry["dimension"]) != dimension:
            return
        far = math.dist(here, where)
        found.append((far, {**row, "pos": [int(part) for part in where], "distance": round(far)}))

    for entry in _live(entries, "container"):
        if isinstance(entry.get("items"), Mapping):
            held = guards.counted_items(item, entry["items"])
            if held:
                add(entry, {"kind": "container", "block": entry.get("block"), "held": held})
    plain = item.removeprefix("minecraft:")

    # A possible byproduct is useful context, but must not displace a known source,
    # count as a new destination for wakes, or restrict work to that sighting's region.
    possible = []
    for entry in _live(entries, "sight"):
        what = str(entry.get("what") or "")
        if what == plain or (what.endswith("_ore") and plain in BLOCK_PRODUCTS.get(what, ())):
            add(entry, {"kind": "sight", "what": what, "count": entry.get("count")})
        elif _supplies(what, plain):
            possible.append(entry)
    if not found:
        for entry in possible:
            add(entry, {"kind": "sight", "what": entry["what"], "count": entry.get("count"), "possible": True})
    if not found:
        return None
    return {**min(found, key=lambda pair: pair[0])[1], "known": len(found)}


def written_before_death(item_id: str, facts: Mapping[str, Any]) -> dict[str, Any] | None:
    """The Body's latest death (last_death: at, age_s) when the Agent last wrote or confirmed
    this item before it (ladder_need_marks written_at); None when it wrote the item after, or
    no death or no write is known. The project log keeps whole seconds: a write in the
    death's own second counts as after it."""
    death = facts.get("last_death") if isinstance(facts.get("last_death"), Mapping) else None
    marks = facts.get("ladder_need_marks") if isinstance(facts.get("ladder_need_marks"), Mapping) else {}
    mark = marks.get(item_id) if isinstance(marks.get(item_id), Mapping) else {}
    if death is None or not _number(death.get("at")) or not mark.get("written_at"):
        return None
    try:
        written = datetime.strptime(str(mark["written_at"]), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    if written.timestamp() + 1 > death["at"]:
        return None
    return {"at": death["at"], "age_s": death.get("age_s")}


def held_by_death(facts: Mapping[str, Any]) -> frozenset[str]:
    """The frame's held_by_death (body_loop.held_by_death): the Agent's item ids that wait until the Agent
    writes each again after the Body's latest death."""
    held = facts.get("held_by_death") if isinstance(facts.get("held_by_death"), Mapping) else {}
    return frozenset(str(item) for item in held.get("items") or ())


def death_mark_words(age: Any) -> str:
    """"written before the Body's death 12 seconds ago", the age left out when unknown."""
    if not _number(age):
        return "written before the Body's latest death"
    whole = max(0, int(age))
    ago = f"{whole} second{'' if whole == 1 else 's'}" if whole < 120 else f"{whole // 60} minutes"
    return f"written before the Body's death {ago} ago"


@dataclass
class Survey:
    """A bounded description of the latest local result, with a fingerprint of all reads."""
    scope: dict = field(default_factory=dict)
    failure: str | None = None
    read_miss: str | None = None
    truncated: bool = False
    complete: bool = False
    waited: bool = False
    last_read: dict | None = None
    fingerprint: str = ''

    def observe(self, tool, args, result, *, read=False, measure=None):
        args = {k: v for k, v in args.items() if k != 'intent'}
        summary = result.got if isinstance(result.got, Mapping) else {}
        # A partial survey may include an earlier miss and still end in a useful finding.
        self.last_read = {"tool": tool, "ok": result.ok} if read else None
        if read:
            if tool == "search_for_block" and result.ok:
                target = summary.get("target")
                if not isinstance(target, Mapping):
                    matches = summary.get("candidates") or summary.get("matches")
                    target = matches[0] if isinstance(matches, list) and matches else None
                if isinstance(target, Mapping):
                    kind, pos = target.get("type"), target.get("pos")
                    if (isinstance(kind, str) and kind and isinstance(pos, (list, tuple))
                            and len(pos) == 3 and all(type(v) is int for v in pos)):
                        self.last_read["observed"] = {"type": kind[:80], "pos": list(pos)}
            evidence = {k: v for k, v in summary.items() if k not in ('sampled_at_ms', 'snapshot_id', 'snapshot_seq')}
            text = json.dumps([self.fingerprint, tool, args, result.compact(), evidence], sort_keys=True, default=str)
            self.complete = (not self.fingerprint or self.complete) and result.ok and summary.get('complete') is True
            self.fingerprint = hashlib.sha256(text.encode()).hexdigest()
        self.truncated |= result.truncated
        # Reads describe survey coverage. A missed search must not overwrite
        # an unresolved physical step, nor survive as a block after a finding.
        if read and not result.ok:
            self.read_miss = result.reason or "failed"
        if not read:
            if not result.ok:
                self.failure = result.reason or "failed"
            elif self.scope.get("tool") == tool:
                self.failure = None
            elif self.failure and measure and not (measure.get("box") or measure.get("include_stored")):
                # An alternate operation actually supplied the requested item.
                # A gain before the miss or while another run owned the Body cannot do this.
                name = measure.get("count")
                delta = (getattr(result, "changed", None) or {}).get("inventory") or {}
                if (isinstance(name, str) and name not in life_profile.MEASURED_FACTS
                        and guards.counted_items(name, delta) >
                        guards.counted_items(name, {k: -v for k, v in delta.items()})):
                    self.failure = None
        if not self.failure or (not read and not result.ok):
            self.scope = {'tool': tool, 'arguments': json.dumps(args, sort_keys=True, default=str)[:180]}

    @property
    def obstacle(self):
        if self.last_read and not self.last_read["ok"] and not self.failure:
            return self.read_miss
        return self.failure

    def fact(self, body, measure, reading):
        scope = {**self.scope, **{k: body[k] for k in ('dimension', 'position') if k in body}}
        return {**({"last_read": self.last_read} if self.last_read else {}),
                'scope': scope, 'complete': self.complete and not self.failure and not self.truncated,
                'truncated': self.truncated, 'failure': self.failure or self.read_miss,
                **({"earlier_read_miss": True} if self.read_miss and not self.obstacle else {}),
                'remaining': reading.get('gap'),
                'count': measure.get('count'), 'target': measure.get('target'), 'have': reading.get('have')}


def survey_words(fact):
    scope = fact['scope']
    coverage = 'truncated' if fact['truncated'] else 'complete' if fact['complete'] else 'incomplete'
    last = final_read_words(fact.get("last_read"))
    obstacle = fact["failure"] or ""
    if fact.get("earlier_read_miss"):
        obstacle = ""
        last += f"Earlier read missed ({fact['failure']}). "
    return (f"{last}Attempt {fact['attempt']}: {fact['count']} {fact['have']}/{fact['target']}, "
            f"{fact['remaining']} remaining; {coverage} local scope: "
            f"{scope.get('tool', 'program')} {obstacle} at {scope.get('position', 'unknown')} "
            f"{scope.get('arguments', '')}").strip()


def final_read_words(read: Any) -> str:
    if isinstance(read, Mapping) and read.get("tool") and isinstance(read.get("ok"), bool):
        detail = read.get("observed")
        found = f" ({detail['type']} at {detail['pos']})" if detail else ""
        return f"Final read: {read['tool']} {'succeeded' if read['ok'] else 'failed'}{found}. "
    return ""


def method_report(reports: Any) -> str:
    """Last observations the Agent's program chose to report. Never evidence that a goal holds."""
    if not isinstance(reports, list):
        return ""
    parts = []
    for row in reports[-3:]:
        if not isinstance(row, Mapping):
            continue
        fields = {k: v for k, v in row.items() if k != "line"}
        if not fields:
            continue
        value = fields["said"] if set(fields) == {"said"} else fields
        text = " ".join(str(value).split())
        if len(text) > 120 and isinstance(value, Mapping) and value.get("tool"):
            # Result dictionaries may start with a large list of coordinates or incidental pickups.
            fields = ("tool", "reason", "item", "before_count", "after_count", "collected_delta",
                      "remaining_count", "position", "furnace_pos", "seconds_to_finish", "handle")
            text = " ".join(f"{k}={value[k]}" for k in fields if value.get(k) is not None)
        parts.append(text if len(text) <= 120 else text[:117] + "...")
    return " / ".join(parts)


def inventory_effects(change):
    """The same owned, signed delta for a receipt and a method account."""
    from minebot.app.reflex_question import gained_words

    if not isinstance(change, Mapping):
        return "", ""
    spent = {name: -count for name, count in change.items() if _number(count) and count < 0}
    gained = {name: count for name, count in change.items() if _number(count) and count > 0}
    return gained_words(spent) if spent else "", gained_words(gained) if gained else ""


def try_fact(row: Mapping[str, Any]) -> str:
    """How one run of a need ended, as a fact: the ending, the stall or the reason, and
    what it spent or lost and what it brought."""
    from minebot.app import reflex_question as rq

    outcome = str(row.get("outcome") or "")
    said = rq.ENDING_WORDS.get(outcome, f"it ended ({outcome})")
    stalled = row.get("stalled") if isinstance(row.get("stalled"), Mapping) else {}
    stopped = row.get("stopped_at") if isinstance(row.get("stopped_at"), Mapping) else {}
    why = (row.get('local_failure') or str(stalled.get("said") or "").strip() or rq.stop_words(stopped.get("why"))
           or rq.stop_words(stopped.get("result")) or rq.stop_words(row.get("reason"))
           or row.get("reason") or stopped.get("result"))
    if why:
        said += f": {why.rstrip('.')}" if stalled.get("said") else f" ({why})"
    spent, gained = inventory_effects(row.get("inventory_change"))
    if spent:
        said += f"; it spent or lost {spent}"
    if gained:
        said += f"; it brought {gained}"
    said = said[:1].upper() + said[1:] + "."
    if (row.get("last_read") or {}).get("observed"):
        said += " " + final_read_words(row["last_read"]).strip()
    return f"{said} {row['unproven']}" if row.get("unproven") else said


SCOPE_BLOCKS = frozenset({"outside_constraint", "scope_unverified", "scope_changed"})


def try_entry(row: Mapping[str, Any]) -> dict[str, Any] | None:
    """One try on a need from the end row of a run: when, the way (the last call it
    made, else the step it stopped on), how it ended and the fact; None for a row
    with no outcome, or one the Agent ended itself (NOT_TRIES)."""
    if not isinstance(row, Mapping) or "outcome" not in row or row.get("outcome") in NOT_TRIES:
        return None
    stopped = row.get("stopped_at") if isinstance(row.get("stopped_at"), Mapping) else {}
    if row.get("reason") in SCOPE_BLOCKS or stopped.get("reason") in SCOPE_BLOCKS:
        # C restricted the step (body_constraints): a block, not a try, and the need stays open.
        return None
    entry: dict[str, Any] = {"at": row.get("at"), "way": row.get("way") or stopped.get("tool") or None,
                             "outcome": str(row.get("outcome")), "fact": try_fact(row)}
    return {key: value for key, value in entry.items() if value is not None}


def tries_words(tries: Iterable[Any]) -> str:
    """The last tries of a need, newest last: "Tried: shoot_target, 3 times: it stalled: ..."."""
    said = []
    for entry in tries or ():
        if not isinstance(entry, Mapping) or not entry.get("fact"):
            continue
        times = int(entry.get("times") or 1)
        way = str(entry.get("way") or "its work")
        head = way + (f", {times} times" if times > 1 else "")
        said.append(f"{head}: {str(entry['fact']).rstrip('.')}")
    return ("Tried: " + "; ".join(said) + ".") if said else ""


def gap_words(measure: Any, state: Mapping[str, Any] | None) -> str:
    """The gap as the frames say it: what is counted, of what target, how many short."""
    if not isinstance(measure, Mapping) or not isinstance(state, Mapping) or "gap" not in state:
        return ""
    if "holds" in measure:
        amounts = state.get("measured_terms")
        result = "holds" if state.get("holds") else "does not hold yet"
        return f"Done test: {result}" + (f" with {amounts}." if amounts else ".")
    what = measure.get("count")
    stored = f" ({state['stored']} of them in remembered containers)" if "stored" in state else ""
    box = measure.get("box")
    if what in life_profile.MEASURED_FACTS:
        counted = f"{what} is {state['have']}"
    elif box is not None:
        if props := measure.get("properties"):
            what += "[" + ", ".join(f"{k}={v}" for k, v in props.items()) + "]"
        counted = f"{state['have']} {what} in the box {list(box[0])} to {list(box[1])}"
    else:
        counted = f"{state['have']} {what}{stored}"
    unread = "; part of the box could not be read" if box is not None else "; the inventory read is not the whole bag"
    if state.get("storage_partial"):
        return f"Counted at least {counted} of {state['target']}; incomplete container reading."
    if state.get("whole") is False:
        return f"Counted at least {counted} of {state['target']}, at most {state['gap']} short{unread}."
    return f"Counted: {counted} of {state['target']}, {state['gap']} short."


def source_ref(source: Mapping[str, Any] | None) -> str:
    """A remembered place as a pointer into the world record: its kind and cell."""
    if not isinstance(source, Mapping):
        return ""
    return f"{source.get('kind')}@{source.get('pos')}"


def source_words(source: Mapping[str, Any] | None) -> str:
    """The nearest known source as a fact, the place said as its record pointer."""
    if not isinstance(source, Mapping):
        return ""
    held = f", held {source['held']} when last seen" if source.get("held") else ""
    return f"Nearest known source: {source_ref(source)}, {source.get('distance')} blocks away{held}."


def goal_reading(project: Mapping[str, Any], facts: Mapping[str, Any],
                 entries: Iterable[Any] | None = None) -> str | None:
    """Read an item's explicit end condition. Its start condition is a separate fact."""
    measure = project.get("measure")
    if isinstance(measure, Mapping):
        known = entries if entries is not None else facts.get("remembered") or ()
        reading = measure_reading(measure, facts, known)
        if reading is None or (reading.get("whole") is False and reading["gap"] > 0):
            return guards.UNKNOWN
        return guards.HOLDS if reading["gap"] == 0 else guards.DOES_NOT_HOLD
    return None


def furnace_stop(tool: str, args: Mapping, result: Mapping) -> tuple[str, str] | None:
    """A failed load, or actual withdrawal of unfinished input without product."""
    if tool == 'smelt_item' and not result.get('success') and result.get('reason') in (
            'fuel_not_found', 'furnace_not_found', 'furnace_wrong_type'):
        return result['reason'], str(args.get('input_item') or '').removeprefix('minecraft:')
    if tool == 'clear_furnace' and args.get('take') == 'all':
        moves = (result.get('metrics') or {}).get('executed') or ()
        moved = {m.get('furnace_slot'): m for m in moves if isinstance(m, Mapping) and m.get('moved_count')}
        if 'input' in moved and 'output' not in moved:
            return 'withdrew unfinished input', str(moved['input'].get('item') or '').removeprefix('minecraft:')
    return None


def fuel_surplus(counts: Mapping[str, int], projects: Iterable[Mapping[str, Any]], stock=None) -> dict[str, int]:
    """Each load uses one kind. Reserve a category once against its total stock."""
    from minebot.contract.fuel import FUEL_BURN_SECONDS

    available = {f: n for f, n in counts.items() if f in FUEL_BURN_SECONDS}
    if not available:
        return {}
    facts = {"inventory_counts": counts, "inventory_complete": True, "storage_totals": stock}
    for project in projects:
        if project.get("status") != "active" or project.get("one_call"):
            continue
        measure = project.get("measure") or {}
        name = measure.get("count")
        if not name or measure.get("box") is not None:
            continue
        fuels = [f for f in available if guards.counted_items(name, {f: 1})]
        if fuels and (reading := measure_reading(measure, facts)):
            spare = max(0, int(reading["have"] - reading["target"]))
            for fuel in fuels:
                available[fuel] = min(available[fuel], spare)
    return available


def furnace_reading(facts: Mapping[str, Any], material: str, fuel: str = '') -> dict | None:
    """Compare observed slots and supplies, not a changing ETA, distance or unrelated loot."""
    from minebot.body.furnace import FUEL_SELECTION_ORDER

    counts = facts.get('inventory_counts')
    if not isinstance(counts, Mapping):
        counts = facts.get('inventory')
    if (not isinstance(counts, Mapping) or facts.get('inventory_complete') is False
            or facts.get('inventory_includes_selected') is False):
        return None
    names = {material, 'furnace', *((fuel,) if fuel else FUEL_SELECTION_ORDER)}
    supplies = {k.removeprefix('minecraft:'): v for k, v in counts.items()
                if v and k.removeprefix('minecraft:') in names}
    slots = {str(f['pos']): f['slots'] for f in facts.get('known_furnaces') or () if 'pos' in f and 'slots' in f}
    return dict(material=material, fuel=fuel, supplies=supplies, slots=slots, dimension=facts.get('dimension'))


# The reason an item stored with a work tree and no program is not offered.
OLD_FORM = ("Its how was written in the old work-tree form, which the Body no longer runs; the Agent must rewrite "
            "it as a program before it can be worked on.")


def _not_workable(project: Mapping[str, Any], facts: Mapping[str, Any], states: Mapping[str, Any],
                  reading: Mapping[str, Any] | None, *, checked: bool) -> str | None:
    """Why a need cannot be worked on now, as one factual sentence; None when it can.

    The offer reads the item's status, observed goal, run state, death hold, phase,
    checked start condition, and whether any of the Agent's ways can start. Prior
    failures are described in the item's account."""
    from minebot.app import reflex_question as rq

    status = project.get("status")
    if status != "active":
        return f"It is marked {status}."
    if isinstance(reading, Mapping) and reading.get("gap") == 0:
        if reading.get("holds"):
            return "Its done test already holds."
        return (f"Closed by its measure: {reading['have']} {project['measure'].get('count')} counted, of "
                f"{reading['target']}.")
    if not isinstance(project.get("measure"), Mapping) and checked and goal_reading(project, facts) == guards.HOLDS:
        return "Its goal already holds."
    if life_profile.old_form(project):
        return OLD_FORM
    if not life_profile.has_ways(project):
        return "It has no ways written: no program to run."
    item = str(project["id"])
    agents = not life_profile.body_item(project)
    if agents and item in held_by_death(facts):
        return "The Body died after the Agent last wrote this item; it waits until the Agent writes it again."
    marks = (facts.get("ladder_need_marks") or {}).get(item) or {}
    if marks.get("method_handoff"):
        return f"Method handed back: {marks['method_handoff']}. Write project.program to restart it."
    state = states.get(item, "offerable")
    account = (facts.get('ladder_accounts') or {}).get(item) or {}
    resuming = state == "suspended" and account.get("resume_after")
    if not resuming and state != "offerable" and state not in rq.RETURNING_STATES:
        return _STATE_WORDS.get(state, f"Its run state is {state}.")
    if not checked:
        return None
    if account.get("review_pending"):
        return "Decision returned this method for review. The need stays open while the Agent considers it."
    if account.get('scope_held'):
        return (f"Its last run was refused by the scope C ({account['scope_held']}) and the same C still holds: it "
                "would be refused again. A change of C lets it run.")
    if account.get('same_attempt'):
        from minebot.app.reflex_tools import HANDED_BACK

        if account['same_attempt'] == HANDED_BACK:
            return ("Decision stopped its last run to call the Agent; it is offered again once the Agent has answered "
                    "that call, or the inventory or the place changes.")
        if account["same_attempt"] == "furnace_pending":
            return "The furnace was loaded. No ready output observed yet."
    if project.get("decision_calls") and not rq.authorized_calls(project, facts):
        return "None of the authorized calls can bind under the current conditions."
    if not rq.fits_phase(project, facts):
        return rq.phase_change_sentence(project, facts) or "It belongs to another phase."
    verdict = rq.ladder_verdict(project, facts)
    if project.get("require_where") and verdict in (None, guards.UNKNOWN):
        return "Waiting for facts that confirm its start condition."
    if verdict == guards.DOES_NOT_HOLD:
        when = str(project.get("when") or project.get('where') or '').strip().rstrip('.')
        return "Its condition was checked and does not hold now" + (f": {when}." if when else ".")
    return None


def needs_view(facts: Mapping[str, Any], profile: Mapping[str, Any] | None = None, *,
               entries: Iterable[Any] | None = None, checked: bool = True) -> list[dict[str, Any]]:
    """Each need on the ladder, in the Agent's order. The Agent's part as it wrote it (id,
    says, measure, when, pace; owner and order beside them), and the program's part under
    its own key, state: have, target and gap with the nearest known
    source, workable and not_workable_because, the last tries, opened_at and closed_at.
    Neither part is written from the other.

    Read the run states, accounts, tries and marks from the frame. entries is the remembered world with what
    containers held (fact_view.FactRecords.entries); without it the frame's remembered
    entries. checked=False reads every need as if none had a condition, in any phase."""

    if profile is None:
        profile = facts.get("life_profile") if isinstance(facts.get("life_profile"), Mapping) else {}
    states = facts.get("ladder_states") if isinstance(facts.get("ladder_states"), Mapping) else {}
    tries = facts.get("ladder_tries") if isinstance(facts.get("ladder_tries"), Mapping) else {}
    marks = facts.get("ladder_need_marks") if isinstance(facts.get("ladder_need_marks"), Mapping) else {}
    world = list(entries) if entries is not None else list(facts.get("remembered") or ())
    current = None
    out: list[dict[str, Any]] = []
    for project in profile.get("projects") or ():
        if not (isinstance(project, Mapping) and project.get("id")) or life_profile.call_item(project):
            continue  # an item made from one of the Agent's calls is a step, not a need (steps_in_hand)
        item = str(project["id"])
        if life_profile.batch_item(project) and states.get(item) == "completed":
            continue
        need: dict[str, Any] = {"id": item, "order": len(out),
                                "owner": "body" if life_profile.body_item(project) else "agent",
                                "says": str(project.get("intent") or ""),
                                "status": str(project.get("status") or "active")}
        if life_profile.batch_item(project):
            need["standing"] = False
        for key in ("measure", "when", "pace"):
            if project.get(key) is not None:
                need[key] = project[key]
        state: dict[str, Any] = {}
        reading = None
        if isinstance(project.get("measure"), Mapping):
            reading = measure_reading(project["measure"], facts, world)
            if reading is not None:
                state.update(reading)
                if reading.get("holds") is False and (terms := guards.measured_terms(project["measure"]["holds"], facts)):
                    state["measured_terms"] = terms
            source = nearest_source(project["measure"], facts, world)
            if source is not None:
                state["possible_source" if source.get("possible") else "source"] = source
            # A sighting can be useful without being a goal. Keep transient observations out of
            # remembered source counts, which also drive wakes and the scope check.
            if reading and reading["gap"] > 0:
                gaps = item_gaps(project["measure"], facts, reading)
                wanted = {name: gap for name, gap in gaps.items() if gap}
                if wanted:
                    if current is None:
                        current = _current_sources(facts)
                    _observed_supplies(state, wanted, *current)
        why = _not_workable(project, facts, states, reading, checked=checked)
        accounts = facts.get("ladder_accounts")
        if isinstance(accounts, Mapping) and item in accounts:
            state["run_account"] = accounts[item]
        state["attempt"] = states.get(item, "offerable")
        state["method_revision"] = (marks.get(item) or {}).get("method_revision")
        state["workable"] = why is None
        if why is not None:
            state["not_workable_because"] = why
        if states.get(item) == "running" and item not in held_by_death(facts):
            state["running"] = True
        state["tries"] = [dict(entry) for entry in tries.get(item) or () if isinstance(entry, Mapping)]
        for key in ("opened_at", "closed_at"):
            if isinstance(marks.get(item), Mapping) and marks[item].get(key):
                state[key] = marks[item][key]
        died = written_before_death(item, facts)
        if died is not None:
            state["written_before_death"] = died
        need["state"] = state
        out.append(need)
    return out


def _observed_supplies(state: dict, wanted: dict[str, int], sources: dict[str, int], drops: dict[str, str],
                       hidden: dict[str, int]) -> None:
    """Describe only supplies for currently missing parts. Do not count a sighting toward the goal."""
    matches, resources = {}, {}
    for name, gap in wanted.items():
        products = (name,)
        if name in guards.CATEGORIES:
            products = tuple(item for item, kinds in _SOURCES.items() if kinds and guards.in_category(item, name))
        for kind, count in sources.items():
            if any(_supplies(kind, product) for product in products):
                matches[kind] = count
                resources[name] = gap
    if matches:
        state["observed_sources"] = matches
        if obscured := {k: hidden[k] for k in matches if hidden.get(k)}:
            state["out_of_sight"] = obscured
        if "holds" in state:
            state["observed_for"] = resources
    for item, stack in drops.items():
        if item in wanted or any(guards.in_category(item, name) for name in wanted if name in guards.CATEGORIES):
            state["observed_drop"] = stack
            break


def _source_counts(state: Mapping[str, Any]) -> str:
    hidden = state.get("out_of_sight", {})
    return ", ".join(f"{n} {kind}" + (f" ({hidden[kind]} out of sight)" if kind in hidden else "")
                     for kind, n in sorted(state["observed_sources"].items()))


def _supply_words(state: Mapping[str, Any]) -> str:
    return ", ".join(f"{name} ({gap} short)" for name, gap in state.get("observed_for", {}).items())


def combat_supplies(facts: Mapping[str, Any]) -> str:
    """A drop can change the value of a fight even without an executable supply job."""
    if facts.get("missing") or facts.get("stale"):
        return ""
    from minebot.app.reflex_question import current_entities
    stacks = drop_samples(current_entities(facts) or (), whole_minutes=True)
    if not stacks:
        return ""
    # A need sets display priority, never visibility or permission to pursue.
    priority = {state["observed_drop"] for need in facts.get("needs") or ()
                if isinstance(need, Mapping) and need.get("status") == "active"
                and (state := _state(need)).get("gap") and state.get("observed_drop")}
    # A distant stack can matter for a planned job. Incidental loot only
    # earns space when a single pickup request can target it.
    ordered = sorted((row for distance, row in stacks.values()
                      if row in priority or distance <= MAX_PICKUP_RADIUS ** 2),
                     key=lambda row: row not in priority)
    if not ordered:
        return ""
    return "Observed drops, not collected: " + "; ".join(ordered[:2])


def current_supplies(facts: Mapping[str, Any], options: Mapping[str, str]) -> str:
    """Show the scorer both sides of a trade-off in its shared state, only for offered jobs."""
    rows = []
    for need in facts.get("needs") or ():
        if not isinstance(need, Mapping) or need_key(need.get("id")) not in options:
            continue
        state = need.get("state", {})
        seen, drop = state.get("observed_sources"), state.get("observed_drop")
        if seen or drop:
            text = f"Dropped stack observed, {drop}." if drop else ""
            if seen:
                sources = _source_counts(state)
                product = _supply_words(state) or need["measure"].get("count")
                text = (text + f" Current sample: {sources}. Possible drop: {product}.").strip()
            if need.get("when"):
                text += f" Agent's condition for {need['id']}: {need['when']}"
            rows.append(text)
    return " ".join(rows)


def supply_hint(state: Mapping[str, Any], *, agent: bool = False) -> str:
    drop = state.get("observed_drop")
    seen = state.get("observed_sources")
    if drop or seen:
        stack = f"Dropped stack observed, {drop}." if drop else ""
        if not seen:
            return stack
        kinds = _source_counts(state)
        purpose = f" for {names}" if (names := _supply_words(state)) else ""
        return (stack + f" Possible sources{purpose} in this sample: {kinds}. Yield unknown.").strip()
    source = state.get("source") or state.get("possible_source")
    if not source or not state.get("gap"):
        return ""
    # A moving Body changes its distance each step. Keep the successor offer stable.
    if source.get("possible"):
        return f"Possible source, last seen: {source['what']} at {source.get('pos')}."
    if agent:
        return source_words(source)
    kind = source.get("what") or source.get("block") or source.get("kind")
    return f"Last recorded source: {kind} at {source.get('pos')}."


def need_words(need: Mapping[str, Any], *, runs_said: bool = False) -> str:
    """What an offered need's option says after its own words, on the same line: its
    gap and the facts of its last tries, and nothing more (no consequence: need ledger
    v1.1). runs_said: the option already says how the need's own runs ended (its run
    account), so only the tries made by the Agent's calls attached to it are added.
    A source is context for the choice, not an instruction to use it."""
    state = need.get("state") if isinstance(need.get("state"), Mapping) else {}
    tries = [entry for entry in state.get("tries") or ()
             if not runs_said or (isinstance(entry, Mapping) and entry.get("by"))]
    parts = [gap_words(need.get("measure"), state), supply_hint(state), tries_words(tries)]
    if need.get("standing") is False:
        parts.insert(0, "One batch.")
    return " ".join(part for part in parts if part)


def need_line(need: Mapping[str, Any], detail: int = 0, *, now: float | None = None) -> str:
    """One need as the Agent reads it in LADDER: its id and words, the gap, whether it can
    be worked on now or why not, and its last tries. detail 1 cuts its words and keeps the
    newest try; 2 keeps the id, the gap and the reason; 3 the id and whether it is workable.
    A need the Agent last wrote before the Body's latest death says so, with the death's
    age at now (the frame's when now is None)."""
    state = need.get("state") if isinstance(need.get("state"), Mapping) else {}
    says = str(need.get("says") or "").strip()
    head = f"- {need.get('id')}"
    if need.get("standing") is False:
        head += " (one batch)"
    if detail < 2 and says:
        head += ": " + (says if detail == 0 or len(says) <= 80 else says[:79].rstrip() + "\u2026")
    parts = [head]
    if detail == 0 and need.get("when"):
        parts.append(f"Fits when {str(need['when']).rstrip('.')}.")
    if detail < 2:
        parts.append(supply_hint(state, agent=True))
    died = state.get("written_before_death")
    if isinstance(died, Mapping):
        age = now - died["at"] if now is not None and _number(died.get("at")) else died.get("age_s")
        words = death_mark_words(age)
        parts.append(words[:1].upper() + words[1:] + ".")
    if detail < 3:
        parts.append(gap_words(need.get("measure"), state))
    if state.get("attempt") == "suspended" and (state.get("run_account") or {}).get("resume_after"):
        parts.append("Suspended with a resume offer.")
    if state.get("workable") is True:
        parts.append("Candidate for Decision. Check the start conditions.")
    elif detail < 3:
        parts.append("Not now: " + str(state.get("not_workable_because") or "").strip())
    else:
        parts.append("Not now.")
    if detail < 2:
        account = state.get("run_account")
        if isinstance(account, Mapping):
            from minebot.app.reflex_question import run_account_sentence

            parts.append(run_account_sentence(account))
        tries = [entry for entry in state.get("tries") or () if isinstance(entry, Mapping)
                 and (not isinstance(account, Mapping) or entry.get("by"))]
        parts.append(tries_words(tries if detail == 0 else tries[-1:]))
    return " ".join(part.strip() for part in parts if part and part.strip())


def steps_in_hand(view: Any) -> bool:
    """One of the Agent's own calls runs or waits to run: a step, not a need, and the Body has work.
    Read from the frame's run states; a kept view (with_pace_marks) carries the answer."""
    if not isinstance(view, Mapping):
        return False
    work = view.get('program_work') or {}
    if work.get('read'):
        return True
    wait = work.get('wait')
    if isinstance(wait, Mapping):
        # A wait that holds the Body is work. A free wait (meanwhile='free') lends it: the Agent's call that waits
        # works nothing, so with no need workable the Body stands while the Agent waits on the same call.
        return wait.get('meanwhile') != 'free'
    if isinstance(view.get(STEPS_IN_HAND), bool):
        return view[STEPS_IN_HAND]
    return bool(programs_running(view))


def workable(need: Mapping[str, Any]) -> bool:
    state = need.get("state") if isinstance(need, Mapping) else None
    return isinstance(state, Mapping) and state.get("workable") is True


def in_hand(need: Mapping[str, Any]) -> bool:
    """The need can be worked on now, or a run of it goes on: either way the Body has work."""
    state = need.get("state") if isinstance(need, Mapping) else None
    return workable(need) or (isinstance(state, Mapping) and state.get("running") is True)


# -- deviations ----------------------------------------------------------------------------


def _needs_of(view: Any) -> tuple[list[Mapping[str, Any]], float | None]:
    if isinstance(view, Mapping):
        needs = view.get("needs")
        at = view.get("at")
        return ([need for need in needs or () if isinstance(need, Mapping)], at if _number(at) else None)
    if isinstance(view, list):
        return [need for need in view if isinstance(need, Mapping)], None
    return [], None


def _state(need: Mapping[str, Any] | None) -> Mapping[str, Any]:
    state = need.get("state") if isinstance(need, Mapping) else None
    return state if isinstance(state, Mapping) else {}


def _pace_step(before: Mapping[str, Any] | None, need: Mapping[str, Any], since: float | None,
               now: float) -> tuple[dict[str, Any] | None, str | None]:
    """The need's pace mark after this view, and the fact when its pace was missed.

    The mark is the gap the Agent's pace is counted from, and when: closing the gap by
    gap_down_by sets a new mark; a gap that grew starts a new mark; within_s passing
    without that is a miss, said once, and the count starts again from the gap now."""
    pace = need.get("pace")
    gap = _state(need).get("gap")
    if need.get("status", "active") != "active" or not isinstance(pace, Mapping) or not _number(gap):
        return None, None
    if before and before.get("status", "active") != "active":
        return {"gap": gap, "at": now}, None
    old = _state(before)
    mark = old.get("pace_mark")
    if not isinstance(mark, Mapping) or not _number(mark.get("gap")) or not _number(mark.get("at")):
        mark = {"gap": old.get("gap") if _number(old.get("gap")) else gap, "at": since if since is not None else now}
    down, within = pace.get("gap_down_by"), pace.get("within_s")
    if not (_number(down) and _number(within)):
        return dict(mark), None
    if gap > mark["gap"] or gap <= mark["gap"] - down:
        return {"gap": gap, "at": now}, None
    if now - mark["at"] >= within:
        fact = (f"The gap of “{need.get('id')}” went from {mark['gap']} to {gap} in {round(now - mark['at'])} s; "
                f"the pace written for it is {down} closer within {within} s.")
        return {"gap": gap, "at": now}, fact
    return dict(mark), None


def with_pace_marks(prev_view: Any, view: Any, now: float) -> dict[str, Any]:
    """The view to keep for the next comparison: its needs with their pace marks carried
    forward from the previous view (the same reading ledger_deviations makes)."""
    before, since = _needs_of(prev_view)
    needs, _at = _needs_of(view)
    by_id = {str(need.get("id")): need for need in before}
    out = []
    for need in needs:
        mark, _fact = _pace_step(by_id.get(str(need.get("id"))), need, since, now)
        row = dict(need)
        if mark is not None:
            row["state"] = {**_state(need), "pace_mark": mark}
        out.append(row)
    return {"at": now, "needs": out, STEPS_IN_HAND: steps_in_hand(view), LOW_SAID: _low_water(prev_view, view)[0]}


def _left_s(need: Mapping[str, Any]) -> float | None:
    """The seconds left on a need by the pace the Agent wrote for it (its gap at that pace); None without one."""
    pace, gap = need.get("pace"), _state(need).get("gap")
    if not isinstance(pace, Mapping) or not _number(gap):
        return None
    down, within = pace.get("gap_down_by"), pace.get("within_s")
    if not (_number(down) and _number(within)) or down <= 0:
        return None
    return gap / down * within


def programs_running(view: Any) -> list[dict[str, str]]:
    """The Agent's own programs that hold the Body now as one-call items (a step for now): [{id, says}]."""
    # A suspended attempt can retain its start in the project log. It does not
    # hold the Body once idle, or carry work past a death that froze its item.
    if not isinstance(view, Mapping) or view.get("body_working") is False:
        return []
    frozen = held_by_death(view)
    profile = view.get("life_profile") if isinstance(view.get("life_profile"), Mapping) else {}
    states = view.get("ladder_states") if isinstance(view.get("ladder_states"), Mapping) else {}
    return [{"id": str(item.get("id")), "says": str(item.get("intent") or "")}
            for item in profile.get("projects") or ()
            if isinstance(item, Mapping) and life_profile.call_item(item) and str(item.get("id")) not in frozen
            and states.get(str(item.get("id"))) == "running"]


def work_held(view: Any) -> dict[str, Any]:
    """How much work the ledger holds for the Body: the queue it works from, read once.

    waiting: the needs that can be started now; running: the needs that run; programs: the Agent's own programs
    that hold the Body as a step for now (programs_running); steps: one of the Agent's own calls runs or waits
    (steps_in_hand); known_left_s: the seconds left on the needs in hand by the paces the Agent wrote, None when
    one of them has no pace or none is in hand."""
    needs, _at = _needs_of(view)
    running = [str(need.get("id")) for need in needs if _state(need).get("running") is True]
    waiting = [str(need.get("id")) for need in needs if workable(need) and str(need.get("id")) not in running]
    left = [_left_s(need) for need in needs if in_hand(need)]
    known = round(sum(left)) if left and None not in left else None
    return {"waiting": waiting, "running": running, "programs": programs_running(view), "steps": steps_in_hand(view),
            "known_left_s": known}


def holds_work(held: Mapping[str, Any]) -> bool:
    """Pending or active work for ledger notices. This does not indicate Body ownership."""
    return bool(held["waiting"] or held["running"] or held["steps"])


def _low(held: Mapping[str, Any]) -> bool:
    """The work held runs low: work runs (a need, or a program of the Agent's) and nothing can be started after
    it, said as it starts; or the paces put what is left of the work in hand within LOW_WATER_S. A read or a
    wait of the Agent's own call with nothing running is no work that runs out."""
    runs = bool(held["running"] or held.get("programs"))
    if not runs:
        return False
    if not held["waiting"]:
        return True
    return held["known_left_s"] is not None and held["known_left_s"] <= LOW_WATER_S


def _low_water(prev_view: Any, view: Any) -> tuple[list[str] | None, dict[str, Any] | None]:
    """The needs in hand when running_low was last said, after this view, and the work held when it is said now.

    It is said when the work held is low and a need is in hand that was not when it was last said, so a
    condition that flickers does not say it again; the record is cleared when the Body has no work."""
    said = prev_view.get(LOW_SAID) if isinstance(prev_view, Mapping) else None
    held = work_held(view)
    if not holds_work(held):
        # A program that lends the Body while it waits is still the same program
        # when it resumes. It has not replenished the queue.
        if isinstance(view, Mapping) and (view.get("program_work") or {}).get("wait"):
            return said, None
        return None, None
    ids = held["running"] + held["waiting"] + [program["id"] for program in held.get("programs") or ()]
    if _low(held) and set(ids) - set(said or ()):
        return ids, held
    return said, None


def _not_workable_words(needs: Iterable[Mapping[str, Any]], *, compact=False) -> str:
    rows = sorted(needs, key=lambda n: (_state(n).get('gap') == 0, n.get('owner') == 'body',
                                        not _state(n).get('gap')))
    named = rows[:NAMED_NEEDS]
    floor = next((n for n in rows if n.get('owner') == 'body'), None)
    if floor and floor not in named:
        named[-1] = floor
    parts = []
    for need in named:
        state = _state(need)
        gap = f" {state['have']}/{state['target']}" if 'have' in state and 'target' in state else ''
        why = str(state.get('not_workable_because') or need.get('status') or 'not workable').rstrip('.')
        text = f"{need.get('id')}{gap}: {why}"
        tries = state.get('tries') or ()
        if tries and not compact:
            text += ' ' + tries_words(tries[-1:])
        parts.append(text)
    return '; '.join(parts)


def supply_words(facts: Mapping[str, Any]) -> str:
    needs = facts.get('needs')
    if needs is None:
        needs = needs_view(facts)
    work = facts.get('program_work') or {}
    wait = work.get('wait')
    if wait:
        status = (f"Wait: {str(wait['condition'])[:65]}, deadline {wait['deadline']:.1f} (monotonic), "
                  f"{wait['meanwhile']} ({'short work possible' if wait['meanwhile'] == 'free' else 'stay here'}).")
    else:
        status = 'No registered wait.'
    if work.get('read'):
        status = f"Reading {work['read']}. {status}"
    reasons = _not_workable_words(needs, compact=True) or 'No needs on this frame'
    line = f'No startable need: {reasons}.'
    budget = 299 - len(status)
    return (line if len(line) <= budget else line[:budget - 3] + '...') + ' ' + status


def _low_fact(held: Mapping[str, Any], needs: Iterable[Mapping[str, Any]]) -> str:
    if held["waiting"]:
        named = ", ".join(f"“{item}”" for item in held["running"] + held["waiting"])
        fact = f"Estimated work including candidates ({named}) at the stated rates is {held['known_left_s']} s."
    else:
        runs = [f"“{item}”" for item in held["running"]] + [
            f"your program “{program['says'][:100]}”" for program in held.get("programs") or ()]
        one = len(runs) == 1
        fact = (f"Work left for the Body: {', '.join(runs)} {'runs' if one else 'run'} now, and nothing is ready to "
                f"start after {'it' if one else 'them'}. A program with when gives Decision a candidate.")
    rest = [need for need in needs if need.get("status", "active") == "active" and not in_hand(need)]
    return fact + (f" Not workable now: {_not_workable_words(rest)}." if rest else "")


def ledger_deviations(prev_view: Any, view: Any, now: float) -> list[dict[str, Any]]:
    """The deviations between two readings of the ledger, as facts:
    gap_grew (an Agent need's gap is larger than before), pace_missed (its gap did not
    close by the pace the Agent wrote, within that time), nothing_workable (no active
    need can be worked on now, none runs and none of the Agent's calls runs or waits, where one could or ran
    before), running_low (work runs, a need or a program of the Agent's, and nothing can be started after
    it, said as it starts; or the paces leave less than LOW_WATER_S of the work in hand; work_held),
    relevant_fact (a remembered source of what a need's measure counts is known that was not before).

    A view is {"at": seconds, "needs": needs_view(...)} or the list of needs; pace marks
    ride on the kept view (with_pace_marks). Pure: nothing is sent or kept. Each
    deviation is {need_id, kind, fact}; need_id is None for nothing_workable and running_low."""
    before, since = _needs_of(prev_view)
    needs, _at = _needs_of(view)
    by_id = {str(need.get("id")): need for need in before}
    out: list[dict[str, Any]] = []
    for need in needs:
        item = str(need.get("id"))
        old = by_id.get(item)
        if old is None or need.get("status", "active") != "active" or old.get("status", "active") != "active":
            continue
        state, was = _state(need), _state(old)
        if need.get("owner") == "agent":
            if _number(was.get("gap")) and _number(state.get("gap")) and state["gap"] > was["gap"]:
                counted = (need.get("measure") or {}).get("count") or ""
                out.append({"need_id": item, "kind": wake_channel.GAP_GREW,
                            "fact": f"The gap of “{item}” grew from {was['gap']} to {state['gap']}"
                                    f" ({state.get('have')} {counted} counted now)."})
            _mark, missed = _pace_step(old, need, since, now)
            if missed:
                out.append({"need_id": item, "kind": wake_channel.PACE_MISSED, "fact": missed})
        source, old_source = state.get("source"), was.get("source")
        known_before = old_source.get("known", 1) if isinstance(old_source, Mapping) else 0
        if isinstance(source, Mapping) and source.get("known", 1) > known_before:
            out.append({"need_id": item, "kind": wake_channel.RELEVANT_FACT,
                        "fact": f"For “{item}”, the remembered world now knows {source.get('known', 1)} source(s) "
                                f"of {(need.get('measure') or {}).get('count')}. {source_words(source)}"})
    active = [need for need in needs if need.get("status", "active") == "active"]
    if active and not holds_work(work_held(view)):
        def version(rows):
            return {n.get('id'): (n.get('measure'), _state(n).get('gap'), _state(n).get('not_workable_because'))
                    for n in rows if n.get("status", "active") == "active"}

        previous = version(before)
        if holds_work(work_held(prev_view)) or any(previous.get(k) != v for k, v in version(active).items()):
            out.append({"need_id": None, "kind": wake_channel.NOTHING_WORKABLE,
                        "fact": f"No need on the ledger can be worked on now ({_not_workable_words(active)})."})
    _said, low = _low_water(prev_view, view)
    if low is not None:
        out.append({"need_id": None, "kind": wake_channel.RUNNING_LOW, "fact": _low_fact(low, needs)})
    return out
