# Trust and verify

Use this after `tri check` and after the brief is written. Official pages beat search snippets.
A claim is trusted only when its quote is on a fetched page.

## What counts as evidence

| Source | Trust for | Never trust for |
|---|---|---|
| Fetched official docs, filings, papers, vendor pages about their own product | Facts and numbers, as a primary source | Unrelated topics |
| Two or more independent fetched sites that are not copies of one release | Facts and numbers | Opinion volume |
| Parallel search excerpts, Parallel task prose | Leads: which URL to fetch next | A claim in the brief |
| last30days posts | Opinion, complaints, practitioner experience | Facts, numbers, dates |
| Firecrawl scrape / JSON extract of a named URL | Page text and exact fields | Broad discovery |

If a number, date, or product limit is not on a fetched official or primary page, mark it unconfirmed.
If the official page and a secondary page disagree, keep both, prefer the official page, and say so.

## Mechanical checks

1. `tri check <run>` merges claims, quote-checks every non-social source, and counts independent sites.
2. Verifiers try to refute every key claim, every flagged claim, and every number.
3. `tri verify <run>` fails closed when:
   - a source id is not `url_id(url)`
   - `sources.jsonl` is non-empty and `candidates.txt` is missing
   - `candidates.txt` drifts from `sources.jsonl` (row count, `url_id`, or the set of source ids)
   - a page filename does not match its frontmatter URL (`pages/*.md`) or JSON `url` (`pages/*.json`)
   - a claim cites a page that was never fetched
   - a quote status in `check.jsonl` no longer matches the page
   - spend rows are not numeric
   - a search file's id does not match its filename
   - a verdict id has no claim
   - the brief is missing **Answer:**, confidence labels, or `## Sources`
   - the brief cites a URL whose page was not fetched (`pages/*.md` or `pages/*.json`)
   - last30days wrote `Sources: none` or `No candidates survived` and the brief has no `Partial:`
     note that names last30days or the social layer

Warnings, not failures: missing `check.jsonl` before the brief exists; empty or failed last30days
output when the brief already has that `Partial:` note; partial social coverage, including
last30days lines that say `Some sources failed:`.

## GOOD and DONE

GOOD, from the original skill definition:
- Every finding has a fetched source and a confidence label.
- Quotes passed `check`.
- Social is labeled as opinion.
- Caps, skips, and failed sources are named in the brief.
- Ambiguity that would change the answer is asked once, not guessed.

DONE:
- `brief.md` is written in the skill format.
- `tri status <run>` has been run.
- `tri verify <run>` prints `VERIFY OK`.
- Partial engines are named. A failed engine is never reported as "no results".

If a required key is missing, stop and ask. Do not invent credentials, swap engines, or raise confidence to fill a gap.
