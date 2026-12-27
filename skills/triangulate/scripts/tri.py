#!/usr/bin/env python3
"""tri.py: the tool layer for the triangulate research skill.

Standard library only. Every command writes its raw output into the run folder
and prints a short summary, so the agent's context stays small.

Commands
  doctor [--live] [--strict]     check keys, Python, and last30days
  init <slug> [--mode M]         create a run folder, print its path
  run <config>                   start a config-driven run (JSON or YAML subset)
  resume <run>                   print the next phase and remaining work
  mark <run> <phase>             advance the resumable phase state machine
  search <run> <plan.json>       run many Parallel searches at once
  pulse <run> "<question>"       quick cited answer (Parallel Responses, low effort)
  task <run> "<question>"        start a Parallel deep-research Task (background)
  task-wait <run>                wait for open Tasks, save results and citations
  fetch <run> [urls...]          full page text: Parallel Extract, Firecrawl fallback
  map <url> [--search term]      list pages on a site (Firecrawl)
  extract-json <run> <url> --prompt "..."   structured fields from one page (Firecrawl)
  claims <run>                   merge claims/*.jsonl into claims.jsonl
  check <run>                    merge claims, then quote check + source independence
  quote <run> <id|url> "<phrase>"  print the page's exact sentences matching a phrase
  status <run> [--json]          elapsed time, estimated spend, counts, phase
  verify <run>                   fail-closed integrity, quote math, citations, verdicts
  deliver <run>                  copy artifacts, write DONE, optional webhook/notify
  engine <run> <name>            record engine status in engines.json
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
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.request
from email.utils import parsedate_to_datetime
from pathlib import Path

PARALLEL = "https://api.parallel.ai"
FIRECRAWL = "https://api.firecrawl.dev"

COST = {
    "search:fast": 0.001,
    "search:advanced": 0.005,
    "extract": 0.001,
    "pulse": 0.01,
    "task:lite": 0.005, "task:base": 0.01, "task:core": 0.025,
    "task:core2x": 0.05, "task:pro": 0.10, "task:ultra": 0.30,
    "firecrawl:credit": 0.005,
}
THIN_PAGE = 800
HARD_DOMAINS = ("linkedin.com", "medium.com")
SOCIAL_DOMAINS = ("x.com", "twitter.com", "instagram.com", "tiktok.com", "facebook.com", "threads.net")

MODES = ("quick", "standard", "deep")
LENSES = ("evidence", "counter", "pulse")
PHASES = ("scoped", "swept", "researched", "checked", "verified", "briefed", "delivered")
SEARCH_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
MODE_BUDGET = {
    "quick": {"usd": 0.10, "minutes": 5, "pages": 8},
    "standard": {"usd": 0.50, "minutes": 15, "pages": 20},
    "deep": {"usd": 2.00, "minutes": 35, "pages": 40},
}
RUN_SUBDIRS = (
    "search", "pages", "claims", "gaps", "plans", "verdicts",
    "social", "tasks", "coverage",
)
DELIVER_FILES = ("brief.md", "claims.jsonl", "check.jsonl", "state.json", "engines.json")
RETRY_HTTP = {429, 500, 502, 503, 504}
JSONL_WARNINGS: list[str] = []


# ---------- setup ----------

def _strip_env_value(raw: str) -> str:
    raw = raw.strip()
    if not raw:
        return ""
    if raw[0] in "'\"":
        q = raw[0]
        end = raw.find(q, 1)
        return raw[1:end] if end != -1 else raw[1:]
    if " #" in raw:
        raw = raw.split(" #", 1)[0]
    return raw.strip().strip("'\"")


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
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            m = re.match(r"\s*(?:export\s+)?([A-Z_]+)\s*=\s*(.*)$", line)
            if m and m.group(1) in wanted and not os.environ.get(m.group(1)):
                os.environ[m.group(1)] = _strip_env_value(m.group(2))


def key(name: str) -> str:
    v = os.environ.get(name, "")
    if not v:
        sys.exit(f"ERROR: {name} is not set. Run `tri.py doctor` for setup steps.")
    return v


def _retry_after_seconds(headers, attempt: int) -> float:
    raw = ""
    if headers is not None:
        raw = headers.get("Retry-After") or headers.get("retry-after") or ""
    raw = str(raw).strip()
    if raw:
        try:
            return max(0.0, float(raw))
        except ValueError:
            try:
                when = parsedate_to_datetime(raw)
                if when.tzinfo is None:
                    when = when.replace(tzinfo=dt.timezone.utc)
                return max(0.0, (when - dt.datetime.now(dt.timezone.utc)).total_seconds())
            except (TypeError, ValueError, OverflowError):
                pass
    return float(2 * (attempt + 1))


def http(method: str, url: str, headers: dict, body: dict | None = None, timeout: int = 120) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    method_u = method.upper()
    idempotent = method_u in ("GET", "HEAD", "OPTIONS")
    last_headers = None
    for attempt in range(3):
        req = urllib.request.Request(url, data=data, method=method_u,
                                     headers={"Content-Type": "application/json", **headers})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                last_headers = r.headers
                return json.loads(r.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            msg = e.read().decode(errors="ignore")[:400]
            if e.code in RETRY_HTTP and attempt < 2:
                time.sleep(_retry_after_seconds(e.headers, attempt))
                continue
            return {"_error": f"HTTP {e.code}: {msg}"}
        except Exception as e:  # network, timeout, bad JSON
            timed_out = isinstance(e, TimeoutError) or "timed out" in str(e).lower()
            if timed_out and not idempotent:
                return {"_error": f"{type(e).__name__}: {e}"}
            if attempt < 2:
                time.sleep(_retry_after_seconds(last_headers, attempt))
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


# ---------- files, locks, jsonl ----------

def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_jsonl(path: Path, *, strict: bool = False) -> list[dict]:
    if not path.is_file():
        return []
    out = []
    for i, line in enumerate(path.read_text(errors="ignore").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as e:
            msg = f"malformed JSONL {path}:{i}: {e.msg}"
            print("WARN " + msg, file=sys.stderr)
            JSONL_WARNINGS.append(msg)
            if strict:
                raise ValueError(msg) from e
            continue
        if not isinstance(row, dict):
            msg = f"malformed JSONL {path}:{i}: expected an object"
            print("WARN " + msg, file=sys.stderr)
            JSONL_WARNINGS.append(msg)
            if strict:
                raise ValueError(msg)
            continue
        out.append(row)
    return out


def write_jsonl(path: Path, rows: list[dict]) -> None:
    atomic_write(path, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def jsonl_file_errors(path: Path) -> list[str]:
    if not path.is_file():
        return []
    errors = []
    for i, line in enumerate(path.read_text(errors="ignore").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as e:
            errors.append(f"malformed JSONL {path.name}:{i}: {e.msg}")
            continue
        if not isinstance(row, dict):
            errors.append(f"malformed JSONL {path.name}:{i}: expected an object")
    return errors


class RunLock:
    """Exclusive lock on the run folder, so parallel subagents don't overwrite each other."""

    def __init__(self, run: Path):
        self.path = run / ".lock"

    def __enter__(self):
        self.f = open(self.path, "a")
        try:
            import fcntl
            fcntl.flock(self.f, fcntl.LOCK_EX)
        except ImportError:
            pass
        return self

    def __exit__(self, *exc):
        self.f.close()


