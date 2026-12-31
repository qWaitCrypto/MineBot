"""The Agent's model never forces a call: whatever the Body does, each request leaves the tool choice as the
turn's settings have it, so a turn may end in words."""
import asyncio
from types import SimpleNamespace

import pytest
from agents import ModelSettings

from minebot.app import effort_routing
from minebot.app.effort_routing import BodyNow, EffortModel, EffortRouter, levels_from
from minebot.app.fact_view import UNKNOWN, WAITING, WORKING

WAKE = {"role": "user", "content": "No need on the ledger can be worked on now."}
SAID = {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Waiting for dawn."}]}


class Recorder:
    def __init__(self):
        self.settings = []

    async def get_response(self, system_instructions, input, model_settings, *args, **kwargs):
        self.settings.append(model_settings)
        return "answered"

    async def stream_response(self, system_instructions, input, model_settings, *args, **kwargs):
        self.settings.append(model_settings)
        yield "answered"


@pytest.mark.parametrize("work", [WAITING, WORKING, UNKNOWN, None])
@pytest.mark.parametrize("input", [None, [WAKE], [WAKE, SAID, WAKE]])
def test_no_request_requires_a_call_whatever_the_body_does(work, input):
    # A router carrying a last_work attribute, as one did when the waiting Body forced a call, changes nothing.
    router = SimpleNamespace(request=lambda: "low", last_work=work)
    model = Recorder()
    effort_model = EffortModel(model, router)

    async def send():
        await effort_model.get_response("SYSTEM", input, ModelSettings(), [], None, [], None)
        return [event async for event in effort_model.stream_response("SYSTEM", input, ModelSettings())]

    asyncio.run(send())
    assert [settings.tool_choice for settings in model.settings] == [None, None]


@pytest.mark.parametrize("work", [WAITING, WORKING, UNKNOWN])
def test_the_router_reading_a_waiting_body_leaves_the_turns_tool_choice(work):
    router = EffortRouter(lambda: BodyNow(False, work), lambda: 0, lambda name, **payload: None, levels_from({}))
    router.turn_started()
    model = Recorder()
    asyncio.run(EffortModel(model, router).get_response("SYSTEM", [WAKE], ModelSettings(tool_choice="auto"),
                                                        [], None, [], None))
    assert model.settings[0].tool_choice == "auto"


def test_the_forced_call_is_gone():
    assert not hasattr(effort_routing, "_called_lately")
    assert not hasattr(EffortModel, "_call_if_waiting")
