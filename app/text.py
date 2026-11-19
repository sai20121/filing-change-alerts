import hashlib
import re
import unicodedata

from app.cfg import cfg

_Q = {"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-", "\xa0": " "}


def norm(t):
    t = unicodedata.normalize("NFKC", t)
    for a, b in _Q.items():
        t = t.replace(a, b)
    return re.sub(r"\s+", " ", t).strip()


def h(t):
    return hashlib.sha1(norm(t).lower().encode()).hexdigest()


def paras(text, min_chars=None):
    """Split section text into paragraphs; merge short fragments (headings, stray lines) into the next one."""
    mn = min_chars or cfg.min_para_chars
    raw = [p.strip() for p in re.split(r"\n\s*\n+", text) if p.strip()]
    out, buf = [], ""
    for p in raw:
        if buf:
            p = buf + "\n" + p
            buf = ""
        if len(p) < mn:
            buf = p
            continue
        out.append(p)
    if buf:
        if out:
            out[-1] = out[-1] + "\n" + buf
        else:
            out.append(buf)
    return out


def contains(hay, needle):
    return norm(needle).lower() in norm(hay).lower()
