# triangulate: Grok Build contributor notes

This clone is tailored for Grok Build. Claude Code plugin commands are not the runtime.

- The skill lives in `skills/triangulate/` (SKILL.md + references + scripts). When the user asks to research, fact-check, compare, or "what's the current state of", read `skills/triangulate/SKILL.md` and follow it.
- A discovery symlink is at `.cursor/skills/triangulate`.
- `scripts/tri.py` is standard-library Python only. Keep it that way: no new dependencies.
- Every command writes raw output into the run folder and prints a short summary. Keep printed output small.
- Use Grok Build native tools: Read, Write, Shell, CreateAgent, GetAgentStatus. Do not rewrite those steps back to Claude Code `Agent`, `Bash` `run_in_background`, or `/plugin`.
- Test changes with `tri.py doctor`, then an offline quote-check on a fixture run folder. When `PARALLEL_API_KEY` is set, also run `tri.py doctor --live` and a quick-mode question end to end.
- Keys come from the environment or `~/.config/triangulate/.env`. Never commit keys or run folders.
- `.cursor/environment.json` is the Grok Build cloud environment for this repo.
