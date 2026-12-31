"""Public guides and README artwork must resolve in a fresh checkout."""

import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[2]
LINK = re.compile(r"""(?:\]\(|(?:src|href)=["'])([^)"'\s]+)""")


def test_public_docs_link_to_existing_files_and_headings():
    guides = [
        ROOT / name for name in (
            "README.md", "README.zh-CN.md", "CONFIGURATION.md", "ARCHITECTURE.md",
            "CONTRIBUTING.md", "SUPPORT.md", "TESTING.md", "THIRD_PARTY.md", "tools/arena/README.md",
            "minecraft/client/body/README.md", "tools/arena/training/README.md",
            "tools/ladder/README.md", "tools/decision_replay/README.md", "tools/eval/README.md",
        )
    ]
    missing = []
    for guide in guides:
        for link in LINK.findall(guide.read_text(encoding="utf-8")):
            target = urlsplit(link)
            if target.scheme or target.netloc:
                continue
            path = (guide.parent / unquote(target.path)).resolve() if target.path else guide
            if not path.is_relative_to(ROOT) or not path.exists():
                missing.append(f"{guide.relative_to(ROOT)} → {link}")
            elif target.fragment and path.suffix == ".md":
                headings = re.findall(r"^#{1,6} (.+)$", path.read_text(encoding="utf-8"), re.MULTILINE)
                anchors = {re.sub(r"[^\w -]", "", h.lower()).strip().replace(" ", "-") for h in headings}
                if unquote(target.fragment) not in anchors:
                    missing.append(f"{guide.relative_to(ROOT)} → {link}")
    assert not missing, "\n".join(missing)
