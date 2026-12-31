"""A preamble (phase commentary) with no call is not the end of a model step on the Responses route."""
import asyncio
from types import SimpleNamespace

from openai.types.responses import (ResponseCompletedEvent, ResponseFunctionToolCall, ResponseOutputMessage,
                                    ResponseOutputText)
from openai.types.responses.response import Response
from openai.types.responses.response_usage import InputTokensDetails, OutputTokensDetails, ResponseUsage

from minebot.app import request_layout
from minebot.app.request_layout import LayoutReportingResponsesModel, RequestLayoutTracker, commentary_only


def _message(text, phase):
    return ResponseOutputMessage(id="m", type="message", role="assistant", status="completed", phase=phase,
                                 content=[ResponseOutputText(type="output_text", text=text, annotations=[])])


def _call():
    return ResponseFunctionToolCall(id="f", type="function_call", call_id="c1", name="run_body_program", arguments="{}")


def _completed(output):
    usage = ResponseUsage(input_tokens=100, output_tokens=10, total_tokens=110,
                          input_tokens_details=InputTokensDetails(cached_tokens=80, cache_write_tokens=0),
                          output_tokens_details=OutputTokensDetails(reasoning_tokens=5))
    response = Response.model_construct(id="r", output=output, usage=usage)
    return ResponseCompletedEvent.model_construct(type="response.completed", response=response, sequence_number=1)


def test_commentary_only_reads_the_phase():
    assert commentary_only([_message("I'll climb out.", "commentary")])
    assert not commentary_only([_message("Done.", "final_answer")])
    assert not commentary_only([_message("I'll climb out.", "commentary"), _call()])
    assert not commentary_only([_message("no phase", None)])


def test_a_preamble_is_asked_on_and_the_step_carries_both(monkeypatch):
    answers = [[_message("I'll climb out.", "commentary")], [_call()]]
    inputs = []

    async def parent_stream(self, system_instructions, input, *args, **kwargs):
        assert system_instructions is None
        inputs.append(input)
        yield _completed(answers[len(inputs) - 1])

    monkeypatch.setattr(request_layout.OpenAIResponsesModel, "stream_response", parent_stream)
    model = LayoutReportingResponsesModel.__new__(LayoutReportingResponsesModel)
    model._tracker = RequestLayoutTracker()
    model._inline_instructions = True

    async def run():
        return [event async for event in model.stream_response("rules", [{"role": "user", "content": "go"}], None, [], None,
                                                                 [], None)]

    events = asyncio.run(run())
    assert inputs[0] == [{"role": "developer", "content": "rules"}, {"role": "user", "content": "go"}]
    assert inputs[1][:-1] == inputs[0]
    assert len(inputs) == 2 and inputs[1][-1]["phase"] == "commentary"
    assert len(events) == 1
    output = events[0].response.output
    assert [item.type for item in output] == ["message", "function_call"]
    assert events[0].response.usage.input_tokens == 100 and events[0].response.usage.output_tokens == 20
    assert model.last_request_layout["commentary_continued"] == 1
    assert model.last_request_layout["continued_input_tokens"] == 100


def test_a_final_answer_ends_the_step(monkeypatch):
    calls = []

    async def parent_stream(self, *args, **kwargs):
        calls.append(1)
        yield _completed([_message("Night is over.", "final_answer")])

    monkeypatch.setattr(request_layout.OpenAIResponsesModel, "stream_response", parent_stream)
    model = LayoutReportingResponsesModel.__new__(LayoutReportingResponsesModel)
    model._tracker = RequestLayoutTracker()

    async def run():
        return [event async for event in model.stream_response(None, "go", None, [], None, [], None)]

    assert len(asyncio.run(run())) == 1 and calls == [1]
