# Testing MineBot

Choose a check that can demonstrate the behavior you changed. A transport
reply can confirm that an action was accepted. To show that an item was
collected, compare the inventory before and after the action.

## Offline checks

From the repository root, activate a Python 3.13 environment. Use an
editable install for development and run the regression suite selected by
[CI](.github/workflows/contributor-truth-gate.yml).

```bash
python -m pip install -e '.[test]'
python -m pytest -q
```

[pyproject.toml](pyproject.toml) selects the default tests. They exercise
Body interfaces, cancellation, message handling, session behavior and
repository checks without starting a game or calling a model. Keep the Git
checkout available for repository checks. If you downloaded a source
archive, unpack it into an empty directory. Run `git init` and `git add .`
there before installing dependencies or adding local configuration. The
checks use the index to inspect the files that would ship and verify the
ignore rules. No commit or remote is needed.

Run the tests for the affected area explicitly. For example, to check client
IPC and launcher preflight, use the following command.

```bash
python -m pytest -q tests/unit/test_real_client_ipc.py \
  tests/unit/test_shell_launch.py::test_doctor_checks_without_creating_a_session
```

For a regression, reproduce the failure and include a nearby case that
should still work. Check observable behavior. Assertions on source strings
or transient implementation details make refactoring harder.

## Java client

With JDK 25 selected, run the client unit tests from the repository root.

```bash
(cd minecraft && ./gradlew :client:body:test)
```

The first build downloads dependencies and builds the patched Baritone jar.
See the [client guide](minecraft/client/body/README.md) for the client
setup and controls. Java unit tests and a successful build still leave
world interaction untested.

## Directed Body check

Use a **disposable, isolated server**. The fixture changes the world and
inventory through RCON. Keep these ports private and stop other bots on this
world before testing.

1. Start a fresh 26.1.2 server on `127.0.0.1:25566` with RCON on port
   `25576`. Set a unique RCON password in the server configuration.
2. In a separate terminal, start a client named `MineBotCombat` on IPC
   port `8768` using the [manual client instructions](minecraft/client/body/README.md).
   Wait for the player to enter the world.
3. In the activated Python environment, set `MINEBOT_TEST_RCON_PASSWORD`
   privately to the same password and run the menu transactions.

```bash
python -m tests.e2e_real_client_body_transactions --disposable-local-server --case menus
```

The fixture supplies resources and calls Body operations directly. Inspect
the report under `logs/` for the observed result of each step. A stopped
case provides no evidence for later steps. Use `--help` to see other cases.

## Live Agent check

Follow [Play locally](README.md#play-locally) on a fresh private server.
Live providers may charge for requests. Pick a goal with a visible outcome,
such as collecting three logs. Record starting inventory, terrain, prompt,
interventions, final inventory and what ended the session. Inspect the trace
under `logs/sessions/` alongside the game.

For a handoff change, introduce an obstacle or send a message while work is
running. Observe whether the bot can still pursue the goal. Test explicit
cancellation separately and verify that the action actually stops. Keep the
failed attempt when retrying with a different setup.

For model-driven tactical behavior, check which Decision requests received
answers. The [Decision replay tools](tools/decision_replay/) can compare
choices on recorded frames. Matching a historical choice tells you how
consistently two systems behave. Assess the quality of the choice using
the situation and outcome.

## Reporting

List the commit, setup, exact commands, expected behavior, observed results
and unresolved risks. Identify checks that used doubles, controlled game
fixtures or a live Agent. Share short, sanitized excerpts and keep raw traces,
credentials, account data and private worlds local.
