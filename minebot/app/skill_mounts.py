"""Skills mounted on plan-ladder items.

A ladder item (a life-profile project) names Skills in ``skills``. The mounted
set is the union of those names over the items on the ladder, in the order
they were first mounted. A mount appends one conversation message carrying the
Skill's guidance with its template references; an unmount appends one line. History is never edited, and
the instructions never carry a body, so a mount change costs no cached prefix.
The compactor puts still-mounted bodies back after any part of the history it
summarises (``context_compaction.py``).

The Skills of the first PLANNED_ITEMS live ladder items mount ahead
(planned_mounts), wherever those items take the Body, as far as the caps
leave room after the ladder and the plans.

The Agent chooses every mount; the program only checks names and caps.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from minebot.app.life_profile import (
    MAX_MOUNTED_SKILL_CHARS,
    MAX_MOUNTED_SKILLS,
    SkillMountError,
    has_ways,
    mounted_skill_names,
    off_ladder,
)
from minebot.app.skills import _without_templates, skill_ladder_items
from minebot.brain.context import skill_mounted_message, skill_unmounted_message


class _SkillSource(Protocol):
    def read(self, name: str, version: str | None = None) -> Any: ...


@dataclass(frozen=True)
class Mount:
    name: str
    item_id: str
    text: str
    chars: int


def _document(source: _SkillSource, name: str) -> Any:
    document = source.read(name)
    if document is None or getattr(document, "status", "active") != "active":
        return None
    return document


def skill_mount_check(source: _SkillSource) -> Callable[[list[str], list[str]], None]:
    """The ``update_life_project`` check: written names exist and load; caps hold after the write."""

    def check(written: list[str], mounted: list[str]) -> None:
        for name in written:
            document = _document(source, name)
            if document is None:
                raise SkillMountError("skill_not_found", f"no Skill named {name!r} in AVAILABLE_SKILLS")
            if not getattr(document, "loadable", True):
                missing = ", ".join(getattr(document, "missing_tools", ()) or ())
                raise SkillMountError("skill_dependency_unavailable",
                                      f"Skill {name!r} cannot be loaded now: missing tools {missing}")
        if len(mounted) > MAX_MOUNTED_SKILLS:
            raise SkillMountError(
                "skill_mount_count_exceeded",
                f"this write would mount {len(mounted)} Skills ({', '.join(mounted)}); at most "
                f"{MAX_MOUNTED_SKILLS} Skills may be mounted at once. Remove one from an item first.")
        chars = 0
        for name in mounted:
            document = _document(source, name)
            chars += len(_mounted_body(document)) if document is not None else 0
        if chars > MAX_MOUNTED_SKILL_CHARS:
            raise SkillMountError(
                "skill_mount_chars_exceeded",
                f"this write would mount {chars} characters of Skill text ({', '.join(mounted)}); at most "
                f"{MAX_MOUNTED_SKILL_CHARS} characters may be mounted at once. Remove one from an item first.")

    return check


def ladder_mounts(projects: Iterable[Mapping[str, Any]],
                  state_of: Callable[[Mapping[str, Any]], Mapping[str, Any]],
                  dimension: str | None = "overworld") -> list[tuple[str, str]]:
    """(name, item id) mounted by the items still on the ladder, whatever their
    run state, with the Body in this dimension (mounted_skill_names).

    An item that finished stays in ``projects`` until the Agent's next write;
    it is already off the ladder, as LADDER shows it, so its Skills unmount.
    """
    return mounted_skill_names(_live(projects, state_of), dimension)


def _live(projects: Iterable[Mapping[str, Any]],
          state_of: Callable[[Mapping[str, Any]], Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The items still on the ladder, in ladder order."""
    live = []
    for item in projects:
        if not isinstance(item, Mapping):
            continue
        run = state_of(item) if has_ways(item) else {}
        if off_ladder(item, run or {}) is None:
            live.append(item)
    return live


