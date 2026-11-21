"""Measured LLM cost per filing. Never estimated: every figure comes from provider usage counts.
Usage is recorded on the comparison, so a filing that produced no alert still reports its cost."""
import argparse
import statistics

from app.db import conn, q


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--ticker", action="append")
    a = ap.parse_args(argv)
    tk = [t.upper() for t in a.ticker] if a.ticker else None
    with conn() as c:
        rows = q(c, """select f.id, co.ticker, f.form, f.period_end,
                              sum(cm.tokens_in) ti, sum(cm.tokens_out) to_, sum(cm.cost_usd) usd,
                              (select count(*) from judgments j where j.comparison_id=any(array_agg(cm.id))) judged,
                              (select count(*) from judgments j where j.comparison_id=any(array_agg(cm.id)) and j.rank is not null) alerted
                       from comparisons cm
                       join filings f on f.id=cm.filing_id
                       join companies co on co.cik=f.cik
                       where cm.status='judged' and (%s::text[] is null or co.ticker=any(%s))
                       group by f.id, co.ticker, f.form, f.period_end order by co.ticker, f.period_end""", tk, tk)
    if not rows:
        print("no judged filings yet; run: uv run python -m app.judge --ticker AAPL")
        return
    print(f"{'ticker':8} {'form':6} {'period':12} {'judged':>7} {'alerted':>8} {'tok_in':>9} {'tok_out':>8} {'usd':>9}")
    for r in rows:
        print(f"{r['ticker']:8} {r['form']:6} {str(r['period_end']):12} {r['judged']:7} {r['alerted']:8} "
              f"{r['ti'] or 0:9} {r['to_'] or 0:8} {float(r['usd'] or 0):9.4f}")
    costs = sorted(float(r["usd"] or 0) for r in rows)
    mean = statistics.mean(costs)
    p90 = costs[min(len(costs) - 1, int(len(costs) * 0.9))]
    silent = sum(1 for r in rows if not r["alerted"])
    print(f"\nfilings: {len(costs)}   mean ${mean:.4f}   median ${statistics.median(costs):.4f}   p90 ${p90:.4f}")
    print(f"silent filings (nothing scored high enough to send): {silent}/{len(rows)}")
    print(f"projected: 500 companies x 5 filings/yr = 2500 filings/yr -> ${mean * 2500:,.2f}/yr at this rate")
    if mean:
        print(f"a $100 credit covers about {int(100 / mean):,} filings")
    with conn() as c:
        cc = q(c, "select count(*) n, coalesce(sum(hits),0) hits, coalesce(sum(cost_usd),0) usd from llm_cache")[0]
    if cc["n"]:
        saved = float(cc["usd"]) / max(1, cc["n"]) * cc["hits"]
        print(f"cache: {cc['n']} answers stored, {cc['hits']} reused -> about ${saved:.2f} not spent again")
    print("\nprices come from app.llm.PRICES; verify at platform.claude.com before quoting them")


if __name__ == "__main__":
    main()