# ---------- run folder helpers ----------

def run_dir(p: str) -> Path:
    d = Path(p)
    if not (d / "run.json").is_file():
        sys.exit(f"ERROR: {d} is not a run folder (no run.json). Use `tri.py init` or `tri.py run` first.")
    return d


def load_run_meta(run: Path) -> dict:
    try:
        return json.loads((run / "run.json").read_text())
    except json.JSONDecodeError:
        sys.exit(f"ERROR: {run / 'run.json'} is not valid JSON")


def save_run_meta(run: Path, meta: dict) -> None:
    atomic_write(run / "run.json", json.dumps(meta, indent=2, ensure_ascii=False) + "\n")


def load_state(run: Path) -> dict:
    path = run / "state.json"
    if not path.is_file():
        meta = load_run_meta(run)
        return {
            "phase": "scoped",
            "mode": meta.get("mode", "standard"),
            "updated": dt.datetime.now().isoformat(timespec="seconds"),
            "history": ["scoped"],
        }
    try:
        return json.loads(path.read_text())
    except json.JSONDecodeError:
        sys.exit(f"ERROR: {path} is not valid JSON")


def save_state(run: Path, state: dict) -> None:
    state["updated"] = dt.datetime.now().isoformat(timespec="seconds")
    atomic_write(run / "state.json", json.dumps(state, indent=2, ensure_ascii=False) + "\n")


def advance_phase(run: Path, phase: str, *, force: bool = False) -> dict:
    if phase not in PHASES:
        sys.exit(f"ERROR: unknown phase {phase!r}. Use one of: {', '.join(PHASES)}")
    state = load_state(run)
    current = state.get("phase", "scoped")
    if current not in PHASES:
        current = "scoped"
    cur_i, new_i = PHASES.index(current), PHASES.index(phase)
    if new_i < cur_i and not force:
        sys.exit(f"ERROR: cannot move phase backward from {current} to {phase} (pass --force to override)")
    if new_i > cur_i + 1 and not force:
        sys.exit(f"ERROR: cannot skip from {current} to {phase}; next is {PHASES[cur_i + 1]}")
    state["phase"] = phase
    hist = list(state.get("history") or [])
    if not hist or hist[-1] != phase:
        hist.append(phase)
    state["history"] = hist
    save_state(run, state)
    return state


