#!/usr/bin/env python3
"""Offline regression tests for `tri verify`."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TRI = ROOT / "skills" / "triangulate" / "scripts" / "tri.py"

sys.path.insert(0, str(TRI.parent))
import tri  # noqa: E402


QUOTE = "SQLite is a C-language library that implements a SQL database engine."
PAGE_URL = "https://example.com/sqlite"
UNREAD_URL = "https://example.com/unread-hit"


def _write_run(base: Path, **opts) -> Path:
    run = base
    for sub in ("search", "pages", "claims", "gaps", "plans", "verdicts", "social", "tasks"):
        (run / sub).mkdir(parents=True, exist_ok=True)
    (run / "run.json").write_text(json.dumps({"slug": "fixture", "mode": "quick", "started": 0}))

    sources = [{
        "id": tri.url_id(PAGE_URL),
        "url": PAGE_URL,
        "title": "SQLite",
        "date": "2026-01-01",
        "excerpt": "",
        "found_by": ["q1"],
        "domain": "example.com",
    }]
    if opts.get("unread_source") or opts.get("cite_unfetched"):
        sources.append({
            "id": tri.url_id(UNREAD_URL),
            "url": UNREAD_URL,
            "title": "Unread",
            "date": None,
            "excerpt": "",
            "found_by": ["q1"],
            "domain": "example.com",
        })
    if opts.get("corrupt_url_id"):
        sources[0]["id"] = "deadbeef0000"
    (run / "sources.jsonl").write_text("".join(json.dumps(s) + "\n" for s in sources))

    if not opts.get("missing_candidates"):
        rows = sources
        if opts.get("candidates_mismatch"):
            other = {
                "id": tri.url_id(UNREAD_URL),
                "url": UNREAD_URL,
                "date": None,
                "found_by": ["q1"],
                "title": "Unread",
            }
            rows = [other] * len(sources)
        lines = [
            f"{r['id']}\t{r['url']}\t{r.get('date')}\t{','.join(r.get('found_by', []))}\t{r.get('title', '')}"
            for r in rows
        ]
        (run / "candidates.txt").write_text("\n".join(lines) + "\n")

    uid = tri.url_id(PAGE_URL)
    (run / "pages" / f"{uid}.md").write_text(
        f"---\nurl: {PAGE_URL}\ntitle: 'SQLite'\ndate: 2026-01-01\nvia: fixture\n"
        f"fetched: 2026-01-01T00:00:00\n---\n\n{QUOTE}\n"
    )
    (run / "claims.jsonl").write_text(json.dumps({
        "id": "A1-1",
        "importance": "key",
        "kind": "fact",
        "claim": "SQLite is a SQL library.",
        "sources": [{"url": PAGE_URL, "quote": QUOTE, "primary": True}],
    }) + "\n")
    (run / "check.jsonl").write_text(json.dumps({
        "id": "A1-1",
        "importance": "key",
        "kind": "fact",
        "independent_domains": 1,
        "quotes": [{"url": PAGE_URL, "status": "exact", "score": 1.0}],
        "flag": [],
        "primary_source": True,
    }) + "\n")
    (run / "spend.jsonl").write_text(json.dumps({
        "t": 0, "item": "search:fast", "usd": 0.001, "note": "q1",
    }) + "\n")

    cites = PAGE_URL
    if opts.get("cite_unfetched"):
        cites += f" {UNREAD_URL}"
    footer = "quick"
    if opts.get("partial"):
        footer += " · Partial: last30days failed (no sources)"
    (run / "brief.md").write_text(
        "# Fixture question\n"
        "**Answer:** SQLite is a SQL library.\n\n"
        "## Findings\n"
        "1. **SQLite is a SQL library** (confidence: high). It is a C library. [1]\n"
        "## Sources\n"
        f"[1] SQLite, example.com, 2026. {cites}\n\n"
        "---\n"
        f"{footer}\n"
    )
    if opts.get("social"):
        (run / "social" / "last30days.md").write_text(opts["social"])
    return run


def _verify(run: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(TRI), "verify", str(run)],
        capture_output=True,
        text=True,
    )


class VerifyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_clean_run_passes(self):
        run = _write_run(self.root / "clean")
        proc = _verify(run)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("VERIFY OK", proc.stdout)

    def test_corrupt_url_id_fails(self):
        run = _write_run(self.root / "bad-id", corrupt_url_id=True)
        proc = _verify(run)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("source id drift", proc.stdout)

    def test_candidates_mismatch_fails(self):
        run = _write_run(self.root / "bad-cand", unread_source=True, candidates_mismatch=True)
        proc = _verify(run)
        self.assertNotEqual(proc.returncode, 0)
        self.assertTrue(
            "candidates.txt" in proc.stdout,
            proc.stdout,
        )

    def test_unfetched_brief_citation_fails(self):
        run = _write_run(self.root / "unfetched", cite_unfetched=True)
        proc = _verify(run)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("not fetched", proc.stdout)

    def test_empty_social_passes_with_partial_note(self):
        run = _write_run(
            self.root / "social-ok",
            social="Sources: none\n",
            partial=True,
        )
        proc = _verify(run)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("VERIFY OK", proc.stdout)
        self.assertIn("WARN", proc.stdout)

    def test_empty_social_fails_without_partial_note(self):
        run = _write_run(self.root / "social-bad", social="No candidates survived\n")
        proc = _verify(run)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("Partial:", proc.stdout)


if __name__ == "__main__":
    unittest.main()
