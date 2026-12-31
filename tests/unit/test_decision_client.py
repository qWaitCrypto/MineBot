import json
import asyncio

import httpx

from minebot.app.decision_client import DecisionAnswer, DecisionClient, DecisionPriority


class FakeClient:
    def __init__(self):
        self.calls = []
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def post(self, url, json):
        self.calls.append(json)
        self.started.set()
        await self.release.wait()
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"answers": {"q": {"choice": "satisfied"}}})

    async def aclose(self):
        return None


def test_single_inflight_and_high_priority_stales_lower_answer():
    async def scenario():
        fake = FakeClient()
        client = DecisionClient(client=fake)
        low = asyncio.create_task(client.ask({"id": "low"}, priority=DecisionPriority.PLAN))
        await fake.started.wait()
        high = asyncio.create_task(client.ask({"id": "high"}, priority=DecisionPriority.SUPERVISION))
        await asyncio.sleep(0)
        fake.release.set()
        low_answer, high_answer = await asyncio.gather(low, high)
        await client.close()
        return low_answer, high_answer, fake.calls

    low, high, calls = asyncio.run(scenario())
    assert low.stale and low.choice == "unknown" and low.raw is None
    assert high.choice == "satisfied"
    assert [call["id"] for call in calls] == ["low", "high"]


def test_successor_keeps_its_answer_when_supervision_arrives():
    async def scenario():
        fake = FakeClient()
        client = DecisionClient(client=fake)
        # Both a successor already on the wire and one still in the queue
        # must reach their caller. Supervision still goes before queued work.
        low = asyncio.create_task(client.ask({"id": "on_wire"}, successor=True))
        try:
            await fake.started.wait()
            queued = asyncio.create_task(client.ask({"id": "queued"}, successor=True))
            await asyncio.sleep(0)
            high = asyncio.create_task(client.ask({"id": "high"}, priority=DecisionPriority.SUPERVISION))
            await asyncio.sleep(0)
            fake.release.set()
            return await asyncio.gather(low, queued, high), fake.calls
        finally:
            fake.release.set()
            await client.close()

    answers, calls = asyncio.run(scenario())
    assert all(answer.choice == "satisfied" and answer.raw and not answer.stale for answer in answers)
    assert calls == [{"id": "on_wire"}, {"id": "high"}, {"id": "queued"}]


def test_client_transport_failure_is_unknown():
    class Broken:
        async def post(self, url, json):
            raise httpx.ConnectError("offline")
        async def aclose(self):
            return None

    async def scenario():
        client = DecisionClient(client=Broken())
        result = await client.ask({"id": "x"})
        await client.close()
        return result

    answer = asyncio.run(scenario())
    assert answer.choice == "unknown"
    assert answer.error_type == "transport"


def test_response_json_decode_failure_is_observable_without_logging_body():
    class InvalidJson:
        async def post(self, url, json):
            return httpx.Response(200, request=httpx.Request("POST", url), content=b"not json")

        async def aclose(self):
            return None

    events = []

    async def scenario():
        client = DecisionClient(client=InvalidJson(), emit=lambda name, **fields: events.append((name, fields)))
        answer = await client.ask({"id": "bad-json"})
        await client.close()
        return answer

    answer = asyncio.run(scenario())
    response = next(fields for name, fields in events if name == "decision_response")
    assert answer.raw is None
    assert answer.error_type == "json_decode"
    assert response["error_type"] == "json_decode"
    assert "body" not in response


class Switched:
    """A scorer that answers while up and refuses while down, as a forwarder that returns 502."""

    def __init__(self):
        self.up = True
        self.asked = 0

    async def post(self, url, json):
        self.asked += 1
        if not self.up:
            return httpx.Response(502, request=httpx.Request("POST", url), text="Bad Gateway")
        return httpx.Response(200, request=httpx.Request("POST", url), json={"answers": {"q": {"choice": "stay"}}})

    async def aclose(self):
        return None