def load_engines(run: Path) -> dict:
    path = run / "engines.json"
    if not path.is_file():
        return {
            "parallel": {"status": "pending", "reason": ""},
            "firecrawl": {"status": "pending", "reason": ""},
            "last30days": {"status": "pending", "reason": ""},
        }
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def set_engine(run: Path, name: str, status: str, reason: str = "") -> None:
    with RunLock(run):
        data = load_engines(run)
        data[name] = {"status": status, "reason": reason[:200],
                      "updated": dt.datetime.now().isoformat(timespec="seconds")}
        atomic_write(run / "engines.json", json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def spend_total(run: Path) -> float:
    total = 0.0
    for s in read_jsonl(run / "spend.jsonl"):
        try:
            total += float(s["usd"])
        except (KeyError, TypeError, ValueError):
            continue
    return total


def pages_read(run: Path) -> int:
    pages = run / "pages"
    if not pages.is_dir():
        return 0
    return len(list(pages.glob("*.md"))) + len(list(pages.glob("*.json")))


def budget_of(run: Path) -> dict:
    meta = load_run_meta(run)
    mode = meta.get("mode") if meta.get("mode") in MODES else "standard"
    budget = dict(MODE_BUDGET[mode])
    cfg = meta.get("budget") or {}
    if isinstance(cfg, dict):
        for k in ("usd", "minutes", "pages"):
            if cfg.get(k) is not None:
                budget[k] = cfg[k]
    return budget


_TIME_BOX_WARNED = False


def run_started(meta: dict) -> float:
    raw = meta.get("started")
    if raw is None or raw == "":
        return time.time()
    try:
        return float(raw)
    except (TypeError, ValueError):
        return time.time()


def elapsed_minutes(run: Path) -> float:
    return (time.time() - run_started(load_run_meta(run))) / 60.0


def time_box_overrun(run: Path) -> tuple[float, float] | None:
    budget = budget_of(run)
    if budget.get("minutes") is None:
        return None
    elapsed_min = elapsed_minutes(run)
    limit = float(budget["minutes"])
    if elapsed_min > limit + 1e-9:
        return elapsed_min, limit
    return None


def warn_time_box(run: Path) -> bool:
    """Wall-clock minutes are advisory: warn and keep going so check/verify can finish."""
    global _TIME_BOX_WARNED
    overrun = time_box_overrun(run)
    if not overrun:
        return False
    elapsed_min, limit = overrun
    if not _TIME_BOX_WARNED:
        print(
            f"WARN time box exceeded: minutes {elapsed_min:.1f} > {limit}. "
            "Skip remaining gap rounds and proceed to Verify.",
            file=sys.stderr,
        )
        _TIME_BOX_WARNED = True
    return True


def enforce_budget(run: Path, *, extra_usd: float = 0.0, extra_pages: int = 0) -> None:
    budget = budget_of(run)
    spent = spend_total(run)
    pages = pages_read(run)
    problems = []
    if budget.get("usd") is not None and spent + extra_usd > float(budget["usd"]) + 1e-9:
        problems.append(f"usd {spent + extra_usd:.3f} > {budget['usd']}")
    if budget.get("pages") is not None and pages + extra_pages > int(budget["pages"]):
        problems.append(f"pages {pages + extra_pages} > {budget['pages']}")
    warn_time_box(run)
    if problems:
        sys.exit("ERROR: budget exceeded: " + "; ".join(problems))


def spend(run: Path, item: str, usd: float, note: str = "") -> None:
    if usd < 0:
        sys.exit("ERROR: refusing to record negative spend")
    enforce_budget(run, extra_usd=usd)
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
    atomic_write(run / "candidates.txt", body + ("\n" if src else ""))


def page_paths(run: Path, url: str) -> tuple[Path, Path]:
    uid = url_id(url)
    return run / "pages" / f"{uid}.md", run / "pages" / f"{uid}.json"


def page_exists(run: Path, url: str) -> bool:
    md, js = page_paths(run, url)
    return md.exists() or js.exists()


def page_text(run: Path, url: str) -> str | None:
    md, js = page_paths(run, url)
    if md.exists():
        return md.read_text(errors="ignore")
    if js.exists():
        try:
            data = json.loads(js.read_text())
        except json.JSONDecodeError:
            return js.read_text(errors="ignore")
        return json.dumps(data, ensure_ascii=False)
    return None


def fetched_page_ids(run: Path) -> set[str]:
    pages = run / "pages"
    if not pages.is_dir():
        return set()
    return {p.stem for p in pages.glob("*.md")} | {p.stem for p in pages.glob("*.json")}


# ---------- YAML subset + config ----------

class ConfigError(Exception):
    pass


def _yaml_error(line_no: int, msg: str) -> None:
    raise ConfigError(f"YAML line {line_no}: {msg}")


def _parse_scalar(raw: str, line_no: int):
    s = raw.strip()
    if s == "" or s in ("null", "Null", "NULL", "~"):
        return None
    if s in ("true", "True", "TRUE"):
        return True
    if s in ("false", "False", "FALSE"):
        return False
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        return s[1:-1]
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        if not inner:
            return []
        items, buf, quote = [], "", None
        for ch in inner:
            if quote:
                buf += ch
                if ch == quote:
                    quote = None
                continue
            if ch in "'\"":
                quote = ch
                buf += ch
                continue
            if ch == ",":
                items.append(_parse_scalar(buf, line_no))
                buf = ""
                continue
            buf += ch
        if quote:
            _yaml_error(line_no, "unterminated quoted string in inline list")
        if buf.strip():
            items.append(_parse_scalar(buf, line_no))
        return items
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    if re.fullmatch(r"-?\d+\.\d+", s):
        return float(s)
    if s.startswith("{") or s.startswith("&") or s.startswith("*") or s.startswith("|") or s.startswith(">"):
        _yaml_error(line_no, "unsupported YAML construct (anchors, tags, flow maps, and block scalars are not in this subset)")
    return s


def parse_yaml_subset(text: str):
    """Parse a strict YAML subset: maps, lists, scalars, comments. No anchors or tags."""
    lines = text.splitlines()
    root: dict | list | None = None
    stack: list[tuple[int, dict | list]] = []

    def current_container():
        return stack[-1][1] if stack else None

    i = 0
    while i < len(lines):
        raw = lines[i]
        line_no = i + 1
        if not raw.strip() or raw.lstrip().startswith("#"):
            i += 1
            continue
        if "\t" in raw[: len(raw) - len(raw.lstrip(" \t"))]:
            _yaml_error(line_no, "tabs are not allowed for indentation")
        indent = len(raw) - len(raw.lstrip(" "))
        content = raw.strip()
        if " #" in content and not (content.startswith("'") or content.startswith('"')):
            content = content.split(" #", 1)[0].rstrip()
        while stack and indent < stack[-1][0]:
            stack.pop()
        if stack and indent > stack[-1][0] and not isinstance(stack[-1][1], (dict, list)):
            _yaml_error(line_no, "unexpected indent")
        if content.startswith("- " ) or content == "-":
            item_raw = "" if content == "-" else content[2:]
            if not stack:
                if root is None:
                    root = []
                elif not isinstance(root, list):
                    _yaml_error(line_no, "list item at top level after a mapping")
                stack.append((indent, root))
            else:
                parent = current_container()
                if isinstance(parent, dict):
                    _yaml_error(line_no, "list item found where a mapping key was expected")
                if not isinstance(parent, list):
                    _yaml_error(line_no, "list item with no parent list")
                if indent != stack[-1][0]:
                    # nested list under a previous list item that was a scalar: not supported unless parent is list
                    if indent < stack[-1][0]:
                        _yaml_error(line_no, "invalid list indent")
            parent = current_container()
            if item_raw.endswith(":") and ": " not in item_raw[:-1]:
                key = item_raw[:-1].strip()
                node: dict = {key: {}}
                parent.append(node)
                stack.append((indent + 2, node[key]))
            elif ":" in item_raw and not item_raw.startswith("{") and not item_raw.startswith("["):
                k, _, rest = item_raw.partition(":")
                node = {k.strip(): _parse_scalar(rest, line_no) if rest.strip() else {}}
                parent.append(node)
                if not rest.strip():
                    stack.append((indent + 2, node[k.strip()]))
                else:
                    stack.append((indent, node))
            else:
                parent.append(_parse_scalar(item_raw, line_no) if item_raw else None)
            i += 1
            continue
        if ":" not in content:
            _yaml_error(line_no, "expected 'key: value' or a list item")
        key, _, rest = content.partition(":")
        key = key.strip()
        if not key:
            _yaml_error(line_no, "empty key")
        if root is None:
            root = {}
            stack.append((indent, root))
        parent = current_container()
        if isinstance(parent, list):
            _yaml_error(line_no, "mapping key found inside a list without '-'")
        if not isinstance(parent, dict):
            _yaml_error(line_no, "mapping key with no parent mapping")
        if rest.strip() == "":
            # look ahead: list or nested map or empty
            nxt = None
            for j in range(i + 1, len(lines)):
                if lines[j].strip() and not lines[j].lstrip().startswith("#"):
                    nxt = lines[j]
                    break
            if nxt is None:
                parent[key] = {}
            else:
                nindent = len(nxt) - len(nxt.lstrip(" "))
                ncontent = nxt.strip()
                if nindent <= indent:
                    parent[key] = {}
                elif ncontent.startswith("-"):
                    parent[key] = []
                    stack.append((nindent, parent[key]))
                else:
                    parent[key] = {}
                    stack.append((nindent, parent[key]))
        else:
            parent[key] = _parse_scalar(rest, line_no)
        i += 1
    return {} if root is None else root


def load_config_file(path: Path) -> dict:
    if not path.is_file():
        raise ConfigError(f"config file not found: {path}")
    text = path.read_text()
    suffix = path.suffix.lower()
    try:
        if suffix == ".json" or text.lstrip().startswith("{"):
            data = json.loads(text)
        elif suffix in (".yaml", ".yml") or True:
            if suffix == ".json":
                data = json.loads(text)
            else:
                try:
                    data = json.loads(text)
                except json.JSONDecodeError:
                    data = parse_yaml_subset(text)
        else:
            data = json.loads(text)
    except json.JSONDecodeError as e:
        raise ConfigError(f"config is not valid JSON: {e.msg} (line {e.lineno})") from e
    except ConfigError:
        raise
    if not isinstance(data, dict):
        raise ConfigError("config root must be a mapping/object")
    return data


def validate_config(data: dict) -> dict:
    errors: list[str] = []
    question = data.get("question")
    if not isinstance(question, str) or not question.strip():
        errors.append("question is required and must be a non-empty string")
    mode = data.get("mode", "standard")
    if mode not in MODES:
        errors.append(f"mode must be one of {', '.join(MODES)} (got {mode!r})")
    scope = data.get("scope") or {}
    if scope and not isinstance(scope, dict):
        errors.append("scope must be a mapping with optional region, timeframe, audience")
        scope = {}
    else:
        for k, v in scope.items():
            if k not in ("region", "timeframe", "audience"):
                errors.append(f"scope.{k} is not a supported field")
            elif v is not None and not isinstance(v, str):
                errors.append(f"scope.{k} must be a string")
    lenses = data.get("lenses", list(LENSES))
    if not isinstance(lenses, list) or not lenses:
        errors.append("lenses must be a non-empty list")
        lenses = list(LENSES)
    else:
        bad = [x for x in lenses if x not in LENSES]
        if bad:
            errors.append(f"lenses contains unknown values: {bad}; allowed: {', '.join(LENSES)}")
        if len(set(lenses)) != len(lenses):
            errors.append("lenses must not contain duplicates")
    budget_in = data.get("budget") or {}
    if budget_in and not isinstance(budget_in, dict):
        errors.append("budget must be a mapping with usd, minutes, pages")
        budget_in = {}
    defaults = MODE_BUDGET[mode] if mode in MODES else MODE_BUDGET["standard"]
    budget = dict(defaults)
    for k in ("usd", "minutes", "pages"):
        if k in budget_in and budget_in[k] is not None:
            v = budget_in[k]
            if not isinstance(v, (int, float)) or isinstance(v, bool) or v <= 0:
                errors.append(f"budget.{k} must be a positive number")
            else:
                budget[k] = int(v) if k == "pages" else float(v)
        extra = set(budget_in) - {"usd", "minutes", "pages"}
        if extra:
            errors.append(f"budget has unknown fields: {sorted(extra)}")
            break
    deliver = data.get("deliver") or {}
    if deliver and not isinstance(deliver, dict):
        errors.append("deliver must be a mapping")
        deliver = {}
    else:
        extra = set(deliver) - {"target_dir", "webhook", "notify"}
        if extra:
            errors.append(f"deliver has unknown fields: {sorted(extra)}")
        for k in ("target_dir", "webhook", "notify"):
            if k in deliver and deliver[k] is not None and not isinstance(deliver[k], str):
                errors.append(f"deliver.{k} must be a string")
    extra_top = set(data) - {"question", "mode", "scope", "lenses", "budget", "deliver"}
    if extra_top:
        errors.append(f"unknown top-level fields: {sorted(extra_top)}")
    if errors:
        raise ConfigError("invalid config:\n- " + "\n- ".join(errors))
    return {
        "question": question.strip(),
        "mode": mode,
        "scope": {
            "region": (scope or {}).get("region") or "",
            "timeframe": (scope or {}).get("timeframe") or "",
            "audience": (scope or {}).get("audience") or "",
        },
        "lenses": list(lenses),
        "budget": budget,
        "deliver": {
            "target_dir": (deliver or {}).get("target_dir") or "",
            "webhook": (deliver or {}).get("webhook") or "",
            "notify": (deliver or {}).get("notify") or "",
        },
    }


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:50]
    return slug or "run"


