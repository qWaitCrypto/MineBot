"""Run the public first-launch path in a disposable user directory."""

from minebot.app.local_launcher import load_runtime_environment
from minebot.shell.app import main
from minebot.shell.launch import LaunchOptions, shell_environment


def test_init_creates_a_private_client_profile_and_preserves_edits(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("MINEBOT_RUNTIME_ENV", raising=False)
    path = tmp_path / "minebot/runtime.env"
    assert main(["init"]) == 0
    assert str(path) in capsys.readouterr().out
    assert path.stat().st_mode & 0o077 == 0
    values = load_runtime_environment(path, environ={})
    assert values["MINEBOT_LLM_MODEL"] == values["MINEBOT_LLM_API_KEY"] == ""
    assert not any("RCON" in key for key in values)
    client = shell_environment(values, LaunchOptions())
    assert client["MINEBOT_BODY_PROVIDER"] == "real_client"
    assert client["MINEBOT_CLIENT_SERVER"] == "127.0.0.1:25565"
    assert client["MINEBOT_CLIENT_USERNAME"] == "MineBot"
    path.write_text("MINEBOT_LLM_API_KEY=private-test-value\n")
    assert main(["init"]) == 0
    assert path.read_text() == "MINEBOT_LLM_API_KEY=private-test-value\n"
    assert "private-test-value" not in capsys.readouterr().out


def test_explicit_profile_wins_and_init_does_not_follow_a_dangling_link(tmp_path, monkeypatch):
    configured = tmp_path / "chosen.env"
    monkeypatch.setenv("MINEBOT_RUNTIME_ENV", str(configured))
    other = tmp_path / "home lab/client.env"
    assert main(["init", "--env-file", str(other)]) == 0
    assert other.is_file() and not configured.exists()
    assert main(["init"]) == 0
    assert configured.read_bytes() == other.read_bytes()
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "missing")
    assert main(["init", "--env-file", str(link)]) == 2
    assert not link.exists()