async def _ask(client, scorer, up, times=1):
    scorer.up = up
    for _ in range(times):
        # A new payload each time: a payload answered before is answered from memory.
        await client.ask({"id": scorer.asked})


def test_an_outage_is_told_once_when_it_begins_once_when_answers_return_and_again_next_time():
    from minebot.app import decision_client as module

    events, told = [], []

    async def scenario():
        scorer = Switched()
        client = DecisionClient(client=scorer, emit=lambda name, **fields: events.append((name, fields)),
                                on_link=lambda state, facts: told.append((state, facts)))
        await _ask(client, scorer, up=False)
        await _ask(client, scorer, up=True)
        assert told == []
        await _ask(client, scorer, up=False, times=module.DOWN_AFTER_FAILURES)
        assert [state for state, _ in told] == ["unavailable"]
        await _ask(client, scorer, up=False, times=2)
        assert [state for state, _ in told] == ["unavailable"]
        await _ask(client, scorer, up=True)
        assert [state for state, _ in told] == ["unavailable", "available"]
        await _ask(client, scorer, up=False, times=module.DOWN_AFTER_FAILURES)
        await client.close()

    asyncio.run(scenario())
    assert [state for state, _ in told] == ["unavailable", "available", "unavailable"]
    assert [facts["unanswered"] for _, facts in told] == [3, 5, 3]
    assert [fields["state"] for name, fields in events if name == "decision_link"] == [
        "unavailable", "available", "unavailable"]


def test_requests_left_unanswered_for_the_silent_stretch_are_an_outage(monkeypatch):
    from minebot.app import decision_client as module

    clock = [100.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    told = []

    async def scenario():
        scorer = Switched()
        client = DecisionClient(client=scorer, on_link=lambda state, facts: told.append((state, facts)))
        await _ask(client, scorer, up=False)
        clock[0] += module.SILENT_AFTER_S - 1
        await _ask(client, scorer, up=False)
        assert told == []
        clock[0] += 1
        await _ask(client, scorer, up=False)
        await client.close()

    asyncio.run(scenario())
    assert told == [("unavailable", {"unanswered": 3, "down_for_s": module.SILENT_AFTER_S, "error": "no_answer"})]


def test_worker_shutdown_does_not_wait_again_when_transport_swallows_cancellation():
    async def run():
        client = DecisionClient()
        started = asyncio.Event()

        async def interrupted_post(request):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                # A transport cleanup can return a last unknown response.
                return DecisionAnswer('unknown', None, 0, request.sequence)

        client._post = interrupted_post
        caller = asyncio.create_task(client.ask({'state': {}, 'questions': {}}))
        await started.wait()
        worker = client._worker
        worker.cancel()
        try:
            done, pending = await asyncio.wait({worker}, timeout=.1)
            assert not pending, 'cancelled worker waited on an empty queue again'
            assert worker.cancelled()
            assert (await caller).choice == 'unknown'
        finally:
            worker.cancel()
            caller.cancel()
            await asyncio.gather(worker, caller, return_exceptions=True)
            await client.close()

    asyncio.run(run())


def test_a_request_its_caller_stopped_waiting_for_is_not_sent():
    async def scenario():
        fake = FakeClient()
        client = DecisionClient(client=fake)
        first = asyncio.create_task(client.ask({"id": "first"}))
        await fake.started.wait()
        dropped = asyncio.create_task(client.ask({"id": "dropped"}))
        kept = asyncio.create_task(client.ask({"id": "kept"}))
        await asyncio.sleep(0)
        dropped.cancel()
        await asyncio.gather(dropped, return_exceptions=True)
        fake.release.set()
        await asyncio.gather(first, kept)
        await client.close()
        return fake.calls

    assert [call["id"] for call in asyncio.run(scenario())] == ["first", "kept"]


def test_the_channel_is_unreachable_from_an_unanswered_request_until_the_next_answer():
    class Flaky:
        down = True

        async def post(self, url, json):
            if self.down:
                raise httpx.ConnectError("offline")
            return httpx.Response(200, request=httpx.Request("POST", url),
                                  json={"answers": {"q": {"choice": "stay"}}})

        async def aclose(self):
            return None

    async def scenario():
        fake = Flaky()
        client = DecisionClient(client=fake)
        seen = [client.unreachable]
        await client.ask({"id": "x"})
        seen.append(client.unreachable)
        fake.down = False
        await client.ask({"id": "x"})
        seen.append(client.unreachable)
        await client.close()
        return seen

    assert asyncio.run(scenario()) == [False, True, False]


class Answering:
    def __init__(self):
        self.calls = []

    async def post(self, url, json):
        self.calls.append(json)
        if json.get("down"):
            raise httpx.ConnectError("offline")
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"answers": {"q": {"choice": "stay"}}})

    async def aclose(self):
        return None


