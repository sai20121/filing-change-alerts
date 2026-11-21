import json
import logging
import os
import random
import re
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import httpx
from lxml import etree

from app.cfg import cfg

SEC = "https://www.sec.gov"
DATA = "https://data.sec.gov"
ATOM_NS = {"a": "http://www.w3.org/2005/Atom"}


class Limiter:
    def __init__(self, rps):
        self.gap = 1.0 / rps
        self.t = 0.0
        self.lock = threading.Lock()

    def wait(self):
        with self.lock:
            now = time.monotonic()
            d = self.t + self.gap - now
            if d > 0:
                time.sleep(d)
            self.t = max(now, self.t + self.gap)


lim = Limiter(cfg.sec_rps)
_cli = httpx.Client(headers={"User-Agent": cfg.sec_ua, "Accept-Encoding": "gzip, deflate"}, timeout=60, follow_redirects=True)


def get(url, tries=5):
    for i in range(tries):
        lim.wait()
        r = _cli.get(url)
        if r.status_code < 400:
            return r
        if r.status_code in (429, 403) or r.status_code >= 500:
            time.sleep(min(60, 2**i + random.random()))
            continue
        r.raise_for_status()
    r.raise_for_status()


def _cache(key):
    p = Path(cfg.cache_dir) / key
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def get_cached(url, key):
    p = _cache(key)
    if p.exists():
        return p.read_bytes()
    b = get(url).content
    p.write_bytes(b)
    return b


# edgartools runs its own http; route it through our limiter so the IP-wide limit holds
def _quiet():
    if not cfg.verbose_libs:
        for n in ("edgar", "edgar.documents", "edgartools", "httpx", "httpcore"):
            logging.getLogger(n).setLevel(logging.WARNING)


def _patch_edgartools():
    import edgar
    from edgar import httprequests as hr

    edgar.set_identity(cfg.sec_ua)
    for name in ("get_with_retry", "get_with_retry_async"):
        if hasattr(hr, name) and not getattr(hr, "_fca_patched", False):
            orig = getattr(hr, name)

            def wrap(*a, _o=orig, **k):
                lim.wait()
                return _o(*a, **k)

            setattr(hr, name, wrap)
    hr._fca_patched = True


_quiet()
_patch_edgartools()


@dataclass
class Hit:
    cik: int
    form: str
    accession: str
    filed_at: datetime
    url: str
    title: str


def latest_feed(form, start=0, count=100):
    """Atom feed of the newest filings of one form across all companies."""
    url = f"{SEC}/cgi-bin/browse-edgar?action=getcurrent&type={form}&company=&dateb=&owner=include&start={start}&count={count}&output=atom"
    root = etree.fromstring(get(url).content)
    out = []
    for e in root.findall("a:entry", ATOM_NS):
        title = e.findtext("a:title", "", ATOM_NS)
        link = e.find("a:link", ATOM_NS).get("href")
        upd = e.findtext("a:updated", "", ATOM_NS)
        m = re.search(r"/data/(\d+)/(\d{10}-\d{2}-\d{6})", link)
        if not m:
            continue
        ftype = title.split(" - ")[0].strip()
        if ftype.upper() != form.upper() and not ftype.upper().startswith(form.upper() + "/"):
            continue
        out.append(Hit(int(m.group(1)), ftype, m.group(2), datetime.fromisoformat(upd), link, title))
    return out


def submissions(cik):
    b = get(f"{DATA}/submissions/CIK{int(cik):010d}.json").content
    return json.loads(b)


def filing_list(cik, forms=("10-K", "10-Q", "10-K/A", "10-Q/A")):
    """[(form, accession, filed(date), report_date(date|None), primary_doc)] newest first, incl. older pages."""
    s = submissions(cik)
    recent = s["filings"]["recent"]
    pages = [recent]
    for f in s["filings"].get("files", []):
        pages.append(json.loads(get(f"{DATA}/submissions/{f['name']}").content))
    out = []
    for p in pages:
        for i, form in enumerate(p["form"]):
            if form not in forms:
                continue
            rd = p["reportDate"][i] or None
            out.append((form, p["accessionNumber"][i], date.fromisoformat(p["filingDate"][i]),
                        date.fromisoformat(rd) if rd else None, p["primaryDocument"][i]))
    out.sort(key=lambda r: r[2], reverse=True)
    return out


def company_tickers():
    b = get_cached(f"{SEC}/files/company_tickers.json", "company_tickers.json")
    d = json.loads(b)
    return {v["ticker"].upper(): (int(v["cik_str"]), v["title"]) for v in d.values()}


def doc_url(cik, accession, primary_doc):
    return f"{SEC}/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/{primary_doc}"


CHARSET = re.compile(rb'charset=["\']?\s*([\w-]+)', re.I)


def decode(b):
    """EDGAR documents are not all UTF-8; many are cp1252. Forcing UTF-8 turns curly quotes
    and currency symbols into U+FFFD, which then shows up in quotes we hand to users."""
    if b[:3] == b"\xef\xbb\xbf":
        return b[3:].decode("utf-8", "replace")
    m = CHARSET.search(b[:4096])
    tries = []
    if m:
        tries.append(m.group(1).decode("ascii", "ignore").lower())
    tries += ["utf-8", "cp1252", "latin-1"]
    for enc in tries:
        try:
            return b.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return b.decode("utf-8", "replace")


def fetch_html(cik, accession, primary_doc):
    return decode(get_cached(doc_url(cik, accession, primary_doc), f"{int(cik)}/{accession}/{primary_doc}"))


def edgar_filing(accession):
    from edgar import Filing, find

    return find(accession)
