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
WIKI_URL = "https://en.wikipedia.org/wiki/SQLite_(database)"
SOCIAL_URL = "https://www.reddit.com/r/sqlite/comments/abc123/write_lock_contention/"


def _write_run(base: Path, **opts) -> Path:
    run = base
    for sub in ("search", "pages", "claims", "gaps", "plans", "verdicts", "social", "tasks", "coverage"):
        (run / sub).mkdir(parents=True, exist_ok=True)
    mode = opts.get("mode", "quick")
    (run / "run.json").write_text(json.dumps({"slug": "fixture", "mode": mode, "started": 0}))

    page_url = opts.get("page_url", PAGE_URL)
    sources = [{
        "id": tri.url_id(page_url),
        "url": page_url,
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

    uid = tri.url_id(page_url)
    (run / "pages" / f"{uid}.md").write_text(
        f"---\nurl: {page_url}\ntitle: 'SQLite'\ndate: 2026-01-01\nvia: fixture\n"
        f"fetched: 2026-01-01T00:00:00\n---\n\n{QUOTE}\n"
    )
    quote = opts.get("quote", QUOTE)
    (run / "claims.jsonl").write_text(json.dumps({
        "id": "A1-1",
        "importance": "key",
        "kind": "fact",
        "claim": "SQLite is a SQL library.",
        "sources": [{"url": page_url, "quote": quote, "primary": True}],
    }) + "\n")
    status = opts.get("quote_status", "exact")
    (run / "check.jsonl").write_text(json.dumps({
        "id": "A1-1",
        "importance": "key",
        "kind": "fact",
        "independent_domains": 1,
        "quotes": [{"url": page_url, "status": status, "score": 1.0 if status == "exact" else 0.1}],
        "flag": [] if status == "exact" else ["quote:" + status],
        "primary_source": True,
    }) + "\n")
    usd = opts.get("usd", 0.001)
    (run / "spend.jsonl").write_text(json.dumps({
        "t": 0, "item": "search:fast", "usd": usd, "note": "q1",
    }) + "\n")

    if opts.get("verdict"):
        (run / "verdicts" / "v1.jsonl").write_text(json.dumps({
            "id": "A1-1", "verdict": opts["verdict"], "confidence": "high",
            "reason": "fixture", "evidence": [], "fixed_quote": None,
        }) + "\n")

    if not opts.get("missing_brief"):
        cites = page_url
        if opts.get("cite_unfetched"):
            cites += f" {UNREAD_URL}"
        footer = mode
        if opts.get("partial"):
            footer += " · Partial: last30days failed (no sources)"
        finding = opts.get(
            "finding",
            "1. **SQLite is a SQL library** (confidence: high). It is a C library. [1]",
        )
        disputed = ""
        if opts.get("disputed"):
            disputed = "## Disputed\n- SQLite is a SQL library. Verifier refuted it.\n"
        sources_block = opts.get("sources_block", f"[1] SQLite, example.com, 2026. {cites}")
        (run / "brief.md").write_text(
            "# Fixture question\n"
            "**Answer:** SQLite is a SQL library.\n\n"
            "## Findings\n"
            f"{finding}\n"
            f"{disputed}"
            "## Sources\n"
            f"{sources_block}\n\n"
            "---\n"
            f"{footer}\n"
        )
    if opts.get("social"):
        (run / "social" / "last30days.md").write_text(opts["social"])
    if opts.get("malformed_jsonl"):
        (run / "spend.jsonl").write_text('{"t":0,"item":"search:fast","usd":0.001}\nNOT JSON\n')
    if opts.get("json_extract"):
        jurl = "https://example.com/pricing"
        jid = tri.url_id(jurl)
        (run / "pages" / f"{jid}.json").write_text(json.dumps({"url": jurl, "data": {"price": "$5"}}))
        if opts.get("register_json"):
            sources.append({
                "id": jid, "url": jurl, "title": "Pricing", "date": None,
                "excerpt": "", "found_by": ["extract-json"], "domain": "example.com",
            })
            (run / "sources.jsonl").write_text("".join(json.dumps(s) + "\n" for s in sources))
            (run / "candidates.txt").write_text("\n".join(
                f"{r['id']}\t{r['url']}\t{r.get('date')}\t{','.join(r.get('found_by', []))}\t{r.get('title', '')}"
                for r in sources
            ) + "\n")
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
        self.assertTrue("candidates.txt" in proc.stdout, proc.stdout)

    def test_unfetched_brief_citation_fails(self):
        run = _write_run(self.root / "unfetched", cite_unfetched=True)
        proc = _verify(run)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("not fetched", proc.stdout)

    def _add_social_claim(self, run: Path) -> None:
        claims = [json.loads(ln) for ln in (run / "claims.jsonl").read_text().splitlines() if ln.strip()]
        claims.append({
            "id": "P-1",
            "importance": "support",
            "kind": "opinion",
            "claim": "Practitioners report write-lock friction.",
            "sources": [{"url": SOCIAL_URL, "quote": "write lock contention", "via": "social"}],
        })
        (run / "claims.jsonl").write_text("".join(json.dumps(c) + "\n" for c in claims))
        checks = [json.loads(ln) for ln in (run / "check.jsonl").read_text().splitlines() if ln.strip()]
        checks.append({
            "id": "P-1",
            "importance": "support",
            "kind": "opinion",
            "independent_domains": 0,
            "quotes": [{"url": SOCIAL_URL, "status": "social", "score": None}],
            "flag": [],
            "primary_source": False,
        })
        (run / "check.jsonl").write_text("".join(json.dumps(c) + "\n" for c in checks))
        sources = [json.loads(ln) for ln in (run / "sources.jsonl").read_text().splitlines() if ln.strip()]
        sources.append({
            "id": tri.url_id(SOCIAL_URL),
            "url": SOCIAL_URL,
            "title": "Write lock contention",
            "date": None,
            "excerpt": "",
            "found_by": ["pulse"],
            "domain": "reddit.com",
        })
        (run / "sources.jsonl").write_text("".join(json.dumps(s) + "\n" for s in sources))
        (run / "candidates.txt").write_text("".join(
            f"{r['id']}\t{r['url']}\t{r.get('date')}\t{','.join(r.get('found_by', []))}\t{r.get('title', '')}\n"
            for r in sources
        ))

    def test_unfetched_social_citation_passes_when_scoped(self):
        run = _write_run(self.root / "social-cite")
        self._add_social_claim(run)
        brief = (run / "brief.md").read_text()
        brief = brief.replace(
            "## Sources\n",
            "## What people are saying (social, last 30 days)\n"
            f"- Practitioners report write-lock friction. Opinion, not verified fact. {SOCIAL_URL}\n"
            "## Sources\n",
        )
        brief = brief.replace(
            f"[1] SQLite, example.com, 2026. {PAGE_URL}",
            f"[1] SQLite, example.com, 2026. {PAGE_URL}\n"
            f"[2] Reddit pulse, reddit.com. {SOCIAL_URL}",
        )
        (run / "brief.md").write_text(brief)
        self.assertFalse((run / "pages" / f"{tri.url_id(SOCIAL_URL)}.md").exists())
        proc = _verify(run)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("VERIFY OK", proc.stdout)

    def test_unfetched_social_url_in_findings_fails(self):
        run = _write_run(
            self.root / "social-finding",
            finding=f"1. **SQLite is a SQL library** (confidence: high). It is a C library. [1] {SOCIAL_URL}",
        )
        self._add_social_claim(run)
        brief = (run / "brief.md").read_text().replace(
            f"[1] SQLite, example.com, 2026. {PAGE_URL}",
            f"[1] SQLite, example.com, 2026. {PAGE_URL}\n"
            f"[2] Reddit pulse, reddit.com. {SOCIAL_URL}",
        )
        (run / "brief.md").write_text(brief)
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

    def test_missing_brief_fails(self):
        run = _write_run(self.root / "no-brief", missing_brief=True)
        proc = _verify(run)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("brief.md is missing", proc.stdout)

    def test_uncited_finding_fails(self):
        run = _write_run(
            self.root / "uncited",
            finding="1. **SQLite is a SQL library** (confidence: high). It is a C library.",
        )
        proc = _verify(run)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("uncited", proc.stdout)

    def test_brief_without_urls_fails(self):
        run = _write_run(self.root / "no-url", sources_block="[1] SQLite, example.com, 2026.")
        proc = _verify(run)
        self.assertNotEqual(proc.returncode, 0)
        self.assertTrue("no URL" in proc.stdout or "no URLs" in proc.stdout, proc.stdout)

    def test_missing_key_quote_fails(self):
        run = _write_run(
            self.root / "missing-quote",
            quote="this sentence is not on the page",
            quote_status="missing",
        )
        proc = _verify(run)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("missing", proc.stdout)

    def test_refuted_claim_outside_disputed_fails(self):
        run = _write_run(self.root / "refuted", verdict="refuted")
        proc = _verify(run)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("Disputed", proc.stdout)

    def test_refuted_claim_in_disputed_passes(self):
        run = _write_run(
            self.root / "refuted-ok",
            verdict="refuted",
            finding="1. **Other finding** (confidence: low). Something else. [1]",
            disputed=True,
        )
        proc = _verify(run)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_standard_without_verdicts_fails(self):
        run = _write_run(self.root / "std", mode="standard")
        proc = _verify(run)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("verdict", proc.stdout)

    def test_standard_with_verdicts_passes(self):
        run = _write_run(self.root / "std-ok", mode="standard", verdict="confirmed")
        proc = _verify(run)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_negative_spend_fails(self):
        run = _write_run(self.root / "neg", usd=-1)
        proc = _verify(run)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("negative spend", proc.stdout)

    def test_parenthesized_url_passes(self):
        run = _write_run(self.root / "wiki", page_url=WIKI_URL)
        proc = _verify(run)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_malformed_jsonl_fails(self):
        run = _write_run(self.root / "bad-jsonl", malformed_jsonl=True)
        proc = _verify(run)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("malformed JSONL", proc.stdout)

    def test_unregistered_json_extract_fails(self):
        run = _write_run(self.root / "json-page", json_extract=True)
        proc = _verify(run)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("not registered", proc.stdout)


if __name__ == "__main__":
    unittest.main()
