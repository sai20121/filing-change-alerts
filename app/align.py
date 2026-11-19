import difflib
from dataclasses import dataclass

import numpy as np
from scipy.optimize import linear_sum_assignment

from app.cfg import cfg


@dataclass
class P:
    id: int | None
    text: str
    hash: str
    emb: np.ndarray | None
    section: str = ""


@dataclass
class Change:
    section: str
    kind: str  # added | removed | modified
    old: P | None
    new: P | None
    sim: float | None
    review: bool

    def diff(self):
        if self.kind != "modified":
            return None
        a, b = self.old.text.split(), self.new.text.split()
        out = []
        for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
            if op == "equal":
                out.append(" ".join(a[i1:i2]))
            if op in ("delete", "replace"):
                out.append("[-" + " ".join(a[i1:i2]) + "-]")
            if op in ("insert", "replace"):
                out.append("{+" + " ".join(b[j1:j2]) + "+}")
        return " ".join(out)


def _sims(A, B):
    if not A or not B:
        return np.zeros((len(A), len(B)))
    return np.stack([p.emb for p in A]) @ np.stack([p.emb for p in B]).T


def align(section, old, new, hi=None, lo=None, all_old=None, all_new=None):
    """old/new: lists of P for one section. all_old/all_new: every P in the filing, for move detection.
    Returns list[Change]. One-to-one; exact hashes first; moves are dropped."""
    hi = hi or cfg.sim_hi
    lo = lo or cfg.sim_lo
    oh = {}
    for p in old:
        oh.setdefault(p.hash, []).append(p)
    used_o, used_n = set(), set()
    for p in new:
        if p.hash in oh and oh[p.hash]:
            q = oh[p.hash].pop(0)
            used_o.add(id(q))
            used_n.add(id(p))
    ro = [p for p in old if id(p) not in used_o]
    rn = [p for p in new if id(p) not in used_n]

    out = []
    mo, mn = set(), set()
    if ro and rn:
        S = _sims(ro, rn)
        ri, ci = linear_sum_assignment(-S)
        for i, j in zip(ri, ci):
            s = float(S[i, j])
            if s < lo:
                continue
            mo.add(i)
            mn.add(j)
            out.append(Change(section, "modified", ro[i], rn[j], s, s < hi))

    # unmatched -> removed/added, unless the same text lives elsewhere in the other filing (a move)
    oth_new = {p.hash for p in (all_new or new)}
    oth_old = {p.hash for p in (all_old or old)}
    rem = [p for i, p in enumerate(ro) if i not in mo and p.hash not in oth_new]
    add = [p for j, p in enumerate(rn) if j not in mn and p.hash not in oth_old]
    if all_new is not None and rem:
        rem = [p for p in rem if not _near(p, all_new, hi)]
    if all_old is not None and add:
        add = [p for p in add if not _near(p, all_old, hi)]
    out += [Change(section, "removed", p, None, None, False) for p in rem]
    out += [Change(section, "added", None, p, None, False) for p in add]
    return out


def _near(p, pool, hi):
    # same-section pool only for similarity moves; cross-section moves must be exact (hash) matches
    cand = [q for q in pool if q.emb is not None and q.hash != p.hash and q.section == p.section]
    if not cand or p.emb is None:
        return False
    s = np.stack([q.emb for q in cand]) @ p.emb
    return bool((s >= hi).any())
