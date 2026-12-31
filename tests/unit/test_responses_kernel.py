import asyncio
import json
from types import SimpleNamespace
import unittest

import httpx
from openai import AsyncOpenAI

from minebot.app.responses_kernel import ResponsesKernel, ResponsesProtocolError, ResponsesTransportError


class Wire:
    def __init__(self, on_send):
        self.sent = []
        self.incoming = asyncio.Queue()
        self.on_send = on_send

    async def send_raw(self, raw):
        event = json.loads(raw)
        self.sent.append(event)
        await self.on_send(event, self)

    async def recv_bytes(self):
        return json.dumps(await self.incoming.get()).encode()

    def feed(self, *events):
        for event in events:
            self.incoming.put_nowait(event)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass


def created(rid):
    return {"type": "response.created", "response": {"id": rid}}


def terminal(rid, *, reason=None):
    return {"type": "response.incomplete" if reason else "response.completed",
            "response": {"id": rid, "status": "incomplete" if reason else "completed",
                         "output": [], "incomplete_details": {"reason": reason}}}


def call(call_id, name="work"):
    return {"type": "response.output_item.done", "item": {
        "type": "function_call", "call_id": call_id, "name": name, "arguments": '{"intent":"finish the requested body work"}', "async": name == "work"}}


def finished(event):
    """Whether this request delivers a finish_task the runtime took."""
    return any(item.get("type") == "function_call_output" and item["call_id"].startswith("finish")
               and json.loads(item["output"]).get("success") for item in event.get("input", []))


async def until(predicate):
    async with asyncio.timeout(5):
        while not predicate():
            await asyncio.sleep(0.001)


