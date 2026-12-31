"""Native Responses loop; tool work belongs to the session, not a response.

Uses the base SDK's HTTP event stream or raw WebSocket connection. Tool calls
use native async semantics; mid-turn steering is available on WebSocket.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from openai import APITimeoutError
from httpx import TransportError

from minebot.app.context_compaction import single_delivery
from minebot.app.conversation import model_input_chars
from minebot.app.prompt_cache import instructions_after_input
from minebot.app.responses_observation import RequestObservation, context_sizes, current_observation, fingerprint


# Relay-reported upstream stream failures are transport incidents, not invalid
# client protocol. Share classification across SSE error and failed responses.
_RETRYABLE_RESPONSE_ERROR_CODES = frozenset({
    "server_error", "rate_limit_exceeded", "request_timeout", "upstream_http2_stream_error",
})


class ResponsesProtocolError(RuntimeError):
    """A concrete API/protocol failure, without silently changing kernels."""


class ResponsesTransportError(TimeoutError):
    """The response stream was lost; session-owned tool work remains valid."""


def _usage_fields(usage: Any) -> dict[str, int | None]:
    """Flatten provider usage for the per-request llm trace.

    Missing provider fields remain ``None``.  The evaluator can distinguish
    an unavailable count from a real zero without estimating from context
    length.
    """
    if not isinstance(usage, dict):
        return {"input_tokens": None, "cached_input_tokens": None, "output_tokens": None}
    details = usage.get("input_tokens_details") or {}
    return {
        "input_tokens": usage.get("input_tokens") if type(usage.get("input_tokens")) is int else None,
        "cached_input_tokens": details.get("cached_tokens") if type(details.get("cached_tokens")) is int else None,
        "output_tokens": usage.get("output_tokens") if type(usage.get("output_tokens")) is int else None,
    }


@dataclass
class PendingCall:
    call_id: str
    name: str
    arguments: str
    task: asyncio.Task[dict[str, Any]]
    asynchronous: bool
    delivered: bool = False
    namespace: str | None = None


@dataclass(frozen=True)
class ResponsesResult:
    final_output: str
    response_id: str | None
    unanswered: bool = False


class _HttpResponsesConnection:
    """Read native SSE events; retain full history for stateless continuation."""

    def __init__(self, client: Any, emit: Callable[..., None] = lambda *a, **kw: None,
                 *, context_mode: str = "native", compact_threshold: int = 150_000,
                 compacted: Callable[[], Awaitable[str]] | None = None, compare_cache: bool = False) -> None:
        self.client = client
        self.emit = emit
        # Called once a summary replaced the history; returns the instructions to send from then on.
        self.compacted = compacted
        self.history: list[dict[str, Any]] = []
        self.events: asyncio.Queue[dict[str, Any] | Exception] = asyncio.Queue()
        self.request: asyncio.Task | None = None
        self.context_usage: dict[str, Any] = {}
        self.context_mode, self.compact_threshold = context_mode, compact_threshold
        self._usage_offset = 0
        self._previous_prefix = None
        self._compare_cache = compare_cache
        self._comparison_id: str | None = None
        self._previous_input: list[str] = []
        # id(item) -> (item, hash, chars): history items never change once sent,
        # so each is hashed and measured once (_item_facts).
        self._item_cache: dict[int, tuple[Any, str, int]] = {}

    async def _settle_stream(self):
        if self.request is None:
            return
        started = time.monotonic()
        # A terminal has already been consumed by the kernel. Normally EOF is
        # immediate and returns the socket to the pool. A missing EOF must not
        # add the whole model read-timeout before the next request can open.
        try:
            await asyncio.wait_for(self.request, timeout=2.0)
        except TimeoutError:
            self.emit("responses_eof_cleanup", status="closed_after_terminal", elapsed_s=round(time.monotonic() - started, 3))
        else:
            self.emit("responses_eof_cleanup", status="drained", elapsed_s=round(time.monotonic() - started, 3))

    async def _summarize(self, payload: dict, inputs: list[dict]) -> list[dict]:
        calls = {i["call_id"] for i in inputs if i.get("type") == "function_call"}
        outputs = {i["call_id"] for i in inputs if i.get("type") == "function_call_output"}
        if calls - outputs:
            self.emit("responses_compaction_deferred", unresolved_calls=sorted(calls - outputs), mode="summary")
            return inputs
        # Ordinary Responses text generation works on third-party endpoints
        # without context_management, /compact or previous_response_id.
        transcript = [{k: v for k, v in i.items() if k != "encrypted_content"} for i in inputs]
        instructions = (
            "Summarize this ongoing Minecraft Agent conversation for its next turn. Do not act or call tools. "
            "Preserve player goals, additions and constraints, current short plan, exact useful coordinates and entity IDs, "
            "verified work, materials, unresolved blockers, failed approaches and why they failed. "
            "Keep historical observations distinct from current facts. Preserve any player cancellation. "
            "Omit repetitive polling, superseded state and internal bookkeeping. Return only a concise continuation summary."
        )
        obs = RequestObservation(self.emit)
        token = current_observation.set(obs)
        obs.record("responses_compaction_started", mode="summary", before_items=len(inputs))
        try:
            stream = await self.client.responses.create(model=payload["model"], instructions=instructions,
                input=[{"role": "user", "content": json.dumps(transcript, ensure_ascii=False)}],
                store=False, stream=True, **{k: payload[k] for k in ("reasoning", "extra_body") if k in payload})
            parts, response = [], None
            async with stream:
                async for item in stream:
                    event = item.model_dump(mode="json", by_alias=True, exclude_none=True)
                    obs.event(event)
                    if event.get("type") == "response.output_text.delta":
                        parts.append(event["delta"])
                    elif event.get("type") in {"response.completed", "response.failed", "response.incomplete"}:
                        response = event["response"]
                        break
            summary = "".join(parts).strip()
            if not summary and response:
                summary = "\n".join(part.get("text", "") for output in response.get("output", [])
                    for part in output.get("content", []) if part.get("type") == "output_text").strip()
            if not summary or not response or response.get("status") != "completed":
                reason = (response or {}).get("incomplete_details") or (response or {}).get("error")
                obs.record("responses_compaction_failed", status=(response or {}).get("status"),
                           details=reason, usage=(response or {}).get("usage"))
                raise ResponsesProtocolError(f"Context summarization did not complete: {reason or 'missing summary/terminal'}")
            # Keep every original player message: user constraints are not left
            # to a lossy summary alone. The live tail follows the summary.
            users = [i for i in inputs if i.get("role") == "user"]
            compacted = users + [{"role": "developer", "content": "CONVERSATION_SUMMARY (historical):\n" + summary}]
            obs.record("responses_compaction_finished", mode="summary", before_items=len(inputs),
                       after_items=len(compacted), usage=response.get("usage"),
                       after_sizes=context_sizes({**payload, "input": compacted}))
            self._usage_offset = 0
            return compacted
        finally:
            obs.finish("summary")
            current_observation.reset(token)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        if self.request is not None:
            self.request.cancel()
            await asyncio.gather(self.request, return_exceptions=True)
            self.request = None
        # History and tool receipts survive. Events from the abandoned stream
        # must never be mistaken for events belonging to its successor.
        while not self.events.empty():
            self.events.get_nowait()

    async def send_raw(self, raw: str) -> list[dict[str, Any]]:
        payload = json.loads(raw)
        if payload.pop("type") != "response.create":
            raise ResponsesProtocolError("HTTP Responses does not support native mid-turn steering")
        await self._settle_stream()
        payload.pop("previous_response_id", None)
        inputs = payload["input"]
        if isinstance(inputs, str):
            inputs = [{"role": "user", "content": inputs}]
        returned = {i["call_id"] for i in self.history if i.get("type") == "function_call_output"}
        inputs = [i for i in inputs if i.get("type") != "function_call_output" or i["call_id"] not in returned]
        # CURRENT_CONTEXT and the radar are one live tail: sent after the
        # conversation on every request, replaced by the next, never kept in it.
        snapshot = payload.pop("_current_context", "")
        radar = payload.pop("_live_context_suffix", "")
        history = self.history + inputs
        counted_at = time.monotonic()
        sizes = await asyncio.to_thread(context_sizes, {**payload, "input": history})
        self.emit("responses_context_counted", elapsed_s=round(time.monotonic() - counted_at, 3),
                  estimates=sizes, usage_offset=self._usage_offset)
        rendered_estimate = max(0, sum(sizes[k] for k in ("instructions", "tools", "visible_input")) + self._usage_offset)
        if self.context_mode == "summary" and self.compact_threshold and rendered_estimate >= self.compact_threshold:
            summarized = await self._summarize(payload, history)
            if summarized is not history and self.compacted is not None:
                # The prefix moves with this request anyway; the instructions may change with it.
                payload["instructions"] = await self.compacted()
            history = summarized
            sizes = context_sizes({**payload, "input": history})
            rendered_estimate = sum(sizes[k] for k in ("instructions", "tools", "visible_input"))
        full_input = history
        if radar and payload.get("context_management"):
            # An opaque server compaction can summarize every input item. Run
            # it once the normal threshold is in reach, without the radar.
            if rendered_estimate + 250 >= self.compact_threshold:
                radar = ""
            else:
                payload.pop("context_management")
        live = "\n".join(part for part in (snapshot, radar) if part)
        if live:
            full_input = [*history, {"role": "developer", "content": "CURRENT_CONTEXT:\n" + live}]
        full_input = await asyncio.to_thread(single_delivery, full_input)
        # Inline after compaction has refreshed the rules. Never persist this
        # head in history or pass it to the conversation summarizer.
        rules = payload.get("instructions")
        inline = bool(rules) and instructions_after_input(payload.get("model", ""))
        if inline:
            full_input = [{"role": "developer", "content": payload.pop("instructions")}, *full_input]
        if live or inline:
            wire_sizes = await asyncio.to_thread(context_sizes, {**payload, "input": full_input})
            rendered_estimate += sum(wire_sizes[k] - sizes[k] for k in ("visible_input", "instructions"))
            sizes = wire_sizes
        # Hashing every input item serializes the whole request; off the loop, as context_sizes above.
        prefix, signatures, input_chars = await asyncio.to_thread(self._item_facts, payload, full_input, rules)
        # This route actually needs a stable routing key: replay controls
        # without it reported zero cache hits; the same prefix with it reused
        # over 90% of input. An explicitly configured accounting key wins.
        payload.setdefault("prompt_cache_key", "minebot-" + prefix)
        shared = 0
        if prefix == self._previous_prefix:
            for old, new in zip(self._previous_input, signatures):
                if old != new:
                    break
                shared += 1
        obs = RequestObservation(self.emit)
        self.emit("live_tail", route="responses", chars=len(full_input[-1]["content"]) if live else 0)
        self.context_usage = {"history_chars": input_chars,
                              "input_chars": input_chars, "context_estimates": sizes,
                              "rendered_estimate": rendered_estimate, "context_mode": self.context_mode,
                              "compact_threshold": self.compact_threshold, "request_key": obs.request_key,
                              "instructions_in_input": inline,
                              "static_prefix_hash": prefix, "static_prefix_reused": prefix == self._previous_prefix,
                              "shared_prefix_items": shared, "cache_key_hash": fingerprint(payload["prompt_cache_key"])}
        self._previous_prefix, self._previous_input = prefix, signatures
        # Comparison requests diagnostics only. HTTP history stays stateless.
        if self._compare_cache and self._comparison_id:
            extra = payload.setdefault("extra_body", {})
            options = extra.setdefault("prompt_cache_options", {})
            options.setdefault("comparison_response_id", self._comparison_id)
        payload.update(input=full_input, store=False, stream=True)
        payload["include"] = list(dict.fromkeys(payload.get("include", []) + ["reasoning.encrypted_content"]))
        self.history = list(history)
        self.request = asyncio.create_task(self._stream(payload, obs))
        return full_input

    def _item_facts(self, payload: dict[str, Any], items: list[Any], rules: str | None) -> tuple[str, list[str], int]:
        """The static prefix hash, one hash per input item and the input's characters; only items not
        seen in the last request are serialized."""
        fresh: dict[int, tuple[Any, str, int]] = {}
        signatures, chars = [], 0
        for item in items:
            hit = self._item_cache.get(id(item))
            if hit is None or hit[0] is not item:
                hit = (item, fingerprint(item), model_input_chars([item]))
            fresh[id(item)] = hit
            signatures.append(hit[1])
            chars += hit[2]
        self._item_cache = fresh
        prefix = fingerprint([rules, payload.get("tools"), payload.get("model")])
        return prefix, signatures, chars

    async def _stream(self, payload: dict[str, Any], observation: RequestObservation | None = None) -> None:
        output_start = len(self.history)
        started, last_event = time.monotonic(), "none"
        terminal = False
        obs = observation or RequestObservation(self.emit)
        token = current_observation.set(obs)
        try:
            async with await self.client.responses.create(**payload) as stream:
                response = getattr(stream, "response", None)
                if response is not None:
                    self.emit("responses_http_open", request_key=obs.request_key, http_version=response.http_version,
                              status_code=response.status_code,
                              latency_s=round(time.monotonic() - started, 3))
                async for item in stream:
                    if terminal:
                        continue
                    event = item.model_dump(mode="json", by_alias=True, exclude_none=True)
                    obs.event(event)
                    last_event = event.get("type", "unknown")
                    is_terminal = event.get("type") in {"response.completed", "response.incomplete", "response.failed"}
                    if event.get("type") == "response.output_item.done":
                        # A complete call may already be executing when the
                        # stream fails. Keep its original call_id for recovery.
                        self.history.append(event["item"])
                    if is_terminal:
                        usage = event["response"].get("usage") or {}
                        estimates = self.context_usage.get("context_estimates", {})
                        visible = sum(estimates.get(k, 0) for k in ("instructions", "tools", "visible_input"))
                        self._usage_offset = usage.get("input_tokens", visible) - visible
                        # Some streams omit completed items from the terminal
                        # response. Keep calls already dispatched on their SSE
                        # events; merge final versions without duplicating them.
                        output = self.history[output_start:]
                        for item in event["response"].get("output", []):
                            key = item.get("call_id") or item.get("id")
                            index = next((i for i, old in enumerate(output)
                                          if key and key == (old.get("call_id") or old.get("id"))), None)
                            if index is not None:
                                output[index] = item
                            elif item not in output:
                                output.append(item)
                        self.history[output_start:] = output
                        if event["type"] == "response.completed":
                            diagnostics = event["response"].get("prompt_cache_diagnostics") or {}
                            if diagnostics.get("type") == "unavailable":
                                self._compare_cache = False
                            self._comparison_id = event["response"].get("id")
                            self._prune_compacted_history()
                    self.events.put_nowait(event)
                    terminal = is_terminal
                    # Let the SDK consume EOF and return the connection to
                    # HTTPX's pool. Breaking on the terminal event abandons the
                    # body and forces another proxy/TLS handshake next time.
            if not terminal:
                raise ResponsesTransportError("HTTP Responses stream ended without a terminal event")
        except asyncio.CancelledError:
            raise
        except (OSError, TransportError, APITimeoutError) as exc:
            if terminal:
                return  # A failed tail cleanup cannot revoke a received terminal.
            # Streaming SDKs can wrap the socket error after the headers arrive.
            cause = exc.__cause__ if isinstance(exc, APITimeoutError) and exc.__cause__ else exc
            error = ResponsesTransportError(
                f"HTTP Responses stream interrupted ({type(cause).__name__}, last_event={last_event}): {exc}")
            error.__cause__ = exc
            self.events.put_nowait(error)
        except Exception as exc:
            if not terminal:
                self.events.put_nowait(exc)
        finally:
            obs.finish("terminal" if terminal else "interrupted")
            current_observation.reset(token)

    def _prune_compacted_history(self) -> None:
        # Only inline compaction output has this pruning rule. Do not apply it
        # to /responses/compact's returned window. Keep unresolved native calls
        # visible until their outputs have been supplied.
        latest = next((i for i in range(len(self.history) - 1, -1, -1)
                       if self.history[i].get("type") == "compaction"), None)
        if latest is None:
            return
        calls = {item["call_id"] for item in self.history[:latest] if item.get("type") == "function_call"}
        results = {item["call_id"] for item in self.history if item.get("type") == "function_call_output"}
        if calls <= results:
            before = len(self.history)
            del self.history[:latest]
            self._usage_offset = 0
            self.emit("responses_history_compacted", mode="native", before_items=before,
                      after_items=len(self.history), removed_items=latest,
                      remaining_sizes=context_sizes({"input": self.history}))
        else:
            self.emit("responses_compaction_deferred", mode="native", unresolved_calls=sorted(calls - results))
    async def recv_bytes(self) -> bytes:
        event = await self.events.get()
        if isinstance(event, Exception):
            raise event
        return json.dumps(event, ensure_ascii=False).encode()


@dataclass(frozen=True)
class RequestTail:
    """One snapshot and its acknowledgement, outside serialized provider data."""
    text: str
    radar: str
    confirm: Callable[[], None]
    created: Callable[[list[Any]], None] | None = None


class ResponsesKernel:
    def __init__(
        self,
        *,
        client: Any,
        model: str,
        tools: Callable[[], list[dict[str, Any]]],
        instructions: Callable[[], Awaitable[str]],
        invoke: Callable[[str, str, str], Awaitable[dict[str, Any]]],
        emit: Callable[..., None],
        speak: Callable[[str], None],
        settings: dict[str, Any] | None = None,
        request_timeout_s: float = 120.0,
        needs_work: Callable[[], bool] = lambda: False,
        proxy: str | None = None,
        transport: str = "websocket",
        tool_namespace: str | None = None,
        context: Callable[[], Awaitable[str | tuple[str, str] | RequestTail]] | None = None,
        effort: Callable[[], str] | None = None,
        on_compacted: Callable[[], None] = lambda: None,
        on_response: Callable[[list[Any]], None] = lambda items: None,
        on_reply: Callable[[bool, int], None] = lambda silent, tokens: None,
    ) -> None:
        self.client, self.model = client, model
        self.tools, self.instructions, self.invoke = tools, instructions, invoke
        self.emit, self.speak = emit, speak
        self.settings = dict(settings or {})
        self.compare_cache = self.settings.pop("_compare_cache", False)
        self.context_mode = self.settings.pop("_context_mode", "native")
        self.compact_threshold = self.settings.pop("_compact_threshold", 150_000)
        self.context = context
        # Called where the conversation's start moves (a compaction, a reset), before the next instructions are read.
        self.on_compacted = on_compacted
        self.on_response = on_response
        self.on_reply = on_reply
        self._unanswered = False
        # Each request's reasoning effort, picked as it is sent (effort_routing.EffortRouter.request).
        self.effort = effort
        self.request_timeout_s = request_timeout_s
        self.needs_work = needs_work
        self.proxy = proxy
        if transport not in {"websocket", "http"}:
            raise ValueError("Responses transport must be websocket or http")
        self.transport = transport
        self.tool_namespace = tool_namespace
        self._request_started_at = 0.0
        self.calls: dict[str, PendingCall] = {}
        # The calls of the latest response, in the order they came.
        self.response_calls: list[str] = []
        self.previous_response_id: str | None = None
        self._connection: Any = None
        self._manager: Any = None
        self._messages: asyncio.Queue[str] = asyncio.Queue()
        self._active = False
        self._active_response_id: str | None = None
        self._auto_successor = False
        self._steering: list[str] = []
        self._spoken_items: set[str] = set()
        self._running = False
        self._halted = False
        self._submitted_calls: list[str] = []
        self._submitted_inputs: list[dict[str, Any]] = []
        self._request_tail: RequestTail | None = None
        self._queued_inputs: list[str] = []

    def halt(self) -> None:
        self._halted = True

    def resume(self) -> None:
        self._halted = False

    @property
    def pending(self) -> list[PendingCall]:
        return [call for call in self.calls.values() if not call.delivered]

    @property
    def is_running(self) -> bool:
        """Whether a reader loop currently owns this kernel."""
        return self._running

    def steer(self, text: str) -> None:
        self._messages.put_nowait(text)

    async def _connect(self) -> None:
        if self._connection is None:
            # Reconnecting would lose accepted steering held by the server.
            if self.transport == "http":
                self._manager = _HttpResponsesConnection(self.client, self.emit,
                    context_mode=self.context_mode, compact_threshold=self.compact_threshold,
                    compacted=self._compacted_instructions, compare_cache=self.compare_cache)
            else:
                options = {"proxy": self.proxy} if self.proxy else {}
                self._manager = self.client.responses.connect(max_retries=0, websocket_connection_options=options)
            self._connection = await self._manager.__aenter__()

    async def _compacted_instructions(self) -> str:
        self.on_compacted()
        return await self.instructions()

    async def _send(self, event: dict[str, Any]) -> Any:
        return await self._connection.send_raw(json.dumps(event, ensure_ascii=False))

    async def _create(self, inputs: list[dict[str, Any]]) -> None:
        prepared_at = time.monotonic()
        instructions = await self.instructions()
        context = await self.context() if self.context else ""
        if isinstance(context, RequestTail):
            snapshot, radar = context.text, context.radar
        else:
            snapshot, radar = context if isinstance(context, tuple) else (context, "")
        tools = self.tools()
        if self.tool_namespace and tools:
            tools = [{"type": "namespace", "name": self.tool_namespace,
                      "description": "Minecraft observations, actions and current task controls.", "tools": tools}]
        event = {
            "type": "response.create", "model": self.model,
            "instructions": instructions, "tools": tools,
            "input": inputs, "store": True, **self.settings,
        }
        if self._unanswered and "max_output_tokens" in event:
            # Routes without output caps deliberately omit this field.
            from minebot.app.effort_routing import RECOVERY_OUTPUT_LIMIT
            event["max_output_tokens"] = min(event["max_output_tokens"], RECOVERY_OUTPUT_LIMIT)
        request_effort = self.effort() if self.effort is not None else None
        self._request_effort = request_effort
        if request_effort is not None:
            event["reasoning"] = {**(event.get("reasoning") or {}), "effort": request_effort}
        if any(not call.task.done() for call in self.pending):
            # Don't request compaction while an earlier call still owes its
            # output. The next settled request can compact.
            event.pop("context_management", None)
        if self.previous_response_id:
            event["previous_response_id"] = self.previous_response_id
        if self.transport == "http":
            # The connection joins both into the one live tail of the request.
            event["_current_context"] = snapshot
            if radar:
                event["_live_context_suffix"] = radar
        else:
            # Chained WebSocket responses inherit all input through the server's
            # previous_response_id: a tail sent here stays in the chain, so the
            # radar, which no later request needs, is not sent on this transport.
            if snapshot:
                event["input"] = await asyncio.to_thread(
                    single_delivery, [*inputs, {"role": "developer", "content": "CURRENT_CONTEXT:\n" + snapshot}])
            self.emit("live_tail", route="responses_websocket",
                      chars=len("CURRENT_CONTEXT:\n" + snapshot) if snapshot else 0)
        self.emit("responses_prepare", elapsed_s=round(time.monotonic() - prepared_at, 3),
                  instruction_chars=len(instructions), snapshot_chars=len(snapshot), tool_count=len(tools))
        self._request_started_at = time.monotonic()
        self.emit("llm_start", effort=request_effort, input_tokens=None,
                  cached_input_tokens=None, output_tokens=None,
                  input_count=len(inputs), has_system_prompt=bool(instructions))
        sent = await self._send(event)
        self._request_tail = context if isinstance(context, RequestTail) and snapshot else None
        # HTTP may compact or remove duplicate items between preparation and send.
        self._submitted_inputs = sent if self.transport == "http" and isinstance(sent, list) else event["input"]
        self._submitted_calls = [item["call_id"] for item in inputs if item.get("type") == "function_call_output"]
        self._active = True
        self._active_response_id = None
        self.emit("responses_request", transport=self.transport, previous_response_id=self.previous_response_id,
                  pending_calls=[c.call_id for c in self.pending], instruction_chars=len(instructions),
                  **getattr(self._connection, "context_usage", {}))

    async def _invoke(self, name: str, arguments: str, call_id: str) -> dict[str, Any]:
        try:
            return await self.invoke(name, arguments, call_id)
        except asyncio.CancelledError:
            return {"success": False, "reason": "cancelled", "canRetry": False}
        except Exception as exc:
            # Execution errors are real tool results; model transport errors
            # are raised by the connection and never disguised as results.
            return {"success": False, "reason": "tool_exception", "canRetry": False,
                    "metrics": {"error_type": type(exc).__name__, "message": str(exc)[:400]}}

    def _dispatch(self, item: dict[str, Any]) -> None:
        if item.get("type") != "function_call" or item.get("status") == "incomplete":
            return
        call_id, name = item["call_id"], item["name"]
        namespace = item.get("namespace")
        arguments = item.get("arguments", "{}")
        if call_id in self.calls:
            old = self.calls[call_id]
            if (name, arguments, namespace) != (old.name, old.arguments, old.namespace):
                raise ResponsesProtocolError("Conflicting duplicate function call: " + call_id)
            return
        definitions = {tool["name"]: tool for tool in self.tools()}
        if self._halted:
            job = self._constant({"success": False, "reason": "cancelled", "canRetry": False})
        elif name not in definitions or namespace not in {None, self.tool_namespace}:
            job = self._constant({"success": False, "reason": "unknown_or_disabled_tool", "tool": name})
        else:
            job = self._invoke(name, arguments, call_id)
        asynchronous = bool(item.get("async", False))
        self.calls[call_id] = PendingCall(call_id, name, arguments, asyncio.create_task(job), asynchronous)
        self.response_calls.append(call_id)
        self.calls[call_id].namespace = namespace
        self.emit("responses_tool_started", tool=name, tool_call_id=call_id, asynchronous=asynchronous)

    @staticmethod
    async def _constant(value: dict[str, Any]) -> dict[str, Any]:
        return value

    def _observe_item(self, item: dict[str, Any]) -> str:
        self._dispatch(item)
        if item.get("type") != "message" or item.get("role") != "assistant":
            return ""
        item_id = item.get("id")
        if item_id in self._spoken_items:
            return ""
        if item_id:
            self._spoken_items.add(item_id)
        text = "\n".join(part.get("text", "") for part in item.get("content", [])
                         if part.get("type") == "output_text").strip()
        if text:
            self.speak(text)
        return text

    async def run(self, text: str, *, max_responses: int | None = None) -> ResponsesResult:
        if self._running:
            raise RuntimeError("Responses kernel already running")
        self._running = True
        reader = message = None
        final_text, response_count = "", 0
        compactions = 0
        answered = False
        queued = self._queued_inputs
        if text:
            queued.append(text)
        try:
            await self._connect()
            if self.transport == "http":
                for item in self._connection.history:
                    self._dispatch(item)
            reader = asyncio.create_task(self._connection.recv_bytes())
            message = asyncio.create_task(self._messages.get())
            while True:
                # Reader is checked first below: a response.created queued on
                # the wire must be seen before deciding where to steer input.
                if not self._active and not self._auto_successor:
                    sync_waiting = any(not c.asynchronous and not c.task.done() for c in self.pending)
                    ready = [c for c in self.pending if c.task.done()]
                    inputs = [] if sync_waiting else [{"type": "function_call_output", "call_id": c.call_id,
                               "output": json.dumps(c.task.result(), ensure_ascii=False)} for c in ready]
                    if not sync_waiting:
                        inputs.extend({"role": "user", "content": value} for value in queued)
                    if inputs:
                        if max_responses is not None and response_count >= max_responses:
                            raise ResponsesProtocolError("Response limit reached with unfinished work")
                        await self._create(inputs)
                        response_count += 1
                        queued.clear()
                    elif not self.pending and self._messages.empty() and not message.done():
                        if self.needs_work():
                            if self._unanswered and response_count:
                                # Give the session its normal bounded retry path, never a busy continue loop.
                                return ResponsesResult(final_text, self.previous_response_id, unanswered=True)
                            queued.append("The current goal is still active. Continue from the latest observations.")
                            continue
                        return ResponsesResult(final_text, self.previous_response_id)
                futures = {reader, message, *(c.task for c in self.pending if not c.task.done())}
                # HTTPX measures actual read inactivity, including SSE comments
                # filtered by the SDK. An event deadline would kill a healthy
                # stream while the server is reasoning or compacting history.
                done, _ = await asyncio.wait(futures, return_when=asyncio.FIRST_COMPLETED,
                                            timeout=self.request_timeout_s if self.transport == "websocket"
                                            and (self._active or self._auto_successor) else None)
                if not done:
                    raise ResponsesTransportError(f"Timed out waiting for a Responses {self.transport} event")
                if reader in done:
                    event = json.loads(reader.result())
                    reader = asyncio.create_task(self._connection.recv_bytes())
                    kind = event.get("type")
                    if kind == "response.created":
                        if self._request_tail and self._request_tail.created:
                            self._request_tail.created(self._submitted_inputs)
                        self.on_response(self._submitted_inputs)
                        self._submitted_inputs = []
                        compactions = 0
                        self.response_calls = []
                        answered = False
                        self.emit("responses_created", response_model=event["response"].get("model"),
                                  request_key=getattr(self._connection, "context_usage", {}).get("request_key"),
                                  latency_s=round(time.monotonic() - self._request_started_at, 3))
                        for call_id in self._submitted_calls:
                            call = self.calls[call_id]
                            call.delivered = True
                            self.emit("responses_tool_output", tool=call.name, tool_call_id=call_id)
                        self._submitted_calls.clear()
                        self.previous_response_id = event["response"]["id"]
                        self._active_response_id = self.previous_response_id
                        self._active, self._auto_successor = True, False
                        if self.transport == "websocket":
                            for value in queued:
                                await self._send({"type": "response.steer", "previous_response_id": self.previous_response_id, "input": value})
                                self._steering.append(value)
                            queued.clear()
                    elif kind == "response.output_item.done":
                        if event["item"].get("type") == "compaction":
                            compactions += 1
                            self.on_compacted()
                        text_out = self._observe_item(event["item"])
                        answered |= bool(text_out)
                        final_text = text_out or final_text
                    elif kind == "response.steer.accepted":
                        self._auto_successor = True
                        if self._steering:
                            self._submitted_inputs.append({'content': self._steering.pop(0)})
                        self.emit("responses_steer_accepted", response_id=self.previous_response_id)
                    elif kind == "response.steer.pending":
                        self._auto_successor = False
                        self.emit("responses_steer_pending", response_id=self.previous_response_id)
                    elif kind in {"response.completed", "response.incomplete", "response.failed"}:
                        response = event["response"]
                        if self.transport == "websocket" and response["id"] != self._active_response_id:
                            # A late terminal cannot close or acknowledge a newer request.
                            continue
                        tail, self._request_tail = self._request_tail, None
                        if tail and response["id"] == self._active_response_id and kind != "response.failed":
                            tail.confirm()
                        self.previous_response_id = response["id"]
                        self._active = False
                        self._active_response_id = None
                        for item in response.get("output", []):
                            text_out = self._observe_item(item)
                            answered |= bool(text_out)
                            final_text = text_out or final_text
                        reason = (response.get("incomplete_details") or {}).get("reason")
                        usage = response.get("usage")
                        fields = _usage_fields(usage)
                        self.emit("llm_end", effort=getattr(self, "_request_effort", None), **fields,
                                  response_type="responses")
                        if isinstance(usage, dict):
                            self.emit("model_usage", effort=getattr(self, "_request_effort", None),
                                      usage=usage, cache_read_ratio=(
                                          fields["cached_input_tokens"] / fields["input_tokens"]
                                          if fields["cached_input_tokens"] is not None and fields["input_tokens"] else 0.0))
                        self.emit("responses_terminal", response_id=self.previous_response_id, reason=reason,
                                  error_code=(response.get("error") or {}).get("code"),
                                  status=response.get("status"), response_model=response.get("model"),
                                  usage=usage, prompt_cache_diagnostics=response.get("prompt_cache_diagnostics"),
                                  compactions=max(compactions, sum(item.get("type") == "compaction" for item in response.get("output", []))),
                                  elapsed_s=round(time.monotonic() - self._request_started_at, 3),
                                  request_key=getattr(self._connection, "context_usage", {}).get("request_key"),
                                  cache_read_ratio=((response.get("usage") or {}).get("input_tokens_details", {}).get("cached_tokens", 0)
                                                    / max(1, (response.get("usage") or {}).get("input_tokens", 0))))
                        silent = (not answered and not self.response_calls and not self.pending
                                  and not self._auto_successor and self.needs_work())
                        if kind == "response.completed" or (
                                kind == "response.incomplete" and reason == "max_output_tokens" and silent):
                            self._unanswered = silent
                            self.on_reply(silent, fields["output_tokens"] or 0)
                            if silent:
                                self.emit("model_response_incomplete", reason=reason or "empty",
                                          output_tokens=fields["output_tokens"])
                        elif kind == "response.failed" or (kind == "response.incomplete" and reason != "steered"):
                            error = response.get("error") or {}
                            if error.get("code") in _RETRYABLE_RESPONSE_ERROR_CODES:
                                raise ResponsesTransportError(f"{kind}: {error}")
                            raise ResponsesProtocolError(f"{kind}: {reason or response.get('error')}")
                    elif kind == "error":
                        error = event.get("error", event)
                        if error.get("code") in _RETRYABLE_RESPONSE_ERROR_CODES:
                            raise ResponsesTransportError(f"{error.get('code')}: {error.get('message', '')}")
                        raise ResponsesProtocolError(f"{error.get('code', 'api_error')}: {error.get('message', '')}")
                if message in done:
                    value = message.result()
                    message = asyncio.create_task(self._messages.get())
                    if self.transport == "websocket" and self._active and self._active_response_id:
                        await self._send({"type": "response.steer", "previous_response_id": self._active_response_id, "input": value})
                        self._steering.append(value)
                    else:
                        queued.append(value)
        except BaseException:
            if self.transport == "http":
                # Preserve jobs, completed items and queued user input. A new
                # run can continue the same history after a failed SSE stream.
                if self._manager is not None:
                    await self._manager.__aexit__(None, None, None)
                self._active = False
                self._active_response_id = None
                self._request_tail = None
                self._submitted_calls.clear()
            raise
        finally:
            self._running = False
            # Tool tasks intentionally survive model cancellation/failure.
            for future in (reader, message):
                if future is not None:
                    if future is message and future.done() and not future.cancelled():
                        queued.append(future.result())
                    future.cancel()
                    await asyncio.gather(future, return_exceptions=True)

    async def close(self) -> None:
        if self._connection is not None:
            await self._manager.__aexit__(None, None, None)
            self._connection = self._manager = None
        self._active = self._auto_successor = False
        self._request_tail = None
        self._active_response_id = None
        if self._steering:
            self.emit("responses_steering_unconfirmed", count=len(self._steering))
            self._steering.clear()

    async def reset(self) -> None:
        """Called only after an explicit control has settled physical work."""
        if any(not c.task.done() for c in self.pending):
            raise RuntimeError("Cannot reset while tools are still running")
        await self.close()
        self.calls.clear()
        self._submitted_calls.clear()
        self.previous_response_id = None
        self.on_compacted()
        self._spoken_items.clear()
        self._unanswered = False
        self._queued_inputs.clear()
        while not self._messages.empty():
            self._messages.get_nowait()
        self._halted = False
