import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

RUN_RECORD = re.compile(r"(?<![\w/-])run-\d+\b|\b(?:M[12]|S7|H[56]) run\b")
GLOBAL_SLEEP_PATCH = re.compile(
    r"""patch(?:\.object)?\(\s*["'][\w.]*asyncio\.sleep["']"""
    r"""|patch\.object\(\s*(?:[\w.]*\.)?asyncio\s*,\s*["']sleep["']"""
    r"""|setattr\(\s*(?:[\w.]*\.)?asyncio\s*,\s*["']sleep["']"""
    r"""|setattr\(\s*["'][\w.]*asyncio\.sleep["']"""
)

SECRET = re.compile(
    r"(?<![\w-])sk-(?:ant-)?[A-Za-z0-9_-]{24,}|(?<!\w)gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}"
    r"|AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY-----"
)


def _tracked(*patterns: str) -> list[Path]:
    out = subprocess.run(["git", "ls-files", "-z", *patterns], cwd=ROOT, capture_output=True, check=True)
    return [ROOT / name for name in out.stdout.decode().split("\0") if name]


def _offending(paths: list[Path], pattern: re.Pattern, allow=lambda line: False) -> list[str]:
    hits = []
    for path in paths:
        for number, line in enumerate(path.read_text(errors="ignore").splitlines(), 1):
            if pattern.search(line) and not allow(line):
                hits.append(f"{path.relative_to(ROOT)}:{number}")
    return hits


def test_shipped_text_names_no_runs():
    paths = [
        p for p in _tracked("minebot", "minecraft", "tools", "tests")
        if p.suffix in {".py", ".java", ".md", ".txt", ".toml", ".yaml", ".yml"}
        and "fixtures" not in p.parts
    ]
    hits = _offending(paths, RUN_RECORD, allow=lambda line: "run_id" in line)
    assert not hits, (
        "The repository is public: say the lesson as what a player or developer knows, "
        "without run numbers or experiment names; evidence belongs in the design doc.\n" + "\n".join(hits)
    )


def test_tests_never_patch_asyncio_sleep():
    hits = _offending(_tracked("tests/*.py", "tests/**/*.py"), GLOBAL_SLEEP_PATCH)
    assert not hits, (
        "Patching asyncio.sleep replaces it process-wide and the session's wait loops spin until the "
        "machine runs out of memory; patch the delay constant instead.\n" + "\n".join(hits)
    )


def test_no_secrets_are_tracked():
    paths = [p for p in _tracked() if p.is_file() and p.stat().st_size < 2_000_000]
    # Redaction tests exercise these two literal examples. Match the value
    # exactly so an unrelated example on a line cannot hide a second token.
    examples = {"sk-" + "exampletokenvalue1234567890", "sk-" + "abcdefghijklmnopqrstuvwxyz123456"}
    hits = _offending(paths, SECRET, allow=lambda line: set(SECRET.findall(line)) <= examples)
    assert not hits, "A key or token is committed; remove it and rotate it.\n" + "\n".join(hits)


def test_public_sources_do_not_depend_on_local_worklogs():
    paths = [
        p for p in _tracked("minebot", "minecraft", "tools", "tests", "*.md")
        if p.suffix in {".py", ".java", ".md", ".json", ".sh", ".txt"}
    ]
    references = re.compile(
        r"\bdocs/(?:worklog/|project\.md)|\b(?:FINAL|CONTRACT-v\d+)\s+§\d"
        r"|\b[a-z]+(?:-[a-z]+)+-20\d{6}(?:\.md|\s+§)"
    )
    hits = _offending(paths, references)
    assert not hits, "Explain the behavior here or link a public guide.\n" + "\n".join(hits)


def test_private_files_and_local_builds_are_ignored():
    private = {
        ".env", "config/runtime.env", "local/provider.env", "chatgpt.json",
        "var/minebot/agent-state.sqlite3", "state.sqlite3-wal", "trace.jsonl.gz",
        "game.mcpr", "minecraft/client/body/run/options.txt", "minecraft/.gradle/state",
        "minecraft/client/body/build/libs/client.jar",
        "world/level.dat", "saves/base/region/r.0.0.mca", "server.properties",
        "usercache.json", "replays/session.mp4", ".codex/auth.json",
        "docs/local-notes.md", "logs/sessions/launch.json",
    }
    public = {".env.example", "minecraft/gradle/wrapper/gradle-wrapper.jar", "minebot/camera/example.toml"}
    result = subprocess.run(
        ["git", "check-ignore", "--no-index", "--stdin"], cwd=ROOT, text=True,
        input="\n".join(sorted(private | public)) + "\n", capture_output=True, check=True,
    )
    assert set(result.stdout.splitlines()) == private
