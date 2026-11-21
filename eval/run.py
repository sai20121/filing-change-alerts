"""Score the judgment layer against hand labels.

  uv run uvicorn app.label:app --port 8000     # label in the browser
  uv run python -m eval.run                    # score

recall      of the changes you marked important, how many were actually sent
precision   of what was sent, how much you agreed with
quote pass  share of classified changes whose quote was verbatim (must be 100% for anything shown)
evid pass   share of top candidates whose explanation survived the evidence check
why grade   your 1-5 grade of the model's wording, where you gave one
"""
import argparse
import json
import statistics
from pathlib import Path

from app.db import conn, q

LABELS = Path("eval/labels.jsonl")


def load():
    if not LABELS.exists():
        return []
    return [json.loads(l) for l in LABELS.read_text().splitlines() if l.strip()]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=0, help="0 = whatever ALERT_MAX allows")
    a = ap.parse_args(argv)
    from app.cfg import cfg
    top = top or cfg.alert_max
    labs = load()
    if not labs:
        print("no labels yet. run: uv run uvicorn app.label:app --port 8000")
        return

    rec, prec, grades, rows = [], [], [], []
    with conn() as c:
        qp = tq = ep = et = 0
        for lab in labs:
            f = q(c, "select id from filings where accession=%s", lab["accession"])
            if not f:
                continue
            fid = f[0]["id"]
            js = q(c, """select j.* from judgments j join comparisons cm on cm.id=j.comparison_id
                         where cm.filing_id=%s and cm.alertable""", fid)
            if not js:
                continue
            tq += len(js)
            qp += sum(1 for j in js if j["quote_ok"])
            checked = [j for j in js if j["evidence_ok"] is not None]
            et += len(checked)
            ep += sum(1 for j in checked if j["evidence_ok"])

            top = {j["change_id"] for j in js if j["rank"] and j["rank"] <= top}
            imp = set(lab.get("important", []))
            if imp:
                rec.append(len(top & imp) / len(imp))
            if top:
                prec.append(len(top & imp) / len(top))
            for k, v in (lab.get("why_grades") or {}).items():
                grades.append(int(v))
            rows.append((lab["ticker"], lab["form"], lab["period_end"], len(imp), len(top), len(top & imp)))

    print(f"{'ticker':8} {'form':6} {'period':12} {'important':>10} {'alerted':>8} {'hit':>4}")
    for r in rows:
        print(f"{r[0]:8} {r[1]:6} {r[2]:12} {r[3]:10} {r[4]:8} {r[5]:4}")
    print()
    pct = lambda x: f"{100 * x:.0f}%"
    print(f"filings     : {len(rows)}   (alerts capped at {top})")
    print(f"recall      : {pct(statistics.mean(rec)) if rec else 'n/a'}   (target 70%+)")
    print(f"precision   : {pct(statistics.mean(prec)) if prec else 'n/a'}")
    print(f"quote pass  : {pct(qp / tq) if tq else 'n/a'}   (must be 100% for anything shown to a user)")
    print(f"evid pass   : {pct(ep / et) if et else 'n/a'}")
    print(f"why grade   : {statistics.mean(grades):.1f}/5 over {len(grades)}" if grades else "why grade   : n/a")


if __name__ == "__main__":
    main()
