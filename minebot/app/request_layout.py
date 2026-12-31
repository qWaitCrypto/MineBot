"""What each Responses request repeated of the one before it.

The provider chooses the rendered order and eligible cache boundaries.
The model reports how much it hit
(``cached_tokens``); this reports what we sent, so a miss can be told apart:
did our request change early, or did the provider not cache a prefix we
repeated? Hashes only; no request text is recorded.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

import httpx
from agents import OpenAIResponsesModel
from openai.types.responses import ResponseCompletedEvent, ResponseOutputItemDoneEvent

# How many times one model step is asked on after an answer that is only commentary (a preamble).
MAX_COMMENTARY_CONTINUES = 2


def commentary_only(output: list[Any]) -> bool:
    """An answer with no call whose last message is a preamble (phase "commentary"): by the Responses
    contract the model has said what it will do and means to go on, not that the turn is over."""
    if any(getattr(item, "type", None) not in ("message", "reasoning") for item in output):
        return False
    messages = [item for item in output if getattr(item, "type", None) == "message"]
    return bool(messages) and getattr(messages[-1], "phase", None) == "commentary"


def _step_usage(parts: list[Any]) -> Any:
    """The step's usage: input as the last request read it (the context the compactor and the cache share
    measure), output summed over every request of the step. The earlier requests' input is said in the layout."""
    usage = parts[-1].model_copy(deep=True)
    usage.output_tokens = sum(getattr(part, "output_tokens", 0) or 0 for part in parts)
    usage.total_tokens = (usage.input_tokens or 0) + usage.output_tokens
    target = getattr(usage, "output_tokens_details", None)
    if target is not None and hasattr(target, "reasoning_tokens"):
        target.reasoning_tokens = sum(getattr(getattr(part, "output_tokens_details", None), "reasoning_tokens", 0) or 0
                                      for part in parts)
    return usage


def _fp(value: Any) -> str:
    text = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha1(text.encode()).hexdigest()[:10]


def _kind(item: Any) -> str:
    if isinstance(item, dict):
        return str(item.get("type") or item.get("role") or "item")
    return "text"


class RequestLayoutTracker:
    """Compares each request body with the previous one that had the same tools."""

    def __init__(self) -> None:
        self._previous: dict[str, list[str]] = {}
        self._previous_kinds: dict[str, list[str]] = {}
        self.last: dict[str, object] | None = None

    def observe(self, request: httpx.Request) -> None:
        if not str(request.url.path).endswith("/responses"):
            return
        try:
            body = json.loads(request.content.decode())
            tools = body.get("tools") or []
            items = body.get("input")
            if isinstance(items, str):
                items = [{"role": "user", "content": items}]
            items = list(items or [])
            hashes = [_fp(item) for item in items]
            kinds = [_kind(item) for item in items]
            head = _fp(tools) + ":" + _fp(body.get("instructions"))
        except Exception:
            self.last = None
            return
        layout: dict[str, object] = {
            "tools": len(tools), "items": len(items), "head": head,
        }
        before = self._previous.get(_fp(tools))
        if before is not None:
            shared = 0
            for ours, theirs in zip(hashes, before):
                if ours != theirs:
                    break
                shared += 1
            layout["previous_items"] = len(before)
            layout["items_shared_with_previous"] = shared
            # The previous request ends with its own CURRENT_CONTEXT item, which
            # is replaced; sharing everything before it is the best possible.
            layout["lost_items"] = max(0, len(before) - 1 - shared)
            if shared < len(before) - 1 and shared < len(items):
                layout["first_difference"] = {
                    "index": shared,
                    "was": self._previous_kinds[_fp(tools)][shared],
                    "now": kinds[shared],
                }
        self._previous[_fp(tools)] = hashes
        self._previous_kinds[_fp(tools)] = kinds
        self.last = layout


class LayoutReportingResponsesModel(OpenAIResponsesModel):
    """Responses model that can say how its last request related to the one before."""

    def __init__(self, *args: Any, tracker: RequestLayoutTracker,
                 inline_instructions: bool = False, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._tracker = tracker
        self._inline_instructions = inline_instructions

    @property
    def last_request_layout(self) -> dict[str, object] | None:
        return self._tracker.last

    async def stream_response(self, system_instructions, input, model_settings, tools, output_schema,  # type: ignore[override]
                              handoffs, tracing, previous_response_id=None, conversation_id=None, prompt=None):
        """One model step. An answer that is only a preamble (commentary_only) is not the step's end: the model
        is asked on with its own preamble in the input, and the step's one completed event carries every item
        and the summed usage, so the runner sees the preamble and what followed as one answer."""
        carried: list[Any] = []
        usages: list[Any] = []
        request_input = input
        # Only replay developer guidance on full-history calls. A chained request
        # already carries earlier messages and must not accumulate copies.
        # Keep the same developer text once per full request, outside persisted history.
        if (system_instructions and self._inline_instructions and previous_response_id is None
                and conversation_id is None and prompt is None):
            items = [{"role": "user", "content": input}] if isinstance(input, str) else input
            request_input = [{"role": "developer", "content": system_instructions}, *items]
            system_instructions = None
        for attempt in range(MAX_COMMENTARY_CONTINUES + 1):
            done_items: list[Any] = []
            completed = None
            async for event in super().stream_response(
                    system_instructions, request_input, model_settings, tools, output_schema, handoffs, tracing,
                    previous_response_id=previous_response_id, conversation_id=conversation_id, prompt=prompt):
                if isinstance(event, ResponseOutputItemDoneEvent):
                    done_items.append(event.item)
                if isinstance(event, ResponseCompletedEvent):
                    completed = event
                    continue
                yield event
            if completed is None:
                return
            output = list(completed.response.output or done_items)
            if completed.response.usage is not None:
                usages.append(completed.response.usage)
            if (attempt < MAX_COMMENTARY_CONTINUES and previous_response_id is None and conversation_id is None
                    and commentary_only(output)):
                carried += output
                base = [{"role": "user", "content": request_input}] if isinstance(request_input, str) else list(request_input)
                request_input = base + [item.model_dump(exclude_unset=True) for item in output]
                continue
            # The prompt_cache_layout event of the step says each answer's message phases and how often it was asked on.
            self._tracker.last = {**(self._tracker.last or {}), "commentary_continued": attempt,
                                  "continued_input_tokens": sum(getattr(part, "input_tokens", 0) or 0
                                                                for part in usages[:-1]),
                                  "phases": [getattr(item, "phase", None) for item in carried + output
                                             if getattr(item, "type", None) == "message"]}
            if carried:
                completed.response.output = carried + output
                if usages:
                    completed.response.usage = _step_usage(usages)
            yield completed
            return


__all__ = ["LayoutReportingResponsesModel", "RequestLayoutTracker"]