def make_run_folder(root: Path, slug: str, *, resume: bool = False) -> Path:
    day = dt.date.today().isoformat()
    base = root / f"{day}-{slug}"
    if resume:
        if not (base / "run.json").is_file():
            # also accept unique suffix folders from today
            matches = sorted(root.glob(f"{day}-{slug}*"))
            matches = [p for p in matches if (p / "run.json").is_file()]
            if not matches:
                sys.exit(f"ERROR: no run to resume at {base}")
            return matches[-1]
        return base
    if not base.exists():
        return base
    suffix = dt.datetime.now().strftime("%H%M%S")
    candidate = root / f"{day}-{slug}-{suffix}"
    n = 1
    while candidate.exists():
        candidate = root / f"{day}-{slug}-{suffix}-{n}"
        n += 1
    return candidate


def init_run_folder(d: Path, *, slug: str, mode: str, question: str = "", config: dict | None = None) -> None:
    for sub in RUN_SUBDIRS:
        (d / sub).mkdir(parents=True, exist_ok=True)
    meta = {
        "slug": slug,
        "mode": mode,
        "started": time.time(),
        "started_iso": dt.datetime.now().isoformat(timespec="seconds"),
        "question": question,
        "budget": (config or {}).get("budget") or dict(MODE_BUDGET[mode]),
        "lenses": (config or {}).get("lenses") or list(LENSES),
        "scope": (config or {}).get("scope") or {},
        "deliver": (config or {}).get("deliver") or {},
    }
    save_run_meta(d, meta)
    if question:
        atomic_write(d / "question.txt", question.strip() + "\n")
    if config is not None:
        atomic_write(d / "config.json", json.dumps(config, indent=2, ensure_ascii=False) + "\n")
    save_state(d, {"phase": "scoped", "mode": mode, "history": ["scoped"]})
    set_engine(d, "parallel", "pending")
    set_engine(d, "firecrawl", "pending")
    set_engine(d, "last30days", "pending")


# ---------- commands ----------

