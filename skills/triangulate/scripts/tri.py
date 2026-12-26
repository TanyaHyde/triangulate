#!/usr/bin/env python3
"""tri.py: the tool layer for the triangulate research skill.

Standard library only. Every command writes its raw output into the run folder
and prints a short summary, so the agent's context stays small.

Commands
  doctor                         check keys, Python, and last30days
  init <slug> [--mode M]         create a run folder, print its path
  search <run> <plan.json>       run many Parallel searches at once
  pulse <run> "<question>"       quick cited answer (Parallel Responses, low effort)
  task <run> "<question>"        start a Parallel deep-research Task (background)
  task-wait <run>                wait for open Tasks, save results and citations
  fetch <run> [urls...]          full page text: Parallel Extract, Firecrawl fallback (hard domains reverse that order)
  map <url> [--search term]      list pages on a site (Firecrawl)
  extract-json <run> <url> --prompt "..."   structured fields from one page (Firecrawl)
  claims <run>                   merge claims/*.jsonl into claims.jsonl
  check <run>                    merge claims, then quote check + source independence for every claim
  quote <run> <id|url> "<phrase>"  print the page's exact sentences matching a phrase
  status <run>                   elapsed time, estimated spend, counts
  verify <run>                   check run-folder integrity, quote math, and hand-offs
  l30                            print the last30days script path, if installed
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import difflib
import glob
import hashlib
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path

PARALLEL = "https://api.parallel.ai"
FIRECRAWL = "https://api.firecrawl.dev"

# Estimated USD per call. Real bills depend on your plan; these keep runs honest.
COST = {
    "search:fast": 0.001,
    "search:advanced": 0.005,
    "extract": 0.001,
    "pulse": 0.01,
    "task:lite": 0.005, "task:base": 0.01, "task:core": 0.025,
    "task:core2x": 0.05, "task:pro": 0.10, "task:ultra": 0.30,
    "firecrawl:credit": 0.005,
}
THIN_PAGE = 800  # chars; below this a fetch counts as failed and Firecrawl retries
HARD_DOMAINS = ("linkedin.com", "medium.com")  # Parallel often returns thin text; go straight to Firecrawl
# Social networks: Firecrawl bills ~30 credits per page and posts are last30days' job. Skipped unless --social.
SOCIAL_DOMAINS = ("x.com", "twitter.com", "instagram.com", "tiktok.com", "facebook.com", "threads.net")


# ---------- setup ----------

def load_env() -> None:
    """Fill missing keys from TRIANGULATE_ENV_FILE, ~/.config/triangulate/.env, then ./.env."""
    wanted = ("PARALLEL_API_KEY", "FIRECRAWL_API_KEY")
    paths: list[Path] = []
    override = os.environ.get("TRIANGULATE_ENV_FILE", "").strip()
    if override:
        paths.append(Path(override).expanduser())
    paths.extend((Path.home() / ".config/triangulate/.env", Path.cwd() / ".env"))
    seen: set[str] = set()
    for path in paths:
        keyp = str(path)
        if keyp in seen or not path.is_file():
            continue
        seen.add(keyp)
        for line in path.read_text(errors="ignore").splitlines():
            m = re.match(r"\s*(?:export\s+)?([A-Z_]+)\s*=\s*(.*)\s*$", line)
            if m and m.group(1) in wanted and not os.environ.get(m.group(1)):
                os.environ[m.group(1)] = m.group(2).strip().strip("'\"")


def key(name: str) -> str:
    v = os.environ.get(name, "")
    if not v:
        sys.exit(f"ERROR: {name} is not set. Run `tri.py doctor` for setup steps.")
    return v


def http(method: str, url: str, headers: dict, body: dict | None = None, timeout: int = 120) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json", **headers})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            msg = e.read().decode(errors="ignore")[:400]
            if e.code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(2 * (attempt + 1))
                continue
            return {"_error": f"HTTP {e.code}: {msg}"}
        except Exception as e:  # network, timeout, bad JSON
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
                continue
            return {"_error": f"{type(e).__name__}: {e}"}
    return {"_error": "unreachable"}


def par(path: str, body: dict | None = None, method: str = "POST", timeout: int = 120) -> dict:
    return http(method, PARALLEL + path, {"x-api-key": key("PARALLEL_API_KEY")}, body, timeout)


def fc(path: str, body: dict, timeout: int = 120) -> dict:
    headers = {}
    token = os.environ.get("FIRECRAWL_API_KEY", "")
    if token:
        headers["Authorization"] = "Bearer " + token
    return http("POST", FIRECRAWL + path, headers, body, timeout)


# ---------- run folder helpers ----------

def run_dir(p: str) -> Path:
    d = Path(p)
    if not (d / "run.json").is_file():
        sys.exit(f"ERROR: {d} is not a run folder (no run.json). Use `tri.py init` first.")
    return d


def spend(run: Path, item: str, usd: float, note: str = "") -> None:
    with RunLock(run), open(run / "spend.jsonl", "a") as f:
        f.write(json.dumps({"t": time.time(), "item": item, "usd": round(usd, 4), "note": note[:120]}) + "\n")


def norm_url(u: str) -> str:
    u = u.strip()
    u = re.sub(r"#.*$", "", u)
    u = re.sub(r"[?&](utm_[^=&]+|ref|fbclid|gclid)=[^&]*", "", u)
    return u.rstrip("/").replace("http://", "https://", 1)


def url_id(u: str) -> str:
    return hashlib.sha1(norm_url(u).encode()).hexdigest()[:12]


def domain(u: str) -> str:
    host = re.sub(r"^https?://", "", u).split("/")[0].split(":")[0].lower()
    host = re.sub(r"^www\.", "", host)
    parts = host.split(".")
    if len(parts) >= 3 and parts[-2] in ("co", "com", "org", "net", "ac", "gov", "edu") and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def read_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    out = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return out


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


class RunLock:
    """Exclusive lock on the run folder, so parallel subagents don't overwrite each other."""

    def __init__(self, run: Path):
        self.path = run / ".lock"

    def __enter__(self):
        self.f = open(self.path, "a")
        try:
            import fcntl
            fcntl.flock(self.f, fcntl.LOCK_EX)
        except ImportError:  # Windows: no lock, single-writer use only
            pass
        return self

    def __exit__(self, *exc):
        self.f.close()


