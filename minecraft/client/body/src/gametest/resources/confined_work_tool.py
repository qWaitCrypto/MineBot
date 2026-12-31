"""Run production Body tools against the GameTest client and print their results.

The GameTest builds the place and then hands the client's IPC to this
process: the same registry the live session builds, the same tool callable,
no Agent and no Decision. One tool: one line on stdout carries the
ToolResult. --plan: a JSON list of steps run one after another in this one
process, as a work sequence runs them, each printed on its own line with the
seconds the tool took; a step with "lava_from" first reads that box with
read_area and aims at the lava source in it nearest the box's first corner.
The run stops at the first step that fails.
"""

import json
import sys
import time

from minebot.app.ownership_ledger import OwnershipLedger
from minebot.app.phase1_runtime import Phase1RuntimeConfig, _recipe_lookup, build_phase1_registry
from minebot.brain.composition import CompositionContext, collect_resource_tool, ensure_tool_for_tool
from minebot.brain.lifecycle import LifecycleState
from minebot.brain.modes import ModeRuntime
from minebot.brain.progress import ProgressAuthority
from minebot.brain.registry import WeldContext
from minebot.game.own_blocks import OwnBlocks
from minebot.game.real_client_body import RealClientBody
from minebot.game.real_client_ipc import RealClientIpc


def run(registry, tool, params):
    started = time.monotonic()
    result = registry.get(tool).callable(params)
    return {**result.to_payload(), "tool_elapsed_s": round(time.monotonic() - started, 3)}


def lava_source(registry, body, box):
    read = run(registry, "read_area", {"start": box[0], "end": box[1]})
    sources = [cell for cell in (read.get("metrics") or {}).get("blocks") or ()
               if cell.get("type") == "minecraft:lava" and (cell.get("properties") or {}).get("level") == "0"]
    here = body.get_state().pos
    sources.sort(key=lambda cell: sum((cell[axis] + 0.5 - here[index]) ** 2 for index, axis in enumerate("xyz")))
    return read, ([sources[0]["x"], sources[0]["y"], sources[0]["z"]] if sources else None)


def life_store(changes):
    """A life record of the test's own, holding the Agent's profile changes (a home and its storage)."""
    import tempfile
    from pathlib import Path

    from minebot.app.life_profile import LifeStore
    from minebot.app.runtime_records import RuntimeScope

    store = LifeStore(Path(tempfile.mkdtemp()), RuntimeScope("gametest", "gametest", "BodyTestBot"))
    store.update(changes, expected_revision=store.read()["revision"], reason="the GameTest's place")
    return store


port, tool, params = int(sys.argv[1]), sys.argv[2], json.loads(sys.argv[3])
life = json.loads(sys.argv[4]) if len(sys.argv) > 4 else None
ipc = RealClientIpc(port=port, timeout_s=30)
try:
    body = RealClientBody("BodyTestBot", ipc)
    # The Body's own blocks, kept from each step's placements as the live session keeps them (OwnershipLedger).
    own_blocks = OwnBlocks(bot_name="BodyTestBot")
    ledger = OwnershipLedger(own_blocks)
    config = Phase1RuntimeConfig(body_provider="real_client", life_store=life_store(life) if life else None,
                                 own_blocks=own_blocks)
    registry = build_phase1_registry(body, config)
    if tool in ("ensure_tool_for", "collect_resource"):
        # The composition stage the live session puts over the Body tools.
        context = CompositionContext(
            registry=registry,
            weld_context=WeldContext(body=body, authority=ProgressAuthority(), goal_text=tool),
            runtime_profile=ModeRuntime().profile_for(LifecycleState.ACTIVE),
            budget=config.budget,
            recipe_lookup=_recipe_lookup(body),
        )
        registry.register(ensure_tool_for_tool(context, _recipe_lookup(body)) if tool == "ensure_tool_for"
                          else collect_resource_tool(context))
    if tool != "--plan":
        print("CONFINED_WORK_RESULT " + json.dumps(run(registry, tool, params), default=str), flush=True)
    else:
        done = 0
        for step in params:
            if step.get("sleep_s"):
                time.sleep(step["sleep_s"])
                continue
            arguments = dict(step["params"])
            if step.get("lava_from"):
                read, source = lava_source(registry, body, step["lava_from"])
                print("CONFINED_WORK_STEP " + json.dumps({"label": "read pool", "group": step["group"], "tool": "read_area",
                                                          "result": read}, default=str), flush=True)
                arguments["pos"] = source
            result = run(registry, step["tool"], arguments)
            ledger.applied(ledger.edits_from(result))
            print("CONFINED_WORK_STEP " + json.dumps({"label": step["label"], "group": step["group"], "tool": step["tool"],
                                                      "result": result}, default=str), flush=True)
            if not result.get("success"):
                if result.get("reason") == "use_no_stand_point":
                    from minebot.body.reach import ReachIntent, block_reach_domain
                    for offset in (0, -1, 1, 2):
                        domain = block_reach_domain(body, ReachIntent(
                            target=tuple(arguments["pos"]), interaction_radius=3.5, vertical_offsets=(offset,),
                            terminal_predicate="interaction_range"))
                        print("CAST_STANDS " + json.dumps({"offset": offset, "candidates": getattr(domain, "candidates", None),
                                                           "rejected": getattr(domain, "rejected", None)}, default=str), flush=True)
                break
            done += 1
        print("CONFINED_WORK_RESULT " + json.dumps({"success": done == sum(1 for step in params if not step.get("sleep_s")),
                                                    "reason": "plan_done", "steps_done": done}), flush=True)
finally:
    ipc.close()