"""Offline demo: loads the fixture filings for a fake ticker and prints the change list. No network.
   make demo            -> fixtures
   make demo-live T=AAPL -> backfill 1 company from EDGAR then print its latest comparison"""
import argparse
import sys
from datetime import date, datetime

from app import pipeline as P
from app.db import conn, migrate, one, q, tx

FIX = [("k_old", "10-K", date(2024, 9, 28), datetime(2024, 11, 1)), ("q_prev", "10-Q", date(2025, 3, 29), datetime(2025, 5, 2)),
       ("q_new", "10-Q", date(2025, 6, 28), datetime(2025, 8, 1)), ("k_new", "10-K", date(2025, 9, 27), datetime(2025, 10, 31))]


def load_fixtures(cik=999_000_001, ticker="DEMO"):
    with tx() as c:
        c.execute("insert into companies(cik,ticker,name,sector,industry,in_universe) values (%s,%s,'Demo Corp','Information Technology','Hardware',false) on conflict do nothing", (cik, ticker))
        c.execute("delete from filings where cik=%s", (cik,))
        ids = [P.upsert_filing(c, cik, form, f"{cik:010d}-25-{i:06d}", fa, pe, f"fixture://{k}.htm") for i, (k, form, pe, fa) in enumerate(FIX)]
    for (k, *_), fid in zip(FIX, ids):
        P.run(fid, open(f"tests/fixtures/{k}.htm").read())
    return ids


def show(ticker):
    with conn() as c:
        f = one(c, """select f.* from filings f join companies co on co.cik=f.cik where co.ticker=%s and f.status in ('compared','judged','alerted')
                      order by f.period_end desc limit 1""", ticker.upper())
        if not f:
            print("no compared filing for", ticker)
            return
        print(f"\n{ticker.upper()} {f['form']} period {f['period_end']} filed {f['filed_at'] and f['filed_at'].date()}")
        for cm in q(c, "select c.*, p.form pf, p.period_end pp from comparisons c join filings p on p.id=c.prev_id where c.filing_id=%s", f["id"]):
            print(f"\n== {cm['kind']} vs {cm['pf']} {cm['pp']}  alertable={cm['alertable']}  {cm['error']}")
            for x in q(c, "select * from changes where comparison_id=%s order by section, kind, id", cm["id"]):
                t = x["diff"] if x["kind"] == "modified" else (x["new_text"] or x["old_text"])
                flag = " [review]" if x["review"] else ""
                print(f"  {x['section']:12} {x['kind']:9}{flag} {t[:150]!r}")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--ticker", default="DEMO")
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--reset", action="store_true", help="re-extract filings already processed")
    ap.add_argument("--years", type=float, default=1.2)
    a = ap.parse_args(argv)
    migrate()
    if a.live:
        from app.backfill import main as bf
        bf(["--ticker", a.ticker, "--years", str(a.years)] + (["--reset"] if a.reset else []))
    else:
        load_fixtures(ticker=a.ticker)
    show(a.ticker)


if __name__ == "__main__":
    main()
