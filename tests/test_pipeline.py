from datetime import date, datetime

import pytest

from app import pipeline as P
from app.db import one, q, tx
from tests.conftest import fx

CIK = 424242
FIX = [("k_old", "10-K", date(2024, 9, 28)), ("q_prev", "10-Q", date(2025, 3, 29)), ("q_new", "10-Q", date(2025, 6, 28)), ("k_new", "10-K", date(2025, 9, 27))]


@pytest.fixture
def filings(db):
    with tx() as c:
        c.execute("insert into companies(cik,ticker,name) values (%s,'TST','Test') on conflict do nothing", (CIK,))
        c.execute("delete from filings where cik=%s", (CIK,))
        ids = {k: P.upsert_filing(c, CIK, form, f"{CIK:010d}-25-{i:06d}", datetime(2025, 1, 1), pe, None) for i, (k, form, pe) in enumerate(FIX)}
    return ids


def counts(c):
    return tuple(one(c, f"select count(*) n from {t}")["n"] for t in ("sections", "paras", "comparisons", "changes"))


def test_pipeline_end_to_end_and_idempotent(filings):
    for k, *_ in FIX:
        P.run(filings[k], fx(k))
    with tx() as c:
        before = counts(c)
        assert {r["status"] for r in q(c, "select status from filings where cik=%s", CIK)} == {"compared"}
        cmp = {(r["kind"], r["alertable"]) for r in q(c, "select kind, alertable from comparisons")}
        assert ("annual", True) in cmp and ("prior_period", True) in cmp
        ch = q(c, """select x.section, x.kind from changes x join comparisons c on c.id=x.comparison_id
                     join filings f on f.id=c.filing_id where f.form_base='10-K' and c.kind='annual'""")
        kinds = sorted((r["section"], r["kind"]) for r in ch)
        assert kinds.count(("risk_factors", "modified")) == 2
        assert ("risk_factors", "removed") in kinds and ("risk_factors", "added") in kinds and ("legal", "added") in kinds
        # q_prev risk_factors is a 10-K pointer -> no wholesale removal rows
        qp = q(c, "select x.* from changes x join comparisons c on c.id=x.comparison_id where c.filing_id=%s and x.section='risk_factors'", filings["q_prev"])
        assert qp == []
    # rerun every stage from scratch: same counts, no duplicates
    with tx() as c:
        c.execute("update filings set status='new' where cik=%s", (CIK,))
    for k, *_ in FIX:
        P.run(filings[k], fx(k))
    with tx() as c:
        assert counts(c) == before


def test_amendment_is_stored_linked_not_compared(filings):
    P.run(filings["k_old"], fx("k_old"))
    with tx() as c:
        aid = P.upsert_filing(c, CIK, "10-K/A", f"{CIK:010d}-25-000099", datetime(2025, 1, 15), date(2024, 9, 28), None)
    P.run(aid, fx("k_old"))
    with tx() as c:
        a = one(c, "select * from filings where id=%s", aid)
        assert a["is_amendment"] and a["amends_id"] == filings["k_old"]
        assert one(c, "select count(*) n from comparisons where filing_id=%s", aid)["n"] == 0


def test_waits_for_unprocessed_prev(filings):
    # k_new's predecessor k_old is registered but not processed -> k_new parks at 'embedded' with a note
    P.run(filings["k_new"], fx("k_new"))
    with tx() as c:
        f = one(c, "select status, error from filings where id=%s", filings["k_new"])
        assert f["status"] == "embedded" and "waiting" in f["error"]
