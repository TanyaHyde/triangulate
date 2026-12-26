#!/usr/bin/env python3
"""Store triangulate API keys in ~/.config/triangulate/.env.

The file lives in your home directory. This script never writes keys into the
git repo, never prints key values, and never asks you to paste a key into chat.

Usage
  python3 setup-keys.py              prompt in the terminal (input is hidden)
  python3 setup-keys.py --from-env   copy keys already exported in this shell
  python3 setup-keys.py --check      say whether keys are present, no values
"""
from __future__ import annotations

import argparse
import getpass
import os
import stat
import sys
from pathlib import Path

KEYS = (
    ("PARALLEL_API_KEY", True, "https://platform.parallel.ai"),
    ("FIRECRAWL_API_KEY", False, "https://www.firecrawl.dev/app/api-keys"),
)


def env_path() -> Path:
    override = os.environ.get("TRIANGULATE_ENV_FILE", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".config" / "triangulate" / ".env"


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


def read_existing(path: Path) -> dict[str, str]:
    found: dict[str, str] = {}
    if not path.is_file():
        return found
    for line in path.read_text(errors="ignore").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name, value = stripped.split("=", 1)
        name = name.replace("export ", "").strip()
        if name in {k[0] for k in KEYS}:
            found[name] = _strip_env_value(value)
    return found


def _mkdir_owned(path: Path) -> None:
    """Create missing parents and chmod only directories this script created."""
    missing: list[Path] = []
    cur = path
    while not cur.exists():
        missing.append(cur)
        if cur.parent == cur:
            break
        cur = cur.parent
    path.mkdir(parents=True, exist_ok=True)
    for d in missing:
        os.chmod(d, stat.S_IRWXU)


def write_env(path: Path, values: dict[str, str]) -> None:
    _mkdir_owned(path.parent)
    lines = [
        "# triangulate keys. Do not commit this file.",
        "# Required: https://platform.parallel.ai",
        f"PARALLEL_API_KEY={values.get('PARALLEL_API_KEY', '')}",
        "# Optional: https://www.firecrawl.dev/app/api-keys",
        f"FIRECRAWL_API_KEY={values.get('FIRECRAWL_API_KEY', '')}",
        "",
    ]
    data = "\n".join(lines).encode()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, data)
    finally:
        os.close(fd)


def status_line(name: str, present: bool, required: bool) -> str:
    need = "required" if required else "optional"
    return f"{name:18} {'set' if present else 'MISSING'}  ({need})"


def cmd_check(path: Path) -> int:
    existing = read_existing(path)
    print(f"file  {path}")
    missing_required = False
    for name, required, _where in KEYS:
        present = bool(os.environ.get(name) or existing.get(name))
        print(status_line(name, present, required))
        missing_required = missing_required or (required and not present)
    return 1 if missing_required else 0


def prompt_key(name: str, required: bool, where: str, current: str) -> str:
    hint = "already set; Enter keeps it" if current else ("required" if required else "optional, Enter skips")
    print(f"{name} ({hint})")
    print(f"  get one at {where}")
    typed = getpass.getpass("  value: ").strip()
    return typed or current


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from-env", action="store_true", help="write keys already exported in this shell")
    ap.add_argument("--check", action="store_true", help="report whether keys are present")
    args = ap.parse_args()
    path = env_path()
    if args.check:
        sys.exit(cmd_check(path))

    values = read_existing(path)
    if args.from_env:
        for name, _required, _where in KEYS:
            exported = os.environ.get(name, "").strip()
            if exported:
                values[name] = exported
    else:
        if not sys.stdin.isatty():
            sys.exit("ERROR: run this in a terminal, or use --from-env / --check.")
        print(f"Writing keys to {path}")
        print("Input is hidden. Nothing is written into the git repo.")
        for name, required, where in KEYS:
            values[name] = prompt_key(name, required, where, values.get(name, ""))

    if not values.get("PARALLEL_API_KEY"):
        sys.exit("ERROR: PARALLEL_API_KEY is required. Nothing was written.")
    write_env(path, values)
    print(f"saved  {path}  mode 600")
    print("This grants local tools on this machine. A cloud agent needs Cloud Agents Secrets, then a new run.")
    sys.exit(cmd_check(path))


if __name__ == "__main__":
    main()