def find_l30() -> str | None:
    home = Path.home()
    pats = [
        str(home / ".grok/skills/last30days/scripts/last30days.py"),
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
    print(f"last30days         {l30 or 'not found (optional: social layer is skipped). Install the last30days skill in Grok Build, or place last30days.py under ~/.grok/skills/last30days/'}")
    if a.live:
        if os.environ.get("PARALLEL_API_KEY"):
            r = par("/v1/search", {"objective": "connectivity test", "search_queries": ["example domain"],
                                   "mode": "fast", "advanced_settings": {"max_results": 1}})
            print("parallel live      " + ("ok" if "results" in r else "FAIL " + r.get("_error", str(r))[:200]))
            ok = ok and "results" in r
        r = fc("/v2/scrape", {"url": "https://example.com", "formats": ["markdown"]})
        print("firecrawl live     " + ("ok" if r.get("success") else "FAIL " + r.get("_error", str(r))[:200]))
        if os.environ.get("FIRECRAWL_API_KEY"):
            mapped = fc("/v2/map", {"url": "https://example.com", "limit": 1})
            print("firecrawl map      " + ("ok" if mapped.get("success") else "FAIL " + mapped.get("_error", str(mapped))[:200]))
        else:
            print("firecrawl map      SKIP  map needs FIRECRAWL_API_KEY")
    print("READY" if ok else "NOT READY: Parallel is required. Firecrawl and last30days are optional but recommended.")
    if (a.live or getattr(a, "strict", False)) and not ok:
        sys.exit(1)


def cmd_l30(a) -> None:
    p = find_l30()
    if not p:
        sys.exit("NOT_INSTALLED")
    print(p)


def cmd_init(a) -> None:
    if a.mode not in MODES:
        sys.exit(f"ERROR: --mode must be one of {', '.join(MODES)} (got {a.mode!r})")
    slug = slugify(a.slug)
    root = Path(a.root)
    day = dt.date.today().isoformat()
    existing = root / f"{day}-{slug}"
    if a.resume:
        if not (existing / "run.json").is_file():
            sys.exit(f"ERROR: --resume requested but {existing} is not an existing run")
        print(existing.resolve())
        return
    if existing.exists():
        sys.exit(f"ERROR: run folder already exists: {existing}. Pass --resume to reuse it, or choose another slug.")
    init_run_folder(existing, slug=slug, mode=a.mode, question=a.question or "")
    print(existing.resolve())


def cmd_run(a) -> None:
    path = Path(a.config)
    try:
        raw = load_config_file(path)
        cfg = validate_config(raw)
    except ConfigError as e:
        sys.exit(f"ERROR: {e}")
    slug = slugify(a.slug or cfg["question"])
    root = Path(a.root)
    root.mkdir(parents=True, exist_ok=True)
    if a.resume:
        d = make_run_folder(root, slug, resume=True)
        print(d.resolve())
        return
    d = make_run_folder(root, slug, resume=False)
    init_run_folder(d, slug=slug, mode=cfg["mode"], question=cfg["question"], config=cfg)
    atomic_write(d / "config.snapshot.json", json.dumps(cfg, indent=2, ensure_ascii=False) + "\n")
    print(d.resolve())


def cmd_resume(a) -> None:
    run = run_dir(a.run)
    state = load_state(run)
    phase = state.get("phase", "scoped")
    nxt = None
    if phase in PHASES and PHASES.index(phase) + 1 < len(PHASES):
        nxt = PHASES[PHASES.index(phase) + 1]
    payload = {
        "run": str(run.resolve()),
        "phase": phase,
        "next": nxt,
        "mode": load_run_meta(run).get("mode"),
        "question": load_run_meta(run).get("question") or "",
        "budget": budget_of(run),
        "spend_usd": round(spend_total(run), 4),
        "pages": pages_read(run),
    }
    print(json.dumps(payload, indent=2, ensure_ascii=False))


def cmd_mark(a) -> None:
    run = run_dir(a.run)
    state = advance_phase(run, a.phase, force=a.force)
    print(f"phase {state['phase']}")


def cmd_engine(a) -> None:
    run = run_dir(a.run)
    if a.name not in ("parallel", "firecrawl", "last30days"):
        sys.exit("ERROR: engine name must be parallel, firecrawl, or last30days")
    if a.status not in ("pending", "ok", "failed", "skipped", "partial"):
        sys.exit("ERROR: --status must be pending, ok, failed, skipped, or partial")
    set_engine(run, a.name, a.status, a.reason or "")
    print(f"engine {a.name} {a.status}")


def load_search_plan(path: Path) -> list[dict]:
    if not path.is_file():
        sys.exit(f"ERROR: search plan not found: {path}")
    try:
        plan = json.loads(path.read_text())
    except json.JSONDecodeError as e:
        sys.exit(f"ERROR: search plan is not valid JSON: {e.msg} (line {e.lineno})")
    if isinstance(plan, dict):
        if "searches" not in plan:
            sys.exit("ERROR: search plan object must contain a 'searches' list")
        plan = plan["searches"]
    if not isinstance(plan, list):
        sys.exit("ERROR: search plan must be a JSON list of search objects")
    cleaned = []
    for i, s in enumerate(plan):
        if not isinstance(s, dict):
            sys.exit(f"ERROR: search plan item {i} must be an object")
        sid = s.get("id")
        if not isinstance(sid, str) or not SEARCH_ID_RE.fullmatch(sid):
            sys.exit(f"ERROR: search id {sid!r} is invalid; use ^[A-Za-z0-9._-]+$")
        if not s.get("objective"):
            sys.exit(f"ERROR: search {sid} is missing objective")
        queries = s.get("queries")
        if not isinstance(queries, list) or not queries or not all(isinstance(q, str) and q.strip() for q in queries):
            sys.exit(f"ERROR: search {sid} needs a non-empty queries list of strings")
        cleaned.append(s)
    if not cleaned:
        sys.exit("ERROR: search plan is empty")
    return cleaned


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
    enforce_budget(run)
    plan = load_search_plan(Path(a.plan))
    seen_ids = {p.stem for p in (run / "search").glob("*.json")}
    todo = plan if a.force else [s for s in plan if s["id"] not in seen_ids]
    if not todo:
        print("nothing to run (all search ids already done)")
        return
    rows, errors, per = [], [], {}
    new = 0
    try:
        with cf.ThreadPoolExecutor(max_workers=8) as ex:
            for s, r in ex.map(_one_search, todo):
                mode = s.get("mode", "advanced")
                if "_error" in r:
                    errors.append(f"{s['id']}: {r['_error'][:160]}")
                    continue
                spend(run, f"search:{mode}", COST.get(f"search:{mode}", 0.005), s["id"])
                atomic_write(run / "search" / f"{s['id']}.json", json.dumps({"spec": s, "response": r}, indent=1))
                res = r.get("results", [])
                per[s["id"]] = len(res)
                for x in res:
                    rows.append({"url": x.get("url", ""), "title": x.get("title", ""), "date": x.get("publish_date"),
                                 "excerpt": " … ".join(x.get("excerpts") or [])[:1500], "found_by": [s["id"]]})
    finally:
        if rows:
            new = add_sources(run, rows)
    total = len(read_jsonl(run / "sources.jsonl"))
    print(f"searches run: {len(per)}  results: {sum(per.values())}  new unique URLs: {new}  total sources: {total}")
    for e in errors:
        print("ERROR " + e)
    if per:
        set_engine(run, "parallel", "ok" if not errors else "partial",
                   "" if not errors else f"{len(errors)} search error(s)")
        _print_candidates(run, a.top, only=set(per))
    else:
        set_engine(run, "parallel", "failed", errors[0] if errors else "all searches failed")
        sys.exit("ERROR: all searches failed")


def _print_candidates(run: Path, top: int, only: set | None = None) -> None:
    fetched = fetched_page_ids(run)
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
    enforce_budget(run, extra_usd=COST["pulse"])
    r = par("/v1/responses", {"model": "parallel", "input": a.question, "reasoning": {"effort": "low"}}, timeout=90)
    if "_error" in r:
        set_engine(run, "parallel", "failed", r["_error"][:160])
        sys.exit("ERROR " + r["_error"])
    spend(run, "pulse", COST["pulse"], a.question)
    atomic_write(run / "search" / "pulse.json", json.dumps(r, indent=1))
    text, urls = [], []
    for o in r.get("output", []):
        for c in o.get("content", []) or []:
            text.append(c.get("text", ""))
            for an in c.get("annotations", []) or []:
                if an.get("url"):
                    urls.append({"url": an["url"], "title": an.get("title", ""), "found_by": ["pulse"]})
    new = add_sources(run, urls)
    set_engine(run, "parallel", "ok")
    print("PULSE (orientation only, not evidence):")
    print(" ".join(text)[:1500])
    print(f"cited URLs: {len(urls)}  new: {new}")


def cmd_task(a) -> None:
    run = run_dir(a.run)
    enforce_budget(run, extra_usd=COST.get(f"task:{a.processor}", 0.1))
    body = {"input": a.question, "processor": a.processor,
            "task_spec": {"output_schema": a.schema or "A concise research answer with specific facts, numbers, dates, and named sources."}}
    r = par("/v1/tasks/runs", body)
    if "_error" in r or "run_id" not in r:
        set_engine(run, "parallel", "failed", r.get("_error", str(r))[:160])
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
            atomic_write(run / "tasks" / f"{t['run_id']}.json", json.dumps(r, indent=1))
            out = r.get("output", {})
            content = out.get("content")
            content = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
            atomic_write(run / "tasks" / f"{t['run_id']}.md", f"# Task: {t['question']}\n\n{content}\n")
            rows = []
            for b in out.get("basis", []) or []:
                for c in b.get("citations", []) or []:
                    rows.append({"url": c.get("url", ""), "title": c.get("title", ""),
                                 "excerpt": " … ".join(c.get("excerpts") or []), "found_by": [f"task:{t['run_id'][-6:]}"]})
            new = add_sources(run, rows)
            print(f"task {t['run_id']} done: {len(content)} chars -> tasks/{t['run_id']}.md, citations {len(rows)}, new URLs {new}")


def _save_page(run: Path, url: str, title: str, date, text: str, via: str) -> Path:
    p = run / "pages" / f"{url_id(url)}.md"
    atomic_write(p, f"---\nurl: {norm_url(url)}\ntitle: {title!r}\ndate: {date}\nvia: {via}\n"
                 f"fetched: {dt.datetime.now().isoformat(timespec='seconds')}\n---\n\n{text}")
    return p


def _firecrawl_page(url: str) -> tuple[str, dict]:
    r = fc("/v2/scrape", {"url": url, "formats": ["markdown"], "onlyMainContent": True, "timeout": 60000}, timeout=90)
    return url, r


def fetch_urls(run: Path, urls: list[str], objective: str = "", social: bool = False) -> list[tuple[str, str, int]]:
    """Fetch full text for URLs not already in pages/. Returns (url, via, chars)."""
    src = {r["id"]: r for r in read_jsonl(run / "sources.jsonl")}
    todo = [u for u in dict.fromkeys(norm_url(u) for u in urls) if not page_exists(run, u)]
    if todo:
        enforce_budget(run, extra_pages=len(todo))
    results: list[tuple[str, str, int]] = []
    if not social:
        results += [(u, "SKIPPED social (use last30days, or --social)", 0) for u in todo if domain(u) in SOCIAL_DOMAINS]
        todo = [u for u in todo if domain(u) not in SOCIAL_DOMAINS]
    retry: list[str] = []
    have_fc = True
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
    if any(n for _, _, n in results):
        set_engine(run, "firecrawl" if any(via == "firecrawl" for _, via, n in results if n) else "parallel", "ok")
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
    enforce_budget(run, extra_pages=0 if page_exists(run, a.url) else 1)
    fmt = {"type": "json", "prompt": a.prompt}
    if a.schema:
        try:
            fmt["schema"] = json.loads(Path(a.schema).read_text())
        except (OSError, json.JSONDecodeError) as e:
            sys.exit(f"ERROR: schema file is not valid JSON: {e}")
    r = fc("/v2/scrape", {"url": a.url, "formats": [fmt], "onlyMainContent": True}, timeout=120)
    if not r.get("success"):
        set_engine(run, "firecrawl", "failed", (r.get("_error") or r.get("error") or str(r))[:160])
        sys.exit("ERROR " + (r.get("_error") or r.get("error") or str(r))[:300])
    d = r.get("data") or {}
    spend(run, "firecrawl:json", COST["firecrawl:credit"] * (d.get("metadata") or {}).get("creditsUsed", 5), a.url)
    out = run / "pages" / f"{url_id(a.url)}.json"
    payload = {"url": a.url, "prompt": a.prompt, "data": d.get("json")}
    atomic_write(out, json.dumps(payload, indent=1, ensure_ascii=False))
    title = ""
    meta = d.get("metadata") or {}
    if isinstance(meta, dict):
        title = meta.get("title") or ""
    add_sources(run, [{"url": a.url, "title": title, "found_by": ["extract-json"],
                       "excerpt": json.dumps(d.get("json"), ensure_ascii=False)[:1500]}])
    set_engine(run, "firecrawl", "ok")
    print(json.dumps(d.get("json"), ensure_ascii=False)[:3000])
    print(f"saved -> {out}")


def cmd_claims(a) -> None:
    merge_claims(run_dir(a.run), verbose=True)


def merge_claims(run: Path, verbose: bool = False) -> list[dict]:
    rows: dict[str, dict] = {}
    claims_dir = run / "claims"
    if claims_dir.is_dir():
        for f in sorted(claims_dir.glob("*.jsonl")):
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
    s = s.replace("—", "-").replace("–", "-").casefold()
    s = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"[^\w%$.,'\- ]+", " ", s, flags=re.UNICODE)
    return re.sub(r"\s+", " ", s).strip()


