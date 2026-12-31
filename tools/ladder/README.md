# Scene regression ladder

Start a dedicated arena slot using the usual MineBot launcher, the commit
under test, and the chosen provider env file. Wait for its control socket.
The arena stages and clears its world, so keep gameplay slots separate.
Start the arena in normal difficulty. Put the full tested commit in
`commit.txt` next to its session directory. The runner checks this identity
and the server difficulty before scoring. Keep provider, difficulty, trial
count and the scenario files identical across checkouts. Record any override
with `--arena-difficulty`. GameTests use the difficulty of each fixture.

The sealed hold arena trial asks the Agent to stay in the cell for 20 seconds.
It checks the position, the walls and ceiling, survival and the continued
presence of the creeper. The sealed engagement GameTest checks a separate
claim about physically reaching an enemy through a wall. A zero exit code
without evidence for the requested scene is an error.

Run from the checkout containing the ladder tool on the arena host.

~~~bash
export JAVA_HOME=/opt/jdk-25 DISPLAY=:99
export PATH="$JAVA_HOME/bin:$PATH"
python tools/ladder/ladder.py run \
  --checkout "$CHECKOUT_UNDER_TEST" \
  --arena-server "$SLOT_SERVER_DIR" \
  --arena-session "$SLOT_SESSION_DIR" \
  --provider-label deepseek-flash --trials 3 \
  --gradle-lock "${TMPDIR:-/tmp}/minebot-gt.lock" --output "$OUTPUT_DIR"
python tools/ladder/ladder.py compare "$OUTPUT_DIR/results.json" --base "$BASE_RESULTS"
~~~

Arena trials report deaths, damage, time, and clears. GameTests make assertions
about the world in the client. Logs are preserved beside each result file.
The low-health rung is recorded without gating comparisons. Missing scenes
and runner errors make a full comparison fail. Repeat --rung NAME to run
only the changed scenes.

For a fault-injection run, launch `python -m tools.ladder.random_decision --seed 7`
in a separate terminal on the arena host. Set `MINEBOT_DECISION_URL` to its
printed loopback URL in the dedicated client's environment before launch.
Use `ARENA_DECISION_MODEL=uniform-7` on the runner and a distinct provider
label such as `deepseek-flash+uniform-7`. Confirm the model in the trace
and record deaths separately from timeouts or mob clears. Stop the fixture
when done. The seed fixes choices for an identical sequence of requests.
The live world can change that sequence.

The swim scenes count the player's actual sprint-swimming pose. The flight
case includes an unarmed pursuer and a second route with an armed shooter.
The pursuit target stays still to measure closing and striking. Use the
open-water arena scene for a live fight in early-game gear.
The scope recovery case interrupts the sampled swim in the native client
and checks that the live runtime can send the low-air swim to dry ground.

Add a rung to the list with an observable criterion and reuse an arena
scene or a named GameTest where possible. Older checkouts missing a named
GameTest need a compatible fixture port before they can supply that baseline.