def add_sources(run: Path, rows: list[dict]) -> int:
    with RunLock(run):
        return _add_sources(run, rows)


def _add_sources(run: Path, rows: list[dict]) -> int:
    """Merge candidate sources into sources.jsonl, deduped by URL. Returns count of new URLs."""
    path = run / "sources.jsonl"
    have = {r["id"]: r for r in read_jsonl(path)}
    new = 0
    for r in rows:
        if not r.get("url"):
            continue
        i = url_id(r["url"])
        if i in have:
            cur = have[i]
            cur["found_by"] = sorted(set(cur.get("found_by", [])) | set(r.get("found_by", [])))
            if not cur.get("date") and r.get("date"):
                cur["date"] = r["date"]
            if len(r.get("excerpt", "")) > len(cur.get("excerpt", "")):
                cur["excerpt"] = r["excerpt"]
        else:
            have[i] = {"id": i, "url": norm_url(r["url"]), "title": r.get("title", "")[:200],
                       "date": r.get("date"), "excerpt": r.get("excerpt", "")[:1500],
                       "found_by": r.get("found_by", []), "domain": domain(r["url"])}
            new += 1
    write_jsonl(path, list(have.values()))
    write_candidates(run)
    return new


def write_candidates(run: Path) -> None:
    """Keep candidates.txt in lockstep with sources.jsonl after every hand-off."""
    src = read_jsonl(run / "sources.jsonl")
    src.sort(key=lambda r: (-len(r.get("found_by", [])), r.get("date") is None))
    body = "\n".join(
        f"{r['id']}\t{r['url']}\t{r.get('date')}\t{','.join(r.get('found_by', []))}\t{r.get('title', '')}"
        for r in src
    )
    (run / "candidates.txt").write_text(body + ("\n" if src else ""))


# ---------- commands ----------

def find_l30() -> str | None:
    home = Path.home()
    # Grok Build / Cursor first, then leftover Claude Code install paths.
    pats = [
        str(home / ".cursor/skills/last30days/scripts/last30days.py"),
        str(home / ".cursor/plugins/cache/*/skills/last30days/scripts/last30days.py"),
        str(home / ".cursor/plugins/cache/*/*/skills/last30days/scripts/last30days.py"),
        str(home / ".cursor/plugins/cache/*/*/*/skills/last30days/scripts/last30days.py"),
        str(home / ".cursor/plugins/cache/*/*/*/*/skills/last30days/scripts/last30days.py"),
        str(home / ".agents/skills/last30days/scripts/last30days.py"),
        str(home / ".claude/skills/last30days/scripts/last30days.py"),
        str(home / ".claude/plugins/cache/*/last30days*/*/scripts/last30days.py"),
        str(home / ".claude/plugins/cache/*/*/*/skills/last30days/scripts/last30days.py"),
        str(home / ".claude/plugins/marketplaces/last30days*/scripts/last30days.py"),
    ]
    for p in pats:
        hits = sorted(glob.glob(p))
        if hits:
            return hits[-1]
    return None


def cmd_doctor(a) -> None:
    ok = True
    py_ok = sys.version_info >= (3, 12)
    print(f"python   {sys.version.split()[0]}  {'ok' if py_ok else 'NEED 3.12+'}")
    ok = ok and py_ok
    for name, where in (("PARALLEL_API_KEY", "https://platform.parallel.ai"),
                        ("FIRECRAWL_API_KEY", "https://www.firecrawl.dev/app/api-keys")):
        if os.environ.get(name):
            print(f"{name:18} set")
        else:
            ok = ok and name != "PARALLEL_API_KEY"
            extra = ""
            if name == "FIRECRAWL_API_KEY":
                extra = "  keyless scrape and JSON extract still work; map needs a key"
            print(f"{name:18} MISSING  get one at {where}, then add it to ~/.config/triangulate/.env{extra}")
    l30 = find_l30()
    print(f"last30days         {l30 or 'not found (optional: social layer is skipped). Install the last30days skill in Grok Build, or place last30days.py under ~/.cursor/skills/last30days/'}")
    if a.live:
        if os.environ.get("PARALLEL_API_KEY"):
            r = par("/v1/search", {"objective": "connectivity test", "search_queries": ["example domain"],
                                   "mode": "fast", "advanced_settings": {"max_results": 1}})
            print("parallel live      " + ("ok" if "results" in r else "FAIL " + r.get("_error", str(r))[:200]))
            ok = ok and "results" in r
        r = fc("/v2/scrape", {"url": "https://example.com", "formats": ["markdown"]})
        print("firecrawl live     " + ("ok" if r.get("success") else "FAIL " + r.get("_error", str(r))[:200]))
        # Firecrawl is optional: report live status, but do not flip overall readiness.
        if os.environ.get("FIRECRAWL_API_KEY"):
            mapped = fc("/v2/map", {"url": "https://example.com", "limit": 1})
            print("firecrawl map      " + ("ok" if mapped.get("success") else "FAIL " + mapped.get("_error", str(mapped))[:200]))
        else:
            print("firecrawl map      SKIP  map needs FIRECRAWL_API_KEY")
    print("READY" if ok else "NOT READY: Parallel is required. Firecrawl and last30days are optional but recommended.")
    if a.live and not ok:
        sys.exit(1)


