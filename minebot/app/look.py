"""The Agent's on-demand read of the real client's render buffer."""

from __future__ import annotations

from base64 import b64decode
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from minebot.brain.registry import RegisteredTool, ToolSidecar
from minebot.contract import JsonObject, ToolResult
from minebot.game.real_client_ipc import RealClientIpcError


class LookReceipt(dict):
    """The normal text receipt with an in-memory attachment outside the mapping."""

    def __init__(self, payload: JsonObject, image_url: str, captured_at: str) -> None:
        super().__init__(payload)
        self.image_url = image_url
        self.drop_note = f"[image from look at {captured_at} dropped]"


@dataclass(frozen=True)
class LookResult(ToolResult):
    image_url: str = field(default="", repr=False)
    captured_at: str = ""

    def to_payload(self) -> JsonObject:
        return LookReceipt(super().to_payload(), self.image_url, self.captured_at)


def look_tool(capture: Callable[[str], dict[str, Any]]) -> RegisteredTool:
    def look(params: JsonObject) -> ToolResult:
        try:
            frame = capture(params.get("mode") or "first")
        except (RealClientIpcError, TimeoutError, OSError) as exc:
            # A failed read carries no evidence about the running Body action.
            return ToolResult(False, "look_unavailable", True, metrics={"detail": str(exc)})
        try:
            text = frame["text"]
            captured_at = frame["captured_at"]
            mime = frame["mime_type"]
            encoded = frame["image_base64"]
            datetime.fromisoformat(captured_at)
            signatures = {"image/png": b"\x89PNG\r\n\x1a\n", "image/jpeg": b"\xff\xd8\xff"}
            if not isinstance(text, str) or not text.strip() or not b64decode(encoded, validate=True).startswith(
                signatures[mime]
            ):
                raise ValueError("invalid look frame")
        except (KeyError, TypeError, ValueError):
            return ToolResult(False, "invalid_look_frame", True)
        return LookResult(
            True, "look_captured", False, metrics={"text": " ".join(text.splitlines())},
            image_url=f"data:{mime};base64,{encoded}", captured_at=captured_at,
        )

    return RegisteredTool(
        name="look",
        description=("The render-buffer view can add visual context when its text measurements leave something unclear. "
                     "Text facts about health, inventory and coordinates remain authoritative."),
        input_schema={
            "type": "object",
            "properties": {"mode": {"type": "string", "enum": ["first", "around", "faces"], "default": "first",
                "description": (
                "first is the current first-person view. Around shows four level directions. "
                "Faces shows front, back, left, right, up and down."
            )}},
            "additionalProperties": False,
        },
        callable=look,
        sidecar=ToolSidecar("look", mutating=False, source="agent.look", tool_type="read",
                            permission="read", agent=True),
    )
