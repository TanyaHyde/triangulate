# triangulate

Fast web research for Grok Build that checks its own work.

Most research agents search once, summarize what they find, and cite pages that may not say what the
summary claims. triangulate does three things differently:

1. **Three engines, three jobs.** Each tool does what it is best at, and nothing else.
2. **Subagents find the gaps.** Analysts read the first sweep, list what is missing (unanswered questions,
   claims with one source, conflicts, no primary source), and run targeted searches to fill it.
3. **Every key claim is checked against its page.** A script confirms each quote is really on the cited
   page and counts independent sites. Verifier subagents then try to disprove the claims that matter.

You get a short brief: the answer first, findings with confidence labels, where sources disagree, what
people are saying, open gaps, and numbered sources. Runs take 5 to 35 minutes, not hours.

This clone is the Grok Build host. Claude Code slash commands, the Claude Agent tool, and `~/.claude`
install paths are not the runtime.

## The three engines

| Engine | Job | Not used for |
|---|---|---|
| [Parallel](https://parallel.ai) | Broad web search with date filters, and agentic deep research with citations | Evidence on its own: its summaries are leads, only fetched pages count |
| [last30days](https://github.com/mvanhorn/last30days-skill) | What people say right now on Reddit, X, YouTube, Hacker News, Polymarket and more | Facts and numbers: social posts back opinion claims only |
| [Firecrawl](https://firecrawl.dev) | Full text of hard pages (JavaScript, PDFs), finding the right page on an official site, pulling exact fields like prices | Broad discovery |

Parallel is required. Firecrawl and last30days are optional: without them the run still works and the
brief says what was skipped.

## How a run works

1. **Scope.** The question becomes 2 to 6 sub-questions.
2. **First sweep.** A deep-research task starts in the background, last30days runs in the background with
   a host-written `--plan`, and several Parallel searches run at once (different wording, a date filter,
   and one search for critics). The best pages are fetched in full.
3. **Analyze and fill gaps.** Analyst subagents (Grok Build `CreateAgent`, in parallel, one per group of
   sub-questions) turn pages into claims with exact quotes, list the gaps, and search again only for
   those gaps. They stop when a round finds little new.
4. **Verify.** A script checks every quote and counts independent sites. Verifier subagents check numbers,
   trace claims back to their origin (three articles copying one press release count as one source), and
   search for contradicting evidence.
5. **Brief.** Findings with high / medium / low confidence, disagreements, social pulse, gaps, sources,
   and a footer with time, estimated cost, and pages read.

## Modes

| | quick | standard (default) | deep |
|---|---|---|---|
| Time box | ~5 min | ~15 min | ~35 min |
| Estimated API cost | under $0.10 | $0.15–0.50 | $0.75–2.00 |
| Pages read | up to 8 | up to 20 | up to 40 |
| Gap rounds | 0 | 1 | 2 |
| Subagents | none | 2 analysts + 1 verifier | up to 4 analysts + 2 verifiers |

Costs are estimates of API spend only (Parallel and Firecrawl). Subagent model usage is billed by the
Grok Build plan as normal. If a run passes its time box, it skips the remaining gap rounds and goes straight
to verification.

## Install

**1. The repo.** Clone it and open it in Grok Build. Grok Build loads `AGENTS.md` at session start.
The skill source is `skills/triangulate/SKILL.md`. Discovery links are at `.agents/skills/triangulate`,
`.cursor/skills/triangulate`, and `.grok/skills/triangulate`.

```bash
git clone https://github.com/TanyaHyde/triangulate.git
```

Cloud agents for this repo use `.cursor/environment.json`.

**2. Keys.** Never put real keys in this repository.

Local machine:
```bash
python3 skills/triangulate/scripts/setup-keys.py
python3 skills/triangulate/scripts/setup-keys.py --check
```
The script writes `~/.config/triangulate/.env` with mode 600. Input is hidden.
You can also export the variables in your shell, or copy `.env.example` to that path and edit it.

Cloud agent: add the same names as Runtime Secrets in the Cloud Agents dashboard
([Secrets & network](https://docs.grok.com/build/agents-window/cloud-agent/security-network)).
Secrets are injected when an agent starts, so start a new run after you add them.
A local terminal script does not give a cloud VM those keys.

- `PARALLEL_API_KEY` (required): [platform.parallel.ai](https://platform.parallel.ai)
- `FIRECRAWL_API_KEY` (recommended): [firecrawl.dev](https://www.firecrawl.dev/app/api-keys).
  Scrape and JSON extract also work without a key. `map` needs the key.

Never paste a key into chat.

**3. last30days (recommended).**
Install the last30days skill in Grok Build. `tri.py l30` searches the Grok Build plugin cache and
`~/.cursor` first, then leftover Claude paths. Reddit, Hacker News, Polymarket and GitHub work with no
setup. last30days needs Python 3.12 or newer, and under an agent it requires `--plan`.

**4. Check.**
```bash
python3 skills/triangulate/scripts/tri.py doctor --live
```
Without `PARALLEL_API_KEY`, doctor still runs and reports `NOT READY`.

## Use

Ask in Grok Build, for example:

```
triangulate: is SQLite good enough for a small SaaS in 2026?
triangulate quick: what does Cloudflare R2 charge for egress?
triangulate deep: compare the top three open-source vector databases for a 50M-row workload
```

You can also just ask "research ..." and the skill triggers.

Each run writes a folder in your current directory, `research/<date>-<slug>/`:

```
brief.md          the answer
claims.jsonl      every claim, with source URLs and exact quotes
check.jsonl       quote check + independent-site count per claim
verdicts/         verifier rulings
pages/            full text of every page read (cached: re-runs don't pay twice)
sources.jsonl     every URL found, and which searches found it
tasks/ social/    deep-research and social-pulse output
spend.jsonl       estimated cost per API call
```

Ask follow-up questions in the same session and the agent answers from the run folder before searching again.

## The script

`skills/triangulate/scripts/tri.py` is the tool layer. Standard-library Python 3.12+, no installs. Every
command saves raw output to the run folder and prints a short summary, so the agent's context stays small.

| Command | Does |
|---|---|
| `setup-keys.py` | Writes keys to `~/.config/triangulate/.env` (never the repo) |
| `doctor [--live]` | Checks keys, Python, last30days |
| `l30` | Prints the last30days script path, if installed |
| `init <slug> --mode M` | Creates a run folder |
| `search <run> <plan.json>` | Runs many Parallel searches at once, dedupes URLs, ranks candidates |
| `pulse <run> "<q>"` | 10-second cited orientation (Parallel Responses, low effort) |
| `task <run> "<q>" --processor core` | Starts a Parallel deep-research task in the background |
| `task-wait <run>` | Collects finished tasks and their citations |
| `fetch <run> --ids a,b` | Full page text: Parallel Extract first, Firecrawl when a page comes back thin. Hard domains (LinkedIn, Medium) try Firecrawl first, then Parallel Extract |
| `map <site> --search term` | Lists pages on a site (Firecrawl) |
| `extract-json <run> <url> --prompt` | Pulls exact fields from one page (Firecrawl) |
| `check <run>` | Merges claims, checks every quote against its page, counts independent sites |
| `quote <run> <id> "<phrase>"` | Prints the page's exact sentences for a phrase, ready to paste as a quote |
| `status <run>` | Elapsed time, estimated spend, counts |
| `verify <run>` | Fail closed on id drift, quote-status drift, spend math, and broken hand-offs |

Social-network URLs (X, Instagram, TikTok, Facebook, Threads) are skipped by `fetch` by default:
Firecrawl bills about 30 credits per page there, and last30days already covers social. Use `--social` to force it.

## Limits

- The quote check confirms a quote is on the page. It cannot tell whether the page itself is right; that is
  what verifiers and the independent-site count are for.
- Some pages block every fetcher. The brief lists them as gaps.
- Cost figures are estimates from public prices. Check your provider dashboards for real spend.
- A live Parallel run needs `PARALLEL_API_KEY` in the environment or `~/.config/triangulate/.env`.

## License

MIT
