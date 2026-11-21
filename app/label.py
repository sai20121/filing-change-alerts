"""Browser labelling for the eval set. Phase 2 only; Phase 3's web.py absorbs this.
   uv run uvicorn app.label:app --port 8000   ->   http://localhost:8000
Mark the changes that genuinely deserve an alert, and grade the model's `why` 1-5.
Writes eval/labels.jsonl, which eval.run scores against."""
import json
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.db import conn, one, q

app = FastAPI()
LABELS = Path("eval/labels.jsonl")

CSS = """body{font:14px/1.5 system-ui;margin:24px;max-width:1100px}
table{border-collapse:collapse;width:100%}td,th{border:1px solid #ddd;padding:6px 8px;vertical-align:top;text-align:left}
.added{background:#f2fff2}.removed{background:#fff2f2}.modified{background:#fffdf0}
del{background:#fbb}ins{background:#bfb;text-decoration:none}
.q{font-style:italic;color:#333}.r{font-weight:700;color:#06c}a{color:#06c}"""


def _saved():
    if not LABELS.exists():
        return {}
    out = {}
    for line in LABELS.read_text().splitlines():
        if line.strip():
            d = json.loads(line)
            out[d["accession"]] = d
    return out


@app.get("/", response_class=HTMLResponse)
def index():
    with conn() as c:
        rows = q(c, """select f.id, f.accession, f.form, f.period_end, co.ticker,
                              count(j.change_id) judged, count(*) filter (where j.rank is not null) alerted
                       from filings f join companies co on co.cik=f.cik
                       left join comparisons cm on cm.filing_id=f.id
                       left join judgments j on j.comparison_id=cm.id
                       where f.status in ('judged','alerted')
                       group by f.id, co.ticker order by co.ticker, f.period_end desc""")
    s = _saved()
    h = [f"<html><head><meta charset=utf-8><style>{CSS}</style></head><body><h1>Label filings</h1>",
         f"<p>{len(s)} filings labelled so far &rarr; <code>eval/labels.jsonl</code></p><table>"
         "<tr><th>ticker</th><th>form</th><th>period</th><th>judged</th><th>alerted</th><th>labelled</th></tr>"]
    for r in rows:
        done = "yes" if r["accession"] in s else ""
        h.append(f"<tr><td><a href='/label/{r['id']}'>{r['ticker']}</a></td><td>{r['form']}</td>"
                 f"<td>{r['period_end']}</td><td>{r['judged']}</td><td>{r['alerted']}</td><td>{done}</td></tr>")
    return "".join(h) + "</table></body></html>"


@app.get("/label/{fid}", response_class=HTMLResponse)
def label(fid: int):
    with conn() as c:
        f = one(c, "select f.*, co.ticker from filings f join companies co on co.cik=f.cik where f.id=%s", fid)
        rows = q(c, """select ch.*, j.label, j.score, j.why, j.quote, j.rank, j.evidence_ok, cm.kind ckind
                       from changes ch join comparisons cm on cm.id=ch.comparison_id
                       left join judgments j on j.change_id=ch.id
                       where cm.filing_id=%s and cm.alertable and j.change_id is not null
                       order by j.rank nulls last, j.score desc, ch.id""", fid)
    prev = _saved().get(f["accession"], {})
    picked, grades = set(prev.get("important", [])), prev.get("why_grades", {})
    h = [f"<html><head><meta charset=utf-8><style>{CSS}</style></head><body>",
         f"<h1>{f['ticker']} {f['form']} {f['period_end']}</h1>",
         "<p>Tick every change that genuinely deserves to be in an alert, whatever the model ranked. "
         "Grade the model's <i>why</i> 1-5 where it wrote one (blank = skip).</p>",
         f"<form method=post action='/label/{fid}'><table>"
         "<tr><th>keep</th><th>rank</th><th>section</th><th>label</th><th>score</th><th>model's why / quote</th><th>grade</th><th>change</th></tr>"]
    for r in rows:
        from app.judge import _cut
        body = _cut(r["diff"] or r["new_text"] or r["old_text"] or "", 700)
        body = body.replace("[-", "<del>").replace("-]", "</del>").replace("{+", "<ins>").replace("+}", "</ins>")
        ck = "checked" if str(r["id"]) in {str(x) for x in picked} else ""
        g = grades.get(str(r["id"]), "")
        rank = f"<span class=r>#{r['rank']}</span>" if r["rank"] else ""
        ev = "" if r["evidence_ok"] is not False else " <b>(dropped: evidence)</b>"
        h.append(f"<tr class={r['kind']}><td><input type=checkbox name=keep value={r['id']} {ck}></td>"
                 f"<td>{rank}</td><td>{r['section']}</td><td>{r['label'] or ''}</td><td>{r['score'] or ''}</td>"
                 f"<td>{r['why'] or ''}{ev}<br><span class=q>{(r['quote'] or '')[:220]}</span></td>"
                 f"<td><input name=g_{r['id']} value='{g}' size=2></td><td>{body}</td></tr>")
    return "".join(h) + "</table><p><button type=submit>Save</button></p></form></body></html>"


@app.post("/label/{fid}")
async def save(fid: int, request: Request):
    form = await request.form()
    keep = form.getlist("keep")
    grades = {k[2:]: v.strip() for k, v in form.items() if k.startswith("g_") and str(v).strip().isdigit()}
    with conn() as c:
        f = one(c, "select f.accession, co.ticker, f.form, f.period_end from filings f join companies co on co.cik=f.cik where f.id=%s", fid)
    rec = {"accession": f["accession"], "ticker": f["ticker"], "form": f["form"],
           "period_end": str(f["period_end"]), "important": [int(k) for k in keep], "why_grades": grades}
    LABELS.parent.mkdir(exist_ok=True)
    old = [l for l in (LABELS.read_text().splitlines() if LABELS.exists() else [])
           if l.strip() and json.loads(l)["accession"] != f["accession"]]
    LABELS.write_text("\n".join(old + [json.dumps(rec)]) + "\n")
    return RedirectResponse("/", status_code=303)
