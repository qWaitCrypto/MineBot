"""The radar lives at the end of the request, outside the replayable prefix."""

import asyncio
import json
from types import SimpleNamespace

from agents import RunConfig, Runner, function_tool
from agents.models.interface import Model, ModelResponse
from agents.usage import Usage
from openai.types.responses import ResponseOutputMessage, ResponseOutputText

from minebot.app.body_program import Facts, preflight_program, program_facts
from minebot.app.prompt_cache import is_current_context_item
from minebot.app.responses_kernel import ResponsesKernel
from minebot.app.runner import RuntimeRunContext
from minebot.brain.lifecycle import LifecycleState
from minebot.game.real_client_body import RealClientBody
from tests.unit.test_agent_runtime_facts import _runtime
from tests.unit.test_radar_combined import ORIGIN, STONE, flat_world
from tests.unit.test_real_client_body import FakeClientIpc
from tests.unit.test_responses_kernel import created, terminal
from tools.radar.representations import combined_scan


class RadarIpc(FakeClientIpc):
    scan = None

    def state(self):
        return {**super().state(), 'spatial_sense': self.scan}


def scans():
    world = flat_world()
    first = combined_scan(world, ORIGIN)
    world.blocks[(0, 0, -2)] = world.blocks[(0, 1, -2)] = STONE
    return first, combined_scan(world, ORIGIN)


def wire_bytes(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode()


def test_program_reads_structured_surroundings_from_the_state_sample():
    ipc = RadarIpc()
    ipc.scan, _ = scans()
    body = RealClientBody('Bot', ipc)
    try:
        state, radar = body.get_context_state()
        assert not state.missing and radar.startswith('RADAR facing W.')
        plain = body.get_reflex_facts()
        assert 'surroundings' not in plain and 'spatial_sense' not in plain
        facts = Facts(program_facts(body.get_program_facts()))
        assert facts.surroundings['rays'][0]['walkable'] == 8
        assert not preflight_program('walk = facts.surroundings["rays"][0]["walkable"]', {})
    finally:
        body.close()


def test_sdk_prefix_is_byte_identical_and_two_turns_store_no_radar():
    @function_tool
    def inspect_column(direction: str) -> str:
        """Inspect the column in a compass direction."""
        return direction

    class CaptureModel(Model):
        def __init__(self):
            self.requests = []

        async def get_response(self, system_instructions, input, model_settings, tools, *args, **kwargs):
            self.requests.append({'system': system_instructions, 'input': input,
                                  'tools': [(tool.name, tool.description, tool.params_json_schema) for tool in tools]})
            return ModelResponse(output=[ResponseOutputMessage(
                id=f'msg-{len(self.requests)}', content=[ResponseOutputText(annotations=[], text='Observed.', type='output_text')],
                role='assistant', status='completed', type='message')], usage=Usage(), response_id=None)

        async def stream_response(self, *args, **kwargs):
            raise AssertionError('unexpected streaming call')
            yield

    from minebot.app.conversation import WindowedConversationSession

    async def scenario(samples):
        ipc = RadarIpc()
        runtime, wrapper, _ = _runtime(RealClientBody('Bot', ipc))
        runtime.body_loop._latest_facts = {'health': 20}
        runtime.body_loop.standing_orders.sync([{
            'id': 'request-tail', 'when': 'health <= 2', 'then': 'raise_shield()',
            'reason': 'test live request visibility', 'valid_for': 'session', 'where': {'health': {'at_most': 2}},
        }])
        model = CaptureModel()
        agent = runtime.agent.clone(model=model, tools=[inspect_column])
        session = WindowedConversationSession()
        try:
            for turn, sample in enumerate(samples, 1):
                ipc.scan = sample
                await Runner.run(agent, f'look {turn}', context=wrapper.context, session=session,
                                 run_config=RunConfig(tracing_disabled=True, call_model_input_filter=runtime._bounded_model_input))
            return model.requests, await session.get_items()
        finally:
            runtime.close()

    with_radar, history = asyncio.run(scenario(scans()))
    without, clean_history = asyncio.run(scenario((None, None)))
    assert wire_bytes(history) == wire_bytes(clean_history)
    assert len(history) == 4 and with_radar[0]['tools']
    for request, baseline in zip(with_radar, without, strict=True):
        last = request['input'][-1]
        assert is_current_context_item(last) and last['content'].count('RADAR ') == 1
        assert wire_bytes({**request, 'input': request['input'][:-1]}) == wire_bytes({**baseline, 'input': baseline['input'][:-1]})
    assert 'N/NE/E/SE/S/SW/W/NW=8' in with_radar[0]['input'][-1]['content']
    assert 'N=1 b2:#' in with_radar[1]['input'][-1]['content']
    assert 'STANDING ORDERS IN FORCE' in with_radar[0]['input'][-1]['content']
    assert 'request-tail v1 [session; fired 0]' in with_radar[0]['input'][-1]['content']
    assert 'RADAR ' not in json.dumps(history)


def test_native_responses_prefix_bytes_and_two_turn_history():
    class Stream:
        def __init__(self, rid):
            self.rid = rid

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def __aiter__(self):
            for event in (created(self.rid), terminal(self.rid)):
                yield SimpleNamespace(model_dump=lambda event=event, **kw: event)

    async def scenario(samples):
        ipc = RadarIpc()
        runtime, wrapper, _ = _runtime(RealClientBody('Bot', ipc))
        runtime._native_context = wrapper.context
        requests = []

        async def capture(**payload):
            requests.append(payload)
            return Stream(f'local-{len(requests)}')

        kernel = ResponsesKernel(client=SimpleNamespace(responses=SimpleNamespace(create=capture)), model='test',
                                 instructions=runtime._responses_instructions, tools=runtime._responses_tools,
                                 context=runtime._responses_context_parts, invoke=None, speak=lambda text: None,
                                 emit=lambda *args, **kwargs: None, transport='http')
        try:
            for turn, sample in enumerate(samples, 1):
                ipc.scan = sample
                await asyncio.wait_for(kernel.run(f'look {turn}'), timeout=20)
            return requests, kernel._connection.history
        finally:
            await kernel.close()
            runtime.close()

    with_radar, history = asyncio.run(scenario(scans()))
    without, clean_history = asyncio.run(scenario((None, None)))
    assert wire_bytes(history) == wire_bytes(clean_history)
    assert 'RADAR ' not in json.dumps(history)
    for request, baseline in zip(with_radar, without, strict=True):
        last = request['input'][-1]
        assert last['role'] == 'developer' and is_current_context_item(last)
        assert last['content'].count('RADAR ') == 1
        assert not any(is_current_context_item(item) for item in request['input'][:-1])
        prefix = {key: request[key] for key in ('instructions', 'tools', 'prompt_cache_key')}
        clean_prefix = {key: baseline[key] for key in prefix}
        assert wire_bytes({**prefix, 'input': request['input'][:-1]}) == wire_bytes({**clean_prefix, 'input': baseline['input'][:-1]})
    assert 'N/NE/E/SE/S/SW/W/NW=8' in with_radar[0]['input'][-1]['content']
    assert 'N=1 b2:#' in with_radar[1]['input'][-1]['content']