def _has_word(s: str) -> bool:
    return bool(re.search(r"\w", s, flags=re.UNICODE))


def _numbers(s: str) -> set[str]:
    return {n.replace(",", "") for n in re.findall(r"\d[\d,]*(?:\.\d+)?", s)}


def quote_status(quote: str, page: str) -> tuple[str, float]:
    q, p = _norm_text(quote), _norm_text(page)
    if not q or not _has_word(q):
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
    run = run_dir(a.run)
    ref = a.source
    uid = ref if re.fullmatch(r"[0-9a-f]{12}", ref) else url_id(ref)
    text = None
    md = run / "pages" / f"{uid}.md"
    js = run / "pages" / f"{uid}.json"
    if md.exists():
        text = md.read_text(errors="ignore").split("---", 2)[-1]
    elif js.exists():
        text = js.read_text(errors="ignore")
    if text is None:
        sys.exit(f"page not fetched: {ref}. Run `tri.py fetch` first.")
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
    warn_time_box(run)
    claims = merge_claims(run)
    if not claims:
        sys.exit("no claims yet: researchers write claims/<role>.jsonl first.")
    need = [s["url"] for c in claims for s in c.get("sources", []) if s.get("url") and s.get("via") != "social"]
    fetch_urls(run, need)
    out, flagged = [], []
    for c in claims:
        checks, domains, primary = [], set(), False
        for s in c.get("sources", []):
            u = s.get("url", "")
            if s.get("via") == "social":
                checks.append({"url": u, "status": "social", "score": None})
                continue
            page = page_text(run, u)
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
            pass
        elif primary:
            pass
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
    state = load_state(run)
    if state.get("phase") in ("scoped", "swept", "researched"):
        # checked is after researched; allow skip only if already past
        try:
            if state.get("phase") == "researched":
                advance_phase(run, "checked")
        except SystemExit:
            pass


def status_payload(run: Path) -> dict:
    meta = load_run_meta(run)
    mins = (time.time() - run_started(meta)) / 60
    sp = read_jsonl(run / "spend.jsonl")
    by: dict[str, float] = {}
    for s in sp:
        k = str(s.get("item", "unknown")).split(":")[0]
        try:
            by[k] = by.get(k, 0) + float(s["usd"])
        except (KeyError, TypeError, ValueError):
            continue
    total = sum(by.values())
    state = load_state(run)
    return {
        "mode": meta.get("mode"),
        "phase": state.get("phase"),
        "elapsed_min": round(mins, 2),
        "spend_usd": round(total, 4),
        "spend_by": {k: round(v, 4) for k, v in sorted(by.items())},
        "sources": len(read_jsonl(run / "sources.jsonl")),
        "pages": pages_read(run),
        "claims": len(read_jsonl(run / "claims.jsonl")),
        "searches": len(list((run / "search").glob("*.json"))),
        "budget": budget_of(run),
        "question": meta.get("question") or "",
    }


def cmd_status(a) -> None:
    run = run_dir(a.run)
    payload = status_payload(run)
    if a.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return
    by = payload["spend_by"]
    print(f"mode {payload['mode']}  phase {payload['phase']}  elapsed {payload['elapsed_min']:.1f} min  "
          f"est. spend ${payload['spend_usd']:.3f}  "
          f"({', '.join(f'{k} ${v:.3f}' for k, v in by.items())})")
    print(f"sources {payload['sources']}  pages read {payload['pages']}  "
          f"claims {payload['claims']}  searches {payload['searches']}")


_URL_TRAIL = ".,;:!?\"'`"


def clean_cited_url(u: str) -> str:
    return u.strip().rstrip(_URL_TRAIL)


def extract_urls(text: str) -> list[str]:
    """Extract http(s) URLs, keeping balanced parentheses such as Wikipedia titles."""
    urls = []
    i = 0
    while True:
        m = re.search(r"https?://", text[i:])
        if not m:
            break
        start = i + m.start()
        j = start
        depth = 0
        while j < len(text):
            c = text[j]
            if c in " \t\n\r<>\"'`":
                break
            if c == "(":
                depth += 1
            elif c == ")":
                if depth == 0:
                    break
                depth -= 1
            elif c in "]}":
                break
            j += 1
        urls.append(clean_cited_url(text[start:j]))
        i = max(j, start + 1)
    return urls


