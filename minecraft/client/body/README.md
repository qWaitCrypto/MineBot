# MineBot Fabric client

The [MineBot launcher](../../../README.md#play-locally) starts this client
by default. The Python Body adapter sends actions over local IPC. The
client executes them in Minecraft Java Edition 26.1.2 and reports the
observed results. Actions can change the world and inventory permanently.

[build.gradle](build.gradle) pins Minecraft, Fabric and the patched Baritone
build. The first build needs Git, Python 3, JDK 25 and network access.
[build_baritone.py](../../../tools/build_baritone.py) checks out the pinned
Baritone revision and applies the [local patch](baritone-patches/).

To run the JVM unit tests without starting a game or a model session,
run this from the repository root.

```bash
(cd minecraft && ./gradlew :client:body:test --no-daemon)
```

## Start a client for a directed test

Use a separate disposable server on `127.0.0.1:25566` configured for an
offline test account. Keep the server isolated and follow the
[directed Body check](../../../TESTING.md#directed-body-check) for RCON
setup. From the repository root, run the following in a separate terminal.

```bash
(
  cd minecraft
  export MINEBOT_CLIENT_SERVER=127.0.0.1:25566
  export MINEBOT_CLIENT_USERNAME=MineBotCombat
  export MINEBOT_CLIENT_IPC_PORT=8768
  ./gradlew :client:body:runClient --no-daemon --console=plain
)
```

The client needs a display. Use a desktop, WSLg or prefix `./gradlew` with
`xvfb-run -a` for a virtual display. Wait for the player to join before
starting the test. Gradle sets first-run options in the local test client's
`run/options.txt`. Handoff tests also need a second client named `Receiver`
on IPC port `8769`.

The launcher selects `MINEBOT_BODY_PROVIDER=real_client` for you. If running
`minebot.app.real_server_session` directly, select that provider explicitly
in the Python process. Set `MINEBOT_REAL_BOT` to the connected player's name
and `MINEBOT_CLIENT_IPC_PORT` to the client's IPC port. The game server,
client IPC and server RCON each have a separate port.

## Check navigation failures

The navigation fixture replaces terrain and inventory, teleports the bot
and temporarily freezes movement. Use a separate disposable server with
RCON on port `25578`. Start a dedicated client as above, substituting that
server's game address, username `BatchProbe` and IPC port `8769`. Keep
the Agent and other fixtures stopped. In the activated Python environment,
set `MINEBOT_TEST_RCON_PASSWORD` privately to the server's RCON password.

```bash
python -m tests.e2e_client_navigation_execution \
  --disposable-local-server --ipc-port 8769 --rcon-port 25578 \
  --player BatchProbe --output logs/client-execution-regression
```

The navigation check detects repeated physical failures of the same
movement. Replanning or idle time alone does not establish a failed action.
For vertical movement, the client uses server block updates to verify
digging and placement. For schematics, the Agent calls `build_schematic`
to verify the result. Raw `builder_file` IPC is a developer control.
