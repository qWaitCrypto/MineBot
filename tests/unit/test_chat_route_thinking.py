"""The chat route's request carries no thinking, and each request repeats the one before it as a prefix."""

import asyncio
import json

import httpx
from agents.model_settings import ModelSettings
from agents.models.interface import ModelTracing
from openai import AsyncOpenAI

from minebot.app.chat_usage import CacheUsageChatCompletionsModel
from minebot.app.prompt_cache import current_context_item

MODEL = "deepseek-v4.1-flash"


def _thinking(text):
    return {"id": "__fake_id__", "type": "reasoning", "summary": [{"type": "summary_text", "text": text}],
            "provider_data": {"model": MODEL}}


def _call(call_id):
    return [{"type": "function_call", "call_id": call_id, "name": "move_to", "arguments": "{}"},
            {"type": "function_call_output", "call_id": call_id, "output": "arrived"}]


def _wake(text):
    return {"role": "user", "content": f"HARNESS_FACT: {text}"}


# One stored conversation as it grows: each request is the history so far, then the live context.
STEPS = [
    [{"role": "user", "content": "turn one"}],
    [_thinking("thought one a"), *_call("c1")],
    [_thinking("thought one b"), *_call("c2")],
    [_wake("turn two")],
    [_thinking("thought two a"), *_call("c3")],
]


def _requests():
    history, out = [], []
    for step in STEPS:
        history.extend(step)
        out.append([*history, current_context_item(f"GOAL: live {len(out)}")])
    return out


async def _sent_messages(items, stream=False, *, recovery=False):
    sent = []

    async def handler(request):
        body = json.loads((await request.aread()).decode())
        sent.append(body if recovery else body["messages"])
        base = {"id": "r", "created": 1, "model": MODEL}
        if body.get("stream"):
            chunk = {**base, "object": "chat.completion.chunk",
                     "choices": [{"index": 0, "delta": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}]}
            return httpx.Response(200, request=request, headers={"content-type": "text/event-stream"},
                                  content=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode())
        return httpx.Response(200, request=request, json={
            **base, "object": "chat.completion",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}]})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = AsyncOpenAI(api_key="k", base_url="http://mock.test/v1", http_client=http, max_retries=0)
    client._platform = "Linux"
    model = CacheUsageChatCompletionsModel(model=MODEL, openai_client=client)
    if recovery:
        from minebot.app.effort_routing import BodyNow, EffortModel, EffortRouter
        router = EffortRouter(lambda: BodyNow(False, "waiting_on_agent", unanswered=True),
                              lambda: 0, lambda *a, **kw: None)
        model = EffortModel(model, router)
    try:
        settings = ModelSettings(max_tokens=32000) if recovery else ModelSettings()
        args = ("sys", list(items), settings, [], None, [], ModelTracing.DISABLED)
        if stream:
            [event async for event in model.stream_response(*args)]
        else:
            await model.get_response(*args)
    finally:
        await http.aclose()
    return sent[0]


def test_deepseek_recovery_is_capped_on_the_wire():
    for stream in (False, True):
        request = asyncio.run(_sent_messages(_requests()[0], stream=stream, recovery=True))
        assert request.get("max_tokens", request.get("max_completion_tokens")) == 4096
        assert request["reasoning_effort"] == "low"


def _thinking_sent(messages):
    return [message for message in messages if message.get("reasoning_content")] or [
        text for text in ("thought one", "thought two") if text in json.dumps(messages)]


def test_no_thinking_reaches_the_provider_at_a_turns_first_call_or_inside_its_tool_loop():
    requests = _requests()
    # requests[3] opens turn two after a tool loop that thought; requests[2] and [4] are inside tool loops.
    for items in (requests[2], requests[3], requests[4]):
        assert any(item.get("type") == "reasoning" for item in items)
        for stream in (False, True):
            messages = asyncio.run(_sent_messages(items, stream))
            assert _thinking_sent(messages) == []
            # What was done still goes: every call and its result.
            calls = [call["id"] for message in messages for call in message.get("tool_calls") or []]
            assert calls == [item["call_id"] for item in items if item.get("type") == "function_call"]
            assert messages[-1]["content"].startswith("CURRENT_CONTEXT:")


def test_each_request_repeats_the_one_before_it_up_to_its_current_context():
    sent = [asyncio.run(_sent_messages(items)) for items in _requests()]
    for before, after in zip(sent, sent[1:]):
        assert before[-1]["content"].startswith("CURRENT_CONTEXT:")
        assert after[:len(before) - 1] == before[:-1]


def test_chat_completions_lowers_minimal_effort_to_low():
    from openai.types.shared import Reasoning

    sent = []

    async def run_effort(effort, route=MODEL):
        async def handler(request):
            body = json.loads((await request.aread()).decode())
            sent.append(body)
            return httpx.Response(200, request=request, json={
                "id": "r", "created": 1, "model": MODEL, "object": "chat.completion",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}]})

        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        client = AsyncOpenAI(api_key="k", base_url="http://mock.test/v1", http_client=http, max_retries=0)
        client._platform = "Linux"
        model = CacheUsageChatCompletionsModel(model=route, openai_client=client)
        try:
            settings = ModelSettings(reasoning=Reasoning(effort=effort))
            await model.get_response("sys", "hello", settings, [], None, [], ModelTracing.DISABLED)
        finally:
            await http.aclose()

    for effort in ("minimal", "low", "medium", "none"):
        asyncio.run(run_effort(effort))
    assert [r.get("reasoning_effort") for r in sent] == ["low", "low", "medium", "none"]
    assert all("thinking" not in r for r in sent)
    for effort in ("low", "medium", "none"):
        asyncio.run(run_effort(effort, MODEL + "-1214-tx"))
    assert [r.get("reasoning_effort") for r in sent[-3:]] == ["low", "medium", None]
    assert sent[-1]["thinking"] == {"type": "disabled"}
    assert all("thinking" not in r for r in sent[:-1])
    asyncio.run(run_effort("none", MODEL + "-1214"))
    assert sent[-1]["thinking"] == {"type": "disabled"} and "reasoning_effort" not in sent[-1]
    asyncio.run(run_effort("low", MODEL + "-1214"))
    assert sent[-1]["reasoning_effort"] == "low" and "thinking" not in sent[-1]
