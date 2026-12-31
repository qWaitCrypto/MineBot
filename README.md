# MineBot

**Give MineBot a goal in plain language. It plans and plays in a real Minecraft Java client.**

[简体中文](README.zh-CN.md) · [Quick start](#offline-quick-start) · [First game](#play-locally) · [Configuration](CONFIGURATION.md) · [Architecture](ARCHITECTURE.md)

Developer preview · Minecraft Java **26.1.2** · Linux or WSL2 · [MIT](LICENSE)

![MineBot setting out from a forest workshop toward the End](assets/readme/hero.webp)

<!-- Gameplay video links: YouTube | Bilibili -->

**MineBot has defeated the Ender Dragon on Normal difficulty.** In survival
play, it has gathered resources from an empty inventory, built a Nether
portal, fought blazes in a fortress, and tracked down a stronghold.

- **Client-side play.** A Fabric mod controls the character. The server needs no MineBot mod or operator privileges for the bot.
- **Asynchronous control.** The Agent can plan the next job while the character moves and reacts to danger.
- **Open-ended goals.** You can change the goal mid-task. The Agent chooses the route and judges open-ended results. There’s no scripted path to the dragon.

## How it plays

Ask for a shield. The Agent can plan a trip for iron while the Body is
still gathering wood. If a skeleton interrupts the trip, Decision can
choose to retreat. The next plan can use a different cave and keep the
same goal.

![MineBot Agent Harness. The Agent plans work while Decision responds to events. Both share one Body and receive feedback from Minecraft.](assets/readme/agent-harness.png)

The solid arrows show who controls the character. The cyan arrows carry
observations and action results back to Decision and the Agent.

| Layer | When it acts | What it does |
| --- | --- | --- |
| [Agent](minebot/app/session.py) | Each planning turn | Writes programs, sets priorities, and revises the plan. |
| [Decision](minebot/app/decision_client.py) | When the situation changes | Chooses whether to continue, interrupt, fight, or retreat. |
| [Body](minecraft/client/body/) | Each game tick | Moves, aims, uses items, and reports what happened. |

## Two ways to play

Start with a language model that supports tool calls. You can run your
first task without setting up a Decision server.

| Model setup | What to try |
| --- | --- |
| Agent only | Gather wood, build a shelter, or explore together. Local reactions to danger are limited. |
| Agent + [Decision service](CONFIGURATION.md#decision-service) | Try combat and expeditions where a tactical model can interrupt work and hand control back. |

The repository includes the Agent runtime, Fabric mod, and Decision client.
You supply the Agent model. The optional Decision server and its weights
are separate.

## Offline quick start

Use Git and Python 3.13 on Linux or WSL2. These commands install the
launcher and check the checkout without starting Minecraft or calling a model.

```bash
git clone https://github.com/qWaitCrypto/MineBot.git
cd MineBot
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test]'
minebot --help
python -m pytest -q
```

The help screen should list `init`, `doctor` and `attach`. The default
[regression suite](TESTING.md) should pass. Run the remaining commands
from this checkout with the virtual environment active.

## Play locally

### 1. Prepare a world and build the client

Use a fresh **26.1.2** test world. MineBot can break blocks, empty
containers and change the world permanently. The server needs no MineBot
mod. Follow [Local server setup](CONFIGURATION.md#local-server) for a
private test server or [use an existing server](CONFIGURATION.md#server-profiles).

The client needs JDK 25, Bash, `ss` and a graphical display. WSLg works
on supported Windows hosts. The first build downloads dependencies and
builds the patched Baritone client.

```bash
java -version
(cd minecraft && ./gradlew :client:body:build)
```

### 2. Connect the Agent

```bash
minebot init
```

Open the file it prints, normally `~/.config/minebot/runtime.env`.
For a Chat Completions provider, fill in `MINEBOT_LLM_MODEL` and
`MINEBOT_LLM_API_KEY`. For a custom endpoint, also set
`MINEBOT_LLM_BASE_URL`. Edit the existing lines. Running `init` again
preserves your settings.

The template uses the offline name `MineBot` on `127.0.0.1:25565`.
[Other providers, login and server options](CONFIGURATION.md) are optional.
Model calls can incur charges and send game observations to your providers.

### 3. Check the connection and give it a task

With the server running, check the selected model, account, address and
reported game version.

```bash
minebot doctor
```

A message that no client is listening yet is normal. The launcher starts
one on the next command. The check does not send a model request.

```bash
minebot "Gather three logs and tell me what you found."
```

Watch the client join the world and check the inventory for three logs.
The session stays open for your next request. If a step fails, start with
[the matching troubleshooting entry](SUPPORT.md#troubleshooting).

Press `:` in the panel to try another goal in the same world.

- “Build a covered bench by the village well. Keep the path clear.”
- “Come mining with me. I’ll dig the tunnel, you light it up.”
- “Defeat the Ender Dragon.”

## Watch and steer

![MineBot panel with the current task, actions and game state](assets/readme/panel-overview.webp)

The panel uses Chinese labels. You can set the Agent's reply language.
These keys apply to an interactive terminal session.

| Key | Action |
| --- | --- |
| `:` | Send a message or change the goal |
| `Tab` / `Enter` | Change pages or inspect an event |
| `?` | Show controls |
| `p` / `!!` | Pause the Agent or cancel an action |
| `Ctrl+D` | Detach and keep playing in the background |
| `q` twice | Stop the Agent and close the client it started |

Use `minebot attach` to return. See [sessions and logs](CONFIGURATION.md#sessions-and-logs)
for multiple sessions, foreground mode and replay.

## Documentation and development

- [Configuration](CONFIGURATION.md) covers models, accounts, and servers.
- [Architecture](ARCHITECTURE.md) follows one request from the Agent to the game.
- [Testing](TESTING.md) covers offline checks, client tests and live verification.
- [Contributing](CONTRIBUTING.md) explains how to share a fix or a reproducible game situation.
- [Support](SUPPORT.md) lists platform coverage and troubleshooting steps.

MineBot's own code is available under the [MIT License](LICENSE).
See [third-party components](THIRD_PARTY.md) for Baritone and other dependencies.
MineBot is an independent project unaffiliated with Mojang Studios or Microsoft.