def cmd_l30(a) -> None:
    p = find_l30()
    if not p:
        sys.exit("NOT_INSTALLED")
    print(p)


def cmd_init(a) -> None:
    slug = re.sub(r"[^a-z0-9]+", "-", a.slug.lower()).strip("-")[:50] or "run"
    d = Path(a.root) / f"{dt.date.today().isoformat()}-{slug}"
    for sub in ("search", "pages", "claims", "gaps", "plans", "verdicts", "social", "tasks"):
        (d / sub).mkdir(parents=True, exist_ok=True)
    if not (d / "run.json").exists():
        (d / "run.json").write_text(json.dumps({"slug": slug, "mode": a.mode, "started": time.time(),
                                                "started_iso": dt.datetime.now().isoformat(timespec="seconds")}, indent=2))
    print(d.resolve())


def _one_search(s: dict) -> tuple[dict, dict]:
    adv: dict = {"max_results": int(s.get("max_results", 10)),
                 "excerpt_settings": {"max_chars_per_result": int(s.get("excerpt_chars", 1200))}}
    policy = {}
    if s.get("after_date"):
        policy["after_date"] = s["after_date"]
    if s.get("include_domains"):
        policy["include_domains"] = s["include_domains"]
    policy["exclude_domains"] = s.get("exclude_domains", ["pinterest.com", "quora.com"])
    adv["source_policy"] = policy
    body = {"objective": s["objective"], "search_queries": s.get("queries", [])[:5],
            "mode": s.get("mode", "advanced"), "advanced_settings": adv}
    return s, par("/v1/search", body, timeout=60)


def cmd_search(a) -> None:
    run = run_dir(a.run)
    plan = json.loads(Path(a.plan).read_text())
    if isinstance(plan, dict):
        plan = plan.get("searches", [])
    seen_ids = {p.stem for p in (run / "search").glob("*.json")}
    plan = [s for s in plan if s.get("id") and s["id"] not in seen_ids] if not a.force else plan
    if not plan:
        print("nothing to run (all search ids already done)")
        return
    rows, errors, per = [], [], {}
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        for s, r in ex.map(_one_search, plan):
            mode = s.get("mode", "advanced")
            if "_error" in r:
                errors.append(f"{s['id']}: {r['_error'][:160]}")
                continue
            spend(run, f"search:{mode}", COST.get(f"search:{mode}", 0.005), s["id"])
            (run / "search" / f"{s['id']}.json").write_text(json.dumps({"spec": s, "response": r}, indent=1))
            res = r.get("results", [])
            per[s["id"]] = len(res)
            for x in res:
                rows.append({"url": x.get("url", ""), "title": x.get("title", ""), "date": x.get("publish_date"),
                             "excerpt": " … ".join(x.get("excerpts") or [])[:1500], "found_by": [s["id"]]})
    new = add_sources(run, rows)
    total = len(read_jsonl(run / "sources.jsonl"))
    print(f"searches run: {len(per)}  results: {sum(per.values())}  new unique URLs: {new}  total sources: {total}")
    for e in errors:
        print("ERROR " + e)
    _print_candidates(run, a.top, only=set(per))


def _print_candidates(run: Path, top: int, only: set | None = None) -> None:
    fetched = {p.stem for p in (run / "pages").glob("*.md")}
    src = read_jsonl(run / "sources.jsonl")
    all_src = list(src)
    if only:
        src = [r for r in src if set(r.get("found_by", [])) & only]
    src.sort(key=lambda r: (-len(r.get("found_by", [])), r.get("date") is None, -(int((r.get("date") or "0")[:4] or 0))))
    all_src.sort(key=lambda r: (-len(r.get("found_by", [])), r.get("date") is None))
    lines = []
    for r in src[:top]:
        mark = "*" if r["id"] in fetched else " "
        lines.append(f"{mark} {r['id']} | hits {len(r.get('found_by', []))} | {r.get('date') or '----------'} | "
                     f"{r['domain']} | {r.get('title', '')[:70]}")
    write_candidates(run)
    scope = "from these searches" if only else "overall"
    print(f"top {min(top, len(src))} candidates {scope} (* = already fetched; full list in candidates.txt):")
    print("\n".join(lines))