def _section(body: str, heading: str) -> str:
    pat = re.compile(rf"^## {re.escape(heading)}\s*$", re.M)
    m = pat.search(body)
    if not m:
        return ""
    rest = body[m.end():]
    nxt = re.search(r"^## ", rest, re.M)
    return rest[: nxt.start()] if nxt else rest


def cmd_verify(a) -> None:
    """Fail closed on mixed IDs, spend drift, quote mismatches, citations, and broken hand-offs."""
    run = run_dir(a.run)
    warn_time_box(run)
    errors: list[str] = []
    warns: list[str] = []
    JSONL_WARNINGS.clear()

    jsonl_paths = [
        run / "sources.jsonl", run / "claims.jsonl", run / "check.jsonl", run / "spend.jsonl",
        run / "tasks" / "open.jsonl",
    ]
    if (run / "claims").is_dir():
        jsonl_paths.extend(sorted((run / "claims").glob("*.jsonl")))
    if (run / "verdicts").is_dir():
        jsonl_paths.extend(sorted((run / "verdicts").glob("*.jsonl")))
    for p in jsonl_paths:
        errors.extend(jsonl_file_errors(p))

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
    pages = list((run / "pages").glob("*.md")) if (run / "pages").is_dir() else []
    json_pages = list((run / "pages").glob("*.json")) if (run / "pages").is_dir() else []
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
        if url_id(u) not in set(src_ids) and sources:
            errors.append(f"JSON extract {p.name} is not registered in sources.jsonl")
        elif not sources:
            errors.append(f"JSON extract {p.name} is not registered in sources.jsonl")

    claims = read_jsonl(run / "claims.jsonl")
    checks = {r["id"]: r for r in read_jsonl(run / "check.jsonl") if "id" in r}
    brief = run / "brief.md"
    if not brief.is_file():
        errors.append("brief.md is missing")
    if claims and not checks:
        errors.append("claims.jsonl present but check.jsonl missing: run `tri check`")
    if checks and len(checks) != len(claims):
        errors.append(f"check.jsonl has {len(checks)} rows, claims.jsonl has {len(claims)}")
    for c in claims:
        row = checks.get(c.get("id"))
        for s in c.get("sources", []):
            u = s.get("url", "")
            if s.get("via") == "social" or not u:
                continue
            page = page_text(run, u)
            if page is None:
                errors.append(f"claim {c.get('id')} cites unfetched {u[:80]}")
                continue
            st, _ = quote_status(s.get("quote", ""), page)
            if row:
                recorded = next((q.get("status") for q in row.get("quotes", []) if q.get("url") == u), None)
                if recorded and recorded != st:
                    errors.append(f"claim {c.get('id')} quote status drifted: check={recorded} now={st}")
            if c.get("importance") == "key" and st in ("missing", "page-unavailable", "no-quote", "number-mismatch"):
                errors.append(f"key claim {c.get('id')} quote status is {st}")
        if c.get("importance") == "key" and row:
            statuses = [q.get("status") for q in row.get("quotes", [])]
            if any(st == "missing" for st in statuses):
                errors.append(f"key claim {c.get('id')} has quote status missing")

    spend_rows = read_jsonl(run / "spend.jsonl")
    total = 0.0
    for s in spend_rows:
        try:
            usd = float(s["usd"])
        except (KeyError, TypeError, ValueError):
            errors.append("spend.jsonl has a non-numeric usd value")
            break
        if usd < 0:
            errors.append("spend.jsonl has negative spend")
            break
        total += usd

    verdicts = []
    verdict_ids = set()
    if (run / "verdicts").is_dir():
        for f in (run / "verdicts").glob("*.jsonl"):
            for v in read_jsonl(f):
                verdicts.append(v)
                verdict_ids.add(v.get("id"))
                if claims and v.get("id") not in {c.get("id") for c in claims}:
                    errors.append(f"verdict {v.get('id')} has no matching claim")
    verdict_by_id = {v.get("id"): v for v in verdicts}

    meta = load_run_meta(run)
    mode = meta.get("mode") if meta.get("mode") in MODES else "quick"
    key_ids = [c.get("id") for c in claims if c.get("importance") == "key"]
    if brief.is_file() and mode in ("standard", "deep"):
        missing_v = [i for i in key_ids if i not in verdict_ids]
        if missing_v:
            errors.append("standard/deep run is missing verifier verdicts for key claims: " + ", ".join(missing_v))

    if brief.is_file():
        body = brief.read_text(errors="ignore")
        if "**Answer:**" not in body:
            errors.append("brief.md is missing the Answer line")
        if "## Sources" not in body:
            errors.append("brief.md is missing the Sources section")
        if "confidence:" not in body:
            errors.append("brief.md is missing confidence labels")
        findings = _section(body, "Findings")
        sources_sec = _section(body, "Sources")
        disputed = _section(body, "Disputed")
        if not findings.strip():
            errors.append("brief.md is missing a Findings section")
        finding_items = [ln for ln in findings.splitlines() if re.match(r"\s*\d+\.\s+", ln)]
        if findings.strip() and not finding_items:
            finding_items = [ln for ln in findings.splitlines() if ln.strip().startswith("**")]
        source_defs = {}
        for ln in sources_sec.splitlines():
            m = re.match(r"\s*\[(\d+)\]\s+(.*)", ln)
            if m:
                source_defs[m.group(1)] = m.group(2)
        cited_nums = set(re.findall(r"\[(\d+)\]", findings))
        if finding_items:
            for ln in finding_items:
                if not re.search(r"\[\d+\]", ln):
                    errors.append("brief finding is uncited: " + ln.strip()[:80])
        if not extract_urls(body):
            errors.append("brief.md has no URLs")
        for n in sorted(cited_nums, key=lambda x: int(x)):
            if n not in source_defs:
                errors.append(f"finding citation [{n}] has no matching entry in ## Sources")
        for n, entry in source_defs.items():
            urls = extract_urls(entry)
            if not urls:
                errors.append(f"Sources [{n}] has no URL")
        cited_urls = {clean_cited_url(u) for u in extract_urls(body)}
        social_sec = _section(body, "What people are saying (social, last 30 days)")
        findings_ids = {url_id(u) for u in extract_urls(findings)}
        social_sec_ids = {url_id(u) for u in extract_urls(social_sec)}
        social_claim_ids = {
            url_id(s.get("url", ""))
            for c in claims
            for s in c.get("sources", [])
            if s.get("via") == "social" and s.get("url")
        }
        social_file_ids: set[str] = set()
        if (run / "social").is_dir():
            social_blob = "\n".join(
                p.read_text(errors="ignore")
                for p in (run / "social").glob("*")
                if p.is_file()
            )
            social_file_ids = {url_id(u) for u in extract_urls(social_blob)}
        missing = []
        for u in cited_urls:
            uid = url_id(u)
            if uid in fetched_ids:
                continue
            # Findings stay fail-closed: factual citations must be fetched pages.
            if uid in findings_ids:
                missing.append(u)
                continue
            if uid in social_claim_ids:
                continue
            if uid in social_sec_ids and (uid in social_claim_ids or uid in social_file_ids):
                continue
            missing.append(u)
        if missing:
            errors.append(f"brief cites {len(missing)} URL(s) that were not fetched")
        claim_urls = {norm_url(s.get("url", "")) for c in claims for s in c.get("sources", []) if s.get("url")}
        for u in cited_urls:
            if claims and norm_url(u) not in claim_urls and url_id(u) not in {url_id(x) for x in claim_urls}:
                # allow source list URLs that were fetched even if not in a claim, but findings URLs should be claimed
                pass
        for c in claims:
            vid = verdict_by_id.get(c.get("id"))
            if not vid or vid.get("verdict") != "refuted":
                continue
            claim_txt = (c.get("claim") or "")[:80]
            in_findings = claim_txt and claim_txt in findings
            in_disputed = (c.get("id") and c.get("id") in disputed) or (claim_txt and claim_txt in disputed)
            if in_findings and not in_disputed:
                errors.append(f"refuted claim {c.get('id')} still appears outside a Disputed section")
            elif c.get("importance") == "key" and not in_disputed and claim_txt and claim_txt in body and claim_txt not in disputed:
                if claim_txt in findings or (claim_txt in body and "## Disputed" not in body):
                    errors.append(f"refuted key claim {c.get('id')} is missing from a Disputed section")

    for p in (run / "search").glob("*.json") if (run / "search").is_dir() else []:
        try:
            spec = json.loads(p.read_text()).get("spec") or {}
        except json.JSONDecodeError:
            errors.append(f"search/{p.name} is not valid JSON")
            continue
        if spec.get("id") and spec.get("id") != p.stem:
            errors.append(f"search/{p.name} id {spec.get('id')} does not match filename")

    engines = load_engines(run)
    social_files = list((run / "social").glob("*")) if (run / "social").is_dir() else []
    social_failed = False
    social_partial = False
    l30 = engines.get("last30days") or {}
    if l30.get("status") in ("failed", "skipped"):
        social_failed = l30.get("status") == "failed"
        if l30.get("status") == "skipped":
            warns.append("last30days skipped")
    if l30.get("status") == "partial":
        social_partial = True
    if social_files:
        blob = "\n".join(p.read_text(errors="ignore") for p in social_files if p.is_file() and p.suffix in {".md", ".txt", ""})
        if "Sources: none" in blob or "No candidates survived" in blob:
            social_failed = True
        elif "## Partial Coverage" in blob or "Some sources failed:" in blob:
            social_partial = True
    if social_failed:
        warns.append("social output says the run produced no sources")
        if brief.is_file():
            body = brief.read_text(errors="ignore")
            if not re.search(r"Partial:.*(?:last30days|social)", body, re.I):
                errors.append("last30days failed or returned no sources; brief is missing a Partial: note")
    elif social_partial:
        warns.append("social coverage is partial; name the failed sources in the brief")

    print(f"verify sources {len(sources)}  pages {len(pages) + len(json_pages)}  claims {len(claims)}  "
          f"checks {len(checks)}  verdicts {len(verdict_ids)}  spend ${total:.3f}")
    for w in warns:
        print("WARN " + w)
    # unique errors, stable order
    seen = set()
    uniq = []
    for e in errors:
        if e not in seen:
            seen.add(e)
            uniq.append(e)
    for e in uniq:
        print("FAIL " + e)
    if uniq:
        sys.exit(f"VERIFY FAIL  {len(uniq)} error(s), {len(warns)} warning(s)")
    print(f"VERIFY OK  {len(warns)} warning(s)")