def test_a_payload_answered_within_the_memory_window_is_answered_again_without_a_request(monkeypatch):
    from minebot.app import decision_client as module

    clock = [100.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    events = []

    async def scenario():
        fake = Answering()
        client = DecisionClient(client=fake, emit=lambda name, **fields: events.append((name, fields)))
        first = await client.ask({"state": {"a": 1}, "id": "x"})
        await client.ask({"state": {"a": 2}, "id": "x"})
        clock[0] += module.REMEMBER_S - 1
        again = await client.ask({"state": {"a": 1}, "id": "x"})
        await client.close()
        return fake.calls, first, again

    calls, first, again = asyncio.run(scenario())
    assert len(calls) == 2
    assert again.choice == first.choice == "stay" and again.raw == first.raw and not again.stale
    responses = [fields for name, fields in events if name == "decision_response"]
    requests = [fields for name, fields in events if name == "decision_request"]
    assert [r.get("cached", False) for r in requests] == [False, False, True]
    assert [r.get("cached", False) for r in responses] == [False, False, True]
    assert responses[2]["choice"] == "stay" and responses[2]["response"] == responses[0]["response"]
    assert requests[2]["payload"] == {"state": {"a": 1}, "id": "x"}


def test_a_payload_is_asked_again_after_the_memory_window_or_in_another_key_order(monkeypatch):
    from minebot.app import decision_client as module

    clock = [100.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])

    async def scenario():
        fake = Answering()
        client = DecisionClient(client=fake)
        await client.ask({"state": {"a": 1, "b": 2}})
        await client.ask({"state": {"b": 2, "a": 1}})
        clock[0] += module.REMEMBER_S + 1
        await client.ask({"state": {"a": 1, "b": 2}})
        await client.close()
        return fake.calls

    assert len(asyncio.run(scenario())) == 3


def test_an_unanswered_payload_is_asked_again():
    async def scenario():
        fake = Answering()
        client = DecisionClient(client=fake)
        first = await client.ask({"down": True})
        second = await client.ask({"down": True})
        await client.close()
        return fake.calls, first, second, client.unreachable

    calls, first, second, unreachable = asyncio.run(scenario())
    assert first.choice == second.choice == "unknown"
    assert len(calls) == 2 and unreachable


def test_a_hosted_scorer_gets_its_model_in_the_body_and_its_key_from_a_file(monkeypatch, tmp_path):
    from minebot.app import decision_client as module

    key = tmp_path / "key"
    key.write_text("sk-test\n")
    monkeypatch.setenv("MINEBOT_DECISION_MODEL", "hosted-1")
    monkeypatch.setenv("MINEBOT_DECISION_API_KEY_FILE", str(key))
    seen = []

    def handler(request):
        seen.append((request.headers.get("authorization"), json.loads(request.content)))
        return httpx.Response(200, json={"answers": {"q": {"choice": "stay"}}})

    real = httpx.AsyncClient
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    events = []

    async def scenario():
        client = DecisionClient(url="https://scorer.example/v1/systemone",
                                emit=lambda name, **fields: events.append((name, fields)))
        answer = await client.ask({"state": {"a": 1}})
        await client.close()
        return answer

    answer = asyncio.run(scenario())
    assert answer.choice == "stay"
    assert seen == [("Bearer sk-test", {"state": {"a": 1}, "model": "hosted-1"})]
    requests = [fields for name, fields in events if name == "decision_request"]
    assert requests[0]["payload"] == {"state": {"a": 1}}
    assert "sk-test" not in repr(events)


