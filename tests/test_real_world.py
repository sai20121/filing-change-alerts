"""Regression tests for failures seen on real Apple 10-K filings (2026 vs 2025)."""
import numpy as np

from app.align import P, align
from app.embed import embed
from app.sections import LIQ_END, PAGE_JUNK, extract
from app.text import h, norm, numbers_only, paras


def test_running_header_is_stripped():
    # "Apple Inc. | 2026 Form 10-K | 3" leaked into content and produced page-number-only "changes"
    for s in ["Apple Inc. | 2026 Form 10-K | 3", "Apple Inc. | 2025 Form 10-K | 7",
              "Microsoft Corporation | 2026 Form 10-Q | 14", "12 | Form 10-K", "28", "Table of Contents"]:
        assert PAGE_JUNK.match(s), s
    for s in ["The Company is subject to other legal proceedings and claims.",
              "Revenue grew in 2026 as described in this Form 10-K and in other filings we make with the SEC.",
              "Business Risks"]:
        assert not PAGE_JUNK.match(s), s


def test_xml_declaration_html_parses():
    # real EDGAR documents start with <?xml ...?>; lxml rejects those as str, so _plain must pass bytes
    html = ('<?xml version="1.0" encoding="UTF-8"?>\n<html><body>'
            '<p style="font-weight:bold">Item 1. Business</p><p>' + "We make things. " * 20 + "</p>"
            '<p style="font-weight:bold">Item 1A. Risk Factors</p><p>' + "Supply could fail. " * 20 + "</p></body></html>")
    secs = {s.name: s for s in extract(html, "10-K")}
    assert secs["business"].status == "ok"
    assert secs["risk_factors"].status == "ok"


def test_liquidity_carved_out_of_mda_not_duplicated():
    body = ("Net sales rose. " * 20 + "\n\nLiquidity and Capital Resources\n\n"
            + "We hold cash of $136.9 billion. " * 20 + "\n\nRecent Accounting Pronouncements\n\n"
            + "The FASB issued a new standard. " * 20)
    html = ('<html><body><p style="font-weight:bold">Item 7. Management\'s Discussion and Analysis</p>'
            + "".join(f"<p>{p}</p>" for p in body.split("\n\n")) + "</body></html>")
    s = {x.name: x for x in extract(html, "10-K")}
    assert s["liquidity"].status == "ok"
    assert "136.9" in s["liquidity"].text
    # the liquidity span must not also sit inside mda, or every change is counted twice
    assert "136.9" not in (s["mda"].text or "")
    # liquidity must stop at the next MD&A heading, not run to the end of Item 7
    assert "FASB" not in s["liquidity"].text
    assert "FASB" in s["mda"].text


def test_reordered_segments_match_their_own_counterpart():
    # Apple reordered segment paragraphs; embeddings alone paired Americas<->Japan
    old = ["Americas Americas net sales increased during 2025 compared to 2024 primarily due to higher net sales of Services.",
           "Japan Japan net sales increased during 2025 compared to 2024 primarily due to higher net sales of iPhone."]
    new = ["Japan Japan net sales increased during 2026 compared to 2025 due to higher net sales of iPhone and Services.",
           "Americas Americas net sales increased during 2026 compared to 2025 due to higher net sales of iPhone."]
    def ps(ts):
        return [P(i, t, h(t), e, "mda") for i, (t, e) in enumerate(zip(ts, embed(ts)))]
    for c in align("mda", ps(old), ps(new), hi=0.7, lo=0.3):
        assert c.kind == "modified"
        assert c.old.text.split()[0] == c.new.text.split()[0], f"{c.old.text[:20]} paired with {c.new.text[:20]}"


def test_number_only_changes_flagged_noise():
    assert numbers_only("Gross margin was 44.1% compared to 43.3% in the prior year.",
                        "Gross margin was 45.0% compared to 44.1% in the prior year.")
    assert numbers_only("As of September 27, 2025, the Company had notes outstanding.",
                        "As of September 26, 2026, the Company had notes outstanding.")
    # a real wording change is never noise
    assert not numbers_only("A disruption could adversely affect our results.",
                            "A disruption has in the past adversely affected our results.")
    assert not numbers_only("Revenue grew 5%.", "Revenue grew 5%.")
