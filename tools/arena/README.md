# Arena tools

Use a disposable server. These tools can replace terrain, change gamerules,
teleport players, clear inventory and summon or remove entities. Keep server
files and credentials outside the checkout. For full Agent trials and
offline plan generation see the [training guide](training/README.md).

## Combat and rescue

Set `ARENA_SERVER_DIR` to the loopback server directory with RCON enabled.
The combat arena uses a flat world with feet at Y=-60 and the EasyBot test
profile. Choose scene IDs from [scenarios.py](scenarios.py).

```bash
python tools/arena/arena.py results.jsonl cave_4_zombies blaze_pair --trials 2
python tools/arena/arena_report.py results.jsonl
```

The Body-only scripts additionally require a run directory. Its `code.txt`
must name the `arm body-only-normal` mode, `server DIR port PORT` and
`ipc PORT`. The server properties must contain the trial directory name.
Set `ARENA_SERVER_MARKER` to its unique marker if your harness names it
differently. Run these from a checkout with MineBot installed.

```bash
python tools/arena/rescue_handoff.py "$run" surface shield
python tools/arena/terrain_travel.py "$run" pit pillar
```

For terrain tests, put the world seed in `seed.txt` and supply `terrain.json`
in the same run directory. Choose a safe staging position near your bridge
site and verify the terrain first. The return target uses X, Y, Z and radius.
The bridge extends 20 blocks east of its top. The synthetic pits and towers
occupy X and Z from −10 to 10. Example geometry for a local test world follows.

```json
{
  "seed": 42, "start": [24.5, 72, 24.5], "return": [48, 72, 24, 2],
  "bridge": {"top": [32, 96, 24], "base_y": 71, "landing_below": 90}
}
```

## Fortress snapshots

Use a stopped world with a single player. The preparation step creates a
new directory, resets entities on the copy and equips the player. Choose
the start and exit blocks from your own world. A known spawner position
is optional. Run the printed goal in your own session before scoring.

```bash
python -m tools.arena.fortress_trial prepare world trial iron --start 0 64 0 --exit 17 64 0
python -m tools.arena.fortress_trial score trial --start 0 64 0 --exit 17 64 0
```

The score requires two live observations at least a second apart near the
exit with at least six rods. Use `profile --seq N` with a supervision event
to inspect recorded posture and rules. Without a sequence it selects the
first suitable profile. The optional `--delegated` flag includes the recorded
rod project adapted to the six-rod goal. Treat recorded code as private,
trusted input.