def cmd_pulse(a) -> None:
    run = run_dir(a.run)
    r = par("/v1/responses", {"model": "parallel", "input": a.question, "reasoning": {"effort": "low"}}, timeout=90)
    if "_error" in r:
        sys.exit("ERROR " + r["_error"])
    spend(run, "pulse", COST["pulse"], a.question)
    (run / "search" / "pulse.json").write_text(json.dumps(r, indent=1))
    text, urls = [], []
    for o in r.get("output", []):
        for c in o.get("content", []) or []:
            text.append(c.get("text", ""))
            for an in c.get("annotations", []) or []:
                if an.get("url"):
                    urls.append({"url": an["url"], "title": an.get("title", ""), "found_by": ["pulse"]})
    new = add_sources(run, urls)
    print("PULSE (orientation only, not evidence):")
    print(" ".join(text)[:1500])
    print(f"cited URLs: {len(urls)}  new: {new}")


def cmd_task(a) -> None:
    run = run_dir(a.run)
    body = {"input": a.question, "processor": a.processor,
            "task_spec": {"output_schema": a.schema or "A concise research answer with specific facts, numbers, dates, and named sources."}}
    r = par("/v1/tasks/runs", body)
    if "_error" in r or "run_id" not in r:
        sys.exit("ERROR " + r.get("_error", str(r))[:300])
    with open(run / "tasks" / "open.jsonl", "a") as f:
        f.write(json.dumps({"run_id": r["run_id"], "processor": a.processor, "question": a.question, "t": time.time()}) + "\n")
    print(f"task started: {r['run_id']} ({a.processor}). Collect it later with `task-wait`.")


def cmd_task_wait(a) -> None:
    run = run_dir(a.run)
    open_tasks = read_jsonl(run / "tasks" / "open.jsonl")
    done_ids = {p.stem for p in (run / "tasks").glob("trun_*.json")}
    pending = [t for t in open_tasks if t["run_id"] not in done_ids]
    if not pending:
        print("no open tasks")
        return
    deadline = time.time() + a.timeout

    def wait_one(t: dict) -> tuple[dict, dict]:
        while True:
            left = int(deadline - time.time())
            if left <= 0:
                return t, {"_error": "timeout"}
            r = par(f"/v1/tasks/runs/{t['run_id']}/result?timeout={min(left, 300)}", method="GET", timeout=min(left, 300) + 30)
            status = (r.get("run") or {}).get("status")
            if status == "completed":
                return t, r
            if status in ("failed", "cancelled"):
                return t, {"_error": status}
            if "_error" in r and "HTTP 408" not in r["_error"] and "timeout" not in r["_error"].lower():
                return t, r

    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        for t, r in ex.map(wait_one, pending):
            if "_error" in r:
                print(f"task {t['run_id']} NOT DONE: {r['_error'][:200]}")
                continue
            spend(run, f"task:{t['processor']}", COST.get(f"task:{t['processor']}", 0.1), t["question"])
            (run / "tasks" / f"{t['run_id']}.json").write_text(json.dumps(r, indent=1))
            out = r.get("output", {})
            content = out.get("content")
            content = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
            (run / "tasks" / f"{t['run_id']}.md").write_text(f"# Task: {t['question']}\n\n{content}\n")
            rows = []
            for b in out.get("basis", []) or []:
                for c in b.get("citations", []) or []:
                    rows.append({"url": c.get("url", ""), "title": c.get("title", ""),
                                 "excerpt": " … ".join(c.get("excerpts") or []), "found_by": [f"task:{t['run_id'][-6:]}"]})
            new = add_sources(run, rows)
            print(f"task {t['run_id']} done: {len(content)} chars -> tasks/{t['run_id']}.md, citations {len(rows)}, new URLs {new}")


def _save_page(run: Path, url: str, title: str, date, text: str, via: str) -> Path:
    p = run / "pages" / f"{url_id(url)}.md"
    p.write_text(f"---\nurl: {norm_url(url)}\ntitle: {title!r}\ndate: {date}\nvia: {via}\n"
                 f"fetched: {dt.datetime.now().isoformat(timespec='seconds')}\n---\n\n{text}")
    return p


def _firecrawl_page(url: str) -> tuple[str, dict]:
    r = fc("/v2/scrape", {"url": url, "formats": ["markdown"], "onlyMainContent": True, "timeout": 60000}, timeout=90)
    return url, r


