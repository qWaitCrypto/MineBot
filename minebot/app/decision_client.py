"""One bounded Decision request channel shared by supervision and plans, and frames asked ahead beside it."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Callable

import httpx


# Decision is silent once three requests in a row go unanswered, or once
# requests have gone unanswered for SILENT_AFTER_S with no answer between them;
# one missed answer is not an outage. The trace, the panel and the Agent hear
# of an outage when it begins and again when an answer ends it.
DOWN_AFTER_FAILURES = 3
SILENT_AFTER_S = 10.0
# The scorer gives the same payload the same answer. A payload it answered
# within REMEMBER_S is answered again from memory, which leaves the server to
# frames it has not seen. Key order is part of the payload: it moves the answer.
REMEMBER_S = 30.0
# A frame the walk will ask next is asked ahead, beside the channel, while the
# question before it is out (ask_ahead); its answer is kept as any answer is.
# At most AHEAD_IN_FLIGHT such frames are out at once.
AHEAD_IN_FLIGHT = 2


def _payload_key(payload: dict[str, Any]) -> str:
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode()).hexdigest()


def settle_single_options(payload: dict[str, Any]) -> tuple[dict[str, str], dict[str, Any] | None]:
    """Split off the questions that need no scorer.

    The hosted scorer refuses a question with fewer than two options, and a
    question with one option has nothing to choose anyway: it is settled with
    that option and left out of the request; one with no options is left out
    and unanswered. Returns the settled {question: option} and the request
    that still has to be sent, or None when no question is left to send.
    """
    questions = payload.get("questions")
    if not isinstance(questions, dict):
        return {}, payload
    settled: dict[str, str] = {}
    kept: dict[str, Any] = {}
    for name, question in questions.items():
        criteria = question.get("criteria") if isinstance(question, dict) else None
        if not isinstance(criteria, dict) or len(criteria) >= 2:
            kept[name] = question
        elif criteria:
            settled[name] = next(iter(criteria))
    if len(kept) == len(questions):
        return {}, payload
    return settled, ({**payload, "questions": kept} if kept else None)


def _answers_something(raw: dict[str, Any] | None) -> bool:
    """The scorer chose an option for some question. Any such answer is kept for
    recall: an intent check (a) or a danger read (d, p) asked again on the same
    words gets the same answer, as a work choice (q) does."""
    answers = raw.get("answers") if isinstance(raw, dict) else None
    return isinstance(answers, dict) and any(
        isinstance(answer, dict) and answer.get("choice") for answer in answers.values())


def _with_settled(answer: "DecisionAnswer", settled: dict[str, str]) -> "DecisionAnswer":
    """The answer as if the scorer had picked each settled option with probability 1."""
    if not settled:
        return answer
    answers = {**((answer.raw or {}).get("answers") or {}),
               **{name: {"choice": option, "probabilities": {option: 1.0}} for name, option in settled.items()}}
    return DecisionAnswer(settled.get("q", answer.choice), {**(answer.raw or {}), "answers": answers},
                          answer.elapsed_s, answer.request_id, answer.stale, answer.error_type)


class DecisionPriority(IntEnum):
    SUPERVISION = 100
    THREAT = 90
    PLAN = 50
    LIFE = 20


@dataclass
class DecisionAnswer:
    choice: str
    raw: dict[str, Any] | None
    elapsed_s: float
    request_id: int
    stale: bool = False
    error_type: str | None = None


@dataclass(order=True)
class _PendingDecision:
    sort_key: tuple[int, int] = field(init=False)
    priority: int
    sequence: int
    payload: dict[str, Any] = field(compare=False)
    future: asyncio.Future[DecisionAnswer] = field(compare=False)
    epoch: int = field(compare=False)
    successor: bool = field(default=False, compare=False)

    def __post_init__(self) -> None:
        self.sort_key = (-int(self.priority), self.sequence)


def _read_key(path: str) -> str:
    key = open(os.path.expanduser(path), encoding="utf-8").read().strip()
    if not key:
        raise ValueError(f"MINEBOT_DECISION_API_KEY_FILE {path} is empty")
    return key


class DecisionClient:
    """Serialize semantic requests and keep stale results from taking effect."""

    def __init__(
        self,
        *,
        url: str | None = None,
        timeout_s: float = 2.0,
        emit: Callable[..., None] | None = None,
        client: httpx.AsyncClient | None = None,
        on_link: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.url = url or os.environ.get("MINEBOT_DECISION_URL", "http://127.0.0.1:10004/v1/systemone")
        # A hosted scorer names its model in the body and takes a bearer key. The key is read from a
        # file, so it never rides in launch scripts, code records or traces.
        self.model = os.environ.get("MINEBOT_DECISION_MODEL") or None
        key_file = os.environ.get("MINEBOT_DECISION_API_KEY_FILE")
        self._headers = {"Authorization": "Bearer " + _read_key(key_file)} if key_file else {}
        self.timeout_s = timeout_s
        self.emit = emit or (lambda *_args, **_kwargs: None)
        self._client = client
        self._own_client = client is None
        self._condition = asyncio.Condition()
        self._pending: list[_PendingDecision] = []
        self._inflight: _PendingDecision | None = None
        self._worker: asyncio.Task[None] | None = None
        self._sequence = 0
        self._epoch = 0
        self._closed = False
        self.on_link = on_link
        self._failures_in_row = 0
        self._first_failure_at: float | None = None
        self._down = False
        self._answered: dict[str, tuple[float, str, dict[str, Any]]] = {}
        self._ahead: dict[str, asyncio.Task[DecisionAnswer]] = {}

    @property
    def unreachable(self) -> bool:
        """The last request sent got no answer (a request error or a timeout)."""
        return self._failures_in_row > 0

    async def ask(
        self,
        payload: dict[str, Any],
        *,
        priority: DecisionPriority = DecisionPriority.PLAN,
        successor: bool = False,
    ) -> DecisionAnswer:
        """Ask a frame. For a successor preview, the caller must revalidate the work and facts."""
        if self._closed:
            return DecisionAnswer("unknown", None, 0.0, -1)
        settled, payload = settle_single_options(payload)
        if payload is None:
            return _with_settled(DecisionAnswer("unknown", None, 0.0, 0), settled)
        key = _payload_key(payload)
        ahead = self._ahead.get(key)
        if ahead is not None:
            # This frame was asked ahead: its answer is waited for, not asked again.
            await asyncio.wait({ahead})
        answer = self._recall(payload, int(priority)) or await self._ask_scorer(payload, priority, successor=successor)
        # A request that got no answer (failed or superseded) stays unanswered as a whole.
        return _with_settled(answer, settled) if answer.raw is not None else answer

    def ask_ahead(self, payload: dict[str, Any], *, priority: DecisionPriority = DecisionPriority.PLAN) -> bool:
        """Ask now, beside the channel, a frame the walk will ask next if the
        answer it waits for is the one expected. Nobody waits for this answer:
        it is kept like any other, so the walk's own ask of the same frame
        (the same facts, the same words) is answered at once, and a frame that
        came out otherwise is asked as usual. False when nothing was sent."""
        self._ahead = {key: task for key, task in self._ahead.items() if not task.done()}
        if self._closed or self._failures_in_row or len(self._ahead) >= AHEAD_IN_FLIGHT:
            return False
        _, payload = settle_single_options(payload)
        if payload is None:
            return False
        key = _payload_key(payload)
        kept = self._answered.get(key)
        if key in self._ahead or (kept is not None and time.monotonic() - kept[0] <= REMEMBER_S):
            return False
        self._sequence += 1
        request = _PendingDecision(priority=int(priority), sequence=self._sequence, payload=payload,
                                   future=asyncio.get_running_loop().create_future(), epoch=self._epoch)
        task = asyncio.create_task(self._post_ahead(request))
        self._ahead[key] = task
        task.add_done_callback(lambda _task, key=key: self._ahead.pop(key, None))
        return True

    async def _post_ahead(self, request: _PendingDecision) -> DecisionAnswer:
        try:
            return await self._post(request, ahead=True)
        except Exception as exc:
            self.emit("decision_client_failed", request_id=request.sequence, error_type=type(exc).__name__,
                      ahead=True)
            return DecisionAnswer("unknown", None, 0.0, request.sequence, error_type=type(exc).__name__)

    async def _ask_scorer(self, payload: dict[str, Any], priority: DecisionPriority, *,
                          successor: bool = False) -> DecisionAnswer:
        loop = asyncio.get_running_loop()
        future: asyncio.Future[DecisionAnswer] = loop.create_future()
        async with self._condition:
            self._sequence += 1
            if self._inflight is not None and int(priority) > self._inflight.priority:
                self._epoch += 1
            # Previews depend on the caller's work and facts, not on whether
            # another question about immediate control arrived in the meantime.
            retained: list[_PendingDecision] = []
            for queued in self._pending:
                if queued.priority < int(priority) and not queued.successor:
                    if not queued.future.done():
                        self.emit("decision_discarded", request_id=queued.sequence, reason="priority_queued")
                        queued.future.set_result(DecisionAnswer("unknown", None, 0.0, queued.sequence, stale=True))
                else:
                    retained.append(queued)
            self._pending = retained
            request = _PendingDecision(
                priority=int(priority), sequence=self._sequence, payload=payload,
                future=future, epoch=self._epoch, successor=successor,
            )
            self._pending.append(request)
            self._pending.sort(key=lambda item: item.sort_key)
            if self._worker is None or self._worker.done():
                self._worker = asyncio.create_task(self._run())
            self._condition.notify_all()
        return await future

    async def _run(self) -> None:
        while True:
            # Transport cleanup may turn a cancellation into a final unknown
            # response. Do not then become an uncancellable empty-queue waiter
            # while asyncio is shutting the session down.
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                raise asyncio.CancelledError
            async with self._condition:
                while not self._pending and not self._closed:
                    await self._condition.wait()
                if self._closed and not self._pending:
                    return
                request = self._pending.pop(0)
                if request.future.done():
                    # The caller stopped waiting (a superseded frame, a call
                    # that ended). Sending it would hold the one channel for
                    # an answer nobody reads.
                    continue
                self._inflight = request
            recalled = self._recall(request.payload, request.priority, request.sequence)
            post = None
            try:
                if recalled is not None:
                    answer = recalled
                else:
                    post = asyncio.create_task(self._post(request))
                    await asyncio.wait({post, request.future}, return_when=asyncio.FIRST_COMPLETED)
                    if not post.done():
                        # The caller stopped waiting while its frame was out (the
                        # call it watched has ended): the channel is not held for
                        # an answer nobody reads; the next question goes now.
                        post.cancel()
                        await asyncio.gather(post, return_exceptions=True)
                        self.emit("decision_abandoned", request_id=request.sequence, priority=request.priority)
                        async with self._condition:
                            self._inflight = None
                        continue
                    answer = post.result()
            except asyncio.CancelledError:
                if post is not None and not post.done():
                    post.cancel()
                    await asyncio.gather(post, return_exceptions=True)
                if not request.future.done():
                    request.future.set_result(DecisionAnswer("unknown", None, 0.0, request.sequence, stale=True))
                raise
            except Exception as exc:
                self.emit("decision_client_failed", request_id=request.sequence, error_type=type(exc).__name__)
                answer = DecisionAnswer("unknown", None, 0.0, request.sequence, error_type=type(exc).__name__)
                self._note_link(type(exc).__name__)
            else:
                if recalled is None:
                    self._note_link(None if answer.raw is not None else "no_answer")
            async with self._condition:
                if request.epoch != self._epoch and not request.successor:
                    # Callers decode ``raw``; a superseded answer keeps none, so
                    # no caller can act on it. The trace already has it
                    # (decision_response).
                    self.emit("decision_discarded", request_id=request.sequence, reason="priority_inflight")
                    answer = DecisionAnswer("unknown", None, answer.elapsed_s, request.sequence, stale=True,
                                            error_type=answer.error_type)
                if not request.future.done():
                    request.future.set_result(answer)
                self._inflight = None
                if self._closed and not self._pending:
                    return

    def _recall(self, payload: dict[str, Any], priority: int, sequence: int | None = None) -> DecisionAnswer | None:
        now = time.monotonic()
        self._answered = {key: kept for key, kept in self._answered.items() if now - kept[0] <= REMEMBER_S}
        kept = self._answered.get(_payload_key(payload))
        if kept is None:
            return None
        if sequence is None:
            self._sequence += 1
            sequence = self._sequence
        _, choice, raw = kept
        self.emit("decision_request", request_id=sequence, priority=priority, payload=payload, cached=True)
        self.emit("decision_response", request_id=sequence, priority=priority,
                  choice=choice, response=raw, elapsed_s=0.0, cached=True)
        return DecisionAnswer(choice, raw, 0.0, sequence)

    async def _post(self, request: _PendingDecision, *, ahead: bool = False) -> DecisionAnswer:
        started = time.monotonic()
        if self._client is None:
            self._client = httpx.AsyncClient(trust_env=False, timeout=self.timeout_s, headers=self._headers)
        marked = {"ahead": True} if ahead else {}
        self.emit("decision_request", request_id=request.sequence, priority=request.priority, payload=request.payload,
                  **marked)
        raw: dict[str, Any] | None = None
        choice = "unknown"
        no_answer_reason = None
        error_type = None
        for attempt in range(2):
            try:
                response = await asyncio.wait_for(
                    self._client.post(self.url, json={**request.payload, "model": self.model} if self.model else request.payload),
                    timeout=self.timeout_s,
                )
                response.raise_for_status()
                try:
                    decoded = response.json()
                except ValueError:
                    error_type = "json_decode"
                    raise
                raw = decoded if isinstance(decoded, dict) else None
                no_answer_reason = None if raw is not None else "invalid_response"
                answers = raw.get("answers", {}) if raw else {}
                # The answer to the request's first question (act, a work question q, a stance k ...), else the
                # first question answered.
                asked = request.payload.get("questions") if isinstance(request.payload, dict) else None
                order = [*(asked or ()), *(answers if isinstance(answers, dict) else ())]
                answer = next((answers[key] for key in order if isinstance(answers, dict)
                               and isinstance(answers.get(key), dict) and answers[key].get("choice")), {})
                selected = answer.get("choice") if isinstance(answer, dict) else None
                if isinstance(selected, str) and selected:
                    choice = selected
                break
            except asyncio.TimeoutError:
                # Answered frames take well under a second; one unanswered
                # after the timeout is queued behind other work on the server.
                # Asking again would answer facts already old: the next frame
                # carries fresh ones.
                no_answer_reason = "timeout"
                break
            except httpx.TransportError as exc:
                # The connection failed before any answer (reset, refused):
                # the same frame is still fresh, asked once more.
                no_answer_reason = "timeout" if isinstance(exc, httpx.TimeoutException) else "transport_error"
                if attempt == 0 and self._own_client and not self._closed and not self._down and request.epoch == self._epoch:
                    await asyncio.sleep(0.15)
                    continue
                break
            except httpx.HTTPError:
                no_answer_reason = "http_error"
                break
            except (ValueError, TypeError):
                no_answer_reason = "invalid_response"
                break
        elapsed = time.monotonic() - started
        if _answers_something(raw):
            self._answered[_payload_key(request.payload)] = (time.monotonic(), choice, raw)
        if no_answer_reason:
            marked["no_answer_reason"] = no_answer_reason
            error_type = error_type or {
                "transport_error": "transport",
                "http_error": "http_status",
                "invalid_response": "invalid_response_shape",
            }.get(no_answer_reason, no_answer_reason)
            marked["error_type"] = error_type
        self.emit("decision_response", request_id=request.sequence, priority=request.priority,
                  choice=choice, response=raw, elapsed_s=elapsed, **marked)
        return DecisionAnswer(choice, raw, elapsed, request.sequence, error_type=error_type)

    def _note_link(self, error: str | None) -> None:
        now = time.monotonic()
        if error is None:
            if self._down:
                facts = {"down_for_s": round(now - (self._first_failure_at or now), 1),
                         "unanswered": self._failures_in_row}
                self.emit("decision_link", state="available", facts=facts)
                self._tell("available", facts)
            self._failures_in_row, self._first_failure_at = 0, None
            self._down = False
            return
        self._failures_in_row += 1
        if self._first_failure_at is None:
            self._first_failure_at = now
        down_for = round(now - self._first_failure_at, 1)
        if self._down or (self._failures_in_row < DOWN_AFTER_FAILURES and down_for < SILENT_AFTER_S):
            return
        self._down = True
        facts = {"unanswered": self._failures_in_row, "down_for_s": down_for, "error": error}
        self.emit("decision_link", state="unavailable", facts=facts)
        self._tell("unavailable", facts)

    def _tell(self, state: str, facts: dict[str, Any]) -> None:
        if self.on_link is None:
            return
        try:
            self.on_link(state, facts)
        except Exception as exc:  # the request channel outlives its listeners
            self.emit("decision_link_listener_failed", error_type=type(exc).__name__, error=str(exc))

    async def close(self) -> None:
        self._closed = True
        for task in list(self._ahead.values()):
            task.cancel()
        await asyncio.gather(*self._ahead.values(), return_exceptions=True)
        async with self._condition:
            for request in self._pending:
                if not request.future.done():
                    request.future.set_result(DecisionAnswer("unknown", None, 0.0, request.sequence, stale=True))
            self._pending.clear()
            self._condition.notify_all()
        if self._worker is not None and not self._worker.done():
            await self._worker
        if self._own_client and self._client is not None:
            await self._client.aclose()


__all__ = ["DecisionAnswer", "DecisionClient", "DecisionPriority"]
