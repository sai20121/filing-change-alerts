"""Build data/universe.csv (ticker,cik,name,sector,industry) from a sector CSV/XLSX + SEC company_tickers.json for CIKs.
   python -m app.universe --src ../Stocks-Chatbot-RAG-/Company_S&HQ.xlsx"""
import argparse
import csv
from pathlib import Path

from app import src_edgar as E


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True, help="csv/xlsx with Symbol, Company Name, Sector, Industry columns")
    ap.add_argument("--out", default="data/universe.csv")
    a = ap.parse_args(argv)
    if a.src.endswith(".xlsx"):
        import pandas as pd

        df = pd.read_excel(a.src)
        rows = df.to_dict("records")
    else:
        rows = list(csv.DictReader(open(a.src)))
    sec = E.company_tickers()
    seen, out, miss = set(), [], []
    for r in rows:
        t = str(r.get("Symbol") or r.get("ticker")).upper().replace(".", "-")
        if t in seen:
            continue
        seen.add(t)
        if t not in sec:
            miss.append(t)
            continue
        out.append({"ticker": t, "cik": sec[t][0], "name": r.get("Company Name") or r.get("name") or sec[t][1],
                    "sector": r.get("Sector") or r.get("sector"), "industry": r.get("Industry") or r.get("industry")})
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    with open(a.out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["ticker", "cik", "name", "sector", "industry"])
        w.writeheader()
        w.writerows(out)
    print(f"wrote {len(out)} rows to {a.out}; no CIK for: {miss}")


if __name__ == "__main__":
    main()
