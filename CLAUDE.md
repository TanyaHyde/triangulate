# triangulate: contributor notes

- The skill lives in `skills/triangulate/` (SKILL.md + references + scripts). Plugin manifests are in `.claude-plugin/`.
- `scripts/tri.py` is standard-library Python only. Keep it that way: no new dependencies.
- Every command writes raw output into the run folder and prints a short summary. Keep printed output small.
- Test changes with a live run: `tri.py doctor --live`, then a quick-mode question end to end.
- Keys come from the environment or `~/.config/triangulate/.env`. Never commit keys or run folders.
