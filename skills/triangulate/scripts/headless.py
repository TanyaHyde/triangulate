#!/usr/bin/env python3
"""Headless triangulate entry: validate a config, create the run, print next steps.

This wrapper never asks questions. A Grok Build workflow or agent still performs
search, the trifecta researchers, synthesis, and delivery. Use it from scripts:

  python3 skills/triangulate/scripts/headless.py research.example.json
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TRI = HERE / "tri.py"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("config", help="JSON or YAML research config")
    ap.add_argument("--root", default="research")
    ap.add_argument("--resume", action="store_true")
    args = ap.parse_args()
    cmd = [sys.executable, str(TRI), "run", args.config, "--root", args.root]
    if args.resume:
        cmd.append("--resume")
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr or proc.stdout)
        sys.exit(proc.returncode)
    run = proc.stdout.strip().splitlines()[-1]
    status = subprocess.run(
        [sys.executable, str(TRI), "status", run, "--json"],
        capture_output=True, text=True, check=True,
    )
    payload = {
        "run": run,
        "status": json.loads(status.stdout),
        "next": "Follow skills/triangulate/SKILL.md from the swept phase. Do not ask clarifying questions.",
        "workflow": ".grok/workflows/triangulate.js",
    }
    print(json.dumps(payload, indent=2))


if __name__ == "__main__":
    main()