def fetch_urls(run: Path, urls: list[str], objective: str = "", social: bool = False) -> list[tuple[str, str, int]]:
    """Fetch full text for URLs not already in pages/. Returns (url, via, chars)."""
    src = {r["id"]: r for r in read_jsonl(run / "sources.jsonl")}
    todo = [u for u in dict.fromkeys(norm_url(u) for u in urls) if not (run / "pages" / f"{url_id(u)}.md").exists()]
    results: list[tuple[str, str, int]] = []
    if not social:
        results += [(u, "SKIPPED social (use last30days, or --social)", 0) for u in todo if domain(u) in SOCIAL_DOMAINS]
        todo = [u for u in todo if domain(u) not in SOCIAL_DOMAINS]
    retry: list[str] = []
    have_fc = True  # scrape works keyless; a key raises limits and unlocks map
    have_par = bool(os.environ.get("PARALLEL_API_KEY"))
    hard = [u for u in todo if domain(u) in HARD_DOMAINS]
    easy = [u for u in todo if domain(u) not in HARD_DOMAINS]
    hard_failed: list[str] = []
    if hard and have_fc:
        with cf.ThreadPoolExecutor(max_workers=5) as ex:
            for u, r in ex.map(_firecrawl_page, hard):
                d = r.get("data") or {}
                text = d.get("markdown") or ""
                credits = (d.get("metadata") or {}).get("creditsUsed", 1)
                if r.get("success"):
                    spend(run, "firecrawl:scrape", COST["firecrawl:credit"] * credits, u)
                if r.get("success") and len(text) >= 200:
                    meta = d.get("metadata") or {}
                    s = src.get(url_id(u), {})
                    _save_page(run, u, meta.get("title", s.get("title", "")), s.get("date") or meta.get("publishedTime"), text, "firecrawl")
                    results.append((u, "firecrawl", len(text)))
                else:
                    hard_failed.append(u)
    else:
        hard_failed = list(hard)
    extract = easy + hard_failed
    if have_par:
        for i in range(0, len(extract), 10):
            batch = extract[i:i + 10]
            body = {"urls": batch, "advanced_settings": {"full_content": {"max_chars_per_result": 60000}}}
            if objective:
                body["objective"] = objective
            r = par("/v1/extract", body, timeout=120)
            if "_error" in r:
                retry += batch
                continue
            spend(run, "extract", COST["extract"] * len(batch), f"{len(batch)} urls")
            got = set()
            for x in r.get("results", []):
                u = norm_url(x.get("url", ""))
                text = x.get("full_content") or "\n\n".join(x.get("excerpts") or [])
                if len(text) >= THIN_PAGE:
                    _save_page(run, u, x.get("title", ""), x.get("publish_date"), text, "parallel-extract")
                    results.append((u, "parallel", len(text)))
                    got.add(u)
            retry += [u for u in batch if u not in got]
    else:
        retry += extract
    # Hard domains already tried Firecrawl; only easy URLs get a Firecrawl retry.
    fc_retry = [u for u in retry if domain(u) not in HARD_DOMAINS]
    hard_still = [u for u in retry if domain(u) in HARD_DOMAINS]
    if fc_retry and have_fc:
        with cf.ThreadPoolExecutor(max_workers=5) as ex:
            for u, r in ex.map(_firecrawl_page, fc_retry):
                d = r.get("data") or {}
                text = d.get("markdown") or ""
                credits = (d.get("metadata") or {}).get("creditsUsed", 1)
                if r.get("success"):
                    spend(run, "firecrawl:scrape", COST["firecrawl:credit"] * credits, u)
                if r.get("success") and len(text) >= 200:
                    meta = d.get("metadata") or {}
                    s = src.get(url_id(u), {})
                    _save_page(run, u, meta.get("title", s.get("title", "")), s.get("date") or meta.get("publishedTime"), text, "firecrawl")
                    results.append((u, "firecrawl", len(text)))
                else:
                    results.append((u, "FAILED " + (r.get("_error") or r.get("error") or "thin page")[:80], 0))
    elif fc_retry:
        results += [(u, "FAILED (Firecrawl fallback unavailable)", 0) for u in fc_retry]
    results += [(u, "FAILED (Firecrawl then Parallel)", 0) for u in hard_still]
    add_sources(run, [{"url": u, "found_by": ["fetch"]} for u, via, n in results if n])
    return results


def cmd_fetch(a) -> None:
    run = run_dir(a.run)
    urls = list(a.urls)
    if a.ids:
        src = {r["id"]: r["url"] for r in read_jsonl(run / "sources.jsonl")}
        for i in [x for chunk in a.ids for x in chunk.split(",") if x.strip()]:
            if i.strip() in src:
                urls.append(src[i.strip()])
            else:
                print(f"unknown source id {i}")
    if a.file:
        urls += [l.split()[0] for l in Path(a.file).read_text().splitlines() if l.strip().startswith("http")]
    if not urls:
        sys.exit("give URLs, --ids, or --file")
    res = fetch_urls(run, urls, a.objective or "", a.social)
    cached = len(set(norm_url(u) for u in urls)) - len(res)
    for u, via, n in res:
        print(f"{url_id(u)} | {via:16} | {n:>6} chars | {u[:100]}")
    if cached > 0:
        print(f"{cached} URL(s) already fetched (cache hit)")


def cmd_map(a) -> None:
    if not os.environ.get("FIRECRAWL_API_KEY"):
        sys.exit("ERROR: map needs FIRECRAWL_API_KEY. Keyless Firecrawl supports scrape and JSON extract only.")
    body = {"url": a.url, "limit": a.limit}
    if a.search:
        body["search"] = a.search
    r = fc("/v2/map", body)
    if "_error" in r:
        sys.exit("ERROR " + r["_error"])
    for l in r.get("links", [])[:a.limit]:
        if isinstance(l, dict):
            print(f"{l.get('url')} | {(l.get('title') or '')[:80]}")
        else:
            print(l)


def cmd_extract_json(a) -> None:
    run = run_dir(a.run)
    fmt = {"type": "json", "prompt": a.prompt}
    if a.schema:
        fmt["schema"] = json.loads(Path(a.schema).read_text())
    r = fc("/v2/scrape", {"url": a.url, "formats": [fmt], "onlyMainContent": True}, timeout=120)
    if not r.get("success"):
        sys.exit("ERROR " + (r.get("_error") or r.get("error") or str(r))[:300])
    d = r.get("data") or {}
    spend(run, "firecrawl:json", COST["firecrawl:credit"] * (d.get("metadata") or {}).get("creditsUsed", 5), a.url)
    out = run / "pages" / f"{url_id(a.url)}.json"
    out.write_text(json.dumps({"url": a.url, "prompt": a.prompt, "data": d.get("json")}, indent=1, ensure_ascii=False))
    print(json.dumps(d.get("json"), ensure_ascii=False)[:3000])
    print(f"saved -> {out}")


