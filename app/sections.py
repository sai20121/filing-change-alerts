import re
from dataclasses import dataclass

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


def _plain(html):
    # EDGAR documents start with <?xml ... encoding=...?>; lxml rejects that in a str, so parse bytes
    tree = LH.fromstring(html.encode("utf-8", "replace") if isinstance(html, str) else html)
    for bad in tree.xpath("//table|//script|//style"):
        bad.drop_tree()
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
        key = f"ITEM {it}"
        if key not in out:  # 10-Q repeats item numbers across Parts; first substantive wins per Part order
            out[key] = text[pos:nxt]
        else:
            out[key + "#2"] = text[pos:nxt]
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
        else:
            if rx is None:
                plain = _plain(html)
                rx = _regex(plain, form_base)
            cand = rx.get(label.upper())
            # 10-Q: Part II Item 1/1A share numbers with Part I items; take the one that mentions the topic
            if form_base == "10-Q" and name in ("legal", "risk_factors"):
                for k in (label.upper(), label.upper() + "#2"):
                    c = rx.get(k)
                    if c and re.search(r"legal proceedings" if name == "legal" else r"risk factors", c[:200], re.I):
                        cand = c
                        break
            if cand and (len(cand) > MIN_SEC or (name == "risk_factors" and NO_CHANGE.search(cand))):
                txt, method = _strip_item_head(cand), "regex_fallback"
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
