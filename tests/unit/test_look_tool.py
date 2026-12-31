from __future__ import annotations

from minebot.app import commit_next

import asyncio
import json

import httpx
from agents import ModelSettings, Runner
from openai import AsyncOpenAI, omit

from minebot.app.chat_usage import CacheUsageChatCompletionsModel
from minebot.app.config import provider_registry_from_env
from minebot.app.look import LookResult, look_tool
from minebot.app.model_provider import ModelProviderRegistry
from minebot.app.runner import AgentRuntime, RuntimeRunContext
from minebot.brain.context import AgentContext
from minebot.brain.lifecycle import LifecycleController, LifecycleState
from minebot.brain.modes import ModeRuntime
from minebot.brain.progress import ProgressAuthority
from minebot.brain.provider import Capabilities, ProviderConfig
from minebot.brain.registry import ToolRegistry
from minebot.game.real_client_body import RealClientBody
from minebot.game.real_client_ipc import RealClientIpcError
from tests.unit.test_real_client_body import FakeClientIpc


MODEL = "deepseek-v4.1-flash-1017"
PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGMwmHUWAAKVAZiOsiTeAAAAAElFTkSuQmCC"
IMAGE_URL = f"data:image/png;base64,{PNG}"
CAPTURE_TIME = "2026-11-12T12:34:56Z"
DROPPED = f"[image from look at {CAPTURE_TIME} dropped]"
TEXT = "Position (4.50, 70.00, 9.50), dimension minecraft:overworld, player facing yaw 90°, pitch -5°; W"


class CaptureClient(FakeClientIpc):
    def __init__(self):
        super().__init__()
        self.modes = []

    def look(self, mode):
        self.modes.append(mode)
        return {"text": TEXT, "captured_at": CAPTURE_TIME, "mime_type": "image/png", "image_base64": PNG}


def test_look_is_a_read_with_a_text_line_and_image():
    client = CaptureClient()
    tool = look_tool(RealClientBody("Bot", client).look)
    for arguments in ({}, {"mode": "around"}, {"mode": "faces"}):
        result = tool.callable(arguments)
        assert isinstance(result, LookResult)
        assert result.success and result.metrics == {"text": TEXT}
        assert result.image_url == IMAGE_URL
        assert PNG not in json.dumps(result.to_payload())
    assert client.modes == ["first", "around", "faces"]
    assert tool.sidecar.agent and not tool.sidecar.can_mutate_body
    assert client.commands == client.actions == client.canceled == []


def test_failed_capture_stays_a_read_error():
    def unavailable(_mode):
        raise RealClientIpcError("client closed")

    result = look_tool(unavailable).callable({})
    assert not result.success and result.reason == "look_unavailable"


def test_provider_manifest_enables_images_from_configured_route_modalities():
    env = {"MINEBOT_LLM_MODEL": MODEL, "MINEBOT_LLM_FAST_MODEL": "other-model",
           "MINEBOT_LLM_API_KEY": "unused"}
    for kind in ("openai_chat", "openai_responses"):
        registry = provider_registry_from_env({**env, "MINEBOT_LLM_KIND": kind,
                                               "MINEBOT_LLM_MODALITIES": "text,image"})
        manifest = {row["name"]: row["capabilities"]["multimodal"] for row in registry.trace_configs()}
        assert manifest == {"primary": True, "fast": True}
        registry = provider_registry_from_env({**env, "MINEBOT_LLM_KIND": kind})
        manifest = {row["name"]: row["capabilities"]["multimodal"] for row in registry.trace_configs()}
        assert manifest == {"primary": False, "fast": False}


def test_chat_request_carries_look_image_once_and_saves_only_text():
    async def exercise():
        requests = []

        async def handler(request):
            assert request.url.path == "/v1/chat/completions"
            assert "Authorization" not in request.headers
            body = json.loads(await request.aread())
            requests.append(body)
            message = {"role": "assistant", "content": "done"}
            finish = "stop"
            if len(requests) == 1:
                message = {"role": "assistant", "tool_calls": [
                    {"id": "look-1", "type": "function", "function": {"name": "look", "arguments": "{}"}},
                    {"id": "look-2", "type": "function", "function": {"name": "look", "arguments": '{"mode":"faces"}'}},
                ]}
                finish = "tool_calls"
            return httpx.Response(200, json={"id": "r", "model": MODEL, "created": 1, "object": "chat.completion",
                                            "choices": [{"index": 0, "message": message, "finish_reason": finish}]})

        ipc = CaptureClient()
        body = RealClientBody("Bot", ipc)
        registry = ToolRegistry()
        registry.register(look_tool(body.look))
        provider = ModelProviderRegistry([ProviderConfig(
            "primary", "openai_chat", MODEL, capabilities=Capabilities(multimodal=True),
        )], env={}, install_tracing_policy=False)
        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        async with AsyncOpenAI(api_key="", admin_api_key="", _enforce_credentials=False,
                               base_url="http://mock.test/v1", http_client=http, max_retries=0) as client:
            client._platform = "Linux"
            provider._models["primary"] = CacheUsageChatCompletionsModel(model=MODEL, openai_client=client)
            runtime = AgentRuntime(
                body=body, registry=registry, agent_context=AgentContext(system_prompt="sys", goal_text="look"),
                lifecycle=LifecycleController(), mode_runtime=ModeRuntime(), authority=ProgressAuthority(),
                model_provider=provider,
            )
            profile = runtime.mode_runtime.profile_for(LifecycleState.ACTIVE)
            config = runtime._run_config(profile)
            config.tracing_disabled = True
            config.model_settings = config.model_settings.resolve(ModelSettings(extra_headers={"Authorization": omit}))
            claim = commit_next.take(runtime.body_control, "already-running", holder="agent_plan")
            try:
                for text in ("What is in front of you?", "Carry on."):
                    context = RuntimeRunContext(runtime.agent_context, runtime.weld_context, profile, runtime=runtime)
                    await Runner.run(runtime._agent_for_profile(profile), text, context=context,
                                     run_config=config, session=runtime.conversation_session)
                    assert context.look_images == {}
                assert runtime.body_control.owns("already-running", claim.generation)
                assert not ipc.canceled and not ipc.commands and not ipc.actions
                stored = await runtime.conversation_session.get_items()
                assert PNG not in json.dumps(stored)
                assert sum(DROPPED in item.get("output", "") for item in stored) == 2
            finally:
                runtime.close()
        return requests

    initial, visible, later = asyncio.run(exercise())
    assert len(initial["tools"]) == 1 and initial["tools"][0]["function"]["name"] == "look"
    messages = visible["messages"]
    first = next(index for index, message in enumerate(messages) if message["role"] == "tool")
    assert [message["content"] for message in messages[first:first + 2]] == [TEXT, TEXT]
    assert messages[first + 2] == {"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": IMAGE_URL, "detail": "auto"}},
        {"type": "image_url", "image_url": {"url": IMAGE_URL, "detail": "auto"}},
    ]}
    assert DROPPED not in json.dumps(visible)
    assert PNG not in json.dumps(later)
    assert [message["content"] for message in later["messages"] if message["role"] == "tool"] == [
        f"{TEXT}\n{DROPPED}", f"{TEXT}\n{DROPPED}",
    ]
