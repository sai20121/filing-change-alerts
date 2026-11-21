# Filing Change Alerts

When a US public company files a new 10-K or 10-Q, compare it with the right earlier filing, rank the changes, and email the ones that matter, each with a reason, the exact quote and a link to the source. A quiet quarter sends nothing.

**Status: Phases 1–2 built (ingestion, extraction, alignment, judgment). Phases 3–5 (alerts, peers, billing) not started.**

## Quick start

```bash
make setup            # uv sync + .env from .env.example  (edit SEC_UA to your name/email)
make db               # Postgres 16 + pgvector via docker compose (or point DB_URL at your own)
make test             # offline test suite on synthetic fixtures
make demo             # offline: loads fixture filings, prints the change list
make demo-live T=AAPL # fetches ~1.2 years of AAPL filings from EDGAR and prints the latest comparison
```

Build the company universe from a sector list (ticker, name, sector, industry) plus SEC's CIK map, then load it:

```bash
uv run python -m app.universe --src path/to/Company_S\&HQ.xlsx   # writes data/universe.csv
uv run python -c "from app.ingest import load_universe; print(load_universe())"   # prints CIK/ticker mismatches
```

Backfill and inspect:

```bash
uv run python -m app.backfill --years 2 --limit-companies 10 [--ticker AAPL] [--resume] [--dry-run] [--all]
uv run python -m app.report --sample 20 --out out/inspect.html
uv run python -m app.worker   # polls EDGAR every 10 min during EDGAR hours, reconciles nightly
```

First real run downloads the `all-MiniLM-L6-v2` embedding model (~90 MB). `EMB_BACKEND=hash` is an offline fallback used by tests; its similarities are lower than the real model's, so do not tune thresholds with it.

## How it works

1. **Discovery.** Worker polls the EDGAR latest-filings Atom feed for 10-K and 10-Q, matches hits to universe CIKs, confirms each against the company's submissions JSON (`data.sec.gov`) for period end and primary document, and keeps a seen-accession checkpoint. A nightly pass walks every company's submissions for the last 3 days to catch anything the feed missed. All requests go through one rate limiter (`SEC_RPS`, default 6/s) with the `SEC_UA` identity header; edgartools' own requests are routed through the same limiter.
2. **Extraction** (`app/sections.py`). Running page headers are removed first: a short line
   repeating five or more times is furniture, not content. Microsoft prints "PART I / Item 1A" at
   the top of every page, which made `ITEM_HEAD` match 107 times in one 10-K and cut every section
   off at the next page's header — risk factors came through at 4.8k characters instead of ~90k.
   The real heading appears once and survives. Where both the library and the regex split find a
   section, the fuller one wins. Form-aware item mapping; edgartools section detection first, regex item split as fallback. Table of contents, page headers and `PART` boundaries are stripped. Liquidity is split out of MD&A only when a clear heading exists. Statuses: `ok`, `absent` (form has no such item), `extraction_failed` (should exist, not found; `method=incorporated_by_reference` when MD&A points to Exhibit 13), `no_change_ref` (10-Q Item 1A that only points back to the 10-K).
3. **Paragraphs + embeddings.** Split on blank lines, merge fragments < 40 chars, hash after Unicode/whitespace/quote normalization. Paragraphs are embedded once per hash per model.
4. **Comparisons** (`app/pipeline.py`):

   | New filing | Against | kind | alerts |
   |---|---|---|---|
   | 10-K | previous 10-K | `annual` | yes |
   | 10-Q | most recent earlier 10-K or 10-Q | `prior_period` | yes |
   | 10-Q | same quarter last year | `yoy_quarter` | stored only |
   | 10-K/A, 10-Q/A | nothing | — | stored, linked to the original via `amends_id` |

5. **Alignment** (`app/align.py`). Exact-hash pairs are unchanged. The rest are matched one-to-one with `linear_sum_assignment` on cosine similarity: ≥ `SIM_HI` → modified; `SIM_LO`..`SIM_HI` → modified with `review=true`; below → unmatched. Unmatched become removed/added unless the same text exists elsewhere in the other filing (a move). Sections that are not `ok` on both sides are skipped, so a 10-Q "no material changes" pointer never shows as a mass removal.

