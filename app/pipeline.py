"""Per-filing stages. Each is idempotent: re-running a stage on the same filing produces no duplicates."""
import traceback

import numpy as np

from app import align as A
from app.db import one, q, tx
from app.embed import embed_section, vec
from app.sections import extract
from app.text import h, paras

ORDER = ["new", "fetched", "extracted", "embedded", "compared", "judged", "alerted"]


def _set(c, fid, status, err=None):
    c.execute("update filings set status=%s, error=%s where id=%s", (status, err, fid))


def upsert_filing(c, cik, form, accession, filed, period_end, url):
    base = form.replace("/A", "")
    r = one(c, """insert into filings(cik, form, form_base, is_amendment, accession, period_end, filed_at, url)
                  values (%s,%s,%s,%s,%s,%s,%s,%s)
                  on conflict (accession) do update set url=coalesce(filings.url, excluded.url), period_end=coalesce(filings.period_end, excluded.period_end)
                  returning id, status""", cik, form, base, form.endswith("/A"), accession, period_end, filed, url)
    if form.endswith("/A"):
        orig = one(c, """select id from filings where cik=%s and form=%s and period_end=%s and id<>%s order by filed_at limit 1""",
                   cik, base, period_end, r["id"])
        if orig:
            c.execute("update filings set amends_id=%s where id=%s", (orig["id"], r["id"]))
    return r["id"]


def extract_stage(c, fid, html):
    f = one(c, "select * from filings where id=%s", fid)
    if f["is_amendment"]:
        _set(c, fid, "extracted", "amendment: stored, not compared")
        return
    # re-extraction invalidates every comparison this filing takes part in; successors get re-compared by the worker
    c.execute("update filings set status='embedded', error='prev re-extracted' where id in (select filing_id from comparisons where prev_id=%s)", (fid,))
    c.execute("delete from comparisons where filing_id=%s or prev_id=%s", (fid, fid))
    c.execute("delete from sections where filing_id=%s", (fid,))
    for s in extract(html, f["form_base"]):
        sid = one(c, "insert into sections(filing_id,name,text,status,method) values (%s,%s,%s,%s,%s) returning id",
                  fid, s.name, s.text, s.status, s.method)["id"]
        if s.status == "ok":
            for i, t in enumerate(paras(s.text)):
                c.execute("insert into paras(section_id,idx,text,hash) values (%s,%s,%s,%s)", (sid, i, t, h(t)))
    _set(c, fid, "extracted")


def embed_stage(c, fid):
    for s in q(c, "select id from sections where filing_id=%s and status='ok'", fid):
        embed_section(c, s["id"])
    _set(c, fid, "embedded")


def prev_filings(c, f):
    """Comparison targets per the rules: (prev_id, kind, alertable)."""
    out = []
    if f["is_amendment"]:
        return out
    if f["form_base"] == "10-K":
        p = one(c, """select id from filings where cik=%s and form_base='10-K' and not is_amendment and period_end<%s
                      order by period_end desc limit 1""", f["cik"], f["period_end"])
        if p:
            out.append((p["id"], "annual", True))
    else:
        p = one(c, """select id from filings where cik=%s and not is_amendment and period_end<%s
                      order by period_end desc limit 1""", f["cik"], f["period_end"])
        if p:
            out.append((p["id"], "prior_period", True))
        y = one(c, """select id from filings where cik=%s and form_base='10-Q' and not is_amendment
                      and period_end between %s - interval '380 days' and %s - interval '350 days'
                      order by period_end desc limit 1""", f["cik"], f["period_end"], f["period_end"])
        if y:
            out.append((y["id"], "yoy_quarter", False))
    return out


def _load(c, fid):
    rows = q(c, """select p.id, p.text, p.hash, p.emb, s.name, s.status from paras p join sections s on s.id=p.section_id
                   where s.filing_id=%s order by s.name, p.idx""", fid)
    by, allp = {}, []
    for r in rows:
        p = A.P(r["id"], r["text"], r["hash"], vec(r["emb"]) if r["emb"] is not None else None, r["name"])
        by.setdefault(r["name"], []).append(p)
        allp.append(p)
    st = {r["name"]: r["status"] for r in q(c, "select name, status from sections where filing_id=%s", fid)}
    return by, allp, st


def compare_stage(c, fid):
    f = one(c, "select * from filings where id=%s", fid)
    if f["period_end"] is None:
        _set(c, fid, "failed", "no period_end")
        return
    for prev_id, kind, alertable in prev_filings(c, f):
        pst = one(c, "select status from filings where id=%s", prev_id)["status"]
        if pst not in ("embedded", "compared", "judged", "alerted"):
            _set(c, fid, "embedded", f"waiting: prev filing {prev_id} has status {pst}")
            return
        cid = one(c, """insert into comparisons(filing_id, prev_id, kind, alertable) values (%s,%s,%s,%s)
                        on conflict (filing_id, prev_id, kind) do update set status='new', error=null returning id""",
                  fid, prev_id, kind, alertable)["id"]
        try:
            n_changes = _compare(c, cid, prev_id, fid)
            c.execute("update comparisons set status='aligned', error=%s where id=%s", (f"{n_changes} changes", cid))
        except Exception as e:
            c.execute("update comparisons set status='failed', error=%s where id=%s", (traceback.format_exc()[-800:], cid))
            raise
    _set(c, fid, "compared")


def _compare(c, cid, old_fid, new_fid):
    c.execute("delete from changes where comparison_id=%s", (cid,))
    ob, oa, ost = _load(c, old_fid)
    nb, na, nst = _load(c, new_fid)
    n = 0
    for sec in sorted(set(ob) | set(nb)):
        # a 10-Q "no material changes" pointer, or a missing section on either side, is not a wholesale removal/addition
        if ost.get(sec) != "ok" or nst.get(sec) != "ok":
            continue
        for ch in A.align(sec, ob.get(sec, []), nb.get(sec, []), all_old=oa, all_new=na):
            c.execute("""insert into changes(comparison_id, section, kind, old_para_id, new_para_id, old_text, new_text, diff, sim, review, noise)
                         values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) on conflict do nothing""",
                      (cid, sec, ch.kind, ch.old and ch.old.id, ch.new and ch.new.id, ch.old and ch.old.text, ch.new and ch.new.text,
                       ch.diff(), ch.sim, ch.review, ch.noise))
            n += 1
    return n


def run(fid, html=None, upto="compared"):
    """Advance one filing through the stages up to `upto`. html needed only if not yet extracted."""
    with tx() as c:
        f = one(c, "select * from filings where id=%s", fid)
        try:
            cur = ORDER.index(f["status"]) if f["status"] in ORDER else 0
            if cur < ORDER.index("extracted") and ORDER.index(upto) >= ORDER.index("extracted"):
                if html is None:
                    raise RuntimeError("html required for extraction")
                extract_stage(c, fid, html)
                cur = ORDER.index("extracted")
            if cur < ORDER.index("embedded") <= ORDER.index(upto):
                embed_stage(c, fid)
                cur = ORDER.index("embedded")
            if cur < ORDER.index("compared") <= ORDER.index(upto):
                compare_stage(c, fid)
        except Exception:
            err = traceback.format_exc()[-1500:]
            c.rollback()
            c.execute("update filings set status='failed', error=%s where id=%s", (err, fid))
            c.commit()
            raise