def cmd_claims(a) -> None:
    merge_claims(run_dir(a.run), verbose=True)


def merge_claims(run: Path, verbose: bool = False) -> list[dict]:
    rows: dict[str, dict] = {}
    for f in sorted((run / "claims").glob("*.jsonl")):
        for r in read_jsonl(f):
            cid = r.get("id") or f"{f.stem}-{len(rows)}"
            r["id"] = cid
            r["from"] = f.stem
            rows[cid] = r
    write_jsonl(run / "claims.jsonl", list(rows.values()))
    if verbose:
        key_n = sum(1 for r in rows.values() if r.get("importance") == "key")
        print(f"claims merged: {len(rows)} (key: {key_n}) -> claims.jsonl")
    return list(rows.values())


# ---------- quote check ----------

def _norm_text(s: str) -> str:
    s = unicodedata.normalize("NFKC", s)
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    s = s.replace("—", "-").replace("–", "-").lower()
    s = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", s)  # markdown links -> text
    s = re.sub(r"[^a-z0-9%$.,'\- ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _numbers(s: str) -> set[str]:
    return {n.replace(",", "") for n in re.findall(r"\d[\d,]*(?:\.\d+)?", s)}


def quote_status(quote: str, page: str) -> tuple[str, float]:
    q, p = _norm_text(quote), _norm_text(page)
    if not q:
        return "no-quote", 0.0
    missing_nums = _numbers(q) - _numbers(p)
    if q in p:
        return "exact", 1.0
    qw, pw = q.split(), p.split()
    if not pw:
        return "missing", 0.0
    anchors = sorted(set(qw), key=len, reverse=True)[:3]
    best = 0.0
    n = len(qw)
    for anc in anchors:
        for i, w in enumerate(pw):
            if w != anc:
                continue
            j = qw.index(anc)
            for shift in (-2, -1, 0, 1, 2):
                start = max(0, i - j + shift)
                for length in (n - 1, n, n + 1):
                    window = " ".join(pw[start:start + max(length, 1)])
                    best = max(best, difflib.SequenceMatcher(None, q, window).ratio())
            if best > 0.97:
                break
    if missing_nums:
        return "number-mismatch", best
    if best >= 0.85:
        return "close", best
    if best >= 0.6:
        return "paraphrase", best
    return "missing", best


def cmd_quote(a) -> None:
    """Print the page sentences that best match a phrase, verbatim, ready to paste as a quote."""
    run = run_dir(a.run)
    ref = a.source
    page_p = run / "pages" / f"{ref if re.fullmatch(r'[0-9a-f]{12}', ref) else url_id(ref)}.md"
    if not page_p.exists():
        sys.exit(f"page not fetched: {ref}. Run `tri.py fetch` first.")
    text = page_p.read_text(errors="ignore").split("---", 2)[-1]
    sents = [re.sub(r"\s+", " ", x).strip() for x in re.split(r"(?<=[.!?])\s+|\n\s*\n", text)]
    sents = [x for x in sents if 20 <= len(x) <= 600]
    want = _norm_text(a.phrase)
    wset = set(want.split())
    def score(x: str) -> float:
        n = _norm_text(x)
        overlap = len(wset & set(n.split())) / max(len(wset), 1)
        return overlap + difflib.SequenceMatcher(None, want, n[:len(want) * 2]).ratio() * 0.5
    for x in sorted(sents, key=score, reverse=True)[:a.n]:
        print(x[:400])
        print("--")


def cmd_check(a) -> None:
    run = run_dir(a.run)
    claims = merge_claims(run)
    if not claims:
        sys.exit("no claims yet: analysts write claims/<id>.jsonl first.")
    need = [s["url"] for c in claims for s in c.get("sources", []) if s.get("url") and s.get("via") != "social"]
    fetch_urls(run, need)  # cache hits are free
    out, flagged = [], []
    for c in claims:
        checks, domains, primary = [], set(), False
        for s in c.get("sources", []):
            u = s.get("url", "")
            if s.get("via") == "social":
                checks.append({"url": u, "status": "social", "score": None})
                continue
            page_p = run / "pages" / f"{url_id(u)}.md"
            page = page_p.read_text(errors="ignore") if page_p.exists() else ""
            st, score = quote_status(s.get("quote", ""), page) if page else ("page-unavailable", 0.0)
            checks.append({"url": u, "status": st, "score": round(score, 2)})
            if st in ("exact", "close"):
                domains.add(domain(u))
                primary = primary or bool(s.get("primary"))
        row = {"id": c["id"], "importance": c.get("importance", "support"), "kind": c.get("kind", "fact"),
               "independent_domains": len(domains), "quotes": checks}
        bad = [x for x in checks if x["status"] not in ("exact", "close", "social")]
        row["flag"] = []
        if bad:
            row["flag"].append("quote:" + ",".join(sorted({x["status"] for x in bad})))
        row["primary_source"] = primary
        if c.get("kind") == "opinion" and any(x["status"] == "social" for x in checks):
            pass  # opinion backed by social posts: no site count needed
        elif primary:
            pass  # a confirmed primary source (official docs, filing, paper) stands on its own
        elif len(domains) < 2:
            row["flag"].append("single-source" if domains else "no-confirmed-source")
        out.append(row)
        if row["flag"]:
            flagged.append(row)
    write_jsonl(run / "check.jsonl", out)
    ok = len(out) - len(flagged)
    print(f"claims checked: {len(out)}  clean (quotes match + primary source or 2+ independent sites): {ok}  flagged: {len(flagged)}")
    for r in sorted(flagged, key=lambda r: r["importance"] != "key"):
        print(f"{r['id']:8} {r['importance']:7} {r['kind']:9} sites={r['independent_domains']}  {' | '.join(r['flag'])}")
    print("details -> check.jsonl")


def cmd_status(a) -> None:
    run = run_dir(a.run)
    meta = json.loads((run / "run.json").read_text())
    mins = (time.time() - meta["started"]) / 60
    sp = read_jsonl(run / "spend.jsonl")
    by: dict[str, float] = {}
    for s in sp:
        k = s["item"].split(":")[0]
        by[k] = by.get(k, 0) + s["usd"]
    total = sum(by.values())
    pages = len(list((run / "pages").glob("*.md")))
    print(f"mode {meta.get('mode')}  elapsed {mins:.1f} min  est. spend ${total:.3f}  "
          f"({', '.join(f'{k} ${v:.3f}' for k, v in sorted(by.items()))})")
    print(f"sources {len(read_jsonl(run / 'sources.jsonl'))}  pages read {pages}  "
          f"claims {len(read_jsonl(run / 'claims.jsonl'))}  searches {len(list((run / 'search').glob('*.json')))}")


_BRIEF_URL_RE = re.compile(r"""https?://[^\s<>"'`)\]\}]+""")
_URL_TRAIL = ".,;:!?\"'`"


def clean_cited_url(u: str) -> str:
    """Strip trailing quotes and punctuation that a brief URL match may keep."""
    return u.strip().rstrip(_URL_TRAIL)


def fetched_page_ids(run: Path) -> set[str]:
    """Source ids that have a fetched markdown page or JSON extract."""
    pages = run / "pages"
    return {p.stem for p in pages.glob("*.md")} | {p.stem for p in pages.glob("*.json")}


def cmd_verify(a) -> None:
    """Fail closed on mixed IDs, spend drift, quote mismatches, and broken hand-offs."""
    run = run_dir(a.run)
    errors: list[str] = []
    warns: list[str] = []
    sources = read_jsonl(run / "sources.jsonl")
    src_ids = []
    for s in sources:
        u = s.get("url", "")
        expect = url_id(u) if u else ""
        if s.get("id") != expect:
            errors.append(f"source id drift: {s.get('id')} != {expect} for {u[:80]}")
        src_ids.append(s.get("id"))
    if len(src_ids) != len(set(src_ids)):
        errors.append("duplicate source ids in sources.jsonl")
    cand = run / "candidates.txt"
    if sources and not cand.is_file():
        errors.append("candidates.txt missing while sources.jsonl is non-empty")
    elif cand.is_file():
        lines = [ln for ln in cand.read_text().splitlines() if ln.strip()]
        if len(lines) != len(sources):
            errors.append(f"candidates.txt has {len(lines)} rows, sources.jsonl has {len(sources)}")
        cand_ids = []
        for ln in lines:
            parts = ln.split("\t")
            if len(parts) < 2 or parts[0] != url_id(parts[1]):
                errors.append("candidates.txt row does not match url_id")
                break
            cand_ids.append(parts[0])
        else:
            if set(cand_ids) != set(src_ids):
                errors.append("candidates.txt source ids do not match sources.jsonl")
    pages = list((run / "pages").glob("*.md"))
    json_pages = list((run / "pages").glob("*.json"))
    fetched_ids = fetched_page_ids(run)
    for p in pages:
        text = p.read_text(errors="ignore")
        m = re.search(r"^url:\s+(\S+)", text, re.M)
        if not m:
            errors.append(f"page {p.name} has no url frontmatter")
            continue
        if p.stem != url_id(m.group(1)):
            errors.append(f"page {p.name} filename does not match url_id")
    for p in json_pages:
        try:
            data = json.loads(p.read_text())
        except json.JSONDecodeError:
            errors.append(f"page {p.name} is not valid JSON")
            continue
        u = data.get("url") or ""
        if not u:
            errors.append(f"page {p.name} has no url")
            continue
        if p.stem != url_id(u):
            errors.append(f"page {p.name} filename does not match url_id")
    claims = read_jsonl(run / "claims.jsonl")
    checks = {r["id"]: r for r in read_jsonl(run / "check.jsonl")}
    brief = run / "brief.md"
    if claims and not checks:
        msg = "claims.jsonl present but check.jsonl missing: run `tri check`"
        (errors if brief.is_file() else warns).append(msg)
    if checks and len(checks) != len(claims):
        errors.append(f"check.jsonl has {len(checks)} rows, claims.jsonl has {len(claims)}")
    for c in claims:
        for s in c.get("sources", []):
            u = s.get("url", "")
            if s.get("via") == "social" or not u:
                continue
            page_p = run / "pages" / f"{url_id(u)}.md"
            if not page_p.exists():
                errors.append(f"claim {c.get('id')} cites unfetched {u[:80]}")
                continue
            st, _ = quote_status(s.get("quote", ""), page_p.read_text(errors="ignore"))
            row = checks.get(c.get("id"))
            if row:
                recorded = next((q.get("status") for q in row.get("quotes", []) if q.get("url") == u), None)
                if recorded and recorded != st:
                    errors.append(f"claim {c.get('id')} quote status drifted: check={recorded} now={st}")
    spend_rows = read_jsonl(run / "spend.jsonl")
    total = 0.0
    for s in spend_rows:
        try:
            total += float(s["usd"])
        except (KeyError, TypeError, ValueError):
            errors.append("spend.jsonl has a non-numeric usd value")
            break
    verdict_ids = set()
    for f in (run / "verdicts").glob("*.jsonl"):
        for v in read_jsonl(f):
            verdict_ids.add(v.get("id"))
            if claims and v.get("id") not in {c.get("id") for c in claims}:
                errors.append(f"verdict {v.get('id')} has no matching claim")
    if brief.is_file():
        body = brief.read_text(errors="ignore")
        if "**Answer:**" not in body:
            errors.append("brief.md is missing the Answer line")
        if "## Sources" not in body:
            errors.append("brief.md is missing the Sources section")
        if "confidence:" not in body:
            errors.append("brief.md is missing confidence labels")
        cited = {clean_cited_url(u) for u in _BRIEF_URL_RE.findall(body)}
        missing = [u for u in cited if url_id(u) not in fetched_ids]
        if missing:
            errors.append(f"brief cites {len(missing)} URL(s) that were not fetched")
    for p in (run / "search").glob("*.json"):
        try:
            spec = json.loads(p.read_text()).get("spec") or {}
        except json.JSONDecodeError:
            errors.append(f"search/{p.name} is not valid JSON")
            continue
        if spec.get("id") and spec.get("id") != p.stem:
            errors.append(f"search/{p.name} id {spec.get('id')} does not match filename")
    social_files = list((run / "social").glob("*"))
    if social_files:
        blob = "\n".join(p.read_text(errors="ignore") for p in social_files if p.is_file() and p.suffix in {".md", ".txt", ""})
        if "Sources: none" in blob or "No candidates survived" in blob:
            warns.append("social output says the run produced no sources")
            if brief.is_file():
                body = brief.read_text(errors="ignore")
                if not re.search(r"Partial:.*(?:last30days|social)", body, re.I):
                    errors.append("last30days failed or returned no sources; brief is missing a Partial: note")
        elif "## Partial Coverage" in blob or "Some sources failed:" in blob:
            warns.append("social coverage is partial; name the failed sources in the brief")
    print(f"verify sources {len(sources)}  pages {len(pages) + len(json_pages)}  claims {len(claims)}  "
          f"checks {len(checks)}  verdicts {len(verdict_ids)}  spend ${total:.3f}")
    for w in warns:
        print("WARN " + w)
    for e in errors:
        print("FAIL " + e)
    if errors:
        sys.exit(f"VERIFY FAIL  {len(errors)} error(s), {len(warns)} warning(s)")
    print(f"VERIFY OK  {len(warns)} warning(s)")


def main() -> None:
    load_env()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("doctor"); s.add_argument("--live", action="store_true"); s.set_defaults(f=cmd_doctor)
    s = sub.add_parser("l30"); s.set_defaults(f=cmd_l30)
    s = sub.add_parser("init"); s.add_argument("slug"); s.add_argument("--mode", default="standard")
    s.add_argument("--root", default="research"); s.set_defaults(f=cmd_init)
    s = sub.add_parser("search"); s.add_argument("run"); s.add_argument("plan")
    s.add_argument("--top", type=int, default=25); s.add_argument("--force", action="store_true"); s.set_defaults(f=cmd_search)
    s = sub.add_parser("pulse"); s.add_argument("run"); s.add_argument("question"); s.set_defaults(f=cmd_pulse)
    s = sub.add_parser("task"); s.add_argument("run"); s.add_argument("question")
    s.add_argument("--processor", default="core"); s.add_argument("--schema"); s.set_defaults(f=cmd_task)
    s = sub.add_parser("task-wait"); s.add_argument("run"); s.add_argument("--timeout", type=int, default=120)
    s.set_defaults(f=cmd_task_wait)
    s = sub.add_parser("fetch"); s.add_argument("run"); s.add_argument("urls", nargs="*")
    s.add_argument("--ids", nargs="+", help="source ids, comma- or space-separated"); s.add_argument("--file"); s.add_argument("--objective")
    s.add_argument("--social", action="store_true", help="also fetch x.com etc. via Firecrawl (~30 credits each)")
    s.set_defaults(f=cmd_fetch)
    s = sub.add_parser("map"); s.add_argument("url"); s.add_argument("--search"); s.add_argument("--limit", type=int, default=20)
    s.set_defaults(f=cmd_map)
    s = sub.add_parser("extract-json"); s.add_argument("run"); s.add_argument("url"); s.add_argument("--prompt", required=True)
    s.add_argument("--schema"); s.set_defaults(f=cmd_extract_json)
    s = sub.add_parser("claims"); s.add_argument("run"); s.set_defaults(f=cmd_claims)
    s = sub.add_parser("check"); s.add_argument("run"); s.set_defaults(f=cmd_check)
    s = sub.add_parser("quote"); s.add_argument("run"); s.add_argument("source", help="source id or URL")
    s.add_argument("phrase"); s.add_argument("-n", type=int, default=3); s.set_defaults(f=cmd_quote)
    s = sub.add_parser("status"); s.add_argument("run"); s.set_defaults(f=cmd_status)
    s = sub.add_parser("verify"); s.add_argument("run"); s.set_defaults(f=cmd_verify)
    a = ap.parse_args()
    a.f(a)


if __name__ == "__main__":
    main()
