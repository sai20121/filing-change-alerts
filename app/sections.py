import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from lxml import html as LH

# canonical name -> (edgartools key, item label) per form
ITEMS = {
    "10-K": {
        "business": ("business", "Item 1"),
        "risk_factors": ("risk_factors", "Item 1A"),
        "legal": ("legal_proceedings", "Item 3"),
        "mda": ("mda", "Item 7"),
        "market_risk": ("market_risk", "Item 7A"),
    },
    "10-Q": {
        "mda": ("mda", "Item 2"),
        "market_risk": ("market_risk", "Item 3"),
        "legal": ("legal_proceedings", "Item 1"),
        "risk_factors": ("risk_factors", "Item 1A"),
    },
}
MIN_SEC = 100  # shorter than this is a TOC fragment, not a section (TOC runs are also dropped in _regex)
ALL = ["business", "risk_factors", "legal", "mda", "liquidity", "market_risk"]

# 10-Q Item 1A that only points back to the 10-K
NO_CHANGE = re.compile(
    r"(no material changes?|not been any material changes?|have not materially changed|"
    r"no material (updates?|developments?))[^.]{0,200}(risk factors|annual report|form 10-k)",
    re.I,
)
INC_BY_REF = re.compile(r"incorporated (herein )?by reference[^.]{0,200}(exhibit 13|annual report to (share|stock)holders)", re.I)
LIQ_HEAD = re.compile(r"^\s*liquidity and capital resources\s*$", re.I | re.M)
PART_HEAD = re.compile(r"^\s*part\s+[iv]+\b[^\n]{0,60}$", re.I | re.M)
ITEM_HEAD = re.compile(r"^\s*(?:part\s+[iv]+\s*[-–—.:]?\s*)?item\s+(\d{1,2}[ab]?)\s*[.:\-–—]?\s", re.I | re.M)
# running headers/footers: bare page numbers, TOC links, and any short line carrying "Form 10-K/Q" + a page number
PAGE_JUNK = re.compile(
    r"^[ \t]*(?:\d{1,4}|table of contents|back to table of contents"
    r"|.{0,60}?\bform\s+10-[kq]\b.{0,20}?\d{1,4}"
    r"|\d{1,4}.{0,20}?\bform\s+10-[kq]\b.{0,60}?)[ \t]*$",
    re.I | re.M,
)
# headings that end the Liquidity subsection inside MD&A
LIQ_END = re.compile(
    r"^\s*(recent accounting pronouncements|critical accounting (estimates|policies)"
    r"|new accounting pronouncements|off-balance sheet)\b.*$", re.I | re.M)


@dataclass
class Sec:
    name: str
    text: str | None
    status: str  # ok | absent | extraction_failed | no_change_ref
    method: str | None


