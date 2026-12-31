"""Chat Completions model: no thinking in the request, and cache hits for every vendor.

The request carries no reasoning item, from an earlier turn or from the tool
loop in progress. A normal agent history holds what was said and done, not
what the model thought; the provider does not need its thinking back to go on
with a tool call (it answers a tool loop sent without it); and with no
thinking in it, the history is the same at every request, so each request
repeats the one before it as a prefix and the provider's cache keeps hitting.
The stored conversation keeps the thinking for the archives; only the request
leaves it out.

OpenAI-compatible endpoints all cache by prefix, but they do not agree on where
the hit count goes: OpenAI, Qwen, GLM and xAI use
``usage.prompt_tokens_details.cached_tokens``; DeepSeek uses
``usage.prompt_cache_hit_tokens``; Moonshot uses a top-level
``usage.cached_tokens``. The Agents SDK reads only the first form, so on the
others a cache hit would be reported as zero. This model moves the vendor field
into the standard place before the SDK converts the usage, for both blocking
and streamed responses.
"""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator
from typing import Any

from agents import ModelSettings, OpenAIChatCompletionsModel
from openai.types.chat import ChatCompletionChunk
from openai.types.completion_usage import CompletionUsage, PromptTokensDetails

# Vendor spellings of "prompt tokens served from cache", in preference order.
_VENDOR_CACHED_FIELDS = ("prompt_cache_hit_tokens", "cached_tokens", "cache_read_input_tokens")


def normalize_chat_usage(usage: CompletionUsage | None) -> None:
    """Fill ``prompt_tokens_details.cached_tokens`` from a vendor field, in place."""
    if usage is None:
        return
    details = usage.prompt_tokens_details
    if details is not None and (details.cached_tokens or 0) > 0:
        return
    extras = usage.model_extra or {}
    cached = next(
        (
            value
            for name in _VENDOR_CACHED_FIELDS
            if type(value := extras.get(name)) is int and value > 0
        ),
        0,
    )
    if not cached:
        return
    if details is None:
        usage.prompt_tokens_details = PromptTokensDetails(cached_tokens=cached)
    else:
        details.cached_tokens = cached


def without_thinking(items: str | list[Any]) -> str | list[Any]:
    """The input without its reasoning items."""
    if isinstance(items, str):
        return items
    return [item for item in items
            if (item.get("type") if isinstance(item, dict) else getattr(item, "type", None)) != "reasoning"]


async def _normalized_chunks(
    stream: AsyncIterator[ChatCompletionChunk],
) -> AsyncIterator[ChatCompletionChunk]:
    async for chunk in stream:
        normalize_chat_usage(chunk.usage)
        yield chunk


def normalize_chat_reasoning(model_settings: ModelSettings, model: str = "") -> ModelSettings:
    """Lower OpenAI's ``minimal`` effort literal to ``low`` for Chat Completions endpoints.

    Most OpenAI-compatible Chat Completions servers recognize ``none`` / ``low`` / ``medium`` / ``high``
    and silently ignore ``minimal``, reverting to their unconstrained default thinking budget.
    """
    reasoning = model_settings.reasoning
    # DS chat uses a separate switch for an explicitly non-thinking request.
    # Leave all other levels, upstream options and provider routes alone.
    if model.startswith("deepseek-") and model.endswith(("-tx", "-1214")) and getattr(reasoning, "effort", None) == "none":
        body = dict(model_settings.extra_body or {})
        body.setdefault("thinking", {"type": "disabled"})
        return dataclasses.replace(model_settings, reasoning=None, extra_body=body)
    if reasoning is None or getattr(reasoning, "effort", None) != "minimal":
        return model_settings
    return dataclasses.replace(model_settings, reasoning=reasoning.model_copy(update={"effort": "low"}))


class CacheUsageChatCompletionsModel(OpenAIChatCompletionsModel):
    """``OpenAIChatCompletionsModel`` that sends no thinking, lowers ``minimal`` effort, and reports cache hits."""

    async def _fetch_response(
        self,
        system_instructions: Any,
        input: Any,
        model_settings: ModelSettings,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        result = await super()._fetch_response(
            system_instructions,
            without_thinking(input),
            normalize_chat_reasoning(model_settings, self.model),
            *args,
            **kwargs,
        )
        if isinstance(result, tuple):
            response, stream = result
            return response, _normalized_chunks(stream)
        normalize_chat_usage(result.usage)
        return result


__all__ = ["CacheUsageChatCompletionsModel", "normalize_chat_reasoning", "normalize_chat_usage", "without_thinking"]
