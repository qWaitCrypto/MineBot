"""Prompt-cache layout shared by the runner and the provider adapters.

Keep stable guidance separate from live facts. The Responses adapter moves
fixed instructions into the first developer message on full-history requests
when the model renders top-level instructions after the cacheable input.
The goal, body state, stance and notices share a trailing CURRENT_CONTEXT
item so the history before it remains eligible for reuse. Its role is chosen
by ModelProviderRegistry.context_role_for. Adapters that need an explicit
breakpoint place it before the live item.
"""

from __future__ import annotations

import re
from typing import Any

CURRENT_CONTEXT_HEADER = "CURRENT_CONTEXT:"
CONTEXT_ROLES = ("user", "developer")


def instructions_after_input(model: str) -> bool:
    """GPT-6.2 onward renders top-level instructions beyond the cacheable input."""
    version = re.match(r"gpt-(\d+)(?:\.(\d+))?(?:-|$)", model)
    return bool(version and (int(version[1]), int(version[2] or 0)) >= (6, 2))


def current_context_item(*sections: str, role: str = "user") -> dict[str, str] | None:
    """The one volatile trailing input item, or None when nothing is live."""
    if role not in CONTEXT_ROLES:
        raise ValueError(f"context role must be one of {CONTEXT_ROLES}, not {role!r}")
    body = "\n\n".join(section for section in sections if section)
    if not body:
        return None
    return {"role": role, "content": f"{CURRENT_CONTEXT_HEADER}\n{body}"}


def is_current_context_text(text: Any) -> bool:
    return isinstance(text, str) and text.startswith(CURRENT_CONTEXT_HEADER)


def is_current_context_item(item: Any) -> bool:
    return (
        isinstance(item, dict)
        and item.get("role") in CONTEXT_ROLES
        and is_current_context_text(item.get("content"))
    )


__all__ = [
    "CONTEXT_ROLES",
    "CURRENT_CONTEXT_HEADER",
    "current_context_item",
    "instructions_after_input",
    "is_current_context_item",
    "is_current_context_text",
]
