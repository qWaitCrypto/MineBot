"""Check cache identity and input order on the outgoing Responses wire."""
import asyncio
import json

import httpx
import pytest

from minebot.app.model_provider import ModelProviderRegistry
from minebot.brain.provider import ProviderConfig


def _registry(kind: str) -> ModelProviderRegistry:
    cfg = ProviderConfig(name="primary", kind=kind, model="m", base_url="https://relay.example/v1", api_key_env="K")
    return ModelProviderRegistry([cfg], env={"K": "x", "MINEBOT_LLM_SESSION_ID": "minebot-s1"},
                                 install_tracing_policy=False)


def test_responses_requests_carry_the_session_id_as_headers_and_cache_key():
    asyncio.run(_send_one())


async def _send_one():
    reg = _registry("openai_responses")
    assert reg.model_settings_for("primary").extra_args == {"prompt_cache_key": "minebot-s1"}
    seen = []
    model = reg.resolve("primary")
    client = model._client

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(500)

    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with pytest.raises(Exception):
        await client.responses.create(model="m", input="hi", prompt_cache_key="minebot-s1")
    assert seen[0].headers["session-id"] == "minebot-s1"
    assert seen[0].headers["x-client-request-id"] == "minebot-s1"
    assert json.loads(seen[0].content)["prompt_cache_key"] == "minebot-s1"
    await reg.aclose()


def test_chat_routes_send_no_session_id():
    reg = _registry("openai_chat")
    assert not (reg.model_settings_for("primary").extra_args or {})

@pytest.mark.parametrize("host,model_name,previous,inline", [
    ("api.openai.com", "gpt-6.2-sol", None, True),
    ("relay.example", "gpt-6.2-sol-plus", None, True),
    ("api.openai.com", "gpt-6.2-astra", None, True),
    ("relay.example", "gpt-6.3-astra", None, True),
    ("api.openai.com", "gpt-6.2-sol", "resp_previous", False),
    ("relay.example", "gpt-6.1-sol", None, False),
    ("relay.example", "gpt-6.2x", None, False),
    ("relay.example", "other-model", None, False),
])
def test_instruction_cache_layout_on_sdk_wire(host, model_name, previous, inline):
    from agents.models.interface import ModelTracing

    async def check():
        cfg = ProviderConfig(name="primary", kind="openai_responses", model=model_name,
                             base_url=f"https://{host}/v1", api_key_env="K")
        reg = ModelProviderRegistry([cfg], env={"K": "x"}, install_tracing_policy=False)
        model = reg.resolve("primary")
        seen = []

        async def handler(request):
            seen.append(json.loads(request.content))
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=b"data: [DONE]\n\n")

        await model._client._client.aclose()
        model._client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        history = [{"role": "user", "content": "go"}]
        try:
            for items in (history, "go"):
                async for _ in model.stream_response("rules", items, reg.model_settings_for("primary"),
                                                     [], None, [], ModelTracing.DISABLED,
                                                     previous_response_id=previous):
                    pass
        finally:
            await reg.aclose()
        assert history == [{"role": "user", "content": "go"}]
        assert len(seen) == 2
        for body in seen:
            assert body.get("instructions") == (None if inline else "rules")
            assert body["input"] == ([{"role": "developer", "content": "rules"}] if inline else []) + history

    asyncio.run(check())


@pytest.mark.parametrize("model,inline,diagnostic", [
    ("gpt-6.2-sol", True, {"type": "cache_miss", "reason": "input_changed", "cache_missed_tokens": 42}),
    ("gpt-6.2-sol", True, {"type": "unavailable"}),
    ("gpt-6.1-sol", False, None),
])
def test_plan_http_replays_rules_once_and_replaces_live_tail(monkeypatch, model, inline, diagnostic):
    from minebot.app.chatgpt_auth import ChatGPTAuth
    from minebot.app.config import provider_registry_from_env
    from minebot.app.responses_kernel import ResponsesKernel

    async def check():
        monkeypatch.setattr(ChatGPTAuth, "access_token", lambda self: "mock")
        reg = provider_registry_from_env({"MINEBOT_LLM_AUTH": "chatgpt", "MINEBOT_LLM_MODEL": model})
        client, _, settings, _ = reg.responses_connection_config()
        seen, log = [], []

        async def handler(request):
            seen.append(json.loads(request.content))
            assert request.headers["session-id"] == reg.session_id
            assert seen[-1]["prompt_cache_key"] == reg.session_id
            assert "x-client-request-id" not in request.headers
            rid = f"resp_{len(seen)}"
            reply = {"id": rid, "status": "completed", "output": []}
            if len(seen) == 2 and diagnostic:
                reply["prompt_cache_diagnostics"] = diagnostic
            events = [{"type": "response.created", "response": {"id": rid}},
                      {"type": "response.completed", "response": reply}]
            body = "".join(f"data: {json.dumps(e)}\n\n" for e in events)
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=body)

        await client._client.aclose()
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

        async def instructions():
            return "Fixed rules" if len(seen) < 2 else "Updated rules"

        async def snapshot():
            return f"inventory={len(seen)}"

        kernel = ResponsesKernel(client=client, model=model, settings=settings, transport="http",
                                 instructions=instructions, context=snapshot, tools=lambda: [], invoke=None,
                                 emit=lambda kind, **kw: log.append((kind, kw)), speak=lambda _: None)
        messages = ("go", "continue", "check")
        try:
            for message in messages:
                await kernel.run(message)
        finally:
            await kernel.close()
            await reg.aclose()
        assert len(seen) == 3
        history = []
        for n, body in enumerate(seen):
            rules = "Updated rules" if n == 2 else "Fixed rules"
            assert body.get("instructions") == (None if inline else rules)
            if n and diagnostic and (n == 1 or diagnostic["type"] != "unavailable"):
                assert body["prompt_cache_options"] == {"comparison_response_id": f"resp_{n}"}
            else:
                assert "prompt_cache_options" not in body
            history.append({"role": "user", "content": messages[n]})
            head = [{"role": "developer", "content": rules}] if inline else []
            tail = [{"role": "developer", "content": f"CURRENT_CONTEXT:\ninventory={n}"}]
            assert body["input"] == head + history + tail
            assert "previous_response_id" not in body and body["store"] is False and body["stream"] is True
        assert seen[0]["prompt_cache_key"] == seen[1]["prompt_cache_key"]
        requests = [facts for event, facts in log if event == "responses_request"]
        assert requests[1]["shared_prefix_items"] == len(seen[0]["input"]) - 1
        assert not requests[2]["static_prefix_reused"]
        terminals = [facts for event, facts in log if event == "responses_terminal"]
        assert terminals[1]["prompt_cache_diagnostics"] == diagnostic

    asyncio.run(check())
