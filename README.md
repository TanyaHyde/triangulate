# triangulate

Fast web research for Grok Build that checks its own work.

Most research agents search once, summarize what they find, and cite pages that may not say what the
summary claims. triangulate does three things differently:

1. **Three engines, three jobs.** Each tool does what it is best at, and nothing else.
2. **A trifecta of researchers.** Evidence, counter, and pulse cover the question with non-overlapping jobs.
3. **Every key claim is checked against its page.** A script confirms each quote is really on the cited
   page and counts independent sites. Verifier subagents then try to disprove the claims that matter.

You get a short brief: the answer first, findings with confidence labels, where sources disagree, what
people are saying, open gaps, and numbered sources. Runs take 5 to 35 minutes, not hours.

This clone is the Grok Build host. Write a config, fire it off, and the run can finish unattended.

## The three engines

| Engine | Job | Not used for |
|---|---|---|
| [Parallel](https://parallel.ai) | Broad web search with date filters, and agentic deep research with citations | Evidence on its own: its summaries are leads, only fetched pages count |
| [last30days](https://github.com/mvanhorn/last30days-skill) | What people say right now on Reddit, X, YouTube, Hacker News, Polymarket and more | Facts and numbers: social posts back opinion claims only |
| [Firecrawl](https://firecrawl.dev) | Full text of hard pages (JavaScript, PDFs), finding the right page on an official site, pulling exact fields like prices | Broad discovery |

Parallel is required. Firecrawl and last30days are optional: without them the run still works and the
brief says what was skipped.

## How a run works

1. **Scope.** A JSON or YAML config sets the question, mode, scope, lenses, budget, and delivery target.
   Headless runs do not pause for clarifying questions.
2. **First sweep.** A deep-research task starts in the background, last30days runs in the background with
   a host-written `--plan`, and several Parallel searches run at once. The best pages are fetched in full.
3. **Trifecta.** Three researchers run in parallel:
   - **Evidence** — primary sources, official docs, filings, hard data
   - **Counter** — critics, failure cases, dissenting data, steelmanned objections
   - **Pulse** — practitioners and last30days sentiment, labelled as opinion
4. **Verify.** A script checks every quote and counts independent sites. Verifier subagents check numbers,
   trace claims back to their origin, and search for contradicting evidence. `tri verify` fails closed.
5. **Brief and deliver.** Findings with high / medium / low confidence, disagreements, social pulse, gaps,
   sources, and a footer with time, estimated cost, and pages read. `tri deliver` copies artifacts to the
   configured folder and writes a `DONE` marker.

## Modes

| | quick | standard (default) | deep |
|---|---|---|---|
| Time box | ~5 min | ~15 min | ~35 min |
| Estimated API cost | under $0.10 | $0.15–0.50 | $0.75–2.00 |
| Pages read | up to 8 | up to 20 | up to 40 |
| Gap rounds | 0 | 1 | 2 |
| Subagents | 3 researchers | 3 researchers + 1 verifier | 3 researchers + 2 verifiers |

Costs are estimates of API spend only (Parallel and Firecrawl). Subagent model usage is billed by the
Grok Build plan as normal. `tri.py` hard-stops on the USD and page budgets. The time box is advisory:
if a run passes it, `tri.py` warns, remaining gap rounds are skipped, and verification still runs.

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
Install the last30days skill in Grok Build. `tri.py l30` searches the Grok Build plugin cache,
`~/.grok`, and `~/.cursor` first, then leftover Claude paths. Reddit, Hacker News, Polymarket and GitHub work with no
setup. last30days needs Python 3.12 or newer, and under an agent it requires `--plan`.

**4. Check.**
```bash
python3 skills/triangulate/scripts/tri.py doctor --live
python3 skills/triangulate/scripts/tri.py doctor --strict
```
Without `PARALLEL_API_KEY`, doctor still runs and reports `NOT READY`. `--strict` exits non-zero.

## Use

Ask in Grok Build, for example:

```
triangulate: is SQLite good enough for a small SaaS in 2026?
triangulate quick: what does Cloudflare R2 charge for egress?
triangulate deep: compare the top three open-source vector databases for a 50M-row workload
```

Config-driven / unattended:

```bash
python3 skills/triangulate/scripts/tri.py run research.example.yaml
python3 skills/triangulate/scripts/headless.py research.example.json
```

In Grok Build, `/triangulate` starts `.grok/workflows/triangulate.js`.

Each run writes a folder in your current directory, `research/<date>-<slug>/`:

```
brief.md          the answer
config.json       validated config snapshot
state.json        phase machine
claims.jsonl      every claim, with source URLs and exact quotes
claims/           evidence / counter / pulse claim files
coverage/         per-lens coverage notes
check.jsonl       quote check + independent-site count per claim
verdicts/         verifier rulings
pages/            full text of every page read (cached: re-runs don't pay twice)
sources.jsonl     every URL found, and which searches found it
engines.json      parallel / firecrawl / last30days status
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
| `doctor [--live] [--strict]` | Checks keys, Python, last30days |
| `l30` | Prints the last30days script path, if installed |
| `init <slug> --mode M` | Creates a run folder |
| `run <config>` | Starts a config-driven run |
| `resume <run>` | Prints the next phase |
| `search <run> <plan.json>` | Runs many Parallel searches at once, dedupes URLs, ranks candidates |
| `pulse <run> "<q>"` | 10-second cited orientation (Parallel Responses, low effort) |
| `task <run> "<q>" --processor core` | Starts a Parallel deep-research task in the background |
| `task-wait <run>` | Collects finished tasks and their citations |
| `fetch <run> --ids a,b` | Full page text: Parallel Extract first, Firecrawl when a page comes back thin |
| `map <site> --search term` | Lists pages on a site (Firecrawl) |
| `extract-json <run> <url> --prompt` | Pulls exact fields from one page (Firecrawl) and registers the source |
| `check <run>` | Merges claims, checks every quote against its page, counts independent sites |
| `quote <run> <id> "<phrase>"` | Prints the page's exact sentences for a phrase, ready to paste as a quote |
| `status <run> [--json]` | Elapsed time, estimated spend, counts, phase |
| `verify <run>` | Fail-closed integrity, citations, quotes, verdicts, spend |
| `deliver <run>` | Verifies first, then copies artifacts, writes `DONE`, optional webhook/notify |

Social-network URLs (X, Instagram, TikTok, Facebook, Threads) are skipped by `fetch` by default:
Firecrawl bills about 30 credits per page there, and last30days already covers social. Use `--social` to force it.

YAML configs use a small stdlib subset (maps, lists, scalars, comments). Invalid configs fail with a clear error.

## Limits

- The quote check confirms a quote is on the page. It cannot tell whether the page itself is right; that is
  what verifiers and the independent-site count are for.
- Some pages block every fetcher. The brief lists them as gaps.
- Cost figures are estimates from public prices. Check your provider dashboards for real spend.
- A live Parallel run needs `PARALLEL_API_KEY` in the environment or `~/.config/triangulate/.env`.

## License

MIT
