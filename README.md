# MineBot

**Give a Minecraft survival player a goal in plain language and watch it figure out how to get there.**

[简体中文](README.zh-CN.md) · [First game](#play-locally) · [Configuration](CONFIGURATION.md) · [Architecture](ARCHITECTURE.md) · [Contributing](CONTRIBUTING.md)

![MineBot setting out from a forest workshop toward the End](assets/readme/hero.webp)

MineBot plays through a real Minecraft Java Edition client. It can collect
resources, craft equipment, build portals, explore and fight. You can talk
to it while it works, change the goal or leave it to choose the next step.

**Developer preview** · Minecraft Java **26.1.2** · Linux or WSL2 · MIT

MineBot has defeated the Ender Dragon on Normal difficulty. Outcomes vary
with terrain, model choices and the time it takes to get a decision.

## How it plays

Ask for a shield. The Agent can plan a trip for iron while the Body is
still gathering wood. If a skeleton interrupts the trip, Decision can
choose to retreat. The next plan can use a different cave and keep the
same goal.

![MineBot Agent Harness. The Agent plans work while Decision responds to events. Both share one Body and receive feedback from Minecraft.](assets/readme/agent-harness.png)

The solid arrows show how the [Agent’s programs](minebot/app/session.py)
and [Decision’s tactical choices](minebot/app/decision_client.py) share
control of the [Body](minecraft/client/body/). The dashed arrows show how
observations from the game inform the next tactical choice and the next plan.

This repository includes the Agent runtime, the Decision client and the
Fabric mod. **Bring a tool-capable language model for the Agent.** The
low-latency Decision service and its weights are separate. Without that
service, the runtime has limited local fallbacks. For model-driven combat
and handoffs, [connect a Decision service](CONFIGURATION.md#decision-service).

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

## Development

- [Architecture](ARCHITECTURE.md) follows one request from the Agent to the game.
- [Testing](TESTING.md) covers offline checks, client tests and live verification.
- [Contributing](CONTRIBUTING.md) explains how to share a fix or a reproducible game situation.
- [Support](SUPPORT.md) lists platform coverage and troubleshooting steps.

MineBot's own code is available under the [MIT License](LICENSE).
See [third-party components](THIRD_PARTY.md) for Baritone and other dependencies.
MineBot is an independent project unaffiliated with Mojang Studios or Microsoft.
