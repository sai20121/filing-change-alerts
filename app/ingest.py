import csv
import json
import logging
from datetime import date, datetime, timedelta, timezone

from app import pipeline as P
from app import src_edgar as E
from app.db import one, q, tx

log = logging.getLogger("ingest")
FORMS = ("10-K", "10-Q", "10-K/A", "10-Q/A")


def load_universe(path="data/universe.csv", validate=True):
    """CSV: ticker,cik,name,sector,industry. Returns list of mismatches against SEC company_tickers.json."""
    rows = list(csv.DictReader(open(path)))
    bad = []
    sec = E.company_tickers() if validate else {}
    with tx() as c:
        c.execute("update companies set in_universe=false")
        for r in rows:
            cik = int(r["cik"])
            t = r["ticker"].upper()
            if validate and t in sec and sec[t][0] != cik:
                bad.append((t, cik, sec[t][0]))
            if validate and t not in sec:
                bad.append((t, cik, None))
            c.execute("""insert into companies(cik,ticker,name,sector,industry,in_universe,updated_at) values (%s,%s,%s,%s,%s,true,now())
                         on conflict (cik) do update set ticker=excluded.ticker, name=excluded.name, sector=excluded.sector,
                         industry=excluded.industry, in_universe=true, updated_at=now()""", (cik, t, r["name"], r["sector"], r["industry"]))
    return bad


def _universe_ciks(c):
    return {r["cik"] for r in q(c, "select cik from companies where in_universe")}


def register(c, cik, form, accession, filed, period_end, primary_doc):
    url = E.doc_url(cik, accession, primary_doc) if primary_doc else None
    return P.upsert_filing(c, cik, form, accession, filed, period_end, url)


def confirm(c, hit):
    """Look the feed hit up in the company's submissions JSON for period_end + primary doc. None if not there yet."""
    for form, acc, filed, rd, doc in E.filing_list(hit.cik):
        if acc == hit.accession:
            return register(c, hit.cik, form, acc, filed, rd, doc)
    return None


def poll():
    """One pass over the latest-filings feeds. Returns new filing ids."""
    new = []
    with tx() as c:
        ciks = _universe_ciks(c)
        seen = one(c, "select value from poll_state where name='seen'")
        seen = set(json.loads(seen["value"])) if seen else set()
        for form in ("10-K", "10-Q"):
            for h in E.latest_feed(form, count=100):
                if h.accession in seen or h.cik not in ciks:
                    continue
                fid = confirm(c, h)
                if fid is None:  # not in submissions yet; try next poll
                    continue
                seen.add(h.accession)
                new.append(fid)
        seen = sorted(seen)[-5000:]
        c.execute("insert into poll_state(name,value,at) values ('seen',%s,now()) on conflict (name) do update set value=excluded.value, at=now()",
                  (json.dumps(seen),))
    return new


def reconcile(days=3):
    """Nightly: walk every universe company's submissions for the last N days; register anything missed."""
    new = []
    since = date.today() - timedelta(days=days)
    with tx() as c:
        for cik in sorted(_universe_ciks(c)):
            for form, acc, filed, rd, doc in E.filing_list(cik):
                if filed < since:
                    break
                if not one(c, "select 1 from filings where accession=%s", acc):
                    new.append(register(c, cik, form, acc, filed, rd, doc))
    return new


def process(fid):
    with tx() as c:
        f = one(c, "select f.*, c.ticker from filings f join companies c on c.cik=f.cik where f.id=%s", fid)
    if f["status"] in ("compared", "judged", "alerted"):
        return
    html = None
    if f["status"] in ("new", "fetched", "failed"):
        doc = f["url"].rsplit("/", 1)[-1]
        html = E.fetch_html(f["cik"], f["accession"], doc)
        with tx() as c:
            c.execute("update filings set status='fetched' where id=%s and status='new'", (fid,))
    P.run(fid, html)


def pending(c):
    return [r["id"] for r in q(c, "select id from filings where status in ('new','fetched','extracted','embedded') order by filed_at")]


def market_hours(now=None):
    now = now or datetime.now(timezone.utc)
    et = now.astimezone(timezone(timedelta(hours=-5)))  # EDGAR disseminates 6am-10pm ET business days (DST ignored: 1h slack)
    return et.weekday() < 5 and 5 <= et.hour < 23