def cmd_deliver(a) -> None:
    run = run_dir(a.run)
    if not getattr(a, "force", False):
        try:
            cmd_verify(argparse.Namespace(run=str(run)))
        except SystemExit as e:
            if e.code not in (0, None):
                sys.exit("ERROR: deliver refused because verify failed. Pass --force to override.")
    meta = load_run_meta(run)
    deliver = meta.get("deliver") or {}
    target = Path(a.target or deliver.get("target_dir") or "")
    if not str(target):
        sys.exit("ERROR: deliver needs --target or config deliver.target_dir")
    target.mkdir(parents=True, exist_ok=True)
    copied = []
    for name in DELIVER_FILES:
        src = run / name
        if src.is_file():
            shutil.copy2(src, target / name)
            copied.append(name)
    if (run / "brief.md").is_file() and "brief.md" not in copied:
        shutil.copy2(run / "brief.md", target / "brief.md")
        copied.append("brief.md")
    atomic_write(target / "DONE", f"delivered {dt.datetime.now().isoformat(timespec='seconds')}\nrun {run.resolve()}\n")
    webhook = a.webhook or deliver.get("webhook") or ""
    notify = a.notify or deliver.get("notify") or ""
    if webhook:
        payload = {"run": str(run.resolve()), "target": str(target.resolve()), "files": copied}
        r = http("POST", webhook, {}, payload, timeout=30)
        if "_error" in r:
            print("WARN webhook failed: " + r["_error"][:160])
        else:
            print("webhook ok")
    if notify:
        try:
            subprocess.run(notify, shell=True, check=False, cwd=str(target),
                           env={**os.environ, "TRIANGULATE_RUN": str(run.resolve()),
                                "TRIANGULATE_DELIVER": str(target.resolve())})
            print("notify ran")
        except OSError as e:
            print(f"WARN notify failed: {e}")
    try:
        advance_phase(run, "delivered", force=True)
    except SystemExit:
        state = load_state(run)
        state["phase"] = "delivered"
        save_state(run, state)
    print(f"delivered {len(copied)} file(s) -> {target.resolve()}")


def main() -> None:
    load_env()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("doctor")
    s.add_argument("--live", action="store_true")
    s.add_argument("--strict", action="store_true")
    s.set_defaults(f=cmd_doctor)
    s = sub.add_parser("l30"); s.set_defaults(f=cmd_l30)
    s = sub.add_parser("init"); s.add_argument("slug"); s.add_argument("--mode", default="standard")
    s.add_argument("--root", default="research"); s.add_argument("--resume", action="store_true")
    s.add_argument("--question", default=""); s.set_defaults(f=cmd_init)
    s = sub.add_parser("run"); s.add_argument("config"); s.add_argument("--root", default="research")
    s.add_argument("--slug", default=""); s.add_argument("--resume", action="store_true"); s.set_defaults(f=cmd_run)
    s = sub.add_parser("resume"); s.add_argument("run"); s.set_defaults(f=cmd_resume)
    s = sub.add_parser("mark"); s.add_argument("run"); s.add_argument("phase")
    s.add_argument("--force", action="store_true"); s.set_defaults(f=cmd_mark)
    s = sub.add_parser("engine"); s.add_argument("run"); s.add_argument("name")
    s.add_argument("--status", required=True); s.add_argument("--reason", default=""); s.set_defaults(f=cmd_engine)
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
    s = sub.add_parser("status"); s.add_argument("run"); s.add_argument("--json", action="store_true"); s.set_defaults(f=cmd_status)
    s = sub.add_parser("verify"); s.add_argument("run"); s.set_defaults(f=cmd_verify)
    s = sub.add_parser("deliver"); s.add_argument("run"); s.add_argument("--target"); s.add_argument("--webhook")
    s.add_argument("--notify"); s.add_argument("--force", action="store_true"); s.set_defaults(f=cmd_deliver)
    a = ap.parse_args()
    a.f(a)


if __name__ == "__main__":
    main()
