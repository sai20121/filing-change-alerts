import numpy as np

from app.align import P, align
from app.embed import embed
from app.text import h


def ps(texts, sec="risk_factors"):
    E = embed(texts)
    return [P(i, t, h(t), e, sec) for i, (t, e) in enumerate(zip(texts, E))]


A = "We depend on a limited number of suppliers for key components, and a disruption could adversely affect our results."
A2 = "We depend on a limited number of suppliers for key components, and a disruption has in the past and could in the future adversely affect our results."
B = "We face intense competition in all of the markets in which we operate, which may reduce our margins over time."
C = "Fluctuations in foreign currency exchange rates could negatively affect our reported revenue and earnings."
D = "We have received requests from a regulator regarding our marketing practices."


def kinds(ch):
    return sorted((c.kind, (c.new or c.old).text[:20]) for c in ch)


def test_one_to_one_no_double_match():
    # two near-identical new paras must not both match the same old para
    old = ps([A, B])
    new = ps([A, A2, B])
    ch = align("risk_factors", old, new, hi=0.7, lo=0.3)
    olds = [id(c.old) for c in ch if c.old]
    assert len(olds) == len(set(olds))
    assert [c.kind for c in ch].count("added") == 1


def test_modified_vs_added_removed_thresholds():
    ch = align("risk_factors", ps([A, B, C]), ps([A2, B, D]), hi=0.9, lo=0.5)
    k = {c.kind for c in ch}
    assert k == {"modified", "removed", "added"}
    m = [c for c in ch if c.kind == "modified"][0]
    assert m.review is True and "{+has in the past and+}" in m.diff()


def test_reorder_is_not_a_change():
    ch = align("risk_factors", ps([A, B, C]), ps([C, A, B]), hi=0.9, lo=0.5)
    assert ch == []


def test_move_across_sections_is_not_a_change():
    old = ps([A, B], "risk_factors") + ps([C], "mda")
    new = ps([A, B, C], "risk_factors") + ps([D], "mda")
    all_old, all_new = old, new
    rf = align("risk_factors", old[:2], new[:3], hi=0.9, lo=0.5, all_old=all_old, all_new=all_new)
    assert [c.kind for c in rf] == []  # C moved in from mda: not an addition
    md = align("mda", old[2:], new[3:], hi=0.9, lo=0.5, all_old=all_old, all_new=all_new)
    assert [c.kind for c in md] == ["added"]  # D is new; C's departure is a move, not a removal