def test_without_a_hosted_scorer_the_body_is_the_payload_and_no_key_is_sent(monkeypatch):
    from minebot.app import decision_client as module

    monkeypatch.delenv("MINEBOT_DECISION_MODEL", raising=False)
    monkeypatch.delenv("MINEBOT_DECISION_API_KEY_FILE", raising=False)
    seen = []

    def handler(request):
        seen.append((request.headers.get("authorization"), json.loads(request.content)))
        return httpx.Response(200, json={"answers": {"q": {"choice": "stay"}}})

    real = httpx.AsyncClient
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))

    async def scenario():
        client = DecisionClient(url="http://127.0.0.1:1/v1/systemone")
        await client.ask({"state": {"a": 1}})
        await client.close()

    asyncio.run(scenario())
    assert seen == [(None, {"state": {"a": 1}})]


def _two(*names):
    return {"type": "choice", "instructions": "x", "criteria": {name: name for name in names}}


def test_single_option_questions_are_settled_locally_and_not_sent():
    class Recording(FakeClient):
        async def post(self, url, json):
            self.calls.append(json)
            return httpx.Response(200, request=httpx.Request("POST", url), json={
                "answers": {"d": {"choice": "in_danger", "probabilities": {"in_danger": 0.9, "safe": 0.1}},
                            "p": {"choice": "move_away"}}})

    async def scenario():
        fake = Recording()
        client = DecisionClient(client=fake)
        answer = await client.ask({"state": "s", "questions": {
            "q": {"type": "choice", "instructions": "x", "criteria": {"stay": "Stay."}},
            "d": _two("safe", "in_danger"), "p": _two("move_away", "engage")}})
        await client.close()
        return answer, fake.calls

    answer, calls = asyncio.run(scenario())
    assert len(calls) == 1 and list(calls[0]["questions"]) == ["d", "p"] and calls[0]["state"] == "s"
    assert answer.choice == "stay"
    assert answer.raw["answers"]["q"] == {"choice": "stay", "probabilities": {"stay": 1.0}}
    assert answer.raw["answers"]["d"]["choice"] == "in_danger"


def test_only_single_option_questions_make_no_request():
    async def scenario():
        fake = FakeClient()
        client = DecisionClient(client=fake)
        lone = await client.ask({"state": "s", "questions": {"q": {"criteria": {"stay": "Stay."}}}})
        empty = await client.ask({"state": "s", "questions": {"q": {"criteria": {}}}})
        await client.close()
        return lone, empty, fake.calls

    lone, empty, calls = asyncio.run(scenario())
    assert calls == []
    assert lone.choice == "stay" and lone.raw["answers"]["q"]["probabilities"] == {"stay": 1.0}
    assert empty.choice == "unknown" and empty.raw is None


def test_a_failed_request_stays_unanswered_whatever_was_settled():
    class Broken:
        async def post(self, url, json):
            raise httpx.ConnectError("offline")

        async def aclose(self):
            return None

    async def scenario():
        client = DecisionClient(client=Broken())
        answer = await client.ask({"questions": {"q": {"criteria": {"stay": "Stay."}}, "d": _two("safe", "in_danger")}})
        await client.close()
        return answer

    answer = asyncio.run(scenario())
    assert answer.choice == "unknown" and answer.raw is None


class Held:
    """A scorer whose answers wait until released; frames may be out together."""

    def __init__(self):
        self.calls = []
        self.release = asyncio.Event()

    async def post(self, url, json):
        self.calls.append(json)
        await self.release.wait()
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"answers": {"q": {"choice": json.get("answer", "stay")}}})

    async def aclose(self):
        return None


