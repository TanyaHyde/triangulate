#!/usr/bin/env python3
"""Mocked end-to-end trifecta run: config -> researchers -> check -> verify -> deliver."""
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

QUOTE_E = "SQLite is a C-language library that implements a SQL database engine."
QUOTE_C = "SQLite is not intended to be a replacement for enterprise databases."
QUOTE_P = "We hit write lock contention once traffic grew."
URL_E = "https://example.com/sqlite-docs"
URL_C = "https://example.com/sqlite-limits"
URL_P = "https://example.com/sqlite-war-story"


def run_tri(*args) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(TRI), *args], capture_output=True, text=True)


def write_page(run: Path, url: str, text: str) -> None:
    uid = tri.url_id(url)
    (run / "pages" / f"{uid}.md").write_text(
        f"---\nurl: {url}\ntitle: 'fixture'\ndate: 2026-01-01\nvia: fixture\n"
        f"fetched: 2026-01-01T00:00:00\n---\n\n{text}\n"
    )


class EndToEndTests(unittest.TestCase):
    def test_mocked_trifecta_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            deliver = root / "deliver"
            cfg = root / "research.json"
            cfg.write_text(json.dumps({
                "question": "Is SQLite good enough for a small SaaS in 2026?",
                "mode": "standard",
                "scope": {"region": "global", "timeframe": "2026", "audience": "engineers"},
                "lenses": ["evidence", "counter", "pulse"],
                "budget": {"usd": 0.5, "minutes": 15, "pages": 20},
                "deliver": {"target_dir": str(deliver)},
            }))
            started = run_tri("run", str(cfg), "--root", str(root / "research"))
            self.assertEqual(started.returncode, 0, started.stderr)
            run = Path(started.stdout.strip())
            self.assertTrue((run / "config.json").is_file())
            self.assertEqual(json.loads((run / "state.json").read_text())["phase"], "scoped")

            sources = []
            for url, title in ((URL_E, "Docs"), (URL_C, "Limits"), (URL_P, "War story")):
                sources.append({
                    "id": tri.url_id(url), "url": url, "title": title, "date": "2026-01-01",
                    "excerpt": "", "found_by": ["r1"], "domain": "example.com",
                })
            (run / "sources.jsonl").write_text("".join(json.dumps(s) + "\n" for s in sources))
            (run / "candidates.txt").write_text("".join(
                f"{s['id']}\t{s['url']}\t{s['date']}\tr1\t{s['title']}\n" for s in sources
            ))
            write_page(run, URL_E, QUOTE_E)
            write_page(run, URL_C, QUOTE_C)
            write_page(run, URL_P, QUOTE_P)
            (run / "spend.jsonl").write_text(json.dumps({"t": 0, "item": "search:fast", "usd": 0.003, "note": "r1"}) + "\n")
            self.assertEqual(run_tri("mark", str(run), "swept").returncode, 0)

            (run / "claims" / "evidence.jsonl").write_text(json.dumps({
                "id": "E-1", "lens": "evidence", "importance": "key", "kind": "fact",
                "claim": "SQLite is a C-language SQL library.",
                "sources": [{"url": URL_E, "quote": QUOTE_E, "primary": True, "date": "2026-01-01"}],
            }) + "\n")
            (run / "claims" / "counter.jsonl").write_text(json.dumps({
                "id": "C-1", "lens": "counter", "importance": "key", "kind": "fact",
                "claim": "SQLite is not intended to replace enterprise databases.",
                "sources": [{"url": URL_C, "quote": QUOTE_C, "date": "2026-01-01"}],
            }) + "\n")
            (run / "claims" / "pulse.jsonl").write_text(json.dumps({
                "id": "P-1", "lens": "pulse", "importance": "support", "kind": "opinion",
                "claim": "Some practitioners report write-lock friction.",
                "sources": [{"url": URL_P, "quote": QUOTE_P, "via": "social"}],
            }) + "\n")
            (run / "coverage" / "evidence.md").write_text("Primary docs support the library claim.\n")
            (run / "coverage" / "counter.md").write_text("Limits page scopes enterprise use.\n")
            (run / "coverage" / "pulse.md").write_text("Opinion: write-lock friction mentioned.\n")
            self.assertEqual(run_tri("mark", str(run), "researched").returncode, 0)

            checked = run_tri("check", str(run))
            self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
            self.assertEqual(run_tri("mark", str(run), "checked").returncode, 0)

            (run / "verdicts" / "v1.jsonl").write_text(
                json.dumps({"id": "E-1", "verdict": "confirmed", "confidence": "high",
                            "reason": "quote on docs", "evidence": [], "fixed_quote": None}) + "\n"
                + json.dumps({"id": "C-1", "verdict": "confirmed", "confidence": "medium",
                              "reason": "quote on limits page", "evidence": [], "fixed_quote": None}) + "\n"
            )
            self.assertEqual(run_tri("mark", str(run), "verified").returncode, 0)

            (run / "brief.md").write_text(
                "# Is SQLite good enough for a small SaaS in 2026?\n"
                "**Answer:** Yes for many small SaaS workloads, with write-concurrency caveats.\n\n"
                "## Findings\n"
                "1. **SQLite is a C-language SQL library** (confidence: high). Official docs say so. [1]\n"
                "2. **SQLite is not intended to replace enterprise databases** (confidence: medium). The limits page says so. [2]\n"
                "## Where sources disagree\n"
                "- Fit for SaaS: docs emphasize simplicity [1] vs limits emphasize enterprise replacement [2]. Evidence favors scoped use.\n"
                "## What people are saying (social, last 30 days)\n"
                "- Some practitioners report write-lock friction. Opinion, not verified fact. [3]\n"
                "## Gaps\n"
                "- No 2026 production outage dataset was fetched.\n"
                "## Sources\n"
                f"[1] SQLite docs, example.com, 2026. {URL_E}\n"
                f"[2] SQLite limits, example.com, 2026. {URL_C}\n"
                f"[3] War story, example.com, 2026. {URL_P}\n\n"
                "---\n"
                "standard · 1.0 min · est. $0.003 · 3 pages read · 3 claims checked, 0 refuted\n"
            )
            self.assertEqual(run_tri("mark", str(run), "briefed").returncode, 0)
            verified = run_tri("verify", str(run))
            self.assertEqual(verified.returncode, 0, verified.stdout + verified.stderr)
            self.assertIn("VERIFY OK", verified.stdout)

            delivered = run_tri("deliver", str(run))
            self.assertEqual(delivered.returncode, 0, delivered.stdout + delivered.stderr)
            self.assertTrue((deliver / "DONE").is_file())
            self.assertTrue((deliver / "brief.md").is_file())
            self.assertTrue((deliver / "claims.jsonl").is_file())
            self.assertTrue((deliver / "check.jsonl").is_file())
            status = json.loads(run_tri("status", str(run), "--json").stdout)
            self.assertEqual(status["phase"], "delivered")


if __name__ == "__main__":
    unittest.main()