Every stage is idempotent; `filings.status` tracks progress (`new → fetched → extracted → embedded → compared → judged → alerted`, or `failed` with the traceback in `error`). Comparison-level failures live on `comparisons.status/error`.

## Phase 2: judgment

Turns hundreds of raw changes into the 3 that matter. Set `ANTHROPIC_API_KEY` in `.env`, then:

```bash
uv run python -m app.llm --probe              # prove the models work, in seconds
uv run python -m app.judge --ticker AAPL      # classify, check, rank
uv run python -m app.cost                     # measured tokens and USD per filing
uv run python -m app.report --ticker AAPL --out out/inspect.html   # alert shown at the top
```

Order per comparison: **rule noise → dedup → classify (cheap model, batched) → quote check → rank → evidence check (main model) → store.**

Two rules are absolute:

0. **The model is shown one quotable block, named as the only source.** The word-level diff is
   included as context and marked unquotable: it interleaves old and new wording, so a quote taken
   across it exists in neither version and fails the check. A change that is otherwise worth
   sending gets exactly one repair attempt — a separate call asking for an unbroken run of words
   from the passage — before it is dropped. Repaired or not, the verbatim check still decides.

1. **No quote, no alert.** Every change shown carries a quote verified verbatim against the filing in code (additions and modifications against the new text, removals against the old). A quote the model invented or paraphrased disqualifies the change from ranking. It is still stored, so the quote pass rate stays measurable.
2. **A filing may produce no alert at all.** Changes are sent only when they score at or above
   `ALERT_MIN_SCORE` (4), up to `ALERT_MAX` (5). When a candidate fails the evidence check it is dropped, not rewritten, and the next candidate is not promoted to pad the count back to three. If nothing survives, no alert is sent.

Ranking is score first, then how much a reader needs to know: going_concern > new_litigation >
risk_escalated > new_risk > guidance_change > the rest.

Discrete external events — `going_concern`, `new_litigation`, `litigation_update` — clear a lower
bar (`ALERT_EVENT_MIN_SCORE`, 3). A ruling in litigation the company already disclosed reads as an
update and tends to score 3, and the flat floor was dropping the Ninth Circuit decision in the Epic
Games case. They are not ranked above higher-scoring changes, only allowed through.

The floor and cap come from grading twelve alerts against real Apple filings: everything scored 4
was worth sending (4/4), everything scored 3 or below was roughly a coin flip (2/8), and a fixed
count of three was wrong in both directions — too few for a dense 10-K carrying about seven worthy
changes, and too many for a quiet 10-Q where it padded with a cross-reference edit. Re-grade and
re-tune these numbers once there are hand labels across more companies.

The cheap model does the bulk classification (that is where the volume is) and the stronger model does the evidence check on the few candidates that could reach the top, which is where a mistake would actually reach a user.

Two alerts whose paragraphs are more than `ALERT_DEDUP_SIM` (0.90) alike are treated as saying the
same thing, and only the higher-scored one is sent: three alerts all reporting supply constraints
read as padding rather than three findings.

### Trying another company

```bash
uv run python -m app.demo --live --ticker MSFT --years 2
uv run python -m app.judge --ticker MSFT
uv run python -m app.report --ticker MSFT --out out/msft.html
```

A ticker not already in the universe is added automatically from SEC's CIK map. Doing this with
Microsoft is what exposed the layout-table bug above: check the `chars` column in the inspection
report for a new filer before trusting its alerts. Risk factors under about 10k characters in a
10-K means extraction failed, not that the company disclosed little.

### Why was this not sent?

```bash
uv run python -m app.judge --explain 0000320193-26-000013
uv run python -m app.judge --explain 0000320193-26-000013 --grep "Epic"
```

Prints every judged candidate with its label, score, and whether it cleared the bar
(`ok`, `low` = below the floor, `QUOTE` = quote not verbatim, `EVID` = explanation unsupported).
Reads stored rows only, so it costs nothing and needs no re-run.

