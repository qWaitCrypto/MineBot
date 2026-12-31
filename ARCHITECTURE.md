# How MineBot plays

A player asks for a shield. MineBot starts mining iron, encounters a hostile
mob, retreats and finds iron somewhere else. The player’s goal stays the same.
The plan, the tactical choice and the path can all change independently.

This guide follows that example through the code. For installation and a
first session, start with the [README](README.md).

## From a request to movement

1. **Agent** interprets the request and keeps track of the player's constraints.
   [AgentSession](minebot/app/session.py) coordinates turns and incoming
   messages. The [context compiler](minebot/brain/context_compiler.py) selects
   observations and prior work for the next turn. The Agent can revise a plan
   it wrote earlier.
2. **Work** can take the form of a program submitted with
   `run_body_program` or a project maintained through `update_life_project`.
   A program can read the inventory, branch and execute several steps. A
   project can make work eligible again when conditions change. See the
   [tool definitions](minebot/app/reflex_tools.py) and
   [program execution](minebot/brain/composition.py).
3. **Decision** selects among the available actions as the situation changes.
   [Question construction](minebot/app/reflex_question.py) supplies the facts
   and options. The [Body loop](minebot/app/body_loop.py) checks the returned
   choice against newer observations before acting. A changed position can
   invalidate a retreat route while the intent to retreat still holds.
4. **Body** carries out the chosen action. The
   [client adapter](minebot/game/real_client_body.py) communicates with the
   Fabric client through [IPC](minebot/game/real_client_ipc.py).
   [MineBotClientBody](minecraft/client/body/src/main/java/dev/minebot/client/body/MineBotClientBody.java)
   operates the character in game ticks. Results flow back to the session.

The Agent can plan while the Body is moving. A new request may queue behind
existing work. Replacing a program leaves its physical effects in the world,
including blocks already mined and items already consumed.

## When control changes hands

The [admission rules](minebot/app/body_control.py) govern access to one
physical character. A claim has a generation so a late result can be associated
with the work that produced it. The [encounter controller](minebot/app/body_encounter.py)
keeps track of the current encounter and when another decision is needed.

If a retreat appears to start late, follow one `handoff_id` through the
[handoff ledger](minebot/app/body_handoff.py). Each event answers a different
question.

| Trace event | What to check |
| --- | --- |
| `body_handoff_release` | Which claim gave up control, and why? |
| `body_handoff_stop` | Did the native action confirm it stopped? Check `stop_confirmed`. |
| `body_handoff_takeover` | Which claim was admitted next? The previous claim can resume. |
| `body_handoff_first_effect` | What physical change was observed, and when? |

A missing event leaves that interval unmeasured. This distinction matters when
comparing model latency with time spent waiting for the client.

## What the world can confirm

An accepted program may still be waiting to run. A finished program can return
`ran_unproven` when its intended effect has not been established. For example,
breaking iron ore and collecting the drop require different observations.
Check the [work record](minebot/app/work_record.py) and the
[progress evidence](minebot/contract/progress.py) before treating an action as
a success.

The [task workspace](minebot/app/tasks.py) stores checkpoints. The
[session](minebot/app/real_server_session.py) also supports narrow checks for
recognized inventory targets. The Agent judges open-ended requests such as
finding a good place to build. A tool receipt alone cannot settle that judgment.

## Where to make a change

| Question | Implementation | Starting test |
| --- | --- | --- |
| Which ground has already been searched? | [Exploration tools](minebot/app/spatial_exploration.py) and [frontier search](minecraft/client/body/src/main/java/dev/minebot/client/body/FrontierSearch.java) | [Search coverage](tests/unit/test_spatial_exploration.py) |
| Can travel turn the camera without spoiling block aim? | [Attention mixin](minecraft/client/body/src/main/java/dev/minebot/client/body/mixin/AttentionMixin.java) | [Client checks](minecraft/client/body/README.md) |
| When can an encounter interrupt work? | [Body loop](minebot/app/body_loop.py) and [encounter controller](minebot/app/body_encounter.py) | [Encounter tests](tests/unit/test_body_encounter.py) |
| How do we observe a handoff? | [Handoff ledger](minebot/app/body_handoff.py) | [Integration tests](tests/unit/test_body_handoff_integration.py) |
| Who decides the goal is complete? | [Session outcome](minebot/app/real_server_session.py) | [Completion tests](tests/unit/test_interactive_goal_completion_authority.py) |

For a behavior change, check the affected layer first, then verify the result
in a disposable world. [Testing](TESTING.md) describes what each check covers.