class ResponsesKernelTests(unittest.IsolatedAsyncioTestCase):
    async def test_http_tail_failure_cannot_revoke_received_terminal(self):
        from minebot.app.responses_kernel import _HttpResponsesConnection
        class Stream:
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            async def __aiter__(self):
                for event in (created("done"), terminal("done")):
                    yield SimpleNamespace(model_dump=lambda event=event, **kw: event)
                raise httpx.RemoteProtocolError("peer closed the chunked tail")
        async def create(**params): return Stream()
        conn = _HttpResponsesConnection(SimpleNamespace(responses=SimpleNamespace(create=create)))
        await conn._stream({})
        self.assertEqual([conn.events.get_nowait()["type"] for _ in range(conn.events.qsize())],
                         ["response.created", "response.completed"])

    async def test_http_finished_stream_reuses_connection(self):
        handlers = []
        async def serve(reader, writer):
            handlers.append(asyncio.current_task())
            try:
                for _ in range(2):
                    headers = await reader.readuntil(b"\r\n\r\n")
                    length = next(int(line.split(b":", 1)[1]) for line in headers.split(b"\r\n")
                                  if line.lower().startswith(b"content-length:"))
                    await reader.readexactly(length)
                    data = b"".join(("data: " + json.dumps(event) + "\n\n").encode()
                                    for event in (created("reuse"), terminal("reuse")))
                    writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n")
                    writer.write(f"{len(data):x}\r\n".encode() + data + b"\r\n0\r\n\r\n")
                    await writer.drain()
            except (ConnectionError, asyncio.IncompleteReadError):
                pass
            finally:
                writer.close()
                await writer.wait_closed()
        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        client = AsyncOpenAI(api_key="local-test", base_url=f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1",
                             max_retries=0, http_client=httpx.AsyncClient(trust_env=False))
        async def instructions(): return "Local reuse test"
        kernel = ResponsesKernel(client=client, model="test", tools=lambda: [], instructions=instructions,
                                 invoke=None, emit=lambda *a, **kw: None, speak=lambda text: None, transport="http")
        try:
            # The first request pays the SDK's cold imports; the guard only bounds a hang.
            await asyncio.wait_for(kernel.run("first"), 30)
            await asyncio.wait_for(kernel.run("second"), 30)
            self.assertEqual(len(handlers), 1)
        finally:
            await kernel.close()
            await client.close()
            server.close()
            await server.wait_closed()
            for handler in handlers:
                handler.cancel()
            await asyncio.gather(*handlers, return_exceptions=True)

    async def test_http_keepalive_survives_event_gap_but_idle_and_eof_fail(self):
        from minebot.app.responses_observation import observe_http_request, observe_http_response
        # Real SDK and loopback SSE: MockTransport cannot enforce socket read
        # timeouts, and its event iterator cannot represent filtered comments.
        # Keep the event gap longer than the read timeout, with room for WSL
        # scheduling under the full suite. A 100ms deadline made this test
        # occasionally measure host scheduling instead of SSE keepalives.
        read_timeout_s, heartbeat_s, heartbeat_count = 0.5, 0.05, 20
        for mode in ("keepalive", "silent", "eof"):
            with self.subTest(mode=mode):
                handlers, heartbeats = [], []
                async def serve(reader, writer):
                    handlers.append(asyncio.current_task())
                    try:
                        headers = await reader.readuntil(b"\r\n\r\n")
                        length = next(int(line.split(b":", 1)[1]) for line in headers.split(b"\r\n")
                                      if line.lower().startswith(b"content-length:"))
                        await reader.readexactly(length)
                        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n")
                        async def send(event):
                            writer.write(("data: " + json.dumps(event) + "\n\n").encode())
                            await writer.drain()
                        await send(created("loopback"))
                        if mode == "eof":
                            return
                        for _ in range(heartbeat_count):
                            await asyncio.sleep(heartbeat_s)
                            if mode == "keepalive":
                                writer.write(b": keepalive\n\n")
                                await writer.drain()
                                heartbeats.append(True)
                        await send(terminal("loopback"))
                    except ConnectionError:
                        pass
                    finally:
                        writer.close()
                        await writer.wait_closed()
                server = await asyncio.start_server(serve, "127.0.0.1", 0)
                port = server.sockets[0].getsockname()[1]
                observations = []
                client = AsyncOpenAI(api_key="local-test", base_url=f"http://127.0.0.1:{port}/v1",
                                      max_retries=0, timeout=httpx.Timeout(read_timeout_s, connect=1),
                                      http_client=httpx.AsyncClient(trust_env=False,
                                          event_hooks={"request": [observe_http_request], "response": [observe_http_response]}))
                async def instructions(): return "Local stream test"
                kernel = ResponsesKernel(client=client, model="test", tools=lambda: [],
                    instructions=instructions, invoke=None, emit=lambda event, **kw: observations.append((event, kw)),
                    speak=lambda text: None, transport="http", request_timeout_s=read_timeout_s)
                try:
                    if mode == "keepalive":
                        result = await asyncio.wait_for(kernel.run("hello"), 3)
                        self.assertEqual(result.response_id, "loopback")
                        self.assertEqual(len(heartbeats), heartbeat_count)
                        await kernel._connection.request
                        summary = next(f for e, f in observations if e == "responses_stream_summary")
                        self.assertEqual(summary["comment_count"], heartbeat_count)
                        self.assertTrue(any(e == "responses_http_phase" for e, f in observations))
                        self.assertNotIn("local-test", json.dumps(observations))
                    else:
                        with self.assertRaisesRegex(ResponsesTransportError,
                                "ReadTimeout.*last_event=response.created" if mode == "silent" else "without a terminal"):
                            await asyncio.wait_for(kernel.run("hello"), 3)
                finally:
                    await kernel.close()
                    await client.close()
                    server.close()
                    await server.wait_closed()
                    for handler in handlers:
                        handler.cancel()
                    await asyncio.gather(*handlers, return_exceptions=True)

    async def test_each_request_takes_the_effort_picked_as_it_is_sent(self):
        async def invoke(name, arguments, call_id):
            return {"success": True}
        async def on_send(event, wire):
            if len(wire.sent) == 1:
                wire.feed(created("r1"), call("c1", "read"), terminal("r1"))
            else:
                wire.feed(created("r2"), terminal("r2"))
        wire = Wire(on_send)
        kernel = self.kernel(wire, invoke)
        kernel.settings = {"reasoning": {"effort": "xhigh", "summary": "auto"}}
        picked = iter(["low", "high"])
        kernel.effort = lambda: next(picked)
        await kernel.run("the Body waits")
        self.assertEqual([event["reasoning"] for event in wire.sent],
                         [{"effort": "low", "summary": "auto"}, {"effort": "high", "summary": "auto"}])
        await kernel.close()

    async def test_namespaced_async_calls_and_compaction_keep_native_results(self):
        from minebot.app.responses_kernel import _HttpResponsesConnection

        invokes = []
        async def invoke(name, arguments, call_id):
            invokes.append((name, call_id))
            return {"success": True}
        async def on_send(event, wire):
            self.assertEqual(event["tools"][0]["type"], "namespace")
            self.assertEqual(event["tools"][0]["name"], "minebot")
            if len(wire.sent) == 1:
                item = {**call("native")["item"], "namespace": "minebot"}
                wire.feed(created("r1"), {"type": "response.output_item.done", "item": item},
                          {"type": "response.output_item.done", "item": {"type": "compaction", "encrypted_content": "opaque"}}, terminal("r1"))
            else:
                self.assertEqual(event["input"][0]["call_id"], "native")
                wire.feed(created("r2"), terminal("r2"))
        wire = Wire(on_send)
        kernel = self.kernel(wire, invoke)
        observed = []
        kernel.emit = lambda name, **kw: observed.append((name, kw))
        kernel.tool_namespace = "minebot"
        await kernel.run("work")
        self.assertEqual(invokes, [("work", "native")])
        self.assertEqual([kw["compactions"] for name, kw in observed if name == "responses_terminal"], [1, 0])
        await kernel.close()

        compact = {"type": "compaction", "encrypted_content": "opaque"}
        pending = call("pending")["item"]
        output = {"type": "function_call_output", "call_id": "pending", "output": '{"success":true}'}
        requests = []
        class Stream:
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            async def __aiter__(self):
                event = terminal("compacted")
                event["response"]["output"] = [compact] if len(requests) == 1 else []
                yield SimpleNamespace(model_dump=lambda **kw: event)
        async def create(**params):
            requests.append(params)
            return Stream()
        connection = _HttpResponsesConnection(SimpleNamespace(responses=SimpleNamespace(create=create)))
        connection.history = [{"role": "user", "content": "goal"}, pending, compact]
        async with connection:
            for inputs in ([{"role": "user", "content": "status?"}], [output], [{"role": "user", "content": "next"}]):
                await connection.send_raw(json.dumps({"type": "response.create", "input": inputs}))
                await connection.recv_bytes()
        self.assertIn(pending, requests[1]["input"])
        self.assertNotIn(pending, requests[2]["input"])
        self.assertEqual(requests[2]["input"], [compact, output, {"role": "user", "content": "next"}])

    async def test_http_snapshot_updates_leave_history_prefix_intact(self):
        from minebot.app.responses_kernel import _HttpResponsesConnection
        requests = []
        class Stream:
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            async def __aiter__(self):
                yield SimpleNamespace(model_dump=lambda **kw: terminal("r1"))
        async def create(**params):
            requests.append(params)
            return Stream()
        connection = _HttpResponsesConnection(SimpleNamespace(responses=SimpleNamespace(create=create)))
        async with connection:
            for text, snapshot in [("Build at 10,70,20", "inventory=3"), ("Continue", "inventory=4")]:
                await connection.send_raw(json.dumps({"type": "response.create", "model": "test",
                    "instructions": "Stable rules", "input": text, "_current_context": snapshot}))
                await connection.recv_bytes()
        first, second = requests
        # The snapshot is the request's live tail: replaced by the next one, never kept in the history.
        self.assertEqual(second["input"][:len(first["input"]) - 1], first["input"][:-1])
        self.assertEqual(first["input"][-1]["content"], "CURRENT_CONTEXT:\ninventory=3")
        self.assertEqual(second["input"][-1]["content"], "CURRENT_CONTEXT:\ninventory=4")
        self.assertNotIn(first["input"][-1], second["input"])
        self.assertFalse(any("CURRENT_CONTEXT" in str(item.get("content", "")) for item in connection.history))
        self.assertTrue(connection.context_usage["static_prefix_reused"])
        self.assertEqual(connection.context_usage["shared_prefix_items"], len(first["input"]) - 1)
        self.assertNotIn("_current_context", second)
        self.assertEqual(first["prompt_cache_key"], second["prompt_cache_key"])
        self.assertEqual(connection.context_usage["context_estimates"]["unit"], "tokens")

    async def test_http_snapshot_and_radar_ride_as_one_transient_tail(self):
        from minebot.app.responses_kernel import _HttpResponsesConnection

        requests = []

        class Stream:
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            async def __aiter__(self):
                yield SimpleNamespace(model_dump=lambda **kw: terminal("r1"))

        async def create(**params):
            requests.append(params)
            return Stream()

        connection = _HttpResponsesConnection(SimpleNamespace(responses=SimpleNamespace(create=create)))
        async with connection:
            for radar in ("RADAR: east is open", "RADAR: west is open"):
                await connection.send_raw(json.dumps({"type": "response.create", "model": "test",
                    "instructions": "Stable rules", "input": "Continue", "_current_context": "inventory=3",
                    "_live_context_suffix": radar}))
                await connection.recv_bytes()

        first, second = requests
        self.assertEqual(first["input"][-1], {"role": "developer",
                                              "content": "CURRENT_CONTEXT:\ninventory=3\nRADAR: east is open"})
        self.assertEqual(second["input"][:len(first["input"]) - 1], first["input"][:-1])
        self.assertEqual(second["input"][-1], {"role": "developer",
                                               "content": "CURRENT_CONTEXT:\ninventory=3\nRADAR: west is open"})
        self.assertEqual(sum("CURRENT_CONTEXT" in str(item.get("content", "")) for item in second["input"]), 1)
        self.assertFalse(any("RADAR:" in item.get("content", "") for item in connection.history))
        self.assertEqual(connection.context_usage["shared_prefix_items"], len(first["input"]) - 1)
        self.assertEqual(first["prompt_cache_key"], second["prompt_cache_key"])

    async def test_api_summary_preserves_player_requirements_and_latest_state(self):
        from minebot.app.responses_kernel import _HttpResponsesConnection
        requests = []
        class Stream:
            def __init__(self, summarize): self.summarize = summarize
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            async def __aiter__(self):
                if self.summarize:
                    yield SimpleNamespace(model_dump=lambda **kw: {"type": "response.output_text.delta", "delta": "House unfinished; roof at 10,70,20."})
                yield SimpleNamespace(model_dump=lambda **kw: terminal("r1"))
        async def create(**params):
            requests.append(params)
            return Stream("tools" not in params)
        conn = _HttpResponsesConnection(SimpleNamespace(responses=SimpleNamespace(create=create)),
            context_mode="summary", compact_threshold=400)
        goal = {"role": "user", "content": "Build a two-storey house; never remove player blocks."}
        addition = {"role": "user", "content": "Add a peaked roof at 10,70,20."}
        conn.history = [goal, call("old")["item"], {"type": "function_call_output", "call_id": "old",
            "output": json.dumps({"success": True, "old_observations": "stone 123,70,89 " * 1000})}, addition]
        async with conn:
            await conn.send_raw(json.dumps({"type": "response.create", "model": "test", "instructions": "Rules",
                "input": "Continue", "_current_context": "inventory=4; next=roof"}))
            await conn.recv_bytes()
        self.assertEqual(len(requests), 2)
        self.assertTrue(requests[0]["stream"])
        self.assertNotIn("context_management", requests[0])
        final = requests[1]["input"]
        self.assertIn(goal, final)
        self.assertIn(addition, final)
        self.assertEqual(final[-1]["content"], "CURRENT_CONTEXT:\n" + "inventory=4; next=roof")
        self.assertFalse(any(i.get("type") == "function_call" for i in final))

    async def test_api_summary_sends_the_instructions_read_after_it(self):
        from minebot.app.responses_kernel import _HttpResponsesConnection
        requests = []
        class Stream:
            def __init__(self, summarize): self.summarize = summarize
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            async def __aiter__(self):
                if self.summarize:
                    yield SimpleNamespace(model_dump=lambda **kw: {"type": "response.output_text.delta", "delta": "Notes."})
                yield SimpleNamespace(model_dump=lambda **kw: terminal("r1"))
        async def create(**params):
            requests.append(params)
            return Stream("tools" not in params)
        async def compacted():
            return "Rules\n\nAVAILABLE_SKILLS:\n- new-skill: written since"
        conn = _HttpResponsesConnection(SimpleNamespace(responses=SimpleNamespace(create=create)),
            context_mode="summary", compact_threshold=400, compacted=compacted)
        conn.history = [{"role": "user", "content": "Build a house."},
                        {"role": "assistant", "content": "stone 123,70,89 " * 1000}]
        async with conn:
            await conn.send_raw(json.dumps({"type": "response.create", "model": "test", "instructions": "Rules",
                "input": "Continue", "_current_context": "inventory=4"}))
            await conn.recv_bytes()
        self.assertEqual(requests[1]["instructions"], "Rules\n\nAVAILABLE_SKILLS:\n- new-skill: written since")

    async def test_terminal_without_eof_does_not_hold_next_request_for_model_timeout(self):
        from minebot.app.responses_kernel import _HttpResponsesConnection
        requests = []
        class Stream:
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            async def __aiter__(self):
                yield SimpleNamespace(model_dump=lambda **kw: terminal("r1"))
                if len(requests) == 1:
                    await asyncio.Event().wait()
        async def create(**params):
            requests.append(params)
            return Stream()
        facts = []
        conn = _HttpResponsesConnection(SimpleNamespace(responses=SimpleNamespace(create=create)),
                                       lambda e, **f: facts.append((e, f)))
        async with conn:
            for n in range(2):
                await asyncio.wait_for(conn.send_raw(json.dumps({"type": "response.create", "input": str(n)})), 3)
                await conn.recv_bytes()
        self.assertEqual(len(requests), 2)
        self.assertTrue(any(f.get("status") == "closed_after_terminal" for e, f in facts))

    def kernel(self, wire, invoke, instructions=None):
        async def default_instructions():
            return "Current goal"
        client = SimpleNamespace(responses=SimpleNamespace(connect=lambda **kw: wire))
        return ResponsesKernel(client=client, model="test", emit=lambda *a, **kw: None,
            speak=lambda text: None, invoke=invoke, instructions=instructions or default_instructions,
            tools=lambda: [{"type": "function", "name": "work", "async": True},
                           {"type": "function", "name": "read"}], request_timeout_s=1)

    async def test_empty_turn_returns_for_session_recovery_and_caps_only_the_next_request(self):
        async def on_send(event, wire):
            n = len(wire.sent)
            response = terminal(str(n), reason="max_output_tokens" if n == 1 else None)
            if n == 1:
                response["response"]["output"] = [{"type": "reasoning", "id": "thought"}]
            wire.feed(created(str(n)), response)
        wire = Wire(on_send)
        kernel = self.kernel(wire, None)
        kernel.settings["max_output_tokens"] = 32000
        kernel.needs_work = lambda: len(wire.sent) < 2
        seen = []
        kernel.on_reply = lambda silent, tokens: seen.append(silent)
        try:
            first = await kernel.run("find stone", max_responses=1)
            self.assertTrue(first.unanswered)
            self.assertEqual(len(wire.sent), 1)
            await kernel.run("check progress")
            await kernel.run("fresh input")
            self.assertEqual(seen, [True, False, False])
            self.assertEqual([r["max_output_tokens"] for r in wire.sent], [32000, 4096, 32000])
        finally:
            await kernel.close()

    async def test_late_result_follows_chat_on_original_call_and_fresh_context(self):
        release, started = asyncio.Event(), asyncio.Event()
        invokes, context = [], {"value": "before"}
        async def invoke(name, arguments, call_id):
            invokes.append(call_id)
            started.set()
            await release.wait()
            context["value"] = "inventory=3"
            return {"success": True, "count": 3}
        async def instructions():
            return context["value"]
        async def on_send(event, wire):
            if event["type"] == "response.create":
                n = len([e for e in wire.sent if e["type"] == "response.create"])
                wire.feed(created(f"r{n}"))
                if n == 1:
                    wire.feed(call("original"), call("original"))
                wire.feed(terminal(f"r{n}"))
        wire = Wire(on_send)
        kernel = self.kernel(wire, invoke, instructions)
        run = asyncio.create_task(kernel.run("Collect logs"))
        await started.wait()
        await until(lambda: not kernel._active)
        kernel.steer("How are you?")
        await until(lambda: len(wire.sent) == 2)
        self.assertFalse(kernel.calls["original"].task.done())
        self.assertEqual(wire.sent[1]["input"], [{"role": "user", "content": "How are you?"}])
        release.set()
        await asyncio.wait_for(run, 2)
        last = wire.sent[-1]
        self.assertEqual(last["previous_response_id"], "r2")
        self.assertEqual(last["input"][0]["call_id"], "original")
        self.assertIn("inventory=3", last["instructions"])
        self.assertNotIn("before", last["instructions"])
        self.assertEqual(invokes, ["original"])
        self.assertTrue(all("tools" in e for e in wire.sent))
        await kernel.close()

    async def test_http_keeps_work_alive_and_replays_native_history_for_late_result(self):
        release, started, finish_response = asyncio.Event(), asyncio.Event(), asyncio.Event()
        requests, spoken = [], []
        class Stream:
            def __init__(self, number):
                self.number = number
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass
            async def __aiter__(self):
                rid = f"http{self.number}"
                yield SimpleNamespace(model_dump=lambda **kw: created(rid))
                output = []
                if self.number == 1:
                    event = call("http-original")
                    reasoning = {"type": "reasoning", "encrypted_content": "opaque"}
                    yield SimpleNamespace(model_dump=lambda **kw: {"type": "response.output_item.done", "item": reasoning})
                    yield SimpleNamespace(model_dump=lambda **kw: event)
                    await finish_response.wait()
                else:
                    item = {"type": "message", "role": "assistant", "id": rid + "-text",
                            "content": [{"type": "output_text", "text": "ACK" if self.number == 2 else "COUNT=3"}]}
                    output = [item]
                event = terminal(rid)
                event["response"]["output"] = output
                yield SimpleNamespace(model_dump=lambda **kw: event)
        async def create(**params):
            requests.append(params)
            return Stream(len(requests))
        async def invoke(*args):
            started.set()
            await release.wait()
            return {"success": True, "count": 3}
        async def instructions():
            return "inventory=3" if release.is_set() else "inventory=0"
        kernel = ResponsesKernel(client=SimpleNamespace(responses=SimpleNamespace(create=create)),
            model="test", tools=lambda: [{"type": "function", "name": "work", "async": True}],
            instructions=instructions, invoke=invoke, emit=lambda *a, **kw: None,
            speak=spoken.append, transport="http", request_timeout_s=2)
        run = asyncio.create_task(kernel.run("Collect"))
        try:
            await started.wait()
            kernel.steer("How is it going?")
            await asyncio.sleep(0.01)
            self.assertEqual(len(requests), 1)  # HTTP input waits for the model, not the body.
            finish_response.set()
            await until(lambda: "ACK" in spoken)
            self.assertFalse(kernel.calls["http-original"].task.done())
            self.assertEqual(requests[1]["input"][-1]["content"], "How is it going?")
            release.set()
            await asyncio.wait_for(run, 2)
            self.assertEqual(spoken, ["ACK", "COUNT=3"])
            last = requests[-1]
            self.assertEqual(sum(i.get("type") == "function_call_output" for i in last["input"]), 1)
            self.assertEqual(last["input"][-1]["call_id"], "http-original")
            self.assertEqual(sum(i.get("type") == "function_call" for i in last["input"]), 1)
            self.assertTrue(any(i.get("encrypted_content") == "opaque" for i in last["input"]))
            self.assertIn("inventory=3", last["instructions"])
            self.assertNotIn("inventory=0", last["instructions"])
            self.assertTrue(all(not p["store"] and "previous_response_id" not in p for p in requests))
        finally:
            release.set()
            finish_response.set()
            run.cancel()
            await asyncio.gather(run, return_exceptions=True)
            await kernel.close()

    async def test_native_steering_uses_automatic_successor_without_duplicate_input(self):
        release, started = asyncio.Event(), asyncio.Event()
        async def invoke(*args):
            started.set()
            await release.wait()
            return {"success": True}
        async def on_send(event, wire):
            if event["type"] == "response.create":
                if not event.get("previous_response_id"):
                    wire.feed(created("r1"), call("job"))
                else:
                    wire.feed(created("r3"), terminal("r3"))
            else:
                self.assertEqual(event["previous_response_id"], "r1")
                wire.feed({"type": "response.steer.accepted"}, terminal("r1", reason="steered"),
                          created("r2"), terminal("r2"))
        wire = Wire(on_send)
        kernel = self.kernel(wire, invoke)
        run = asyncio.create_task(kernel.run("Start"))
        await started.wait()
        kernel.steer("Then return home")
        await until(lambda: kernel.previous_response_id == "r2" and not kernel._active)
        self.assertFalse(kernel.calls["job"].task.done())
        self.assertEqual(len(wire.sent), 2)
        release.set()
        await asyncio.wait_for(run, 2)
        self.assertEqual(wire.sent[-1]["previous_response_id"], "r2")
        self.assertEqual(wire.sent[-1]["input"][0]["call_id"], "job")
        self.assertEqual(sum("Then return home" in json.dumps(e) for e in wire.sent), 1)
        await kernel.close()

    async def test_http_failed_stream_preserves_running_call_and_resumes_once(self):
        for failure in ("interrupted", "timeout", "eof", "api_error",
                        "upstream_error", "nested_upstream_error", "upstream_response_failed"):
            with self.subTest(failure=failure):
                await self._http_failed_stream_preserves_running_call_and_resumes_once(failure)

    async def _http_failed_stream_preserves_running_call_and_resumes_once(self, failure):
        started, release = asyncio.Event(), asyncio.Event()
        requests, invoked = [], []
        class Stream:
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            async def __aiter__(self):
                yield SimpleNamespace(model_dump=lambda **kw: created(f"r{len(requests)}"))
                if len(requests) == 1:
                    yield SimpleNamespace(model_dump=lambda **kw: call("original"))
                    await started.wait()
                    if failure == "interrupted":
                        raise OSError("stream interrupted")
                    if failure == "timeout":
                        raise httpx.ReadTimeout("No network bytes within the SDK read timeout")
                    if failure == "api_error":
                        yield SimpleNamespace(model_dump=lambda **kw: {"type": "error", "code": "server_error", "message": "unavailable"})
                    if failure in {"upstream_error", "nested_upstream_error", "upstream_response_failed"}:
                        error = {"code": "upstream_http2_stream_error", "message": "Upstream HTTP/2 stream failed"}
                        event = ({"type": "response.failed", "response": {"id": "r1", "status": "failed", "error": error}}
                                 if failure == "upstream_response_failed" else
                                 {"type": "error", "error": error} if failure == "nested_upstream_error" else
                                 {"type": "error", **error})
                        # A partial next call must never execute during recovery.
                        yield SimpleNamespace(model_dump=lambda **kw: {"type": "response.output_item.added", "item": {
                            "type": "function_call", "call_id": "partial", "name": "work", "arguments": "", "async": True}})
                        yield SimpleNamespace(model_dump=lambda **kw: {"type": "response.function_call_arguments.delta",
                            "call_id": "partial", "delta": '{"unfinished":'})
                        yield SimpleNamespace(model_dump=lambda **kw: event)
                    return
                yield SimpleNamespace(model_dump=lambda **kw: terminal("r2"))
        async def create(**params):
            requests.append(params)
            return Stream()
        async def invoke(name, arguments, call_id):
            invoked.append(call_id)
            started.set()
            await release.wait()
            return {"success": True, "count": 24}
        async def instructions(): return "Fresh world state"
        kernel = ResponsesKernel(client=SimpleNamespace(responses=SimpleNamespace(create=create)),
            model="test", tools=lambda: [{"name": "work", "async": True}], instructions=instructions,
            invoke=invoke, emit=lambda *a, **kw: None, speak=lambda text: None, transport="http", request_timeout_s=0.1)
        try:
            with self.assertRaises(ResponsesTransportError) as caught:
                await kernel.run("Collect 24 logs")
            from minebot.app.model_provider import is_retryable_model_error
            self.assertTrue(is_retryable_model_error(caught.exception))
            self.assertFalse(kernel.calls["original"].task.done())
            release.set()
            await asyncio.wait_for(kernel.run("Continue from the actual result"), 2)
            history = requests[-1]["input"]
            self.assertEqual(invoked, ["original"])
            self.assertEqual(sum(i.get("call_id") == "original" and i.get("type") == "function_call" for i in history), 1)
            self.assertEqual(sum(i.get("call_id") == "original" and i.get("type") == "function_call_output" for i in history), 1)
        finally:
            release.set()
            await kernel.close()

    async def test_permanent_response_errors_remain_nonretryable(self):
        from minebot.app.model_provider import is_retryable_model_error
        for code in ("invalid_request_error", "unknown_provider_error"):
            with self.subTest(code=code):
                async def on_send(event, wire):
                    wire.feed(created("r1"), {"type": "error", "code": code, "message": "Rejected"})
                wire = Wire(on_send)
                kernel = self.kernel(wire, lambda *args: None)
                try:
                    with self.assertRaises(ResponsesProtocolError) as caught:
                        await kernel.run("Work")
                    self.assertFalse(is_retryable_model_error(caught.exception))
                finally:
                    await kernel.close()

    async def test_http_context_failure_keeps_unsubmitted_user_message(self):
        requests, failures = [], [True]
        class Stream:
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            async def __aiter__(self):
                yield SimpleNamespace(model_dump=lambda **kw: created("r1"))
                yield SimpleNamespace(model_dump=lambda **kw: terminal("r1"))
        async def create(**params):
            requests.append(params)
            return Stream()
        async def instructions():
            if failures.pop() if failures else False:
                raise OSError("state read failed")
            return "Current state"
        kernel = ResponsesKernel(client=SimpleNamespace(responses=SimpleNamespace(create=create)),
            model="test", tools=lambda: [], instructions=instructions, invoke=None,
            emit=lambda *a, **kw: None, speak=lambda text: None, transport="http")
        try:
            with self.assertRaisesRegex(OSError, "state read failed"):
                await kernel.run("After handoff, return home")
            await kernel.run("")
            self.assertEqual(requests[0]["input"], [{"role": "user", "content": "After handoff, return home"}])
        finally:
            await kernel.close()

    async def test_a_read_does_not_wait_for_a_running_call_and_every_call_of_a_response_runs(self):
        """No Body work is a model call now: the kernel refuses no call for another that runs."""
        release, read = asyncio.Event(), asyncio.Event()
        invokes = []
        async def invoke(name, *args):
            invokes.append(name)
            if name == "work":
                await release.wait()
            else:
                read.set()
            return {"success": True}
        async def on_send(event, wire):
            n = len(wire.sent)
            wire.feed(created(f"r{n}"))
            if n == 1:
                wire.feed(call("write1"), call("write2"), call("read1", "read"))
            wire.feed(terminal(f"r{n}"))
        wire = Wire(on_send)
        kernel = self.kernel(wire, invoke)
        run = asyncio.create_task(kernel.run("Start"))
        await read.wait()
        await until(lambda: invokes.count("work") == 2)
        self.assertFalse(kernel.calls["write1"].task.done() or kernel.calls["write2"].task.done())
        release.set()
        await asyncio.wait_for(run, 2)
        await kernel.close()

    async def test_model_cancellation_preserves_job_until_explicit_control(self):
        started, release, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
        async def invoke(*args):
            started.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return {"success": True}
        async def on_send(event, wire):
            wire.feed(created("r1"), call("job"), terminal("r1"))
        wire = Wire(on_send)
        kernel = self.kernel(wire, invoke)
        run = asyncio.create_task(kernel.run("Start"))
        await started.wait()
        run.cancel()
        await asyncio.gather(run, return_exceptions=True)
        self.assertFalse(cancelled.is_set())
        self.assertFalse(kernel.calls["job"].task.done())
        kernel.halt()
        kernel._dispatch(call("late")["item"])
        await until(lambda: kernel.calls["late"].task.done())
        self.assertEqual(kernel.calls["late"].task.result()["reason"], "cancelled")
        # The application performs physical cancellation, then settles the job.
        kernel.calls["job"].task.cancel()
        await asyncio.gather(kernel.calls["job"].task)
        self.assertTrue(cancelled.is_set())
        await kernel.reset()
        self.assertEqual(kernel.calls, {})

    async def test_accepted_steering_waits_for_required_sync_result(self):
        release, started = asyncio.Event(), asyncio.Event()
        async def invoke(*args):
            started.set()
            await release.wait()
            return {"success": True}
        async def on_send(event, wire):
            if event["type"] == "response.steer":
                wire.feed({"type": "response.steer.accepted"}, {"type": "response.steer.pending"}, terminal("r1"))
            elif event.get("previous_response_id"):
                wire.feed(created("r2"), terminal("r2"))
            else:
                wire.feed(created("r1"), call("read1", "read"))
        wire = Wire(on_send)
        kernel = self.kernel(wire, invoke)
        run = asyncio.create_task(kernel.run("Read"))
        await started.wait()
        kernel.steer("Also tell me the weather")
        await until(lambda: not kernel._active and len(wire.sent) == 2)
        release.set()
        await asyncio.wait_for(run, 2)
        self.assertEqual(wire.sent[-1]["input"][0]["call_id"], "read1")
        self.assertEqual(len(wire.sent[-1]["input"]), 1)
        self.assertEqual(sum("weather" in json.dumps(e) for e in wire.sent), 1)
        await kernel.close()

    async def test_run_body_program_answers_a_read_in_its_result_and_drives_the_body_on_responses(self):
        """The Responses route offers run_body_program: a program that only reads answers in its own
        function_call_output, and a program that takes the Body answers with a receipt while its step runs."""
        import tempfile
        import threading
        from pathlib import Path
        from minebot.app.reflex_tools import ReflexManager, register_program_tool
        from minebot.app.runtime_state import RuntimeScope, RuntimeStateStore
        from minebot.app.session import AgentSession, SessionCommand
        from minebot.app.tasks import TaskWorkspace
        from minebot.app.wiring import build_agent_runtime
        from minebot.brain.registry import RegisteredTool, ToolRegistry, ToolSidecar
        from minebot.contract import ToolResult
        from tests.unit.test_agent_runner_spine import FakeBody
        body, registry, worked = FakeBody(), ToolRegistry(), threading.Event()
        registry.register(RegisteredTool("look", "Look around", {"type": "object", "properties": {}},
            lambda params: ToolResult(True, "seen", False, metrics={"blocks": 3}), ToolSidecar("look", False)))
        registry.register(RegisteredTool("work", "Move", {"type": "object", "properties": {}},
            lambda params: worked.set() or ToolResult(True, "arrived", False), ToolSidecar("work", False, body_mutating=True)))

        def program(call_id, code):
            item = call(call_id, "run_body_program")
            item["item"]["arguments"] = json.dumps({"code": code, "intent": "the work is done"})
            return item

        async def on_send(event, wire):
            n = len(wire.sent)
            wire.feed(created(f"r{n}"))
            if n == 1:
                # A real preamble leaves this test within a single turn. A silent response
                # would hand control back to the session before the first tool.
                wire.feed({"type": "response.output_item.done", "item": {
                    "type": "message", "role": "assistant", "id": "plan",
                    "content": [{"type": "output_text", "text": "I will look first."}]}})
            elif n == 2:
                wire.feed(program("read", "r = look()\nreport(seen=r.ok)"))
            elif n == 3:
                wire.feed(program("drive", "work()"))
            elif n >= 4 and not finished(event):
                # finish_task waits for the driving program's end: the model asks again until it is taken.
                finish = call(f"finish{n}", "finish_task")
                finish["item"]["arguments"] = json.dumps({"status": "complete", "summary": "Done", "evidence": ["seen"]})
                wire.feed(finish)
            wire.feed(terminal(f"r{n}"))
        wire = Wire(on_send)
        client = SimpleNamespace(responses=SimpleNamespace(connect=lambda **kw: wire))
        provider = SimpleNamespace(kernel="responses", responses_connection_config=lambda: (client, "test", {}, 2))
        temporary = tempfile.TemporaryDirectory()
        store = RuntimeStateStore(Path(temporary.name) / "state.sqlite3")
        workspace = TaskWorkspace(store, RuntimeScope("server", "world", "Bot"))

        def make_parts(goal):
            parts = build_agent_runtime(body=body, registry=registry, goal_text=goal, model_provider=provider)
            parts.runtime.native_task_workspace = workspace
            manager = ReflexManager(parts.runtime)
            parts.runtime.reflex_manager = manager
            manager.bind_loop(asyncio.get_running_loop())
            register_program_tool(registry, manager)
            parts.runtime.post_wake({'kind': 'step_ended', 'need_id': 'first'})
            return parts
        session = AgentSession(make_parts, task_workspace=workspace)
        session.submit(SessionCommand.start("Look, then move"))
        try:
            result = await asyncio.wait_for(session.step(), 10)
            self.assertEqual(result.status, "completed", result.message)
            offered = [tool["name"] for event in wire.sent for tool in event.get("tools", [])]
            self.assertIn("run_body_program", offered)
            self.assertNotIn("work", offered)
            outputs = {item["call_id"]: json.loads(item["output"])
                       for event in wire.sent for item in event.get("input", [])
                       if item.get("type") == "function_call_output"}
            self.assertEqual(outputs["read"]["summary"]["execution_result"], "completed")
            # A read changed nothing in the world: its result is its execution's.
            self.assertEqual(outputs["read"]["summary"]["goal_result"], "completed")
            self.assertEqual(outputs["read"]["summary"]["goal_verdict"], "no_world_change")
            self.assertEqual(outputs["read"]["summary"]["program"]["reports"], [{"line": 2, "seen": True}])
            self.assertTrue(outputs["drive"]["success"], outputs["drive"])
            self.assertNotIn("program", outputs["drive"].get("summary", {}))
            await until(worked.is_set)
            rows = session.parts.runtime.trace.events
            wake = next(r for r in rows if r['event'] == 'agent_wake')
            read, drive = [r for r in rows if r['event'] == 'body_program_started']
            self.assertEqual(read['caused_by'], wake['turn_id'])
            self.assertEqual(read['answers'], wake['caused_by'])
            # START doesn't drain the log. Its first tool result takes the notice, too late for read.
            self.assertFalse(read['answers'])
            [delivery] = [r for r in rows if r['event'] == 'need_events_delivered']
            self.assertEqual(delivery['turn_id'], wake['turn_id'])
            drive_input = next(event for event in wire.sent if any(
                item.get('call_id') == 'read' for item in event.get('input', []) if isinstance(item, dict)))
            self.assertEqual(drive['answers'], delivery['answers'] if 'NEED_EVENTS' in json.dumps(drive_input) else [])
            self.assertEqual(drive['tool_call_id'], 'drive')
            self.assertNotIn(wake['turn_id'], json.dumps(wire.sent))
        finally:
            await session.aclose()
            store.close()
            temporary.cleanup()


    async def test_a_program_receipt_and_its_reflex_result_ride_the_responses_requests(self):
        """Offline, the requests a Responses session sends: no Body function is a tool, run_body_program's
        description holds the function table; the program's receipt is its call's function_call_output, and
        its end comes as a REFLEX_RESULT in the input of the next turn's request."""
        import tempfile
        import threading
        from pathlib import Path
        from minebot.app.reflex_tools import ReflexManager, register_program_tool
        from minebot.app.runtime_state import RuntimeScope, RuntimeStateStore
        from minebot.app.session import AgentSession, SessionCommand
        from minebot.app.tasks import TaskWorkspace
        from minebot.app.wiring import build_agent_runtime
        from minebot.brain.registry import RegisteredTool, ToolRegistry, ToolSidecar
        from minebot.contract import ToolResult
        from tests.unit.test_agent_runner_spine import FakeBody
        body, registry, gate = FakeBody(), ToolRegistry(), threading.Event()
        registry.register(RegisteredTool("look", "Look around.", {"type": "object", "properties": {}},
            lambda params: ToolResult(True, "seen", False), ToolSidecar("look", False)))
        def work(_params):
            if gate.wait(20):
                return ToolResult(True, "arrived", False)
            return ToolResult(False, "test_gate_timeout", False)

        registry.register(RegisteredTool("work", "Move to the work.", {"type": "object", "properties": {}},
            work, ToolSidecar("work", False, body_mutating=True)))

        async def on_send(event, wire):
            n = len(wire.sent)
            wire.feed(created(f"r{n}"))
            if n == 1:
                item = call("drive", "run_body_program")
                item["item"]["arguments"] = json.dumps({"code": "work()", "intent": "the Body is at the work"})
                wire.feed(item)
            wire.feed(terminal(f"r{n}"))
        wire = Wire(on_send)
        provider = SimpleNamespace(kernel="responses", responses_connection_config=lambda: (
            SimpleNamespace(responses=SimpleNamespace(connect=lambda **kw: wire)), "test", {}, 2))
        temporary = tempfile.TemporaryDirectory()
        store = RuntimeStateStore(Path(temporary.name) / "state.sqlite3")
        workspace = TaskWorkspace(store, RuntimeScope("server", "world", "Bot"))

        def make_parts(goal):
            parts = build_agent_runtime(body=body, registry=registry, goal_text=goal, model_provider=provider)
            parts.runtime.native_task_workspace = workspace
            parts.runtime.event_wait_mode = True
            manager = ReflexManager(parts.runtime)
            parts.runtime.reflex_manager = manager
            manager.bind_loop(asyncio.get_running_loop())
            register_program_tool(registry, manager)
            return parts
        session = AgentSession(make_parts, task_workspace=workspace)
        session.submit(SessionCommand.start("Go to the work"))
        try:
            await asyncio.wait_for(session.step(), 10)
            tools = {tool["name"]: tool for tool in wire.sent[0]["tools"]}
            self.assertIn("run_body_program", tools)
            self.assertEqual([name for name in tools if name in registry.names()
                              and registry.get(name).sidecar.can_mutate_body], [])
            self.assertNotIn("look", tools)
            description = tools["run_body_program"]["description"]
            self.assertIn("work() - Move to the work.", description)
            outputs = {item["call_id"]: json.loads(item["output"]) for event in wire.sent
                       for item in event.get("input", []) if item.get("type") == "function_call_output"}
            receipt = outputs["drive"]
            self.assertEqual((receipt["success"], receipt["reason"]), (True, "started"))
            self.assertTrue(receipt["summary"]["program_id"].startswith("program-"))
            sent = len(wire.sent)
            gate.set()
            manager = session.parts.runtime.reflex_manager
            await until(lambda: manager.unfinished_programs() == [])
            await asyncio.wait_for(session.step(), 10)
            self.assertGreater(len(wire.sent), sent)
            later = json.dumps([item for event in wire.sent[sent:] for item in event.get("input", [])])
            self.assertIn("REFLEX_RESULT", later)
            self.assertIn(f"REFLEX_RESULT: program_id: {receipt['summary']['program_id']}; kind: body_program; "
                          "intent: the Body is at the work; status: ran_unproven", later)
            self.assertIn("execution_result: completed", later)
            self.assertIn("goal_result: ran_unproven", later)
            self.assertNotIn("ran unproven (completed)", later)
            self.assertIn("program.steps: (tool: work; ok: yes; reason: arrived; line: 1)", later)
            self.assertNotIn("EXECUTION_FACT", json.dumps(wire.sent))
            self.assertNotIn("RUNNING_TOOLS", json.dumps(wire.sent))
        finally:
            await session.aclose()
            store.close()
            temporary.cleanup()

    async def test_a_wait_over_chained_responses_delivers_each_result_once(self):
        """Offline, through AgentSession and the kernel on a scripted wire: a program is sent, the next response
        (chained by previous_response_id) calls wait, the program ends and its REFLEX_RESULT is the wait's answer;
        a fact queued while that response is still active comes once, in the next turn; no task is left."""
        import tempfile
        import threading
        from pathlib import Path
        from minebot.app.reflex_tools import ReflexManager, register_program_tool
        from minebot.app.runtime_state import RuntimeScope, RuntimeStateStore
        from minebot.app.session import AgentSession, SessionCommand
        from minebot.app.tasks import TaskWorkspace
        from minebot.app.work_queue import WorkIntentKind
        from minebot.app.wiring import build_agent_runtime
        from minebot.brain.registry import RegisteredTool, ToolRegistry, ToolSidecar
        from minebot.contract import ToolResult
        from tests.unit.test_agent_runner_spine import FakeBody
        body, registry, gate = FakeBody(), ToolRegistry(), threading.Event()
        registry.register(RegisteredTool("work", "Move to the work.", {"type": "object", "properties": {}},
            lambda params: gate.wait(5) and ToolResult(True, "arrived", False),
            ToolSidecar("work", False, body_mutating=True)))
        background = []

        async def answer_the_wait(wire):
            kernel = session.parts.runtime.responses_kernel
            await until(lambda: "hold" in kernel.calls)
            gate.set()
            await until(lambda: kernel.calls["hold"].task.done())
            # The response that called wait is still active: this fact is queued for a later turn.
            session.parts.runtime.notify_reflex_fact({"kind": "life", "activity_id": "home-1",
                                                      "status": "home_blocked", "reason": "home_arrival_blocked"})
            wire.feed(terminal("r2"))

        async def on_send(event, wire):
            n = len(wire.sent)
            wire.feed(created(f"r{n}"))
            if n == 1:
                item = call("drive", "run_body_program")
                item["item"]["arguments"] = json.dumps({"code": "work()", "intent": "the Body is at the work"})
                wire.feed(item, terminal("r1"))
            elif n == 2:
                item = call("hold", "wait")
                item["item"]["arguments"] = "{}"
                wire.feed(item)
                background.append(asyncio.create_task(answer_the_wait(wire)))
            else:
                wire.feed(terminal(f"r{n}"))
        wire = Wire(on_send)
        provider = SimpleNamespace(kernel="responses", responses_connection_config=lambda: (
            SimpleNamespace(responses=SimpleNamespace(connect=lambda **kw: wire)), "test", {}, 2))
        temporary = tempfile.TemporaryDirectory()
        store = RuntimeStateStore(Path(temporary.name) / "state.sqlite3")
        workspace = TaskWorkspace(store, RuntimeScope("server", "world", "Bot"))

        def make_parts(goal):
            parts = build_agent_runtime(body=body, registry=registry, goal_text=goal, model_provider=provider)
            parts.runtime.native_task_workspace = workspace
            parts.runtime.event_wait_mode = True
            manager = ReflexManager(parts.runtime)
            parts.runtime.reflex_manager = manager
            manager.bind_loop(asyncio.get_running_loop())
            register_program_tool(registry, manager)
            return parts
        before = set(asyncio.all_tasks())
        session = AgentSession(make_parts, task_workspace=workspace)
        session.submit(SessionCommand.start("Go to the work"))
        try:
            await asyncio.wait_for(session.step(), 10)
            self.assertEqual(wire.sent[1]["previous_response_id"], "r1")
            self.assertEqual(wire.sent[2]["previous_response_id"], "r2")
            outputs = {item["call_id"]: json.loads(item["output"]) for event in wire.sent
                       for item in event.get("input", []) if item.get("type") == "function_call_output"}
            program_id = outputs["drive"]["summary"]["program_id"]
            answer = outputs["hold"]["summary"]
            self.assertEqual(answer["answer"], "A result arrived.")
            [said] = answer["results"]
            self.assertTrue(said.startswith(f"REFLEX_RESULT: program_id: {program_id}"))
            await asyncio.wait_for(session.step(), 10)
            sent = json.dumps([item for event in wire.sent for item in event.get("input", [])])
            self.assertEqual(sent.count(f"program_id: {program_id}"), 1)
            self.assertEqual(sent.count("home_arrival_blocked"), 1)
            self.assertEqual(session.work_queue.queued_intents(WorkIntentKind.REFLEX_FACT), [])
        finally:
            await session.aclose()
            store.close()
            temporary.cleanup()
        await asyncio.gather(*background)
        left = [task for task in asyncio.all_tasks() - before
                if task is not asyncio.current_task() and not task.done()]
        self.assertEqual(left, [])

    async def test_native_binding_rejects_bad_input_and_finish_waits_for_the_running_program(self):
        """finish_task while a program runs is refused, naming it: its result is not in yet."""
        import threading
        from minebot.app.reflex_tools import ReflexManager, register_program_tool
        from minebot.app.runner import RuntimeRunContext, tool_invoker_for
        from minebot.app.wiring import build_agent_runtime
        from minebot.brain.registry import RegisteredTool, ToolRegistry, ToolSidecar
        from minebot.contract import ToolResult
        from tests.unit.test_agent_runner_spine import FakeBody
        calls, registry, gate = [], ToolRegistry(), threading.Event()

        def work(params):
            gate.wait(5)
            calls.append(params)
            return ToolResult(True, "collected", False)

        tool = registry.register(RegisteredTool("work", "Collect", {
            "type": "object", "properties": {"count": {"type": "integer", "minimum": 1}},
            "required": ["count"], "additionalProperties": False},
            work, ToolSidecar("work", False, body_mutating=True)))
        wire = Wire(lambda *args: None)
        provider = SimpleNamespace(kernel="responses", responses_connection_config=lambda: (
            SimpleNamespace(responses=SimpleNamespace(connect=lambda **kw: wire)), "test", {}, 2))
        parts = build_agent_runtime(body=FakeBody(), registry=registry, goal_text="Collect", model_provider=provider)
        runtime = parts.runtime
        ctx = RuntimeRunContext(agent_context=parts.context, weld_context=runtime.weld_context,
            profile=parts.modes.profile_for(parts.lifecycle.state), trace=runtime.trace, runtime=runtime)
        runtime._native_context = ctx
        try:
            for arguments in ({}, {"count": -1}, {"count": "3"}, {"count": 3, "typo": True}):
                result = await tool_invoker_for(tool)(SimpleNamespace(context=ctx, tool_call_id="bad"), json.dumps(arguments))
                self.assertEqual(result["reason"], "invalid_tool_input")
            self.assertEqual(calls, [])
            manager = ReflexManager(runtime)
            runtime.reflex_manager = manager
            manager.bind_loop(asyncio.get_running_loop())
            register_program_tool(registry, manager)
            program = manager.agent_program("work(count=3)", "three are collected")["metrics"]["program_id"]
            finish = json.dumps({"status": "complete", "summary": "Collected", "evidence": ["count=3"]})
            result = await runtime._invoke_responses_tool("finish_task", finish, "finish")
            self.assertEqual((result["reason"], result["metrics"]["programs"]), ("body_work_pending", [program]))
            gate.set()
            await until(lambda: manager.unfinished_programs() == [])
            self.assertEqual(calls, [{"count": 3}])
            self.assertTrue((await runtime._invoke_responses_tool("finish_task", finish, "finish2"))["success"])
        finally:
            await runtime.aclose()

    async def test_unattended_native_blocker_leaves_the_body_and_goal_active(self):
        from minebot.app.reflex_tools import ReflexManager, register_program_tool
        from minebot.app.runner import RuntimeRunContext
        from minebot.app.runtime_state import RuntimeScope, RuntimeStateStore
        from minebot.app.tasks import TaskWorkspace
        from minebot.app.wiring import build_agent_runtime
        from minebot.brain.registry import RegisteredTool, ToolRegistry, ToolSidecar
        from minebot.contract import ToolResult
        from tests.unit.test_agent_runner_spine import FakeBody

        store = RuntimeStateStore(":memory:")
        self.addCleanup(store.close)
        workspace = TaskWorkspace(store, RuntimeScope("server", "world", "Bot"), unattended=True)
        task = workspace.start("Make the square welcoming", source="user")
        registry, moves = ToolRegistry(), []
        registry.register(RegisteredTool("work", "Move", {"type": "object", "properties": {}},
            lambda params: moves.append(params) or ToolResult(True, "arrived", False),
            ToolSidecar("work", False, body_mutating=True)))
        provider = SimpleNamespace(kernel="responses", responses_connection_config=lambda: (None, "test", {}, 2))
        parts = build_agent_runtime(body=FakeBody(), registry=registry, goal_text=task.goal_text, model_provider=provider)
        runtime = parts.runtime
        self.addAsyncCleanup(runtime.aclose)
        runtime.native_task_workspace = workspace
        runtime._native_context = RuntimeRunContext(agent_context=parts.context, weld_context=runtime.weld_context,
            profile=parts.modes.profile_for(parts.lifecycle.state), trace=runtime.trace, runtime=runtime)
        manager = ReflexManager(runtime)
        runtime.reflex_manager = manager
        manager.bind_loop(asyncio.get_running_loop())
        register_program_tool(registry, manager)

        blocked = json.dumps({"status": "blocked", "summary": "Route obstructed", "evidence": ["no path"]})
        rejected = await runtime._invoke_responses_tool("finish_task", blocked, "old-call")
        self.assertFalse(rejected["success"], rejected)
        self.assertEqual(rejected["reason"], "task_outcome_not_allowed")
        self.assertEqual(workspace.current_task, task)
        self.assertIsNone(store.get_latest_checkpoint(task.task_id))
        self.assertIsNone(runtime.native_task_outcome)
        finish = next(tool for tool in runtime._responses_tools() if tool["name"] == "finish_task")
        self.assertEqual(finish["parameters"]["properties"]["status"]["enum"], ["complete"])
        drive = json.dumps({"code": "work()", "intent": "reach the square by another route"})
        receipt = await runtime._invoke_responses_tool("run_body_program", drive, "alternative")
        self.assertTrue(receipt["success"], receipt)
        await until(lambda: moves and not manager.unfinished_programs())
        done = json.dumps({"status": "complete", "summary": "Square decorated", "evidence": ["lanterns lit"]})
        self.assertTrue((await runtime._invoke_responses_tool("finish_task", done, "finish"))["success"])
        self.assertTrue(workspace.completion_requested)

    async def test_continue_reopens_blocked_native_task_without_resetting_plan_or_history(self):
        from minebot.app.session import AgentSession, SessionCommand
        from minebot.app.wiring import build_agent_runtime
        from minebot.app.runtime_state import RuntimeScope, RuntimeStateStore
        from minebot.app.tasks import TaskWorkspace
        from minebot.brain.registry import RegisteredTool, ToolRegistry, ToolSidecar
        from minebot.contract import ToolResult
        from tests.unit.test_agent_runner_spine import FakeBody
        from minebot.app.reflex_tools import ReflexManager, register_program_tool
        from pathlib import Path
        import tempfile

        for guidance in ("", "Continue ground work first"):
            with self.subTest(guidance=guidance), tempfile.TemporaryDirectory() as directory:
                store = RuntimeStateStore(Path(directory) / "state.sqlite3")
                workspace = TaskWorkspace(store, RuntimeScope("server", "world", "Bot"))
                body, registry, moves = FakeBody(), ToolRegistry(), []
                def move(params):
                    moves.append(params)
                    body.x = 3.0
                    return ToolResult(True, "arrived", can_retry=False)
                registry.register(RegisteredTool("work", "Move", {"type": "object", "properties": {}},
                    move, ToolSidecar("work", False, body_mutating=True)))
                drive = json.dumps({"code": "work()", "intent": "the Body has arrived"})
                async def on_send(event, wire):
                    n = len(wire.sent)
                    wire.feed(created(f"r{n}"))
                    if n == 1 or (n >= 4 and not finished(event)):
                        finish = call(f"finish{n}", "finish_task")
                        finish["item"]["arguments"] = json.dumps({
                            "status": "blocked" if n == 1 else "complete",
                            "summary": "Route obstructed" if n == 1 else "Arrived",
                            "evidence": ["route failed" if n == 1 else "position checked"]})
                        wire.feed(finish)
                    elif n == 3:
                        resumed = call("resumed-move", "run_body_program")
                        resumed["item"]["arguments"] = drive
                        wire.feed(resumed)
                    wire.feed(terminal(f"r{n}"))
                wire = Wire(on_send)
                provider = SimpleNamespace(kernel="responses", responses_connection_config=lambda: (
                    SimpleNamespace(responses=SimpleNamespace(connect=lambda **kw: wire)), "test", {}, 2))
                def make_parts(goal):
                    parts = build_agent_runtime(body=body, registry=registry, goal_text=goal, model_provider=provider)
                    parts.runtime.native_task_workspace = workspace
                    manager = ReflexManager(parts.runtime)
                    parts.runtime.reflex_manager = manager
                    manager.bind_loop(asyncio.get_running_loop())
                    register_program_tool(registry, manager)
                    return parts
                session = AgentSession(make_parts, task_workspace=workspace)
                session.submit(SessionCommand.start("Move and verify"))
                try:
                    await asyncio.wait_for(session.step(), 10)
                    runtime = session.parts.runtime
                    task_id = workspace.current_task.task_id
                    workspace.update_plan(expected_revision=0, summary="Preserve this plan",
                        steps=[{"title": "Move"}, {"title": "Verify"}])
                    self.assertEqual(runtime.native_task_outcome["status"], "blocked")
                    # A read/chat does not remove the terminal action restriction.
                    rejected = await runtime._invoke_responses_tool("run_body_program", drive, "before-resume")
                    self.assertEqual(rejected["reason"], "task_finished")
                    self.assertEqual(moves, [])
                    session.submit(SessionCommand.continue_(guidance))
                    await asyncio.wait_for(session.step(), 10)
                    self.assertIs(session.parts.runtime, runtime)
                    await until(lambda: len(moves) == 1)
                    self.assertEqual(body.x, 3.0)
                    self.assertEqual(store.get_plan(task_id).summary, "Preserve this plan")
                    self.assertEqual(store.get_task(task_id).status.value, "completed")
                    history = [item for event in wire.sent for item in event.get("input", [])]
                    self.assertTrue(any(item.get("call_id") == "finish1" for item in history))
                    outputs = {item["call_id"]: json.loads(item["output"]) for item in history
                               if item.get("type") == "function_call_output"}
                    self.assertTrue(outputs["resumed-move"]["success"])
                    self.assertTrue(any(e["event"] == "native_task_resumed" for e in runtime.trace.snapshot()))
                finally:
                    await session.aclose()
                    store.close()

if __name__ == "__main__":
    unittest.main()
