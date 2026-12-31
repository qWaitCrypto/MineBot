# Configuring MineBot

[Quick start](README.md#play-locally) · [Server profiles](#server-profiles) · [Agent provider](#agent-provider) · [Decision service](#decision-service) · [Sessions](#sessions-and-logs)

There are three separate connections. The Fabric client joins a Minecraft
server. The Agent sends observations to a language model. Decision sends
short tactical questions to a separate service. Minecraft account login
and model authentication use different credentials.

## Local server

Use a clean directory outside the repository and a Minecraft Java Edition
26.1.2 server JAR that you supply. With JDK 25 selected, run the following
from that directory, using the actual name of your server file.

```bash
java -jar server.jar nogui
```

Follow the server's own setup instructions. Review its license before
accepting it. Stop the server before editing `server.properties`. For the
local example, set these keys once each.

```properties
server-ip=127.0.0.1
server-port=25565
online-mode=false
enable-rcon=false
```

Use this offline-name configuration only for an isolated loopback test world.
Keep authentication on for shared servers. Start the server again with the
same command. Leave it running and open a second terminal in the MineBot
checkout. Run `source .venv/bin/activate` there. The normal client never
needs server operator privileges or RCON.

| Connection | Default in the example | What uses it |
| --- | --- | --- |
| Game | `127.0.0.1:25565` | The Minecraft client and server status check |
| Client IPC | `127.0.0.1:8768` | Python and the local Fabric client |
| Decision | `127.0.0.1:10004` | A separately supplied tactical service |

## Server profiles

For the local example, `minebot init` already selects `MineBot` and the
server above. To select another server for one session, use the same
arguments for the check and the launch.

```bash
minebot doctor --server 127.0.0.1:25565 --bot MineBot
minebot --server 127.0.0.1:25565 --bot MineBot "Gather three logs."
```

On a server that requires authenticated players, use an approved Minecraft
application ID with `minebot login --client-id YOUR_CLIENT_ID`. Follow
the instructions and use the name reported by `minebot accounts` as
`--bot` or `--account`. Use `minebot logout NAME` to remove the account.
Only use servers where you have permission to run a bot.

To save an address and account, choose a profile name. Adding a profile
again replaces its settings. The following example makes `local` the default.

```bash
minebot servers add local 127.0.0.1:25565 --account MineBot --default
minebot servers
minebot doctor --profile local
minebot --profile local "Gather three logs."
```

Command-line address and bot options take precedence over a selected
or default server profile. Profile values take precedence over the
runtime settings. The profile list lives in `~/.config/minebot/servers.toml`
under the default configuration directory.

## Agent provider

Run `minebot init` for the Fabric client. It creates a private
`runtime.env` using `$XDG_CONFIG_HOME/minebot` or `~/.config/minebot`.
Existing files are left intact. The older `minebot-local --init` command
is for a different test harness. If your file selects
`MINEBOT_BODY_PROVIDER=java`, create a separate client profile.

```bash
minebot init --env-file ~/.config/minebot/client.env
```

Edit the printed file, then pass the same `--env-file` to both
`minebot doctor` and `minebot`. You can also set `MINEBOT_RUNTIME_ENV`
to its path. An explicit file wins over that variable. Values already
exported by your shell override keys in the file. Use one assignment per
key and quote values containing spaces. Keep credentials outside the checkout.

### API key

For the default Chat Completions client, edit these lines in the
generated file. Replace each example value. Leave the URL commented
out when using the provider's default endpoint.

```dotenv
MINEBOT_LLM_KIND=openai_chat
MINEBOT_LLM_MODEL=your-tool-capable-model
MINEBOT_LLM_API_KEY=your-private-key
# MINEBOT_LLM_BASE_URL=https://your-provider.example/v1
MINEBOT_AGENT_LANGUAGE=English
```

| Provider interface | `MINEBOT_LLM_KIND` | Configuration |
| --- | --- | --- |
| Chat Completions | `openai_chat` | API key and model, plus the URL for a compatible endpoint |
| Responses | `openai_responses` | API key and model supporting Responses tools |
| Anthropic Messages | `anthropic_messages` | Model and `ANTHROPIC_API_KEY` or `MINEBOT_LLM_API_KEY` |
| LiteLLM | `litellm` | Install `python -m pip install -e '.[litellm]'` and configure the provider |

For a model with reasoning levels, the Agent defaults to `medium` for
deep requests and `low` for short ones. To use a fixed level, set both
`MINEBOT_AGENT_EFFORT_DEEP` and `MINEBOT_AGENT_EFFORT_SHORT` to the
same supported value.

### ChatGPT login

Run `minebot-auth login` and follow the prompts. Set
`MINEBOT_LLM_AUTH=chatgpt`, `MINEBOT_LLM_KIND=openai_responses` and
`MINEBOT_LLM_MODEL` to a model available to the account. Remove custom
`MINEBOT_LLM_BASE_URL` and `OPENAI_BASE_URL` settings from both the
shell and the file. The runtime selects the corresponding transport
automatically. Keep login links and credentials private.

## Decision service

The default Decision endpoint is `http://127.0.0.1:10004/v1/systemone`.
The repository includes the client and [replay tools](tools/decision_replay/).
Supply your own compatible low-latency service via `MINEBOT_DECISION_URL`.
The service and its model weights are separate from this repository.
The [client](minebot/app/decision_client.py) sends an HTTP POST with
`state` and `questions`. A minimal request looks like this.

```json
{
  "state": {"health": 20, "food": 20},
  "questions": {
    "q": {
      "type": "choice",
      "instructions": "Choose an action.",
      "criteria": {"stay": "Stay here.", "go_home": "Walk home."}
    }
  }
}
```

Return HTTP 200 with a JSON object. Match each question name and use a
key from that question's `criteria` as its `choice`. For the request above,
one valid reply is

```json
{"answers": {"q": {"choice": "stay"}}}
```

Question names and choices vary by frame. A question with one option is
settled locally. See the [offline client tests](tests/unit/test_decision_client.py)
for multi-question replies, probabilities and timeouts.

If the service requires a model name or bearer token, set
`MINEBOT_DECISION_MODEL` or `MINEBOT_DECISION_API_KEY_FILE` respectively.
The latter takes a **file path**. If the service is unavailable, the runtime
can fall back to local behavior but loses model-driven tactical decisions.
Check the Reflex page when evaluating combat or emergency responses.

## Sessions and logs

`minebot` normally starts a supervised session in an interactive terminal.
Use `minebot --foreground` if closing the panel should stop the bot.
`minebot --plain` accepts lines from standard input. For the supervised
panel, use `Ctrl+D` to detach, then `minebot attach --list` and
`minebot attach` to return. Press `q` twice to stop or choose `k` at the
quit prompt to keep the client running.

![Inspecting a task and its actions in the panel](assets/readme/panel-actions.webp)

Sessions write logs under `logs/sessions/`. To view a trace, replace
`SESSION` with its actual directory name.

```bash
minebot-panel --replay logs/sessions/SESSION
```

Memory persists in `var/minebot/agent-state.sqlite3` by default, with a
separate conversation database alongside it. For a new world or a
separate bot, set `MINEBOT_AGENT_STATE_DB` to a new path. Treat the
databases and logs as private.

The launcher runs [open-client.sh](tools/open-client.sh) by default.
`MINEBOT_CLIENT_LAUNCH` selects a custom launch command. See the
[Fabric guide](minecraft/client/body/README.md) for manual startup.
