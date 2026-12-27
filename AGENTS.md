# triangulate

Grok Build loads this file at session start. Keep it short. The research workflow lives in the triangulate skill.

## Layout

- Skill source: `skills/triangulate/` (`SKILL.md`, `references/`, `scripts/tri.py`)
- Discovery links: `.agents/skills/triangulate`, `.cursor/skills/triangulate`, `.grok/skills/triangulate`
- Tool layer: `python3 skills/triangulate/scripts/tri.py` (stdlib only; no new dependencies)
- Headless: `.grok/workflows/triangulate.js` and `python3 skills/triangulate/scripts/headless.py <config>`
- Cloud environment: `.cursor/environment.json`

## When to use the skill

If the user asks to research, fact-check, compare, or "what's the current state of", read the triangulate `SKILL.md` and follow it. Use Grok Build tools: `read_file`, `write`, `run_terminal_command`, `spawn_subagent`, `get_command_or_subagent_output`. Launch the three researchers in parallel with `spawn_subagent` (`subagent_type: "general-purpose"`, `background: true`).

## Commands

- Parse check: `python3 -c "import ast, pathlib; ast.parse(pathlib.Path('skills/triangulate/scripts/tri.py').read_text())"`
- Doctor: `python3 skills/triangulate/scripts/tri.py doctor`
- Strict doctor: `python3 skills/triangulate/scripts/tri.py doctor --strict` (exits non-zero when NOT READY)
- Live doctor: `python3 skills/triangulate/scripts/tri.py doctor --live` (Parallel needs `PARALLEL_API_KEY`; Firecrawl scrape can run keyless and does not decide overall readiness)
- Config run: `python3 skills/triangulate/scripts/tri.py run research.example.json`
- After a run: `python3 skills/triangulate/scripts/tri.py verify <run>` (see `skills/triangulate/references/verify.md`)
- Every `tri.py` command writes raw output into the run folder and prints a short summary. Keep printed output small.

## Keys

Keys come from the environment, `TRIANGULATE_ENV_FILE`, or `~/.config/triangulate/.env`. Never print, paste, or commit keys. Never commit `research/` run folders.
Local setup: `python3 skills/triangulate/scripts/setup-keys.py`. Cloud agents: Cloud Agents dashboard Runtime Secrets, then a new run.

## Cursor Cloud specific instructions

Cloud agents read this file. `PARALLEL_API_KEY` is required for a live Parallel run. `FIRECRAWL_API_KEY` is optional. If a required key is missing, run offline checks (`doctor`, quote check on a fixture run) and stop before inventing credentials.