def _mounted_body(document: Any) -> str:
    body = str(getattr(document, "body", "") or "")
    items = skill_ladder_items(body)
    if not items:
        return body
    refs = ", ".join(f"{document.name}/{key}" for key in items)
    return _without_templates(body).rstrip() + f"\n\nLadder templates for update_life_project: {refs}."


def skill_chars(source: _SkillSource, name: str) -> int:
    """The characters of a Skill's body as it would be mounted; 0 when it cannot be."""
    document = _document(source, name)
    return len(_mounted_body(document)) if document is not None else 0


# The live ladder items whose Skills mount ahead of the Body (planned_mounts).
PLANNED_ITEMS = 3


def planned_mounts(projects: Iterable[Mapping[str, Any]],
                   state_of: Callable[[Mapping[str, Any]], Mapping[str, Any]],
                   held: Iterable[tuple[str, str]],
                   chars_of: Callable[[str], int]) -> list[tuple[str, str]]:
    """(name, item id) of the Skills the first PLANNED_ITEMS live ladder items hold, in any dimension,
    as far as the caps leave room after what is held; a Skill that does not fit waits until its item's
    dimension mounts it."""
    names = {name for name, _holder in held}
    chars = sum(chars_of(name) for name in names)
    planned: list[tuple[str, str]] = []
    for name, item_id in mounted_skill_names(_live(projects, state_of)[:PLANNED_ITEMS], None):
        size = chars_of(name)
        if name in names or len(names) >= MAX_MOUNTED_SKILLS or chars + size > MAX_MOUNTED_SKILL_CHARS:
            continue
        names.add(name)
        chars += size
        planned.append((name, item_id))
    return planned


class SkillMounts:
    """Follows the ladder's mounted set and appends a message for each change."""

    def __init__(self, source: _SkillSource, *, deliver: Callable[[str], None],
                 emit: Callable[..., None] = lambda *args, **kwargs: None) -> None:
        self.source = source
        self.deliver = deliver
        self.emit = emit
        self._mounted: dict[str, Mount] = {}

    def sync(self, wanted: Iterable[tuple[str, str]], *, announce: bool = True) -> None:
        """Make the mounted set ``wanted`` (name, item id), in first-mount order.

        ``announce=False`` takes the set as already in the conversation (a
        restart): no message, and the compactor shows any body the visible
        history no longer has.
        """
        wanted = list(wanted)
        names = {name for name, _item in wanted}
        for name in [name for name in self._mounted if name not in names]:
            mount = self._mounted.pop(name)
            if announce:
                self.deliver(skill_unmounted_message(name))
            self.emit("skill_unmounted", name=name, item_id=mount.item_id, chars=mount.chars,
                      announced=announce)
        for name, item_id in wanted:
            if name in self._mounted:
                continue
            document = _document(self.source, name)
            if document is None or not getattr(document, "loadable", True):
                # Checked when written; a Skill file that went away since is
                # reported, never silently swapped.
                self.emit("skill_mount_unavailable", name=name, item_id=item_id)
                continue
            body = _mounted_body(document)
            mount = Mount(name, item_id, skill_mounted_message(name, item_id, body), len(body))
            self._mounted[name] = mount
            if announce:
                self.deliver(mount.text)
            self.emit("skill_mounted", name=name, item_id=item_id, chars=mount.chars, announced=announce)

    def mounted(self) -> list[Mount]:
        return list(self._mounted.values())

    def mounted_texts(self) -> list[str]:
        return [mount.text for mount in self._mounted.values()]

    def budget(self) -> dict[str, int]:
        return {"mounted_skill_count": len(self._mounted),
                "mounted_skill_chars": sum(mount.chars for mount in self._mounted.values())}


__all__ = ["Mount", "SkillMounts", "ladder_mounts",
           "planned_mounts", "skill_chars", "skill_mount_check"]