def _clean(t):
    t = t.replace("\xa0", " ")
    t = PAGE_JUNK.sub("", t)
    t = _strip_running(t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def _strip_item_head(t):
    return re.sub(r"^\s*item\s+\d{1,2}[ab]?\s*[.:\-–—]?\s*[^\n]*\n+", "", t, count=1, flags=re.I)


def _edgartools(html, form):
    from edgar.documents import ParserConfig, parse_html

    doc = parse_html(html, ParserConfig(form=form, extract_xbrl=False, table_extraction=False))
    out = {}
    for k, s in doc.sections.items():
        txt = s.text() if callable(getattr(s, "text", None)) else getattr(s, "text", None)
        if txt:
            out[k] = (txt, f"edgartools_{getattr(s, 'detection_method', 'unknown')}", getattr(s, "confidence", 0))
    return out


def _strip_running(t):
    """Remove running page headers. Microsoft prints "PART I / Item 1A" at the top of every page,
    so ITEM_HEAD matched 107 times in one 10-K and every section ended at the next page's header.
    A short line repeating many times is furniture; the real heading ("ITEM 1A. RISK FACTORS")
    appears once and survives."""
    lines = t.split("\n")
    seen = Counter(l.strip() for l in lines if 0 < len(l.strip()) <= 80)
    rep = {k for k, n in seen.items() if n >= 5}
    if not rep:
        return t
    return "\n".join(l for l in lines if l.strip() not in rep)


NUMCELL = re.compile(r"^[\s$€£(){}\[\]%+\-–—.,0-9]*$")


def _is_data_table(el):
    """A financial table (figures, short labels) vs a layout table (paragraphs of prose).
    Only the first is dropped: the second often contains the filing itself."""
    cells = el.xpath(".//td|.//th")
    if not cells:
        return False
    texts = [(c.text_content() or "").strip() for c in cells]
    if any(len(t) > 300 for t in texts):
        return False  # a cell holding a paragraph means this is layout
    words = sum(len(t.split()) for t in texts)
    if len(cells) >= 4 and words / len(cells) < 12:
        return True  # many short cells: a figures table
    numish = sum(1 for t in texts if not t or NUMCELL.match(t))
    return len(cells) >= 3 and numish / len(cells) >= 0.5


def _plain(html):
    # EDGAR documents start with <?xml ... encoding=...?>; lxml rejects that in a str, so parse bytes
    tree = LH.fromstring(html.encode("utf-8", "replace") if isinstance(html, str) else html)
    for bad in tree.xpath("//script|//style|//*[local-name()='header']"
                          "|//*[contains(translate(@style,'DISPLAYNO:','displayno:'),'display:none')]"):
        bad.drop_tree()
    # Many filers lay the whole document out inside tables. Dropping every table loses the
    # filing (Microsoft's risk factors came through at 3.5k chars against Apple's 86k).
    # Drop tables that hold figures; keep tables that hold prose. Deepest first, so a data
    # table nested in a layout table still goes.
    for t in sorted(tree.xpath("//table"), key=lambda e: -len(list(e.iterancestors()))):
        if _is_data_table(t):
            t.drop_tree()
    for br in tree.xpath("//br"):
        br.tail = "\n" + (br.tail or "")
    for el in tree.xpath("//p|//div|//li|//h1|//h2|//h3|//h4|//tr"):
        el.tail = "\n\n" + (el.tail or "")
    return _clean(tree.text_content())


def _regex(text, form):
    """Split plain text at Item headings. Returns {item_label_lower: text}."""
    heads = [(m.start(), m.group(1).upper()) for m in ITEM_HEAD.finditer(text)]
    # TOC = a run of 3+ headings each < 160 chars apart; drop those runs, keep everything else
    gaps = [heads[i + 1][0] - heads[i][0] for i in range(len(heads) - 1)] + [len(text) - heads[-1][0] if heads else 0]
    drop = set()
    i = 0
    while i < len(heads):
        j = i
        while j < len(heads) and gaps[j] < 160:
            j += 1
        if j - i >= 2:  # i..j are short, j is the run's last member
            drop.update(range(i, j + 1))
        i = max(j, i + 1)
    parts = [m.start() for m in PART_HEAD.finditer(text)]
    body = []
    for i, (pos, it) in enumerate(heads):
        if i in drop:
            continue
        nxt = heads[i + 1][0] if i + 1 < len(heads) else len(text)
        nxt = min([nxt] + [p for p in parts if pos < p < nxt])
        body.append((pos, it, nxt))
    out = {}
    for pos, it, nxt in body:
        out.setdefault(f"ITEM {it}", []).append(text[pos:nxt])
    return out


def extract(html, form_base):
    """html -> list[Sec] for every canonical name."""
    want = ITEMS[form_base]
    res = {}
    try:
        et = _edgartools(html, form_base)
    except Exception:
        et = {}
    plain = None
    rx = None
    for name, (ekey, label) in want.items():
        txt, method = None, None
        if ekey in et and (len(et[ekey][0]) > MIN_SEC or (name == "risk_factors" and NO_CHANGE.search(et[ekey][0]))):
            txt, method = _strip_item_head(_clean(et[ekey][0])), et[ekey][1]
        if True:
            if rx is None:
                plain = _plain(html)
                rx = _regex(plain, form_base)
            spans = rx.get(label.upper()) or []
            cand = max(spans, key=len) if spans else None
            # 10-Q: Part II Item 1/1A share numbers with Part I items; take the one naming the topic
            if form_base == "10-Q" and name in ("legal", "risk_factors"):
                topic = r"legal proceedings" if name == "legal" else r"risk factors"
                named = [c for c in spans if re.search(topic, c[:200], re.I)]
                if named:
                    cand = max(named, key=len)
            if cand and (len(cand) > MIN_SEC or (name == "risk_factors" and NO_CHANGE.search(cand))):
                cand = _strip_item_head(cand)
                # whichever found more of the section wins: edgartools truncates on some filers,
                # the regex split on others
                if txt is None or len(cand) > len(txt) * 1.2:
                    txt, method = cand, "regex_fallback"
        res[name] = (txt, method)

    # Liquidity is a subsection of MD&A: carve it out of mda so changes aren't counted in both.
    liq = None
    mda_txt = res.get("mda", (None, None))[0]
    if mda_txt:
        m = LIQ_HEAD.search(mda_txt)
        if m:
            e = LIQ_END.search(mda_txt, m.end())
            end = e.start() if e else len(mda_txt)
            liq = _clean(mda_txt[m.end():end])
            mda_txt = _clean(mda_txt[:m.start()] + "\n\n" + mda_txt[end:])
            res["mda"] = (mda_txt, res["mda"][1])

    out = []
    for name in ALL:
        if name == "liquidity":
            out.append(Sec("liquidity", liq, "ok", "mda_subheading") if liq else Sec("liquidity", None, "absent", None))
            continue
        if name not in want:
            out.append(Sec(name, None, "absent", None))
            continue
        txt, method = res[name]
        # a section whose whole body just points at an exhibit carries no comparable content
        if txt is not None and len(txt) < 600 and INC_BY_REF.search(txt):
            out.append(Sec(name, None, "extraction_failed", "incorporated_by_reference"))
            continue
        if txt is None:
            probe = plain if plain is not None else _plain(html)
            if name == "mda" and INC_BY_REF.search(probe):
                out.append(Sec(name, None, "extraction_failed", "incorporated_by_reference"))
            else:
                out.append(Sec(name, None, "extraction_failed", None))
            continue
        # bare pointer back to the 10-K (no listed changes) -> not a removal of every risk
        if name == "risk_factors" and form_base == "10-Q" and len(txt) < 400 and NO_CHANGE.search(txt):
            out.append(Sec(name, txt, "no_change_ref", method))
            continue
        out.append(Sec(name, txt, "ok", method))
    return out


def probe(html, form_base):
    """Compact structural report for one filing: why did a section come out the size it did?
    python -m app.sections --accession 0000950170-26-012345"""
    from lxml import html as LH
    raw = LH.fromstring(html.encode("utf-8", "replace") if isinstance(html, str) else html)
    tables = raw.xpath("//table")
    data = sum(1 for t in tables if _is_data_table(t))
    print(f"html chars        : {len(html):,}")
    print(f"tables            : {len(tables)} ({data} classed as figures, {len(tables)-data} as layout)")
    plain = _plain(html)
    print(f"text after _plain : {len(plain):,}")
    heads = [(m.start(), m.group(1).upper()) for m in ITEM_HEAD.finditer(plain)]
    print(f"item headings     : {len(heads)}  {[h[1] for h in heads][:30]}")
    parts = [m.start() for m in PART_HEAD.finditer(plain)]
    print(f"part headings     : {len(parts)} at {parts[:12]}")
    rx = _regex(plain, form_base)
    print(f"after TOC drop    : {sorted(rx)}")
    for k in sorted(rx):
        print(f"   {k:12} {len(rx[k]):>8,} chars   {rx[k][:70]!r}")
    print("\nfinal sections:")
    for s in extract(html, form_base):
        print(f"   {s.name:13} {s.status:18} {str(s.method):26} {len(s.text or ''):>8,}")
    # where does the biggest gap in the text sit? a section cut short usually ends at a heading
    print(f"\nfirst 300 chars of text: {plain[:300]!r}")


if __name__ == "__main__":
    import argparse

    from app.db import conn, one
    from app.src_edgar import fetch_html

    from app.db import q

    ap = argparse.ArgumentParser()
    ap.add_argument("--accession")
    ap.add_argument("--ticker", help="probe this company's newest filing")
    ap.add_argument("--form", default="10-K")
    ap.add_argument("--list", action="store_true", help="just list what is stored")
    a = ap.parse_args()
    with conn() as c:
        if a.list or not (a.accession or a.ticker):
            for r in q(c, """select co.ticker, f.form, f.period_end, f.accession, f.status
                             from filings f join companies co on co.cik=f.cik
                             where (%s::text is null or co.ticker=%s)
                             order by co.ticker, f.period_end desc""",
                       a.ticker.upper() if a.ticker else None, a.ticker.upper() if a.ticker else None):
                print(f"  {r['ticker']:6} {r['form']:7} {r['period_end']}  {r['accession']}  {r['status']}")
            raise SystemExit(0)
        if a.accession:
            f = one(c, "select f.*, co.ticker from filings f join companies co on co.cik=f.cik where f.accession=%s", a.accession)
            if not f:
                print(f"no filing {a.accession}. stored filings:")
                for r in q(c, """select co.ticker, f.form, f.period_end, f.accession from filings f
                                 join companies co on co.cik=f.cik order by co.ticker, f.period_end desc limit 40"""):
                    print(f"  {r['ticker']:6} {r['form']:7} {r['period_end']}  {r['accession']}")
                raise SystemExit(1)
        else:
            f = one(c, """select f.*, co.ticker from filings f join companies co on co.cik=f.cik
                          where co.ticker=%s and f.form=%s order by f.period_end desc limit 1""",
                    a.ticker.upper(), a.form)
            if not f:
                raise SystemExit(f"no {a.form} stored for {a.ticker.upper()}")
    print(f"{f['ticker']} {f['form']} {f['period_end']}  {f['url']}\n")
    url = f["url"] or ""
    if url.startswith("fixture://"):
        doc = Path("tests/fixtures") / url.removeprefix("fixture://")
        probe(doc.read_text(), f["form_base"])
    else:
        probe(fetch_html(f["cik"], f["accession"], url.rsplit("/", 1)[-1]), f["form_base"])
