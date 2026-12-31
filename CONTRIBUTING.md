# Contributing to MineBot

A reproducible failure is a useful contribution on its own. We also welcome
gameplay skills, behavioral tests, client improvements, platform fixes and
clearer setup instructions. See [Support](SUPPORT.md) for platform coverage.

## Start with a case

Use the [issue forms](.github/ISSUE_TEMPLATE/) to describe a bug, a failure
in a world or a design proposal. For changes to tactical authority, memory,
transport, multiplayer access or world permissions, explain the intended
behavior before starting a large implementation.

For a gameplay failure, give the smallest setup someone else can run. Include
the version, starting state, goal, observed actions, expected result and
actual world or inventory state. Mention any operator intervention. A seed,
short fixture and sanitized trace excerpt are usually enough.

Keep credentials, account files, private builds, player information and
unredacted sessions out of public issues and pull requests.

## Set up a development checkout

From the repository root, use Python 3.13 on Linux or WSL2.

```bash
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test]'
python -m pytest -q
```

These checks run without a game, JDK or model account. For a live client,
follow [Play locally](README.md#play-locally). The [testing guide](TESTING.md)
covers focused regressions and real-world checks.

## Find the right layer

| Work | Start here |
|---|---|
| Goals, plans, memory and tools | [Runtime](minebot/app/) and [Agent context](minebot/brain/) |
| Tactical decisions and action handoffs | [Decision client](minebot/app/decision_client.py) and [Body loop](minebot/app/body_loop.py) |
| Movement, building, inventory and combat | [Body](minebot/body/), [game adapter](minebot/game/) and [Fabric client](minecraft/client/body/) |
| Observation and control | [Panel](minebot/panel/), [launcher](minebot/shell/) and [camera](minebot/camera/) |
| Play knowledge and regression cases | [Skills](minebot/skills/catalog/) and [tests](tests/) |

The Agent owns the goal and strategy. Decision chooses tactics and handoffs.
The Body executes actions and reports what changed. Keep game-specific
transport behind the Body boundary and imports from `minebot/game/` out of
`minebot/brain/`.

For example, a route can become unsafe while the bot is retreating. Recheck
the route against current terrain and report blocked execution. Leave the
choice of whether to keep retreating or fight to Decision. This lets other
goals and encounters use the same movement capability.

## Submit a change

Use the [pull request template](.github/pull_request_template.md). Keep the
diff focused and separate unrelated cleanup. For a bug, exercise the failing
behavior and a nearby case that should still work. Verify physical outcomes
with observable changes in the world, inventory or server events.

Report the exact commands and results. Distinguish offline checks, directed
Body tasks and a live Agent run. Say what you could not verify and which
failures remain. Leave generated media, builds, logs, caches and local worlds
out of the change.