### Measuring it

```bash
uv run uvicorn app.label:app --port 8000   # tick the changes that deserve an alert; grade the wording
uv run python -m eval.run                  # recall@3, precision@3, quote pass, evidence pass, why grade
```

Labels are stored in `eval/labels.jsonl`, keyed by accession, so re-labelling a filing replaces its row.

### Checking the model before a long run

```bash
uv run python -m app.llm            # which models this key can see
uv run python -m app.llm --probe    # one real call per model, proves the output shape
```

`--probe` is worth running after any model or prompt change: it fails in seconds instead of
part-way through a 15-minute filing.

### Not paying twice

Answers are cached in `llm_cache`, keyed by the exact text sent to the model plus the model name
and `PROMPT_VERSION`. Re-extraction creates new `changes` rows with new ids, so keying on the text
is what makes the cache survive a pipeline change: only paragraphs that actually changed are
re-judged. Bump `PROMPT_VERSION` in `app/judge.py` whenever a system prompt changes, or old answers
would be reused against new instructions. `--no-cache` forces fresh calls.

What is already stored, and never re-fetched: filing HTML in `.cache/edgar/`, extracted text and
paragraphs in Postgres. Re-running only re-does work whose inputs changed.

### Rate limits

Groq's free tier allows 8,000 tokens per minute. `LLM_TPM` makes the client spend from a rolling
60-second budget and wait when the next call would not fit, rather than firing and retrying 429s.
Defaults (`LLM_BATCH=4`, `LLM_MAX_CHARS=700`, `LLM_MAX_TOKENS=900`) keep one request near 3,300
tokens, so roughly two requests per minute: a 140-change annual comparison takes around 15 minutes.
On a paid tier raise `LLM_TPM` and `LLM_BATCH` together.

Structured output differs by provider. On Anthropic the schema is sent as a **forced tool call**,
so the reply is a typed object rather than JSON parsed out of prose. On OpenAI-compatible providers
it is a strict JSON schema, falling back to plain JSON mode if the model cannot satisfy it.

429s honour the provider's `retry-after` header rather than guessing a backoff. `LLM_TPM` adds a
client-side tokens-per-minute budget on top; leave it at 0 on Anthropic and set it to 8000 on
Groq's free tier.

`gpt-oss` models (Groq) reason before answering and that reasoning is billed as output. With too
small a `LLM_MAX_TOKENS` they spend the whole budget thinking and return nothing, which Groq reports
as `json_validate_failed` with an empty `failed_generation`. `LLM_REASONING=low` and a generous
`LLM_MAX_TOKENS` avoid it. Claude models have no such behaviour.

Costs printed by `app.cost` use the table in `app/llm.py`. Verify current rates at
platform.claude.com before quoting a figure: published prices change. If a batch still fails it is split in half and retried, and only a single change that fails
alone is skipped, so one bad batch never costs the whole filing.

## Known limitations (Phase 1)

- Tables holding figures are dropped; only prose is compared. Tables holding prose are kept:
  many filers lay the whole document out in tables, and dropping all of them reduced Microsoft's
  risk factors from 20+ pages to 3.5k characters, so the judge saw a fragment and found almost
  nothing. `_is_data_table` decides, and it is a heuristic worth re-checking on a new filer.
- Amendments are stored and linked but not compared.
- A 10-Q that lists risk-factor changes "except as noted below" is compared only with the prior 10-Q's risk factors, not the 10-K's. When the prior 10-Q is a bare pointer, no risk-factor comparison is produced for that pair.
- `SIM_HI`/`SIM_LO` (0.92 / 0.60) are starting guesses; tune against hand labels in Phase 2.
- Period end comes from the submissions JSON `reportDate`; filings without one are marked failed.
- No 8-K handling yet.
- Phase 2: thresholds and the scoring rubric are untuned until there are hand labels to score against. Run the labeller before trusting recall@3.
- Phase 2: `numbers_only` treats any number-only change as noise, so a large movement in a figure is filtered along with a trivial one. Revisit once labels show whether that loses anything.
- Nothing here is investment advice.
