#!/usr/bin/env python3
"""Fail CI if skill or docs still name legacy Cursor Cloud tools."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NEEDLES = ("CreateAgent", "GetAgentStatus", "block_until_ms")
SCAN = [
    ROOT / "AGENTS.md",
    ROOT / "README.md",
    ROOT / "skills" / "triangulate",
    ROOT / ".grok" / "workflows",
]
SCAN_SUFFIXES = {".md", ".py", ".json", ".yml", ".yaml", ".js"}


def iter_files(path: Path):
    if path.is_file():
        yield path
        return
    for p in path.rglob("*"):
        if p.is_file() and p.suffix in SCAN_SUFFIXES:
            yield p


def workflow_js_files():
    seen: set[Path] = set()
    for pattern in ("**/.grok/workflows/*.js", "**/*workflow*.js"):
        for path in ROOT.glob(pattern):
            if path.is_file() and path not in seen:
                seen.add(path)
                yield path


def main() -> int:
    hits = []
    scanned: set[Path] = set()
    for root in SCAN:
        if not root.exists():
            continue
        for path in iter_files(root):
            scanned.add(path.resolve())
    for path in workflow_js_files():
        scanned.add(path.resolve())
    for path in sorted(scanned):
        text = path.read_text(errors="ignore")
        for needle in NEEDLES:
            if needle in text:
                hits.append(f"{path.relative_to(ROOT)}: {needle}")
    if hits:
        print("legacy tool names found:")
        print("\n".join(hits))
        return 1
    print("legacy tool names: none")
    return 0


if __name__ == "__main__":
    sys.exit(main())
