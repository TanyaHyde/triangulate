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


def _fail(proc: subprocess.CompletedProcess, fallback: str) -> None:
    sys.stderr.write(proc.stderr or proc.stdout or fallback)
    if not (proc.stderr or proc.stdout or fallback).endswith("\n"):
        sys.stderr.write("\n")
    sys.exit(proc.returncode or 1)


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
        _fail(proc, "ERROR: tri run failed\n")
    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    if not lines:
        sys.stderr.write("ERROR: tri run printed no run folder\n")
        sys.exit(1)
    run = lines[-1]
    if not (Path(run) / "run.json").is_file():
        sys.stderr.write(f"ERROR: {run} is not a run folder (no run.json)\n")
        sys.exit(1)
    status = subprocess.run(
        [sys.executable, str(TRI), "status", run, "--json"],
        capture_output=True, text=True,
    )
    if status.returncode != 0:
        _fail(status, "ERROR: tri status failed\n")
    try:
        status_payload = json.loads(status.stdout)
    except json.JSONDecodeError:
        sys.stderr.write("ERROR: tri status did not return JSON\n")
        sys.exit(1)
    payload = {
        "run": run,
        "status": status_payload,
        "next": "Follow skills/triangulate/SKILL.md from the scoped phase. Do not ask clarifying questions.",
        "workflow": ".grok/workflows/triangulate.js",
    }
    print(json.dumps(payload, indent=2))


if __name__ == "__main__":
    main()
