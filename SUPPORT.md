# Support

Start with [the quick start](README.md#offline-quick-start) and
[configuration guide](CONFIGURATION.md). The supported development path
uses Linux or WSL2, Python 3.13, JDK 25 and Minecraft Java Edition 26.1.2.
The [CI workflow](.github/workflows/contributor-truth-gate.yml) checks
selected Python tests on Ubuntu. Native Windows and macOS are unverified.

## Troubleshooting

Run `minebot doctor` from the activated environment. Match the first
failing step to the table. The launcher labels are in Chinese.

| Symptom | What to check |
| --- | --- |
| `minebot` is missing | Activate the virtual environment and run `python -m pip show minebot` in the checkout. |
| 环境 · configuration | Check the file path, model and provider. Exported variables override file values. An older test profile may need [a separate client file](CONFIGURATION.md#agent-provider). |
| 账号 · account | Use the exact name from `minebot accounts` on authenticated servers. An offline name works only where the server permits it. |
| 服务器 · server | Confirm that the server has finished starting, then compare the game address with `minebot servers`. Check the port from the same environment that runs MineBot. |
| 客户端 · client | A missing IPC listener before the first launch is expected. If startup fails, check `java -version`, the display, `ss`, and the first error in `client.log`. |
| 进服 · joining | Confirm the game version, player name and authentication mode. Check whether the launcher reused a client that was already connected elsewhere. |
| Agent · no reply | Check `agent.log` for a rejected request, unsupported model feature or timeout. The server ping does not exercise provider authentication. |
| Limited combat responses | Check the Reflex page and [Decision service](CONFIGURATION.md#decision-service) separately from the Agent model. |
| Panel closed | Run `minebot attach --list` and `minebot attach`. Press `q` twice to stop the session. |

Logs are under `logs/sessions/`. For a reproducible failure, note the
first step that failed, the exact command or goal, and what changed in
the game. See [Testing](TESTING.md) for focused checks.

## Report an issue

Choose a [bug report, gameplay failure or design proposal](.github/ISSUE_TEMPLATE/).
A short, sanitized excerpt is usually enough. Remove credentials, login
links, account names, private server addresses and world data. Keep raw
traces and session databases local. See [Contributing](CONTRIBUTING.md).

During the developer preview, maintainers aim to acknowledge actionable
reports within seven calendar days. Resolution time varies by issue.
