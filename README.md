# Filing Change Alerts

When a US public company files a new 10-K or 10-Q, compare it with the right earlier filing, rank the changes, and email the top 3 that matter, each with a reason, the exact quote and a link to the source.

**Status: Phase 1 (ingestion, extraction, alignment) built. Phases 2–5 (judgment, alerts, peers, billing) not started.**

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
2. **Extraction** (`app/sections.py`). Form-aware item mapping; edgartools section detection first, regex item split as fallback. Table of contents, page headers and `PART` boundaries are stripped. Liquidity is split out of MD&A only when a clear heading exists. Statuses: `ok`, `absent` (form has no such item), `extraction_failed` (should exist, not found; `method=incorporated_by_reference` when MD&A points to Exhibit 13), `no_change_ref` (10-Q Item 1A that only points back to the 10-K).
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

## Known limitations (Phase 1)

- Tables are dropped; only prose is compared.
- Amendments are stored and linked but not compared.
- A 10-Q that lists risk-factor changes "except as noted below" is compared only with the prior 10-Q's risk factors, not the 10-K's. When the prior 10-Q is a bare pointer, no risk-factor comparison is produced for that pair.
- `SIM_HI`/`SIM_LO` (0.92 / 0.60) are starting guesses; tune against hand labels in Phase 2.
- Period end comes from the submissions JSON `reportDate`; filings without one are marked failed.
- No 8-K handling yet.
- Nothing here is investment advice.
