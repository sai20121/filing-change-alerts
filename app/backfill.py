import argparse
import logging
import sys
from datetime import date, timedelta

from app import ingest as I
from app import src_edgar as E
from app.db import conn, migrate, one, q, tx

log = logging.getLogger("backfill")


def _ensure(tickers):
    """Add a ticker the universe does not have yet, looking its CIK up at SEC.
    Trying a new company should not need a hand-written SQL insert first."""
    want = [t.upper() for t in tickers]
    with conn() as c:
        have = {r["ticker"] for r in q(c, "select ticker from companies where ticker=any(%s)", want)}
    missing = [t for t in want if t not in have]
    if not missing:
        return
    sec = E.company_tickers()
    with tx() as c:
        for t in missing:
            if t not in sec:
                log.warning("%s: no CIK at SEC, skipping", t)
                continue
            cik, name = sec[t]
            c.execute("""insert into companies(cik,ticker,name,in_universe) values (%s,%s,%s,false)
                         on conflict (cik) do update set ticker=excluded.ticker""", (cik, t, name))
            log.info("added %s (CIK %s) %s", t, cik, name)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--years", type=float, default=2)
    ap.add_argument("--ticker", action="append", help="repeatable")
    ap.add_argument("--limit-companies", type=int, default=10)
    ap.add_argument("--all", action="store_true", help="whole universe (overrides --limit-companies)")
    ap.add_argument("--resume", action="store_true", help="skip companies that already have filings registered")
    ap.add_argument("--dry-run", action="store_true", help="list what would be fetched, touch nothing")
    ap.add_argument("--reset", action="store_true",
                    help="re-extract filings already processed (use after changing extraction or alignment code)")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", stream=sys.stdout)
    migrate()
    since = date.today() - timedelta(days=int(365 * a.years) + 120)  # +120d so the first filing has a predecessor

    if a.ticker:
        _ensure(a.ticker)
    with conn() as c:
        if a.ticker:
            cos = q(c, "select cik, ticker from companies where ticker = any(%s) order by ticker", [t.upper() for t in a.ticker])
        else:
            cos = q(c, "select cik, ticker from companies where in_universe order by ticker" + ("" if a.all else " limit %s"),
                    *([] if a.all else [a.limit_companies]))
    if a.reset and not a.dry_run:
        with tx() as c:
            ciks = [co["cik"] for co in cos]
            c.execute("delete from comparisons where filing_id in (select id from filings where cik = any(%s))", (ciks,))
            n = c.execute("update filings set status='new', error=null where cik = any(%s)", (ciks,)).rowcount
        log.info("reset %d filings for re-extraction", n)

    for co in cos:
        with conn() as c:
            if a.resume and one(c, "select 1 from filings where cik=%s and status='compared' limit 1", co["cik"]):
                log.info("%s: done, skipping", co["ticker"])
                continue
        fl = [f for f in E.filing_list(co["cik"]) if f[2] >= since]
        fl.sort(key=lambda f: f[2])  # oldest first so each filing's predecessor exists
        log.info("%s: %d filings since %s", co["ticker"], len(fl), since)
        if a.dry_run:
            for form, acc, filed, rd, doc in fl:
                print(f"  {co['ticker']:6} {form:7} filed={filed} period={rd} {acc}")
            continue
        for form, acc, filed, rd, doc in fl:
            with tx() as c:
                fid = I.register(c, co["cik"], form, acc, filed, rd, doc)
            try:
                I.process(fid)
            except Exception:
                log.exception("%s %s failed", co["ticker"], acc)


if __name__ == "__main__":
    main()
