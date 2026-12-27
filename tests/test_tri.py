#!/usr/bin/env python3
"""Unit tests for tri.py correctness, config, budget, and state."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TRI = ROOT / "skills" / "triangulate" / "scripts" / "tri.py"
HEADLESS = ROOT / "skills" / "triangulate" / "scripts" / "headless.py"
SETUP = ROOT / "skills" / "triangulate" / "scripts" / "setup-keys.py"

sys.path.insert(0, str(TRI.parent))
import tri  # noqa: E402
import importlib.util

spec = importlib.util.spec_from_file_location("setup_keys", SETUP)
setup_keys = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup_keys)


def run_tri(*args, cwd=None, env=None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(TRI), *args],
        capture_output=True, text=True, cwd=cwd, env=env,
    )


class QuoteTests(unittest.TestCase):
    def test_unicode_greek_exact(self):
        self.assertEqual(tri.quote_status("Ελληνικά", "Ελληνικά κείμενο")[0], "exact")

    def test_greek_does_not_match_punctuation(self):
        self.assertNotEqual(tri.quote_status("Ελληνικά.", ".")[0], "exact")

    def test_accented_latin(self):
        self.assertEqual(tri.quote_status("café", "un café noir")[0], "exact")
        self.assertNotEqual(tri.quote_status("café", "cafe")[0], "exact")

    def test_cyrillic_and_cjk(self):
        self.assertEqual(tri.quote_status("Привет мир", "текст Привет мир тут")[0], "exact")
        self.assertEqual(tri.quote_status("日本語", "これは日本語です")[0], "exact")

    def test_punctuation_only_is_no_quote(self):
        self.assertEqual(tri.quote_status("!!!", "hello !!! world")[0], "no-quote")


class UrlTests(unittest.TestCase):
    def test_balanced_parentheses(self):
        url = "https://en.wikipedia.org/wiki/SQLite_(database)"
        self.assertEqual(tri.extract_urls(f"See {url}."), [url])


class YamlAndConfigTests(unittest.TestCase):
    def test_example_yaml_and_json(self):
        y = tri.validate_config(tri.load_config_file(ROOT / "research.example.yaml"))
        j = tri.validate_config(tri.load_config_file(ROOT / "research.example.json"))
        self.assertEqual(y["question"], j["question"])
        self.assertEqual(y["lenses"], ["evidence", "counter", "pulse"])

    def test_invalid_mode(self):
        with self.assertRaises(tri.ConfigError) as ctx:
            tri.validate_config({"question": "q", "mode": "turbo"})
        self.assertIn("mode must be", str(ctx.exception))

    def test_yaml_error_has_line(self):
        with self.assertRaises(tri.ConfigError) as ctx:
            tri.parse_yaml_subset("question: ok\n\tmode: standard\n")
        self.assertIn("YAML line", str(ctx.exception))


class InitAndRunTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_init_refuses_collision(self):
        p1 = run_tri("init", "same", "--mode", "quick", "--root", str(self.root), "--question", "Q1")
        self.assertEqual(p1.returncode, 0, p1.stderr)
        run = Path(p1.stdout.strip())
        self.assertTrue((run / "question.txt").is_file())
        p2 = run_tri("init", "same", "--mode", "deep", "--root", str(self.root))
        self.assertNotEqual(p2.returncode, 0)
        self.assertIn("already exists", p2.stderr + p2.stdout)
        meta = json.loads((run / "run.json").read_text())
        self.assertEqual(meta["mode"], "quick")

    def test_init_resume(self):
        p1 = run_tri("init", "same", "--mode", "quick", "--root", str(self.root))
        run = Path(p1.stdout.strip())
        p2 = run_tri("init", "same", "--mode", "deep", "--root", str(self.root), "--resume")
        self.assertEqual(p2.returncode, 0, p2.stderr)
        self.assertEqual(Path(p2.stdout.strip()), run)

    def test_invalid_mode_init(self):
        p = run_tri("init", "x", "--mode", "turbo", "--root", str(self.root))
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("--mode must be", p.stderr + p.stdout)

    def test_run_saves_config_and_unique_suffix(self):
        cfg = self.root / "c.json"
        cfg.write_text(json.dumps({"question": "Is SQLite enough?", "mode": "quick"}))
        p1 = run_tri("run", str(cfg), "--root", str(self.root / "research"))
        self.assertEqual(p1.returncode, 0, p1.stderr)
        run1 = Path(p1.stdout.strip())
        self.assertTrue((run1 / "config.json").is_file())
        self.assertTrue((run1 / "state.json").is_file())
        p2 = run_tri("run", str(cfg), "--root", str(self.root / "research"))
        self.assertEqual(p2.returncode, 0, p2.stderr)
        run2 = Path(p2.stdout.strip())
        self.assertNotEqual(run1, run2)

    def test_status_json_and_resume(self):
        cfg = self.root / "c.json"
        cfg.write_text(json.dumps({"question": "Q", "mode": "quick"}))
        run = Path(run_tri("run", str(cfg), "--root", str(self.root / "r")).stdout.strip())
        st = run_tri("status", str(run), "--json")
        self.assertEqual(st.returncode, 0, st.stderr)
        payload = json.loads(st.stdout)
        self.assertEqual(payload["phase"], "scoped")
        rs = run_tri("resume", str(run))
        self.assertEqual(json.loads(rs.stdout)["next"], "swept")
        mk = run_tri("mark", str(run), "swept")
        self.assertEqual(mk.returncode, 0, mk.stderr)
        skip = run_tri("mark", str(run), "checked")
        self.assertNotEqual(skip.returncode, 0)

    def test_headless_starts_from_scoped_and_handles_status_errors(self):
        cfg = self.root / "c.json"
        cfg.write_text(json.dumps({"question": "Q", "mode": "quick"}))
        proc = subprocess.run(
            [sys.executable, str(HEADLESS), str(cfg), "--root", str(self.root / "h")],
            capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertIn("scoped phase", payload["next"])
        self.assertNotIn("swept phase", payload["next"])
        self.assertTrue((Path(payload["run"]) / "run.json").is_file())
        bad = subprocess.run(
            [sys.executable, str(HEADLESS), str(self.root / "missing.json"), "--root", str(self.root / "h")],
            capture_output=True, text=True,
        )
        self.assertNotEqual(bad.returncode, 0)
        self.assertNotIn("Traceback", bad.stderr + bad.stdout)


class SearchSafetyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        p = run_tri("init", "s", "--mode", "quick", "--root", str(self.root))
        self.run = Path(p.stdout.strip())

    def tearDown(self):
        self._tmp.cleanup()

    def test_bad_plan_json(self):
        plan = self.root / "bad.json"
        plan.write_text("{nope")
        p = run_tri("search", str(self.run), str(plan))
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("not valid JSON", p.stderr + p.stdout)
        self.assertNotIn("Traceback", p.stderr)

    def test_path_traversal_id_rejected(self):
        plan = self.root / "trav.json"
        plan.write_text(json.dumps([{"id": "../../escaped", "objective": "x", "queries": ["x"]}]))
        p = run_tri("search", str(self.run), str(plan))
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("invalid", p.stderr + p.stdout)
        self.assertFalse((self.root / "escaped.json").exists())

    def test_all_searches_fail_nonzero(self):
        plan = self.root / "plan.json"
        plan.write_text(json.dumps([{"id": "q1", "objective": "t", "queries": ["sqlite"], "mode": "fast"}]))
        env = os.environ.copy()
        env["PARALLEL_API_KEY"] = "invalid-key-for-test"
        p = run_tri("search", str(self.run), str(plan), env=env)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("all searches failed", p.stderr + p.stdout)


class BudgetAndJsonTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_page_budget_enforced(self):
        cfg = self.root / "c.json"
        cfg.write_text(json.dumps({
            "question": "Q", "mode": "quick",
            "budget": {"usd": 1, "minutes": 30, "pages": 1},
        }))
        run = Path(run_tri("run", str(cfg), "--root", str(self.root / "r")).stdout.strip())
        (run / "pages" / "aaaaaaaaaaaa.md").write_text("---\nurl: https://example.com/a\n---\n\nhi\n")
        with self.assertRaises(SystemExit):
            tri.enforce_budget(run, extra_pages=1)

    def test_time_box_is_advisory_for_check_and_verify(self):
        cfg = self.root / "c.json"
        cfg.write_text(json.dumps({
            "question": "Q", "mode": "quick",
            "budget": {"usd": 1, "minutes": 5, "pages": 8},
        }))
        run = Path(run_tri("run", str(cfg), "--root", str(self.root / "r")).stdout.strip())
        meta = json.loads((run / "run.json").read_text())
        meta["started"] = 1  # older than any minutes budget
        (run / "run.json").write_text(json.dumps(meta))
        url = "https://example.com/sqlite"
        uid = tri.url_id(url)
        quote = "SQLite is a C-language library that implements a SQL database engine."
        (run / "pages" / f"{uid}.md").write_text(
            f"---\nurl: {url}\ntitle: 'SQLite'\ndate: 2026-01-01\nvia: fixture\n"
            f"fetched: 2026-01-01T00:00:00\n---\n\n{quote}\n"
        )
        tri.add_sources(run, [{"url": url, "title": "SQLite", "found_by": ["q1"]}])
        (run / "claims" / "evidence.jsonl").write_text(json.dumps({
            "id": "E-1", "importance": "key", "kind": "fact",
            "claim": "SQLite is a SQL library.",
            "sources": [{"url": url, "quote": quote, "primary": True}],
        }) + "\n")
        (run / "spend.jsonl").write_text(json.dumps({
            "t": 0, "item": "search:fast", "usd": 0.001, "note": "q1",
        }) + "\n")
        checked = run_tri("check", str(run))
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        self.assertIn("time box exceeded", checked.stderr + checked.stdout)
        (run / "brief.md").write_text(
            "# Q\n"
            "**Answer:** SQLite is a SQL library.\n\n"
            "## Findings\n"
            "1. **SQLite is a SQL library** (confidence: high). It is a C library. [1]\n"
            "## Sources\n"
            f"[1] SQLite, example.com, 2026. {url}\n\n"
            "---\n"
            "quick\n"
        )
        verified = run_tri("verify", str(run))
        self.assertEqual(verified.returncode, 0, verified.stdout + verified.stderr)
        self.assertIn("VERIFY OK", verified.stdout)
        self.assertIn("time box exceeded", verified.stderr + verified.stdout)
        with self.assertRaises(SystemExit) as ctx:
            tri.enforce_budget(run, extra_usd=2)
        self.assertIn("budget exceeded", str(ctx.exception))
        self.assertIn("usd", str(ctx.exception))

    def test_json_extract_registers_and_checks(self):
        p = run_tri("init", "j", "--mode", "quick", "--root", str(self.root))
        run = Path(p.stdout.strip())
        url = "https://example.com/pricing"
        uid = tri.url_id(url)
        quote = '"price": "$5"'
        (run / "pages" / f"{uid}.json").write_text(json.dumps({"url": url, "prompt": "price", "data": {"price": "$5"}}))
        tri.add_sources(run, [{"url": url, "title": "Pricing", "found_by": ["extract-json"]}])
        (run / "claims" / "evidence.jsonl").write_text(json.dumps({
            "id": "E-1", "importance": "key", "kind": "fact", "claim": "Price is $5.",
            "sources": [{"url": url, "quote": quote, "primary": True}],
        }) + "\n")
        proc = run_tri("check", str(run))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        checks = [json.loads(ln) for ln in (run / "check.jsonl").read_text().splitlines() if ln.strip()]
        self.assertEqual(checks[0]["quotes"][0]["status"], "exact")


class EnvAndHttpTests(unittest.TestCase):
    def test_load_env_strips_inline_comments(self):
        with tempfile.TemporaryDirectory() as tmp:
            envf = Path(tmp) / "k.env"
            envf.write_text("PARALLEL_API_KEY=secretvalue # trailing comment\n")
            old = os.environ.get("PARALLEL_API_KEY")
            old_file = os.environ.get("TRIANGULATE_ENV_FILE")
            try:
                os.environ.pop("PARALLEL_API_KEY", None)
                os.environ["TRIANGULATE_ENV_FILE"] = str(envf)
                tri.load_env()
                self.assertEqual(os.environ.get("PARALLEL_API_KEY"), "secretvalue")
            finally:
                if old is None:
                    os.environ.pop("PARALLEL_API_KEY", None)
                else:
                    os.environ["PARALLEL_API_KEY"] = old
                if old_file is None:
                    os.environ.pop("TRIANGULATE_ENV_FILE", None)
                else:
                    os.environ["TRIANGULATE_ENV_FILE"] = old_file

    def test_read_jsonl_warns(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.jsonl"
            path.write_text('{"a":1}\nNOT JSON\n{"b":2}\n')
            rows = tri.read_jsonl(path)
            self.assertEqual(rows, [{"a": 1}, {"b": 2}])
            self.assertTrue(tri.jsonl_file_errors(path))

    def test_setup_keys_does_not_chmod_existing_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp) / "existing"
            parent.mkdir()
            os.chmod(parent, 0o755)
            before = stat.S_IMODE(parent.stat().st_mode)
            setup_keys.write_env(parent / ".env", {"PARALLEL_API_KEY": "x", "FIRECRAWL_API_KEY": ""})
            after = stat.S_IMODE(parent.stat().st_mode)
            self.assertEqual(before, after)

    def test_http_does_not_retry_post_timeout(self):
        calls = {"n": 0}

        def boom(*_a, **_k):
            calls["n"] += 1
            raise TimeoutError("timed out")

        with mock.patch("urllib.request.urlopen", side_effect=boom):
            result = tri.http("POST", "https://example.invalid/x", {}, {"a": 1}, timeout=1)
        self.assertIn("_error", result)
        self.assertEqual(calls["n"], 1)

    def test_doctor_strict_not_ready(self):
        env = os.environ.copy()
        env.pop("PARALLEL_API_KEY", None)
        env["TRIANGULATE_ENV_FILE"] = "/tmp/does-not-exist-triangulate.env"
        env["HOME"] = tempfile.mkdtemp()
        p = run_tri("doctor", "--strict", env=env)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("NOT READY", p.stdout)


def _write_verifiable_brief(run: Path) -> str:
    url = "https://example.com/sqlite"
    uid = tri.url_id(url)
    quote = "SQLite is a C-language library that implements a SQL database engine."
    (run / "pages" / f"{uid}.md").write_text(
        f"---\nurl: {url}\ntitle: 'SQLite'\ndate: 2026-01-01\nvia: fixture\n"
        f"fetched: 2026-01-01T00:00:00\n---\n\n{quote}\n"
    )
    tri.add_sources(run, [{"url": url, "title": "SQLite", "found_by": ["q1"]}])
    (run / "claims.jsonl").write_text(json.dumps({
        "id": "E-1", "importance": "key", "kind": "fact",
        "claim": "SQLite is a SQL library.",
        "sources": [{"url": url, "quote": quote, "primary": True}],
    }) + "\n")
    (run / "check.jsonl").write_text(json.dumps({
        "id": "E-1", "importance": "key", "kind": "fact",
        "independent_domains": 1,
        "quotes": [{"url": url, "status": "exact", "score": 1.0}],
        "flag": [], "primary_source": True,
    }) + "\n")
    (run / "spend.jsonl").write_text(json.dumps({
        "t": 0, "item": "search:fast", "usd": 0.001, "note": "q1",
    }) + "\n")
    (run / "brief.md").write_text(
        "# Q\n"
        "**Answer:** SQLite is a SQL library.\n\n"
        "## Findings\n"
        "1. **SQLite is a SQL library** (confidence: high). It is a C library. [1]\n"
        "## Sources\n"
        f"[1] SQLite, example.com, 2026. {url}\n\n"
        "---\n"
        "quick\n"
    )
    return url


class SearchBudgetFlushTests(unittest.TestCase):
    def test_mid_batch_budget_stop_still_registers_completed_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "c.json"
            cfg.write_text(json.dumps({
                "question": "Q", "mode": "quick",
                "budget": {"usd": 0.006, "minutes": 30, "pages": 8},
            }))
            run = Path(run_tri("run", str(cfg), "--root", str(root / "r")).stdout.strip())
            plan = root / "plan.json"
            plan.write_text(json.dumps([
                {"id": "q1", "objective": "first", "queries": ["sqlite"], "mode": "advanced"},
                {"id": "q2", "objective": "second", "queries": ["sqlite wal"], "mode": "advanced"},
            ]))

            def fake_par(path, body=None, method="POST", timeout=120):
                objective = (body or {}).get("objective", "hit")
                return {"results": [{
                    "url": f"https://example.com/{objective}",
                    "title": objective,
                    "excerpts": [f"{objective} excerpt"],
                }]}

            args = type("Args", (), {"run": str(run), "plan": str(plan), "top": 25, "force": False})()
            with mock.patch.object(tri, "par", side_effect=fake_par):
                with self.assertRaises(SystemExit) as ctx:
                    tri.cmd_search(args)
            self.assertIn("budget exceeded", str(ctx.exception))
            self.assertTrue((run / "search" / "q1.json").is_file())
            sources = [json.loads(ln) for ln in (run / "sources.jsonl").read_text().splitlines() if ln.strip()]
            urls = {row["url"] for row in sources}
            self.assertIn("https://example.com/first", urls)


class DeliveryTests(unittest.TestCase):
    def test_deliver_writes_done(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "c.json"
            out = root / "out"
            cfg.write_text(json.dumps({
                "question": "Q", "mode": "quick",
                "deliver": {"target_dir": str(out)},
            }))
            run = Path(run_tri("run", str(cfg), "--root", str(root / "r")).stdout.strip())
            _write_verifiable_brief(run)
            proc = run_tri("deliver", str(run))
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertTrue((out / "DONE").is_file())
            self.assertTrue((out / "brief.md").is_file())
            self.assertTrue((out / "state.json").is_file())

    def test_deliver_refuses_invalid_run_unless_forced(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "c.json"
            out = root / "out"
            forced = root / "forced"
            cfg.write_text(json.dumps({
                "question": "Q", "mode": "quick",
                "deliver": {"target_dir": str(out)},
            }))
            run = Path(run_tri("run", str(cfg), "--root", str(root / "r")).stdout.strip())
            (run / "brief.md").write_text("# Q\n**Answer:** yes.\n")
            refused = run_tri("deliver", str(run))
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn("deliver refused", refused.stderr + refused.stdout)
            self.assertFalse((out / "DONE").exists())
            forced_proc = run_tri("deliver", str(run), "--force", "--target", str(forced))
            self.assertEqual(forced_proc.returncode, 0, forced_proc.stdout + forced_proc.stderr)
            self.assertTrue((forced / "DONE").is_file())
            self.assertTrue((forced / "brief.md").is_file())


if __name__ == "__main__":
    unittest.main()
