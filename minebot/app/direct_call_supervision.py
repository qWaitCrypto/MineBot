"""Default Decision supervision for every mutating Body call.

The supervisor compiles bounded facts from :mod:`execution_snapshot`, asks one
finite-choice Decision question for each new fact frame, and leaves admission,
stopping and settlement to the existing runtime entry points. Direct calls and
plan call nodes use this same path.
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import json
import os
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from minebot.app import act_frame, commit_next, fact_view, ledger
from minebot.app import reflex_question as rq
from minebot.app.body_encounter import CombatChanges
from minebot.app.decision_client import DecisionClient, DecisionPriority
from minebot.app.execution_snapshot import FACT_FRAME_INTERVAL_S  # noqa: F401 (imported from here)
from minebot.app.runtime_trace import emit_to_sink
from minebot.body.combat_facts import MAX_BOW_RANGE
from minebot.contract import ToolResult
from minebot.contract.execution import tool_observation_scope

MAX_SUPERVISION_READS = 4
# Kept as a compatibility export. There is no per-call question limit.
MAX_QUESTION_CHARS = 16_000
FAST_COMPLETION_GRACE_S = 0.02
# Once a call's own stop has settled, its tool has this long to return its
# result; past it the call ends as stopped and the tool unwinds alone
# (BodyLoop._handoff).
STOPPED_CALL_GRACE_S = 0.05
# What each default tool is for, recorded as the intent of the call it starts.
_DEFAULT_ACTION_TEXT = rq.DEFAULT_ACTION_INTENTS

format_call = rq.call_text


class CallSupervisor:
    """Observe all mutating calls through one frame-by-frame Decision loop."""

    def __init__(
        self,
        runtime: Any,
        *,
        decision_url: str | None = None,
        max_reads: int = MAX_SUPERVISION_READS,
    ) -> None:
        self.runtime = runtime
        self.decision_url = decision_url or os.environ.get(
            "MINEBOT_DECISION_URL", "http://127.0.0.1:10004/v1/systemone"
        )
        self.max_reads = max(0, int(max_reads))
        self._client = getattr(runtime, "decision_client", None) or DecisionClient(
            url=self.decision_url, emit=runtime.trace.emit
        )
        self.current: dict[str, Any] | None = None
        self._live_calls: dict[int, dict[str, Any]] = {}
        self._latest_finished_call: str | None = None
        self._latest_finished_at: float | None = None
        self._latest_call_text = ""
        # Health and air history belongs to the Body, not to one call.
        self._vitals = rq.VitalWindow()
        self._combat_call: tuple[str, CombatChanges] | None = None

    def _begin_supervision(self, record: dict[str, Any]) -> None:
        # Protection can outlive the interrupted work. Completions are not
        # nested, and re-entry can reuse a call_id while a prior run unwinds.
        self._live_calls[id(record)] = record
        self.current = record

    def _end_supervision(self, record: dict[str, Any]) -> None:
        del self._live_calls[id(record)]
        if self.current is record:
            self.current = next(reversed(self._live_calls.values()), None)

    def observe_call_result(self, tool: str, params: Mapping[str, Any], result: Any, *,
                            acts_on_body: bool = True) -> None:
        """Remember completion independently of the call whose result is judged. A call that cannot act on the
        Body (a ledger write, a wiki read) is the Agent's own bookkeeping, not a Body fact: said as the finished
        call, a ledger write's whole JSON stood in the frames that followed it, the intent check (a) among them."""
        if not acts_on_body:
            return
        if isinstance(result, ToolResult):
            result = result.to_payload()
        if isinstance(result, Mapping):
            self._latest_call_text = rq.call_text(tool, params)
            self._latest_finished_call = rq.result_sentence(self._latest_call_text, result)
            self._latest_finished_at = time.monotonic()

    def _ended_before_run(self, call_id: str | None) -> bool:
        """The latest finished call ended before the current run of call_id started: it is not that run's."""
        record = self.current
        if call_id is None or not isinstance(record, Mapping) or record.get("call_id") != call_id:
            return False
        started = record.get("run_started_at", record.get("started_at"))
        ended = getattr(self, "_latest_finished_at", None)
        return isinstance(started, (int, float)) and isinstance(ended, (int, float)) and ended < started

    def _with_latest_result(self, request: dict[str, Any], call_id: str | None = None) -> dict[str, Any]:
        """The latest finished call as the frame's finished_call. A frame of call_id's run says none that ended
        before that run started: that call is not the run's, and said beside it the frame read as the running
        call having ended."""
        state = request["state"]
        latest = getattr(self, "_latest_finished_call", None)
        if latest and 'exchange' in state and self._ended_before_run(call_id):
            state['before_this_run'] = latest
        if latest and not self._ended_before_run(call_id):
            judged = state.get("finished_call")
            if judged and rq.changed_nothing_said_once(judged, latest, getattr(self, "_latest_call_text", "")):
                # The same ending; the judged one was written with the Body
                # read before the call, so it knows whether anything changed.
                return request
            if judged and judged != latest:
                state["original_call_result"] = judged
            state["finished_call"] = latest
        return request

    async def close(self) -> None:
        if self._client is not None:
            await self._client.close()

    def _start_monitor(
        self, record: dict[str, Any], tool: Any, params: Mapping[str, Any],
        wake: asyncio.Event, worker: asyncio.Task[Any],
    ) -> asyncio.Task[Any] | None:
        """Start the Body-owned frame consumer.

        The concrete per-Body loop supplies this hook.  Keeping the call
        runner responsible only for registration and awaiting the returned
        task prevents a second supervision implementation from appearing in
        the execution path.
        """
        raise RuntimeError("a BodyLoop is required for mutating calls")

    async def _wait_monitor(self, record: Mapping[str, Any]) -> None:
        """Wait for a Body-owned monitor when a concrete loop registered one."""
        return None

    async def _body_now(self) -> dict[str, Any]:
        """A fresh read of the Body; a concrete Body loop reads it."""
        return {}

    async def _tell_body_during(self, record: dict[str, Any], result: Any) -> None:
        """The result carries what happened to the Body while the call ran
        (rq.body_during): from the Body as the call started to a fresh read as
        it ended, with the lowest health sampled between. The read is kept for
        the result question, which judges the Body as it is now."""
        payload = result if isinstance(result, dict) else getattr(result, "result", None)
        if not isinstance(payload, dict):
            return
        record["body_after"] = after = await self._body_now()
        started = record.get("run_started_at", record.get("started_at"))
        lowest = self._vitals.lowest_health(started) if isinstance(started, (int, float)) else None
        # The read is a sample of the Body like any frame's: whether it is still harmed as the call ends.
        # Capture the separation at the end of a retreat. The pursuer can close
        # the gap while we release this call and ask about the next one.
        retreat = (record.get("supervision_context") or {}).get("reflex_action_choice") == "move_away"
        ended = {**after, **self._vitals.add(time.monotonic(), after, retreat_ended=retreat)} if after else {}
        during = rq.body_during(record.get("body_at_start"), ended, lowest)
        if during is None:
            return
        if not isinstance(payload.get("metrics"), dict):
            payload["metrics"] = {}
        payload["metrics"][rq.BODY_DURING] = during
        CallSupervisor.observe_call_result(self, record["tool"], record["params"], payload)
        self._observe_body_during(record["tool"], record["params"], payload)

    def _observe_body_during(self, tool: str, params: Mapping[str, Any], payload: Mapping[str, Any]) -> None:
        """A concrete Body loop checks the result's conclusion against what happened to the Body."""
        return None

    def _frame(self, execution: Mapping[str, Any] | None, *,
               recorded: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Add what health and air were a few seconds ago to this frame's facts.

        The frame input keeps a copy of ``recorded``, the execution as it came
        (by default ``execution`` itself), for replay."""
        if not execution:
            return {}
        facts = dict(execution.get("facts") or {})
        frame_clock = time.monotonic()
        source = execution if recorded is None else recorded
        frame_input = {"execution": copy.deepcopy({key: value for key, value in source.items()
                                                  if key != "_frame_input"}),
                       "monotonic_s": frame_clock,
                       "vital_samples": copy.deepcopy(self._vitals._samples),
                       "protections": copy.deepcopy(self._vitals._protections)}
        self._last_frame_input = frame_input
        facts.update(self._vitals.add(frame_clock, facts))
        if "food_item" not in facts and (food := rq.meal_item(facts)):
            facts["food_item"] = food
        return {**execution, "facts": facts, "_frame_input": frame_input}

    def _snapshot(self, call_id: str) -> dict[str, Any]:
        snapshots = getattr(self.runtime, "execution_snapshots", None)
        current = snapshots.current() if snapshots is not None else None
        if isinstance(current, dict) and current.get("operation_id") == call_id:
            return current
        last = snapshots.last() if snapshots is not None else None
        if isinstance(last, dict) and last.get("operation_id") == call_id:
            return last
        return {}

    @staticmethod
    def _bounded(value: Any, *, depth: int = 0) -> Any:
        if depth >= 5:
            return "<bounded>"
        if isinstance(value, Mapping):
            out: dict[str, Any] = {}
            for index, (key, item) in enumerate(value.items()):
                if index >= 32:
                    out["_omitted"] = len(value) - 32
                    break
                out[str(key)[:100]] = CallSupervisor._bounded(item, depth=depth + 1)
            return out
        if isinstance(value, (list, tuple)):
            result = [CallSupervisor._bounded(item, depth=depth + 1) for item in value[:64]]
            if len(value) > 64:
                result.append(f"<{len(value) - 64} omitted>")
            return result
        if isinstance(value, str):
            return value[:500]
        if isinstance(value, (int, float, bool)) or value is None:
            return value
        return str(value)[:500]

    def _durable_plan_context(self) -> dict[str, Any]:
        """Read the current Agent goal and durable ``in_progress`` step."""
        context = getattr(self.runtime, "agent_context", None)
        goal = str(getattr(context, "goal_text", "") or "")[:800]
        # The durable task plan is a planning aid, not the dispatch intent for
        # a physical call.  Its current_step can lag behind the call by an
        # entire Agent turn, so do not present that stale field to Decision.
        current_step = ""
        workspace = getattr(self.runtime, "native_task_workspace", None)
        try:
            task = None if workspace is None else workspace.current_task
            if task is not None:
                goal = str(getattr(task, "goal_text", "") or goal)[:800]
                plan = workspace.store.get_plan(task.task_id)
                steps = [] if plan is None else getattr(plan, "steps", [])
                for step in steps:
                    status = getattr(getattr(step, "status", None), "value", getattr(step, "status", ""))
                    if str(status) == "in_progress":
                        # Keep the lookup for compatibility with older callers,
                        # but never copy the durable title into a call question.
                        break
        except Exception:
            # Missing plan state is an empty fact, not a reason to make a stop.
            pass
        native_plan = getattr(self.runtime, "native_plan", None)
        if not current_step and isinstance(native_plan, Mapping):
            for step in native_plan.get("steps", []):
                if isinstance(step, Mapping) and str(step.get("status") or "") == "in_progress":
                    break
        return {"goal": goal, "current_step": current_step}

    def _plan_context(
        self, *, supervision_context: Mapping[str, Any] | None,
        tool: Any, params: Mapping[str, Any],
    ) -> dict[str, Any]:
        plan = self._durable_plan_context()
        if isinstance(supervision_context, Mapping):
            for key in ("goal", "node_description", "intent", "intent_chain", "is_plan"):
                if key in supervision_context:
                    plan[key] = supervision_context[key]
        agent_intent = str(plan.get("intent") or "").strip()
        node_description = str(plan.get("node_description") or "").strip()
        if not node_description:
            node_description = agent_intent or str(plan.get("current_step") or "").strip()
        intents = plan.get("intent_chain")
        if not isinstance(intents, list):
            intents = [] if not intents else [str(intents)]
        return self._bounded({
            "goal": str(plan.get("goal") or "")[:180],
            "node_description": node_description[:200],
            "intent": str(plan.get("intent") or "")[:500],
            "intent_chain": [str(item)[:160] for item in intents[:4]],
        })

    @staticmethod
    def _compact_result(value: Any) -> dict[str, Any]:
        if not isinstance(value, Mapping):
            return {"result": str(value)[:500]}
        result = {key: value[key] for key in ("success", "reason", "canRetry", "complete", "outcome") if key in value}
        summary = value.get("summary")
        if isinstance(summary, Mapping):
            result["summary"] = CallSupervisor._bounded(dict(summary), depth=0)
        metrics = value.get("metrics")
        if value.get("reason") == "legs_walked" and isinstance(metrics, Mapping) and "moved_blocks" in metrics:
            result.setdefault("summary", {})["moved_blocks"] = metrics["moved_blocks"]
        if isinstance(metrics, Mapping) and value.get("reason") == "shield_duration_elapsed":
            result.setdefault("summary", {}).update({k: metrics[k] for k in ("hits_blocked", "elapsed_ms")
                                                     if k in metrics})
        if isinstance(metrics, Mapping) and metrics.get("event") == "engageDone" and (note := rq.melee_outcome(metrics)):
            result.setdefault("summary", {})["melee_outcome"] = note
        if isinstance(metrics, Mapping) and value.get("reason") == "no_clear_shot" and (note := rq.blocked_line(metrics)):
            result.setdefault("summary", {})["blocked_line"] = note
        return result

    @staticmethod
    def _recent_here(recent: Mapping[str, Any] | None, facts: Mapping[str, Any]) -> Mapping[str, Any]:
        if (recent and recent["dimension"] == facts.get("dimension")
                and not facts.get("stale") and not facts.get("missing")):
            return recent
        return {}

    @staticmethod
    def _composition_step(context: Mapping[str, Any], facts: Mapping[str, Any]) -> Mapping[str, Any]:
        step = context.get("composition_step") or {}
        if facts.get("stale") or facts.get("missing"):
            return {}
        if step.get("dimension") and step["dimension"] != facts.get("dimension"):
            return {}
        return step

    def _question(
        self, call_id: str, tool: Any, params: Mapping[str, Any],
        execution: Mapping[str, Any], *, idle_s: float, purpose: str,
        supervision_context: Mapping[str, Any] | None,
        options: Mapping[str, str] | None = None,
        decision_context: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Write one frame as a request; all wording lives in reflex_question."""
        plan = self._plan_context(supervision_context=supervision_context, tool=tool, params=params)
        context = decision_context if isinstance(decision_context, Mapping) else {}
        tool_name = str(getattr(tool, "name", "unknown"))
        result = context.get("tool_result")
        running = not isinstance(result, Mapping)
        facts = execution.get("facts") if isinstance(execution.get("facts"), Mapping) else {}
        if not running and isinstance(context.get("body_state"), Mapping) and context["body_state"]:
            facts = context["body_state"]
        call_params = context.get("tool_arguments", params)
        intent = str(plan.get("intent") or plan.get("node_description") or "")
        history = context.get("history")
        earlier = rq.attempt_lines(
            [item for item in history if isinstance(item, Mapping)],
            int(context.get("history_earlier") or 0),
        ) if isinstance(history, list) else []
        interrupted = context.get("interrupted_history")
        interrupted_lines = rq.interruption_lines(
            [item for item in interrupted if isinstance(item, Mapping)],
            int(context.get("interrupted_history_earlier") or 0),
        ) if isinstance(interrupted, list) else []
        state = rq.frame_state(
            goal=str(plan.get("goal") or ""), intent=intent, tool=tool_name,
            params=call_params if isinstance(call_params, Mapping) else {}, facts=facts,
            running=running, phase=execution.get("phase"), elapsed_s=execution.get("elapsed_s"),
            progress_signal=execution.get("progress_signal"),
            since_progress_s=execution.get("since_progress_s"),
            result=result if isinstance(result, Mapping) else None, earlier_attempts=earlier,
            interrupted_attempts=interrupted_lines,
        )
        if options is None:
            options = rq.frame_options(
                tool=tool_name, params=call_params if isinstance(call_params, Mapping) else {},
                intent=intent, facts=facts, running=running,
                result=result if isinstance(result, Mapping) else None,
            )
        if running and (supervision_context or {}).get("is_life_project") and not (supervision_context or {}).get("is_agent_call"):
            state, options = rq.project_frame(state, options, facts,
                                              running=(supervision_context or {}).get("life_project_id"))
        elif (running and (supervision_context or {}).get("is_ladder_item")
              and not (supervision_context or {}).get("is_agent_call") and "call_agent" in options):
            # The Agent's own ladder item: set it aside, beside handing it back.
            options = {**{key: text for key, text in options.items() if key != "call_agent"},
                       "set_aside": rq.set_aside_option("Stop the current action"),
                       "call_agent": options["call_agent"]}
        words = state
        if purpose == "default_result_frame":
            # After a protective action: the words protection is judged on (checked in replay).
            words = rq.protection_state(state, facts, ("agent_stance", "stance_moved", "agent_rules"))
        reflex = bool(running and (supervision_context or {}).get("is_reflex_action"))
        if reflex:
            # Only the words protection is judged on. The protective intent
            # ("The Agent wants ... Move away") and the running-call line made
            # Decision keep fleeing at one block while health fell.
            words = rq.protection_state(state, facts, ("agent_stance", "stance_moved", "agent_rules"))
            if suspended := supervision_context.get("suspended_intent"):
                words["agent_intent"] = suspended
                words["suspended_call"] = supervision_context["suspended_call"]
                words["paused_work"] = supervision_context.get("paused_work")
            choice = str(supervision_context.get("reflex_action_choice") or "")
            fight = rq.running_fight(facts, 'engage' if tool_name == 'engage_entity' else choice,
                                     facts.get("melee_target_id") or (params or {}).get('target')
                                     or (params or {}).get('target_spec'))
            if fight is not None:
                words["current_work"] = fight[0]
            elif tool_name == "engage_entity":
                # The native fight may still be collecting drops after its target disappeared.
                words["current_work"] = execution.get("phase") or "Finishing the current engagement."
            else:
                seal = rq.running_seal(tool_name, call_params if isinstance(call_params, Mapping) else None, choice)
                carried = None if seal else rq.running_default(facts, choice)
                if seal or carried:
                    words["current_work"] = seal or carried[0]
            if not words.get("current_work") and intent:
                # The Body's own act is the running work continue goes on with, never the Agent's intent.
                words["current_work"] = f"{intent.strip().rstrip('.')} (the Body's own protective act)"
        if (supervision_context or {}).get("is_life_action"):
            words = rq.idle_state(facts, options)
            if running:
                words["current_work"] = rq.call_text(tool_name, params)
        if running and not reflex and tool_name == "engage_entity" and facts.get("melee_target_id"):
            if fight := rq.running_fight(facts, "engage", facts["melee_target_id"]):
                words["current_work"] = fight[0]
                words["engaged_target"] = facts["melee_target_id"]
        go_on, work = act_frame.going_on(options, running=running)
        if "agent_thinking" not in facts:
            # The Agent's turn is runtime state; the Body's sample this call carries does not hold it.
            seconds = getattr(self.runtime, "agent_thinking_s", None)
            facts = {**facts, "agent_thinking": getattr(self.runtime, "agent_thinking", False) is True,
                     "agent_thinking_s": seconds if isinstance(seconds, (int, float)) else None}
        withheld = tuple(context.get("withheld_acts") or ())
        context_map = supervision_context or {}
        encounter = None
        encounter_id = context_map.get("encounter_id") if isinstance(context_map, Mapping) else None
        controller = getattr(self, "encounter_controller", None)
        active_encounter = getattr(controller, "current", None) if controller is not None else None
        if encounter_id and active_encounter is not None and active_encounter.active \
                and active_encounter.encounter_id == str(encounter_id):
            encounter = controller
        # Native progress supersedes the previous idle reading, even on a lite
        # sample. In that gap the running operation still owns its action.
        # An explicit idle or different native action takes precedence.
        active_id = facts.get("active_action_id")
        running_encounter = bool(
            encounter and (reflex or context_map.get("is_agent_call")) and purpose == "running_frame"
            and execution.get("operation_id") == call_id and execution.get("tool") == tool_name
            and execution.get("state") == "running" and execution.get("control") == "held"
            and (not active_id or active_id == execution.get("action_id")))
        # A walk needs a live native action. An engagement still owns its pickup
        # between the end of one native command and the start of the next.
        owns_action = bool(active_id or not facts.get("active_action_known"))
        retreating = bool(running and tool_name == "move_away" and rq.live_walk(tool_name, execution))
        running_retreat = bool(running_encounter and retreating and context_map.get("reflex_action_choice") == "move_away")
        # Joining a fight doesn't turn a program step into a protective
        # default. Keep its actual arguments when Decision says to continue.
        counter = bool(running and tool_name == "engage_entity" and context_map.get("walk_from"))
        running_action = bool(running_encounter and owns_action and (
            counter or tool_name in {"consume_item", "ranged_attack", "raise_shield"} or
            (not reflex and execution.get("action_id") and tool_name in {"move_away", "engage_entity"})))
        combat_history = controller if callable(getattr(controller, "recent", None)) else active_encounter
        if (active_encounter is None or not active_encounter.active) and tool_name in {"engage_entity", "ranged_attack"}:
            # A voluntary attack has no protective encounter owner or mode.
            if self._combat_call is None or self._combat_call[0] != call_id:
                self._combat_call = (call_id, CombatChanges())
            combat_history = self._combat_call[1]
            combat_history.observe(facts)
        returned = purpose == "default_result_frame"
        # Dedicated guarding replaces the current action. Retreat and melee
        # already defend in motion. Do not renew a guard on reach alone.
        if ((running and tool_name in {"raise_shield", "move_away", "engage_entity", "shelter_in_place"})
                or ((running or (returned and tool_name in {"raise_shield", "move_away"}))
                    and not rq.shield_now(facts))):
            withheld += ("shield",)
        interruptions = ()
        if purpose == "running_frame" and running:
            interruptions = rq.work_withheld(tool_name, execution, context_map)
            withheld += interruptions
            if running_action and "move_away" in interruptions:
                # In an encounter, "agent" ends the action instead of just notifying.
                withheld += ("call_agent",)
        if returned and go_on == "stay":
            # Bind the return before the frame adds sight lines for each shooter.
            words["return_to_idle"] = rq.idle_return(facts)
        if returned and isinstance(result, Mapping):
            receipt = [rq.protection_receipt(tool_name, result)]
            if tool_name == "raise_shield" and (guards := rq.guard_history(history, facts)):
                receipt.append(guards)
            if route := rq.protection_backtrack(context.get("history")):
                receipt.append(route)
            for key in ("same_place", "on_the_way"):
                if context.get(key):
                    receipt.append(act_frame._clip(context[key], 200))
            words["finished_protection"] = " ".join(receipt)
        # The protective action just ended. An idle action has no parent and a
        # revoked return no longer carries authority to pursue the previous goal.
        no_parent = returned and (context_map.get("idle_protection") or context.get("return_blocked") == "return_revoked")
        paused = returned and not no_parent and context.get("paused_work")
        goal = None if no_parent else context_map.get("goal")
        if paused:
            words["idle_work"] = paused
            if goal and goal in (context_map.get("intent") or ""):
                goal = None
        work_held = running and rq.work_held(execution, context_map)
        frame = act_frame.frame(facts, words, intent_raw=None if reflex or no_parent else context_map.get("intent"),
                                goal=goal, go_on=go_on, withheld=withheld, offered=options,
                                encounter=encounter, history=combat_history, running_retreat=running_retreat,
                                running_engagement=running_encounter and reflex and tool_name == "engage_entity",
                                continuing_sweep=bool(running and reflex and tool_name == "engage_entity"
                                    and not context_map.get("is_life_action") and facts.get("finishing")
                                    and (params or {}).get("sweep", True)),
                                running_action=running_action, work_held=bool(work_held),
                                resumable_goal=bool(work_held and context_map.get("is_plan")
                                                    and commit_next.Goal.of(tool_name, params)))
        request: dict[str, Any] = frame.request
        progress = facts.get("combat_progress") or {}
        if running and progress.get("owner") and progress["owner"] == execution.get("action_id"):
            request["state"]["combat_progress"] = {k: v for k, v in progress.items() if k != "owner"}
        method = context_map.get("decision_rule") or {}
        if method.get("project") and not returned:
            request["state"]["method"] = {"project": method["project"], "when": method["when"],
                                          "intent": method["then"]}
            if not (facts.get("missing") or facts.get("stale")):
                reading = ledger.measure_reading(method["measure"], facts, facts.get("remembered") or ())
                if reading:
                    request["state"]["method"]["progress"] = ledger.gap_words(method["measure"], reading)
            if running and (act := request["questions"].get("act")):
                if "continue" in act["criteria"]:
                    act["criteria"]["continue"] = f"Continue {rq.call_text(tool_name, params)}."
                if "call_agent" in act["criteria"]:
                    act["criteria"]["call_agent"] = "Stop this method and return the project to the Agent."
        if (not reflex or context_map.get("is_life_action")) and not returned:
            if effects := rq.work_effects(facts, call_params, result):
                request["state"]["work_effects"] = effects
                if facts.get("construction"):
                    state["construction_evidence"] = effects
            if not running and state.get("finished_call"):
                request["state"]["finished_call"] = act_frame._clip(state["finished_call"], 500)
                if earlier:
                    request["state"]["earlier_attempts"] = earlier[-2:]
                if interrupted_lines:
                    request["state"]["interruptions"] = interrupted_lines[-2:]
            if running and state.get("phase_change"):
                request["state"]["phase_change"] = state["phase_change"]
        if running and not reflex and context_map.get("step_retry"):
            request["state"]["work"] += " " + context_map["step_retry"]
        if running and not reflex and tool_name == "move_to":
            act_frame.compare_destination(request, facts, params)
        recent = self._recent_here(context_map.get("recent_work"), facts) if running and not reflex else {}
        if running and not reflex and frame.encounter_id is None and (act := request["questions"].get("act")):
            travel = self._recent_here(context_map.get("recent_travel"), facts)
            if step := self._composition_step(context_map, facts):
                request["state"]["work"] += " " + rq.composition_step_words(step)
            # Calling an already active Agent is redundant for its direct command.
            # Returning delegated work, however, also stops the current method.
            delegated = (context_map.get("is_life_project") or context_map.get("is_ladder_item"))
            if (delegated and not context_map.get("is_agent_call") and "call_agent" in options
                    and "call_agent" not in withheld and act["criteria"].keys() == {"continue"}
                    and (recent.get("last_failed") or recent.get("retry_after_failure"))):
                act["criteria"]["call_agent"] = "Stop this delegated method and return it to the Agent for review."
            if context_map.get("is_agent_call") and "call_agent" in act["criteria"]:
                # Routine exposure alone is no reason to wake the Agent mid-command.
                review = (recent.get("last_failed") or recent.get("retry_after_failure") or travel.get("moved_back")
                          or (step and not step["ok"]) or state.get("phase_change"))
                if frame.evidence and "move_away" in interruptions and not review:
                    del act["criteria"]["call_agent"]
                else:
                    act["criteria"]["call_agent"] = ("Notify the Agent about stalled progress or a needed change. "
                                                     "The command keeps running after this request.")
            if ("call_agent" in act["criteria"]
                    and act["criteria"].keys() <= {"continue", "call_agent", "eat", "set_aside"}
                    and recent and not frame.evidence):
                if here := rq._cell(facts.get("position", facts.get("pos"))):
                    request["state"]["work"] += f" Current cell {here}."
                request["state"]["work"] += " Recent program results: " + recent["text"]
                if measure := recent.get("measure"):
                    reading = ledger.measure_reading(measure, facts, facts.get("remembered") or ())
                    if reading and reading.get("whole", True):
                        request["state"]["work"] += " " + ledger.gap_words(measure, reading)
                act["instructions"] += (" Compare the results with the goal. Has anything changed that makes "
                                        "this attempt more promising? Request review if the method needs revision.")
                recent = {}
            # Review the journey when the alternatives are about going on or asking.
            # In a fight an added travel instruction competed with the immediate shot.
            if ("call_agent" in act["criteria"] and act["criteria"].keys() <= {"continue", "call_agent", "eat"}
                    and not frame.evidence and travel):
                request["state"]["work"] += " Earlier in this program, " + travel["text"]
                act["instructions"] += (" Consider what the recent steps achieved together for the Agent's goal. "
                                        "A detour can serve it.")
        # During a tactical choice the plan is still an intention. Keep the
        # preceding physical failure in view without a second review prompt.
        if (recent.get("last_failed") and recent.get("previous_step")
                and (frame.encounter_id or len(request["questions"].get("act", {}).get("criteria", {})) > 1)):
            request["state"]["work"] += " Previous program step: " + recent["previous_step"]
        if returned and frame.encounter_id:
            # Nothing is still running. Retain the actual ways out of protection, including
            # the suspended work's own return guards and any available equipment changes.
            question = request["questions"]["encounter"]
            question["instructions"] = "The action ended. What should the Body do next?"
            for key, text in options.items():
                if key in {"resume", "stay"} or key.startswith("equip:"):
                    question["criteria"][key] = act_frame._clip(text, 300)
        if paused and frame.encounter_id:
            choices = request["questions"]["encounter"]["criteria"]
            if "agent" in choices:
                choices["agent"] = "End protection and return the interrupted work to the Agent for review."
            if "stay_put" in choices:
                choices["stay_put"] += " The interrupted call stays paused."
        # A sole work option skips the second question. Decision still needs to know what
        # continuing means and when the Agent wants it, including any trade-off.
        if go_on and ledger.chosen_need(go_on) is not None and frame.encounter_id is None:
            request["state"]["plan"] = options[go_on]
            criteria = request["questions"]["act"]["criteria"]
            if "continue" in criteria:
                criteria["continue"] = "Begin the job in the Agent's plan."
        if work and frame.encounter_id is None and (sources := ledger.current_supplies(facts, work)):
            request["state"]["resources"] = sources
        if returned and context.get("return_blocked"):
            if context["return_blocked"] == "return_revoked":
                request["state"]["work"] = "The earlier work can no longer be resumed."
            else:
                request["state"]["work"] = ((request["state"]["work"] + " " if paused else "") +
                                            "The earlier work is paused while the Body remains in reach of a threat.")
            act = request["questions"].get("act")
            if act:
                choices = act["criteria"]
                choices.pop("continue", None)
                if not choices:
                    choices["call_agent"] = "Hand the Body back to the Agent."
        elif returned and frame.encounter_id is None and go_on == "resume":
            # Describe the actual binding of continue, including what was
            # interrupted. A return to idle has no suspended work to resume.
            choices = request["questions"]["act"]["criteria"]
            if "continue" in choices:
                choices["continue"] = act_frame._clip(options[go_on], 300)
        if frame.encounter_id is None:
            question = request["questions"]["act"]
            choices = question["criteria"]
            if running and not reflex:
                if not context_map.get("is_agent_call"):
                    choices.update({k: v for k, v in options.items()
                                    if k in {"put_down", "set_aside", "inspect"} or ledger.chosen_need(k)})
                if "continue" in choices and choices.keys() <= {"continue", "call_agent", "put_down", "set_aside"}:
                    choices["continue"] = f"Continue {tool_name} under the current instructions."
                    if context_map.get("is_agent_call") and "call_agent" in choices:
                        choices["continue"] += " Progress or the ongoing attempt warrants no alert."
                    question["instructions"] = ("Does the command's net progress warrant continuing quietly or alerting the Agent?"
                                                if context_map.get("is_agent_call") and "call_agent" in choices
                                                else "What should happen to the current work given the results so far?")
            elif not running and not returned and "continue" in choices:
                if go_on == "call_agent":
                    choices.pop("continue")
                    choices["call_agent"] = "Return the result to the Agent for review."
                elif go_on in options:
                    choices["continue"] = act_frame._clip(options[go_on], 300)
                elif work:
                    choices["continue"] = "Choose a next step for the work that just ended."
        act_frame.bind_attacks(frame, facts, retreating=retreating, counter=counter)
        if running:
            choices = request["questions"]["encounter" if frame.encounter_id else "act"]["criteria"]
            if (tool_name == "consume_item" and go_on == "keep_going" and "continue" in choices
                    and "eat" in choices and (params or {}).get("item") == rq.meal_item(facts)):
                # Both labels dispatch the same bite. Keep the cost visible.
                choices["continue"] = "Continue the current bite. " + choices.pop("eat")
            if "shield" in choices:
                choices["shield"] = f"Interrupt {tool_name}. " + choices["shield"]
            walking = rq.live_walk(tool_name, execution)
            for key in choices:
                if key in rq.STEP_OPTIONS:
                    choices[key] += (f" Keep {tool_name} running if feasible."
                                     if rq.step_owner(tool_name, execution) else f" Interrupt {tool_name}.")
                if not walking:
                    continue
                tactic = frame.attacks.get(key, (key,))[0]
                proposal = rq.rule_action(key, facts) if key in frame.rule_targets else None
                if (tactic in {"shoot", "ranged", "eat"}
                        or proposal and proposal[0] != "raise_shield"
                        and rq.can_borrow_walk(proposal[0], rq.ordinary_rule(key, facts))):
                    choices[key] += (
                        " Carry the next safe strides of this walk if available. A dodge can end the walk or release a draw early.")
        if bind := getattr(self, "_bind_retries", None):
            bind(frame, facts)
        act_frame.focus(frame)
        request = dict(frame.request)
        size = len(json.dumps(request, ensure_ascii=False, separators=(",", ":"), default=str))
        # Private values, removed before the request reaches Decision.
        request["_request_chars_before"] = size
        request["_request_chars"] = size
        request["_frame"] = frame
        if work and frame.encounter_id is None:
            request["_work"] = act_frame.work_question(frame, work)
        if (frame.encounter_id is None and running and intent and not context_map.get("is_life_action")
                and not context_map.get("is_reflex_action")
                and not context_map.get("is_agent_call") and not context_map.get("intent_of_plan")
                and not facts.get("finishing")):
            # Whether the intent is reached: its own request, asked by judge. Never of the Agent's own program: it
            # ends its steps by its own return, until or goal; Decision does not judge them done.
            request["_done"] = rq.done_question(state, intent)
        return request

    async def judge(
        self, call_id: str, tool: Any, params: Mapping[str, Any],
        execution: Mapping[str, Any], idle_s: float, *,
        purpose: str = "running_frame",
        supervision_context: Mapping[str, Any] | None = None,
        options: Mapping[str, str] | None = None,
        decision_context: Mapping[str, Any] | None = None,
        question: Mapping[str, Any] | None = None,
    ) -> rq.FrameChoice:
        # Plan nodes compile their terminal facts through the existing tree
        # compiler. The Body loop judges that same request; rebuilding it here
        # would change the goal bounds, repeat wording and request metadata.
        request = copy.deepcopy(dict(question)) if question is not None else self._question(
            call_id, tool, params, execution, idle_s=idle_s,
            purpose=purpose, supervision_context=supervision_context, options=options,
            decision_context=decision_context,
        )
        frame = request.pop("_frame", None)
        work_request = request.pop("_work", None)
        if frame is None:
            self._with_latest_result(request, call_id)
        tool_name = getattr(tool, "name", "unknown")
        compiled_chars = len(json.dumps(
            request, ensure_ascii=False, separators=(",", ":"), default=str,
        )) if question is not None else 0
        request_chars_before = int(request.pop("_request_chars_before", compiled_chars))
        request_chars = int(request.pop("_request_chars", request_chars_before))
        done_request = request.pop("_done", None)
        if done_request is not None:
            self._with_latest_result(done_request, call_id)
        fact_revision = execution.get("fact_revision")
        emit_to_sink(
            self.runtime.trace, "call_supervision_request", tool_call_id=call_id, tool=tool_name,
            body_mutating=bool(getattr(getattr(tool, "sidecar", None), "can_mutate_body", False)),
            purpose=purpose, idle_s=round(idle_s, 3), fact_revision=fact_revision,
            loop_state=getattr(self, "loop_state", None),
            request_chars_before=request_chars_before, request_chars=request_chars,
            request=request, done_request=done_request, work_request=work_request,
            frame_input=execution.get("_frame_input", {"execution": dict(execution)}),
            compiler_input={"params": dict(params), "supervision_context": dict(supervision_context or {}),
                            "decision_context": dict(decision_context or {}),
                            "options": dict(options) if options is not None else None,
                            # The facts the frame was compiled from, complete: a
                            # replay gate recompiles the frame from them alone. The trace
                            # keeps its own copy of every record it is given.
                            "facts": dict(execution.get("facts"))
                            if isinstance(execution.get("facts"), Mapping) else None},
            clock={"request_monotonic_s": time.monotonic(),
                   "elapsed_s": execution.get("elapsed_s"),
                   "since_progress_s": execution.get("since_progress_s")},
        )
        started = time.monotonic()
        raw: dict[str, Any] | None = None
        done_raw: dict[str, Any] | None = None
        work_raw: dict[str, Any] | None = None
        try:
            asked = await self._client.ask(request, priority=DecisionPriority.SUPERVISION)
            raw = asked.raw
            answer = (act_frame.choice(raw, frame, purpose=purpose, frame_id=call_id) if frame is not None
                      else rq.q_choice(raw, request["questions"], purpose=purpose, frame_id=call_id))
            if answer.choice == "continue" and work_request is not None:
                # The work goes on: which way the Agent's plan goes on is the frame's own work question.
                worked = await self._client.ask(work_request, priority=DecisionPriority.SUPERVISION)
                work_raw = worked.raw
                answer = rq.q_choice(work_raw, work_request["questions"], purpose=purpose, frame_id=call_id)
            # Ordinary work goes on; the separate intent question decides
            # whether it moves on to its next step.
            if done_request is not None and answer.choice == "keep_going":
                done = await self._client.ask(done_request, priority=DecisionPriority.SUPERVISION)
                done_raw = done.raw
                shown = rq.done_choice(done_raw)
                answer = (rq.UNKNOWN if shown is None
                          else rq.FrameChoice("next_step", "q", purpose, call_id) if shown == "shown" else answer)
        except Exception:
            answer = rq.UNKNOWN
        choice = answer.choice
        elapsed = time.monotonic() - started
        # The answer may still be discarded or vetoed. BodyLoop records
        # the actual action at dispatch, after revalidating the frame.
        self.runtime.trace.emit(
            "call_supervision_result", tool_call_id=call_id, tool=tool_name,
            purpose=purpose, response=raw, done_response=done_raw, work_response=work_raw, choice=choice, branch=answer.branch,
            unknown=choice == "unknown", elapsed_s=elapsed,
            decision_ms=round(elapsed * 1000.0, 3), fact_revision=fact_revision,
        )
        return answer

    @staticmethod
    def _shown_is_success(payload: dict[str, Any], handoff: Mapping[str, Any]) -> None:
        """The hand ended a direct call because the result the Agent named is
        already shown. That call succeeded; it was not preempted.

        The stop changes the Body generation, so the tool's own result came
        back wrapped as ``preempted`` and the Agent read a failure: most of the
        preempted or stopped results it got were of this kind, many of them
        craft_item, and it spent turns re-reading the inventory or calling
        again. The tool's own result stays
        in ``metrics.original_result``.
        """
        facts = handoff.get("facts") if isinstance(handoff, Mapping) else None
        if not (isinstance(facts, Mapping) and facts.get("reason") == "decision_step_done"
                and facts.get("confirmed") is True) or payload.get("success") is True:
            return
        payload["metrics"].pop("preempted", None)
        payload["metrics"]["ended_as"] = payload.get("reason")
        payload["success"] = True
        payload["reason"] = "wanted_result_shown"
        payload["canRetry"] = False

    async def _register_monitor(
        self, record: dict[str, Any], tool: Any, params: Mapping[str, Any],
        wake: asyncio.Event, worker: asyncio.Task[Any],
    ) -> asyncio.Task[Any] | None:
        """Hand a live call to the monitor, or stop it.

        A call nobody supervises must not keep writing to the world while the
        Agent is told it failed: otherwise blocks go on being placed from
        place_block calls that have already returned "active monitor" errors.
        """
        try:
            return self._start_monitor(record, tool, params, wake, worker)
        except BaseException:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            raise

    async def _judge_frame(
        self, call_id: str, tool: Any, params: Mapping[str, Any],
        execution: Mapping[str, Any], idle_s: float, *, purpose: str,
        supervision_context: Mapping[str, Any] | None,
        options: Mapping[str, str] | None = None,
        decision_context: Mapping[str, Any] | None = None,
        question: Mapping[str, Any] | None = None,
    ) -> rq.FrameChoice:
        """Call the overridable judge while accepting slice-1 test seams."""
        signature = inspect.signature(self.judge)
        accepts_context = (
            "purpose" in signature.parameters
            or "supervision_context" in signature.parameters
            or "options" in signature.parameters
            or "decision_context" in signature.parameters
            or any(param.kind is inspect.Parameter.VAR_KEYWORD for param in signature.parameters.values())
        )
        if accepts_context:
            compiled = {"question": question} if question is not None else {}
            return await self.judge(
                call_id, tool, params, execution, idle_s,
                purpose=purpose, supervision_context=supervision_context, options=options,
                decision_context=decision_context,
                **compiled,
            )
        return await self.judge(call_id, tool, params, execution, idle_s)

    async def _bounded_read(self, record: dict[str, Any], tool: Any,
                            params: Mapping[str, Any]) -> dict[str, Any]:
        reader = getattr(tool, "supervision_reader", None)
        if not callable(reader):
            # Generic body reads repeat the same broad state and are not a
            # Decision option.  The execution snapshot already carries the
            # bounded state facts for every cadence frame.
            return {}
        try:
            if callable(reader):
                value = await self.runtime._read_lane.run(reader, dict(params))
                source = "registered_reader"
            else:
                body = getattr(self.runtime, "body", None)
                getter = getattr(body, "get_state", None)
                if not callable(getter):
                    return {}
                value = await self.runtime._read_lane.run(getter)
                source = "body_state"
        except Exception as exc:
            self.runtime.trace.emit(
                "call_supervision_read_unknown", tool_call_id=record["call_id"],
                tool=getattr(tool, "name", "unknown"), error_type=type(exc).__name__,
            )
            return {}
        facts = dict(fact_view.raw_facts(value, {}))
        snapshots = getattr(self.runtime, "execution_snapshots", None)
        before = record.get("last_read_facts")
        if before == self._bounded(facts):
            return {}
        record["last_read_facts"] = self._bounded(facts)
        if snapshots is not None:
            snapshots.enrich(record["call_id"], facts, source=source)
        record["reads"] += 1
        record["reader_new_fact"] = True
        self.runtime.trace.emit(
            "call_supervision_read", tool_call_id=record["call_id"],
            tool=getattr(tool, "name", "unknown"), read_number=record["reads"],
            facts=self._bounded(facts),
        )
        return facts

    @staticmethod
    def _facts_for_options(execution: Mapping[str, Any]) -> Mapping[str, Any]:
        facts = execution.get("facts")
        return facts if isinstance(facts, Mapping) else {}

    @classmethod
    def _options_for(
        cls, tool: Any, record: Mapping[str, Any], supplied: Mapping[str, str] | None = None,
        execution: Mapping[str, Any] | None = None,
    ) -> dict[str, str]:
        """The concrete things the Body may do in this frame."""
        current = execution or {}
        terminal = str(current.get("state") or "") in {"succeeded", "failed", "cancelled", "unknown"}
        context = record.get("supervision_context")
        context = context if isinstance(context, Mapping) else {}
        if context.get("is_life_action") and not terminal:
            # Chosen again under its own name, the running action carries on
            # (BodyLoop._continues_running); another option switches.
            return rq.life_running_options(cls._facts_for_options(current),
                                           str(context.get("reflex_action_choice") or ""))
        reflex_choice = context.get("reflex_action_choice")
        if context.get("is_reflex_action") and not terminal and isinstance(reflex_choice, str):
            # The protective choice again, the running action one option of it.
            params = record.get('params') or {}
            return rq.protecting_options(cls._facts_for_options(current), reflex_choice,
                                         params.get('target') or params.get('target_spec'),
                                         tool=getattr(tool, 'name', record.get('tool')))
        unchanged = terminal and rq.body_unchanged_by_call(cls._facts_for_options(current))
        history = record.get("history") if isinstance(record.get("history"), list) else []
        if terminal and not unchanged and len(history) >= 2:
            # A tool that reads no start position (explore_for) never looked
            # unchanged: run again, it ended where the last attempt ended, with
            # the same things carried, again and again within seconds.
            # Two attempts ending alike are the same attempt.
            last, before = (entry.get("body") if isinstance(entry, Mapping) else None for entry in history[-2:][::-1])
            unchanged = rq.body_unchanged_by_call(last, before)
        options = rq.frame_options(
            unchanged=unchanged,
            tool=str(record.get("tool") or getattr(tool, "name", "unknown")),
            params=record.get("params") if isinstance(record.get("params"), Mapping) else {},
            intent=str(context.get("intent") or context.get("node_description") or ""),
            facts=cls._facts_for_options(current),
            running=not terminal,
            result=current.get("result") if isinstance(current.get("result"), Mapping) else None,
            next_call=str(context.get("next_call") or ""),
            tree=supplied,
            intent_of_plan=bool(context.get("intent_of_plan")),
            repeat_note=rq.ending_streak_sentence(record.get("ending_streak")) if terminal else "",
        )
        # A protective call is already the selected response to danger.  It
        # must be allowed to run or finish, never start the same protective
        # action again from its own supervision frame.
        reflex_choice = context.get("reflex_action_choice")
        if isinstance(reflex_choice, str):
            response = cls._default_action(reflex_choice, current)
            if reflex_choice != "ranged" or response is None or response[1].get("target") == record.get("params", {}).get("target"):
                options.pop(reflex_choice, None)
        if context.get("is_reflex_action") and not terminal:
            options.pop("next_step", None)
        if callable(getattr(tool, "supervision_reader", None)) and record.get("reader_new_fact"):
            options["inspect"] = "Read one new registered fact."
        return options

    @staticmethod
    def _tree_options(context: Mapping[str, Any] | None) -> Mapping[str, str] | None:
        if not isinstance(context, Mapping):
            return None
        for key in ("node_options", "tree_options", "options"):
            value = context.get(key)
            if isinstance(value, Mapping):
                return {str(option): str(description) for option, description in value.items()}
            if isinstance(value, list):
                compiled: dict[str, str] = {}
                for item in value:
                    if isinstance(item, Mapping) and item.get("id"):
                        compiled[str(item["id"])] = str(item.get("intent") or item.get("description") or "")
                if compiled:
                    return compiled
        return None

    @classmethod
    def _leave_harm(cls, facts: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
        """Walk out of this cell. Water, digging and bucket use have their own choices."""
        here = rq._point(facts.get("position", facts.get("pos")))
        return ("move_away", {"danger_pos": list(here)}) if here is not None else None

    @classmethod
    def _default_action(cls, choice: str, execution: Mapping[str, Any],
                        target: str | None = None) -> tuple[str, dict[str, Any]] | None:
        """The call a choice compiles to on these facts; target is the entity a fight was chosen against."""
        facts = cls._facts_for_options(execution)
        if choice == "shield":
            if choice not in rq.defensive_options(facts):
                return None
            threats = act_frame.reaching(*act_frame.mobs(facts))
            if not rq.direct_hits(facts) and len(threats) == 1 and threats[0].id:
                return "raise_shield", {"target": threats[0].id}
            return "raise_shield", {}
        if rq._end_bed_choice(choice):
            raw = choice.removeprefix("use_bed_").split("_")
            if len(raw) == 3:
                try:
                    pos = [int(value) for value in raw]
                except ValueError:
                    pos = None
                if pos is not None and choice in rq.end_bed_options(facts):
                    return "use_on_block", {"pos": pos, "item": None, "allow_unchanged": True}
        if choice.startswith(rq.RULE_PREFIX):
            action = rq.planned_action(rq.rule_action(choice, facts), facts)
            if action and target is not None and action[0] in {"engage_entity", "ranged_attack"}:
                bound = {**action[1], "target": target}
                if not rq.engaged_mob(("engage_entity", bound), facts):
                    return None
                return action[0], bound
            return action
        if choice in rq.STEP_OPTIONS:
            direction = choice.removeprefix("step_")
            for step in facts.get("steps") or []:
                cell = rq._cell(step.get("to")) if isinstance(step, Mapping) else None
                if cell and step.get("direction") == direction and step.get("hurts") is not True:
                    return "__reflex_step", {"pos": cell, "timeout_s": 3.0}
        if choice == "step_into_water":
            route = rq.water_route(facts)
            if route:
                # The walk's own time on foot, with as much again to spare.
                seconds = facts.get("water_to_step_into_s")
                timeout = max(3.0, 2.0 * float(seconds)) if rq._number(seconds) else 3.0
                return "__reflex_step", {"pos": route["cells"][-1], "water_route": route, "timeout_s": timeout}
        if choice == "swim_up":
            return "swim", {"goal": "surface_and_hold", "hold_s": 1}
        if choice == "dig_to_air":
            return "go_to_surface", {}
        if choice == "go_ashore":
            water = facts.get("water_mobility")
            shore = rq._cell(water.get("exit")) if isinstance(water, Mapping) else None
            if shore:
                return "swim", {"goal": "go_ashore", "pos": shore}
        if choice == "scoop_water" and rq.scoop_water_offered(facts):
            cell = rq._cell(facts.get("water_source_in_reach"))
            return "__reflex_use_item", {"item": "bucket", "look_at": [cell[0] + 0.5, cell[1] + 0.4, cell[2] + 0.5]}
        if choice == "cushion_fall" and rq.cushion_fall_offered(facts):
            return "__reflex_cushion_fall", {"item": "water_bucket", "timeout_s": 10.0}
        if choice == "put_out_fire":
            ground = rq.fire_bucket_stand(facts)
            if ground:
                return "__reflex_put_out_fire", {"stand": ground}
        if choice == "stay_put":
            # The Body holds where it is while its place harms it; its own reflexes go on.
            return "__reflex_hold", {}
        if choice == "eat":
            item = rq.meal_item(facts)
            if isinstance(item, str) and item.strip():
                return "consume_item", {"item": item.strip()}
        if choice in {"engage", "ranged"}:
            near = rq.hostiles(facts)
            chosen = next((mob for mob in near if target is not None and str(mob.get("id")) == target), None)
            if target is not None and chosen is None:
                return None  # The named opponent is gone. Only a new choice can replace it.
            # An unnamed melee uses the Agent's posture.
            target_entry = chosen or (rq.melee_target(near, facts) if choice == "engage" else rq._hurt_target(near, facts))
            target = target_entry.get("id") if target_entry else None
            if isinstance(target, str) and target:
                if choice == "engage":
                    # Decision chose to fight and is asked again whenever the Body
                    # is hurt; the tool's own low-health default would refuse that
                    # choice and leave the Body standing still. What the kill drops
                    # is kept, whoever chose the fight: the fight ends only when no
                    # hostile is left within its reach, so the pickup after it is safe.
                    return "engage_entity", {"target": target, "disengage_health": 0, "pick_up_drops": True}
                bows, arrows = rq.archery(facts)
                if bows and arrows:
                    weapon = bows[0]
                    # As far as the bow reaches. The Body no longer walks to a
                    # target out of range; it says out_of_range and the distance.
                    return "ranged_attack", {"target": target, "weapon": weapon, "max_range": MAX_BOW_RANGE}
        if act_frame.leaves_harm(choice, facts):
            return cls._leave_harm(facts)
        if choice == "move_away":
            near, known = act_frame.mobs(facts)
            target = act_frame.threat_reference(facts, act_frame.reaching(near, known)
                                                or act_frame.surveyed_shooters(facts, near))
            pos = target.get("pos") if target else None
            if isinstance(pos, (list, tuple)) and len(pos) == 3:
                if dodge := rq.arena_dodge(target, facts):
                    return "move_away", dodge
                # One run from every creature that can hurt the Body, leg by leg on
                # fresh facts, until none can within the horizon, no way gains a
                # second, or a leg gains no distance while the Body is hurt (its
                # exposure). Each leg is short; as many as the tool takes.
                return rq.planned_action(("move_away", {"danger_pos": [float(value) for value in pos],
                                                        "from_hostiles": True, "maintenance_checks": 8,
                                                        **({"threat_id": target["id"]} if target.get("id")
                                                           and target.get("recent_attacker") else {})}), facts)
        if choice == "go_home" and not rq.home_here(facts):
            # Into the portal cell itself (radius 0): standing in it carries the
            # Body to the home's dimension, as move_to radius 0 does in the live game.
            portal = rq.home_portal(facts)
            if portal:
                return "move_to", {"pos": portal, "radius": 0, "timeout_s": 60.0}
            return None
        if choice == "go_home":
            pos = rq.home_target(facts)
            # Arrival within 1 block lands inside rq.AT_PLACE_BLOCKS. With
            # radius 2 (counted on block cells) the walk ended 2.3 blocks
            # away, still "not home", and was asked and re-run every 1.5 s.
            if isinstance(pos, (list, tuple)) and len(pos) == 3:
                return "move_to", {"pos": list(pos), "radius": 1, "timeout_s": 60.0}
        if choice == "return_into":
            return "return_into", {}
        if choice == "approach_player":
            players = rq.nearby_players(facts)
            if players:
                player = players[0]
                return "move_to", {"pos": player.get("pos"), "radius": 1, "timeout_s": 60.0}
        if choice == "follow_player":
            players = rq.nearby_players(facts)
            if players and players[0].get("id"):
                return "follow_entity", {"target": players[0]["id"], "timeout_s": 60.0}
        if choice == "look_player":
            players = rq.nearby_players(facts)
            if players and isinstance(players[0].get("pos"), (list, tuple)):
                return "__reflex_look_at", {"pos": list(players[0]["pos"]), "timeout_s": 5.0}
        if choice == "seek_player":
            profile = facts.get("life_profile") or {}
            visible = {str(p.get("name")) for p in rq.nearby_players(facts)}
            for relationship in profile.get("relationships") or []:
                name = relationship.get("player") if isinstance(relationship, Mapping) else None
                if name and name not in visible:
                    return "search_for_entity", {"entity_name": name, "entity_types": ["player"],
                                                  "max_distance": 2.0, "timeout_s": 60.0}
        return None

    @staticmethod
    def _deterministic_terminal(execution: Mapping[str, Any], read: Mapping[str, Any]) -> dict[str, Any] | None:
        """Preserve the existing build_structure material evidence rule."""
        if not read.get("complete") or not read.get("remaining_cells"):
            return None
        facts = execution.get("facts") if isinstance(execution.get("facts"), Mapping) else {}
        if facts.get("builder_paused") is not True or facts.get("creative") is True:
            return None
        if facts.get("inventory_complete") is not True or facts.get("inventory_includes_selected") is not True:
            return None
        construction = facts.get("construction") if isinstance(facts.get("construction"), Mapping) else {}
        item, inventory = construction.get("material_item"), facts.get("inventory")
        if not isinstance(item, str) or not item or not isinstance(inventory, Mapping):
            return None
        if inventory.get(item, 0) != 0:
            return None
        return {"reason": "material_exhausted", "confirmed": True, "construction": read}

    @staticmethod
    def _handoff_facts(
        execution: Mapping[str, Any], *, reason: str, confirmed: bool,
        decision: str | None, plan: Mapping[str, Any] | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        facts = execution.get("facts") if isinstance(execution.get("facts"), Mapping) else {}
        evidence = {
            key: facts.get(key) for key in
            ("position", "navigation", "pathing", "processes", "builder_paused", "goal")
            if key in facts
        }
        construction = facts.get("construction")
        if isinstance(construction, Mapping):
            evidence["construction"] = {
                key: value for key, value in construction.items() if key != "material_item"
            }
        safe: dict[str, Any] = {
            "reason": reason, "confirmed": confirmed,
            "what": {
                "tool": execution.get("tool"), "phase": execution.get("phase"),
                "elapsed_s": execution.get("elapsed_s"),
                "no_progress_s": execution.get("since_progress_s"),
                "last_progress_at": execution.get("last_progress_at"),
                "progress_signal": execution.get("progress_signal"),
            },
            "body": {"position": facts.get("position")},
            "decision": {"choice": decision, "evidence": evidence},
        }
        if isinstance(plan, Mapping):
            safe["plan"] = {
                key: plan.get(key) for key in
                ("goal", "current_step", "node_description", "intent_chain")
                if plan.get(key)
            }
        if isinstance(extra, Mapping) and isinstance(extra.get("construction"), Mapping):
            construction = dict(extra["construction"])
            construction.pop("material_item", None)
            safe["construction"] = construction
        if isinstance(extra, Mapping) and isinstance(extra.get("tool_result"), Mapping):
            safe["result"] = CallSupervisor._compact_result(extra["tool_result"])
        if isinstance(extra, Mapping) and isinstance(extra.get("history"), str):
            safe["history"] = extra["history"][:900]
        return CallSupervisor._bounded(safe)

    def _effect_lost(self, record: Mapping[str, Any]) -> bool:
        """The call's effect cannot be undone and what came back cannot tell what it did (commit_next.Effect.lost)."""
        family = commit_next.FAMILIES.get(record["tool"])
        records = getattr(self.runtime, "work_records", None)
        return family is not None and records is not None and records.effect(family, (record["call_id"],)).lost()

    async def _handed_back(self, record: dict[str, Any], result: Any,
                           timeout_s: float | None) -> tuple[bool, Any, float | None]:
        """A direct call to go on (protection handed it back, or Decision chose to run it again) goes on by the one
        hand-back decision (ReflexManager.hand_back), as a program's step does: sent again, sized again, or ended
        with its result. Only a call with nothing to decide on (no absolute goal, no count, an effect that can be
        undone) is sent again as it was."""
        manager = getattr(self.runtime, "reflex_manager", None)
        hand_back = getattr(manager, "hand_back", None)
        tool, params = record["tool"], record["params"]
        if tool == "engage_entity" and params.get("sweep") is False:
            record["params"] = params = commit_next.resume_arguments(tool, params, result)
        registered = self.runtime.registry.get(tool) if hasattr(self.runtime, "registry") else None
        mode = getattr(getattr(registered, "sidecar", None), "inventory_count", None)
        counts = commit_next.counts_of(tool, params, mode, None)
        if not callable(hand_back) or (commit_next.Goal.of(tool, params) is None and not counts
                                       and tool not in commit_next.FAMILIES):
            return True, result, timeout_s
        deadline = record["started_at"] + timeout_s if timeout_s else None
        handoff = self.runtime.direct_call_handoffs.get(record["call_id"]) or {}

        def live() -> str | None:
            if getattr(self, "_dead", False):
                return "death"
            return None if self.current is record else "replaced"

        decision = await hand_back(tool, params, deadline=deadline, live=live, call_id=record["call_id"],
                                   settlement=handoff.get("settlement"), counts=counts,
                                   dispatches=(record["call_id"],), prefix="")
        if decision.kind == "redispatch":
            if decision.arguments is not None:
                record["params"] = dict(decision.arguments)
            return True, result, decision.remaining or timeout_s
        if decision.kind == "none":
            return False, result, timeout_s
        from minebot.app.reflex_tools import _handback_result
        return False, _handback_result(decision), timeout_s

    async def run(
        self, tool: Any, callback: Any, args: tuple[Any, ...], *, call_id: str,
        timeout_s: float | None, supervision_context: Mapping[str, Any] | None = None,
        readmit: Callable[[], Awaitable[None]] | None = None, claim_id: str | None = None,
    ) -> Any:
        loop = asyncio.get_running_loop()
        wake = asyncio.Event()
        record: dict[str, Any] = {
            # The claim the call holds the Body under: what its result frame's own steps run under.
            "call_id": call_id, "claim_id": claim_id, "action_id": None, "cancel_requested": False,
            "settling": False, "reads": 0, "questions": 0, "unknown_answers": 0,
            "supervision_context": dict(supervision_context or {}),
            "tool": getattr(tool, "name", "unknown"),
            "params": dict(args[1]) if len(args) > 1 and isinstance(args[1], Mapping) else {},
            "started_at": time.monotonic(),
            "timeout_s": timeout_s,
            "initial_reader_done": False,
            "reader_new_fact": False,
            "history": copy.deepcopy((supervision_context or {}).get("history", [])),
            "history_total": (len((supervision_context or {}).get("history", []))
                              + int((supervision_context or {}).get("history_earlier") or 0)),
        }
        # A hand-off an earlier call stored under the same id is not this
        # call's: read back, it would end this call as a hand-back with no
        # Decision question.
        handoffs = getattr(self.runtime, "direct_call_handoffs", None)
        if isinstance(handoffs, dict):
            handoffs.pop(call_id, None)
        # The Body as the call starts: what its result says happened to the Body is measured from here.
        record["body_at_start"] = dict(getattr(self, "_latest_facts", None) or {})

        def receive(payload: Mapping[str, Any]) -> None:
            if self.current is record and payload.get("call_id") == call_id:
                if step := payload.get("composition_step"):
                    record["supervision_context"]["composition_step"] = step
                    if step["ok"]:
                        record.pop("reviewed_obstacle", None)
                        return
                else:
                    record["action_id"] = payload.get("action_id")
                wake.set()

        telemetry = getattr(self.runtime, "panel_telemetry", None)
        snapshots = getattr(self.runtime, "execution_snapshots", None)
        handoffs = getattr(self.runtime, "body_handoffs", None)

        def notify(payload: Mapping[str, Any]) -> None:
            if "composition_step" in payload:
                # A receipt changes the basis for review. It is not native
                # movement, progress, or a new action id.
                loop.call_soon_threadsafe(receive, {"call_id": call_id, **payload})
                return
            if snapshots is not None:
                snapshots.observe(call_id, payload)
            # The same native progress the unsupervised path gives the handoff ledger: without it a
            # takeover's first effect was never seen on a supervised call.
            if handoffs is not None:
                handoffs.observe_progress(operation_id=call_id, payload=payload)
            observe = getattr(self, "observe_native_action_progress", None)
            if callable(observe):
                observe(call_id, payload)
            if telemetry is not None:
                telemetry.observe(call_id, payload)
            loop.call_soon_threadsafe(receive, {**dict(payload), "call_id": call_id})

        def invoke() -> Any:
            if snapshots is not None:
                snapshots.running(call_id)
            with tool_observation_scope(call_id, notify):
                result = callback(*args)
                self.observe_call_result(record["tool"], record["params"], result)
                return result

        params = args[1] if len(args) > 1 and isinstance(args[1], Mapping) else {}
        monitor: asyncio.Task[Any] | None = None
        worker: asyncio.Task[Any] | None = None
        direct = (getattr(self.runtime, "reflex_manager", None) is not None
                  and not bool(record["supervision_context"].get("is_plan"))
                  and not bool(record["supervision_context"].get("is_reflex_action")))
        self._begin_supervision(record)
        try:
            while True:
                record["run_started_at"] = time.monotonic()
                worker = asyncio.create_task(self.runtime.execution_lane.run(invoke, timeout_s=timeout_s))
                record["worker"] = worker
                # Give very short calls a small completion race window. This
                # is scheduling protection, not a supervision gate: calls
                # that remain live are always handed to BodyLoop._monitor.
                grace = FAST_COMPLETION_GRACE_S
                if grace:
                    done, _ = await asyncio.wait({worker}, timeout=grace)
                    if not done:
                        monitor = await self._register_monitor(record, tool, params, wake, worker)
                        record["monitor_task"] = monitor
                else:
                    monitor = await self._register_monitor(record, tool, params, wake, worker)
                    record["monitor_task"] = monitor
                try:
                    result = await worker
                except asyncio.CancelledError as stopped:
                    task = asyncio.current_task()
                    if not record["cancel_requested"] or (task is not None and task.cancelling() > 0):
                        raise
                    # Our own stop reached the tool as a cancellation. That
                    # ends this call, not its caller: the stop still has to
                    # settle and be handed on like any other stopped call,
                    # with what the work had done when its record rode the stop.
                    done = getattr(stopped.__cause__, "facts", None)
                    result = {"success": False, "reason": "stopped_by_decision",
                              "canRetry": True, "metrics": dict(done) if isinstance(done, dict) else {}}
                    self.observe_call_result(record["tool"], record["params"], result)
                record["result"] = result
                if monitor is not None:
                    await monitor
                    monitor = None
                elif record.get("monitor_registered"):
                    await self._wait_monitor(record)
                await self._tell_body_during(record, result)
                # A direct call: when it ends, Decision chooses between running
                # it again, calling it done, and the Agent. A program's step is
                # judged by its program's own code instead.
                again = False
                if direct and record.pop("resume_original", False):
                    again, result, timeout_s = await self._handed_back(record, result, timeout_s)
                elif direct and not record["cancel_requested"]:
                    again = await self._decide_result(record, tool, params, result) == "repeat"
                    if again and self._effect_lost(record):
                        # A result frame lost on the way: an effect that cannot be undone is not run again blind.
                        again, result, timeout_s = await self._handed_back(record, result, timeout_s)
                if not again:
                    break
                if len(args) > 1 and isinstance(args[1], Mapping) and dict(args[1]) != record["params"]:
                    # Sized again by the hand-back (what its receipts leave): the call goes on with that count.
                    args = (args[0], dict(record["params"]), *args[2:])
                    params = args[1]
                # The unified stop released the old Body claim. A resumed
                # direct call must re-enter the same admission boundary before
                # the callback can write; it cannot reuse the old generation.
                if readmit is not None:
                    await readmit()
                record["cancel_requested"] = record["settling"] = False
                record.pop("result", None)
                record["initial_reader_done"] = record["reader_new_fact"] = False
                record.pop("decision", None)
                self.runtime.direct_call_handoffs.pop(call_id, None)
                if snapshots is not None:
                    snapshots.begin(call_id, record["tool"], record["params"])
                wake.clear()
            handoff = self.runtime.direct_call_handoffs.pop(call_id, None)
            payload = result if isinstance(result, dict) else getattr(result, "result", None)
            if handoff is not None and isinstance(payload, dict):
                if not isinstance(payload.get("metrics"), dict):
                    payload["metrics"] = {}
                payload["metrics"]["direct_call_handoff"] = handoff
                if direct:
                    self._shown_is_success(payload, handoff)
            metrics = payload.get("metrics") if isinstance(payload, dict) else None
            if isinstance(metrics, dict) and metrics.get("control_unknown"):
                self.runtime.body_control.mark_unknown()
            return result
        finally:
            try:
                if monitor is not None:
                    monitor.cancel()
                    await asyncio.gather(monitor, return_exceptions=True)
                if worker is not None and not worker.done():
                    # Cancelled inside the completion grace, before any monitor:
                    # the writer must not run on with nobody judging it.
                    worker.cancel()
                    await asyncio.gather(worker, return_exceptions=True)
                decision_task = record.get("decision_task")
                if isinstance(decision_task, asyncio.Task) and not decision_task.done():
                    decision_task.cancel()
                    await asyncio.gather(decision_task, return_exceptions=True)
                self.runtime.trace.emit(
                    "call_supervision_finished", tool_call_id=call_id,
                    tool=getattr(tool, "name", "unknown"),
                    body_mutating=bool(getattr(getattr(tool, "sidecar", None), "can_mutate_body", False)),
                    reads=record["reads"],
                    questions=record["questions"], unknown_answers=record.get("unknown_answers", 0),
                    elapsed_s=round(time.monotonic() - record["started_at"], 3),
                    requests_per_min=round(
                        record["questions"] / max(time.monotonic() - record["started_at"], 0.001) * 60.0, 3,
                    ),
                )
            finally:
                self._end_supervision(record)



# Compatibility name for slice-1 callers.
DirectBuildSupervisor = CallSupervisor

__all__ = [
    "CallSupervisor", "DirectBuildSupervisor", "MAX_SUPERVISION_READS",
]
