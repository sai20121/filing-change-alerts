import argparse
import html as H
from pathlib import Path

from app.db import conn, q

CSS = """body{font:14px/1.4 system-ui;margin:20px;max-width:1200px}h2{margin-top:40px;border-top:2px solid #ccc;padding-top:10px}
table{border-collapse:collapse;width:100%}td,th{border:1px solid #ddd;padding:4px 6px;vertical-align:top;text-align:left}
.ok{color:#060}.bad{color:#a00}.warn{color:#a60}.para{border-left:3px solid #ddd;padding-left:6px;margin:2px 0;white-space:pre-wrap;font-size:12px}
.added{background:#e6ffe6}.removed{background:#ffe6e6}.modified{background:#fff8dc}.noiserow{opacity:.45}ol.alert li{margin:8px 0}.q{color:#444;font-style:italic}.diff del{background:#fbb}.diff ins{background:#bfb;text-decoration:none}"""


def esc(s):
    return H.escape(s or "")


def diff_html(d):
    d = esc(d)
    return d.replace("[-", "<del>").replace("-]", "</del>").replace("{+", "<ins>").replace("+}", "</ins>")


def render(c, fids):
    out = [f"<html><head><meta charset=utf-8><style>{CSS}</style></head><body><h1>Inspection report</h1><p>{len(fids)} filings sampled from the local database.</p>"]
    for fid in fids:
        f = q(c, "select f.*, co.ticker, co.name cname from filings f join companies co on co.cik=f.cik where f.id=%s", fid)[0]
        out.append(f"<h2>{esc(f['ticker'])} {esc(f['form'])} period={f['period_end']} filed={f['filed_at'] and f['filed_at'].date()} status=<b>{esc(f['status'])}</b></h2>")
        if f["url"]:
            out.append(f"<p><a href='{esc(f['url'])}'>{esc(f['accession'])}</a></p>")
        if f["error"]:
            out.append(f"<p class=bad>{esc(f['error'])}</p>")
        alerts = q(c, """select j.rank, j.label, j.score, j.why, j.quote, ch.section
                          from judgments j join changes ch on ch.id=j.change_id
                          join comparisons cm on cm.id=j.comparison_id
                          where cm.filing_id=%s and j.rank is not null order by j.rank""", fid)
        if alerts:
            out.append(f"<h3>Alert: {len(alerts)} change(s) worth sending</h3><ol class=alert>")
            for j in alerts:
                out.append(f"<li><b>{esc(j['label'])}</b> <small>({j['section']}, score {j['score']})</small><br>"
                           f"{esc(j['why'])}<br><span class=q>&ldquo;{esc(j['quote'])}&rdquo;</span></li>")
            out.append("</ol>")
        elif q(c, "select 1 from judgments j join comparisons cm on cm.id=j.comparison_id where cm.filing_id=%s limit 1", fid):
            out.append("<h3>Alert</h3><p><i>Nothing scored high enough to send. No email for this filing.</i></p>")
        out.append("<h3>Sections</h3><table><tr><th>name</th><th>status</th><th>method</th><th>chars</th><th>paras</th></tr>")
        for s in q(c, "select s.*, (select count(*) from paras p where p.section_id=s.id) n from sections s where filing_id=%s order by name", fid):
            cls = "ok" if s["status"] == "ok" else ("warn" if s["status"] in ("absent", "no_change_ref") else "bad")
            out.append(f"<tr><td>{s['name']}</td><td class={cls}>{s['status']}</td><td>{esc(s['method'])}</td><td>{len(s['text'] or '')}</td><td>{s['n']}</td></tr>")
        out.append("</table>")
        for s in q(c, "select id, name, status from sections where filing_id=%s and status='ok' order by name", fid):
            ps = q(c, "select idx, text from paras where section_id=%s order by idx", s["id"])
            out.append(f"<details><summary>{s['name']}: {len(ps)} paragraphs (boundaries)</summary>")
            out += [f"<div class=para>[{p['idx']}] {esc(p['text'][:600])}{'…' if len(p['text'])>600 else ''}</div>" for p in ps]
            out.append("</details>")
        for cm in q(c, """select c.*, p.form pform, p.period_end pperiod from comparisons c join filings p on p.id=c.prev_id where c.filing_id=%s order by c.kind""", fid):
            out.append(f"<h3>Comparison: {cm['kind']} vs {esc(cm['pform'])} {cm['pperiod']} (alertable={cm['alertable']}, status={cm['status']}, {esc(cm['error'])})</h3>")
            ch = q(c, "select * from changes where comparison_id=%s order by noise, section, kind, id", cm["id"])
            nz = sum(1 for x in ch if x["noise"])
            out.append(f"<p>{len(ch)} changes, {nz} flagged noise (number/date only) &rarr; <b>{len(ch)-nz} substantive</b></p>")
            if not ch:
                out.append("<p>no changes</p>")
                continue
            out.append("<table><tr><th>section</th><th>kind</th><th>sim</th><th>flags</th><th>text / diff</th></tr>")
            for x in ch:
                body = diff_html(x["diff"]) if x["kind"] == "modified" else esc(x["new_text"] or x["old_text"])
                flags = " ".join(f for f, on in (("review", x["review"]), ("noise", x["noise"])) if on)
                out.append(f"<tr class='{x['kind']}{' noiserow' if x['noise'] else ''}'><td>{x['section']}</td><td>{x['kind']}</td>"
                           f"<td>{'' if x['sim'] is None else round(x['sim'],2)}</td>"
                           f"<td>{flags}</td><td class=diff>{body}</td></tr>")
            out.append("</table>")
    out.append("</body></html>")
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", type=int, default=20)
    ap.add_argument("--ticker", action="append")
    ap.add_argument("--out", default="out/inspect.html")
    a = ap.parse_args(argv)
    with conn() as c:
        if a.ticker:
            fids = [r["id"] for r in q(c, "select f.id from filings f join companies co on co.cik=f.cik where co.ticker=any(%s) order by f.period_end", [t.upper() for t in a.ticker])]
        else:
            fids = [r["id"] for r in q(c, "select id from filings where status<>'new' order by random() limit %s", a.sample)]
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(render(c, fids), encoding="utf-8")
    print(f"wrote {a.out} ({len(fids)} filings)")


if __name__ == "__main__":
    main()