def test_a_frame_asked_ahead_goes_out_beside_the_channel_and_answers_the_walk_without_a_second_request():
    events = []

    async def scenario():
        fake = Held()
        client = DecisionClient(client=fake, emit=lambda name, **fields: events.append((name, fields)))
        first = asyncio.create_task(client.ask({"id": "result"}))
        await asyncio.sleep(0)
        assert client.ask_ahead({"id": "pass", "answer": "repeat"})
        assert not client.ask_ahead({"id": "pass", "answer": "repeat"})  # already out
        await asyncio.sleep(0.01)
        out_together = [call["id"] for call in fake.calls]
        fake.release.set()
        await first
        joined = await client.ask({"id": "pass", "answer": "repeat"})
        await client.close()
        return out_together, joined, fake.calls

    out_together, joined, calls = asyncio.run(scenario())
    assert sorted(out_together) == ["pass", "result"]
    assert joined.choice == "repeat" and len(calls) == 2
    ahead = [fields for name, fields in events if name == "decision_request" and fields.get("ahead")]
    assert [fields["payload"]["id"] for fields in ahead] == ["pass"]


def test_a_frame_asked_while_its_ahead_request_is_out_waits_for_that_answer():
    async def scenario():
        fake = Held()
        client = DecisionClient(client=fake)
        client.ask_ahead({"id": "pass", "answer": "repeat"})
        await asyncio.sleep(0)
        walk = asyncio.create_task(client.ask({"id": "pass", "answer": "repeat"}))
        await asyncio.sleep(0.01)
        fake.release.set()
        answer = await walk
        await client.close()
        return answer, fake.calls

    answer, calls = asyncio.run(scenario())
    assert answer.choice == "repeat" and len(calls) == 1


def test_an_ahead_frame_that_came_out_otherwise_is_asked_as_usual():
    async def scenario():
        fake = Held()
        fake.release.set()
        client = DecisionClient(client=fake)
        client.ask_ahead({"id": "pass", "facts": 1})
        await asyncio.sleep(0.01)
        answer = await client.ask({"id": "pass", "facts": 2})
        await client.close()
        return answer, fake.calls

    answer, calls = asyncio.run(scenario())
    assert answer.choice == "stay" and [call["facts"] for call in calls] == [1, 2]


def test_a_frame_nobody_waits_for_any_more_does_not_hold_the_channel():
    events = []

    async def scenario():
        fake = Held()
        client = DecisionClient(client=fake, emit=lambda name, **fields: events.append((name, fields)))
        watched = asyncio.create_task(client.ask({"id": "running frame"}))
        await asyncio.sleep(0.01)
        watched.cancel()  # the call it watched has ended
        await asyncio.gather(watched, return_exceptions=True)
        result = asyncio.create_task(client.ask({"id": "result"}))
        await asyncio.sleep(0.01)
        sent = [call["id"] for call in fake.calls]
        fake.release.set()
        answer = await result
        await client.close()
        return sent, answer

    sent, answer = asyncio.run(scenario())
    assert sent == ["running frame", "result"] and answer.choice == "stay"
    assert [name for name, _ in events if name == "decision_abandoned"] == ["decision_abandoned"]


def test_an_answer_with_no_work_choice_is_recalled_like_any_other(monkeypatch):
    from minebot.app import decision_client as module

    clock = [100.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])

    class IntentCheck(Answering):
        async def post(self, url, json):
            self.calls.append(json)
            return httpx.Response(200, request=httpx.Request("POST", url),
                                  json={"answers": {"a": {"choice": "not_shown"}}})

    async def scenario():
        fake = IntentCheck()
        client = DecisionClient(client=fake)
        asked = {"state": {"agent_intent": "a stone_pickaxe"}, "questions": {"a": {"criteria": {"shown": "", "not_shown": ""}}}}
        first = await client.ask(asked)
        clock[0] += 1
        again = await client.ask(asked)
        await client.close()
        return fake.calls, first, again

    calls, first, again = asyncio.run(scenario())
    assert len(calls) == 1
    assert again.raw == first.raw and again.raw["answers"]["a"]["choice"] == "not_shown"
