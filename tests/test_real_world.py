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


# ---------- filers who lay the document out in tables ----------

PROSE = ("We face intense competition across all of the markets in which we operate, which could "
         "materially affect our results of operations and financial condition in any period.")
PROSE2 = ("Our business depends on attracting and retaining talented employees, and a failure to "
          "do so could harm our product development efforts and our competitive position.")
FIGURES = ("<table>" + "".join(f"<tr><td>Segment {i}</td><td>{i*1000:,}</td><td>{i*900:,}</td></tr>"
                                for i in range(1, 8)) + "</table>")


def test_prose_inside_layout_tables_is_kept():
    """Microsoft lays its 10-K out in tables. Dropping every table took its risk factors
    from 20+ pages to 3.5k characters, so the judge only ever saw a fragment."""
    from app.sections import _plain
    html = f"<html><body><table><tr><td><p>{PROSE}</p><p>{PROSE2}</p></td></tr></table>{FIGURES}</body></html>"
    out = _plain(html)
    assert "intense competition" in out and "talented employees" in out
    assert "6,000" not in out and "6,300" not in out, "figures tables should still be dropped"


def test_data_table_nested_inside_a_layout_table_still_goes():
    from app.sections import _plain
    html = f"<html><body><table><tr><td><p>{PROSE}</p>{FIGURES}</td></tr></table></body></html>"
    out = _plain(html)
    assert "intense competition" in out
    assert "6,000" not in out


def test_table_laid_out_filing_extracts_full_sections():
    from app.sections import extract
    body = "".join(f"<p>{PROSE} Sentence {i}.</p>" for i in range(12))
    html = ('<html><body>'
            f'<table><tr><td><p style="font-weight:bold">Item 1A. Risk Factors</p>{body}</td></tr></table>'
            f'<table><tr><td><p style="font-weight:bold">Item 3. Legal Proceedings</p>'
            f'<p>{PROSE2}</p><p>{PROSE2}</p></td></tr></table>'
            '</body></html>')
    s = {x.name: x for x in extract(html, "10-K")}
    assert s["risk_factors"].status == "ok"
    assert len(s["risk_factors"].text) > 1500, f"only got {len(s['risk_factors'].text or '')} chars"
    assert s["legal"].status == "ok"


# ---------- filers who print the item number on every page ----------

RISK = ("Our operations and financial results are subject to various risks and uncertainties, "
        "including those described below, that could adversely affect our business. ")


def _msft_shaped(pages=14):
    """Microsoft repeats "PART I / Item 1A" as a running header on every page. ITEM_HEAD matched
    it 107 times in one 10-K, so every section ended at the next page's header."""
    body = []
    for i in range(pages):
        body.append("<p>PART I</p><p>Item 1A</p>"
                    + ("<p>ITEM 1A. RISK FACTORS</p>" if i == 0 else "")
                    + "".join(f"<p>{RISK} Page {i} point {j}.</p>" for j in range(4)))
    return ("<html><body><p>PART I</p><p>Item 1</p><p>ITEM 1. BUSINESS</p><p>" + RISK * 3 + "</p>"
            + "".join(body)
            + "<p>PART I</p><p>Item 3</p><p>ITEM 3. LEGAL PROCEEDINGS</p><p>" + RISK * 2 + "</p></body></html>")


def test_running_page_headers_do_not_cut_sections_short():
    from app.sections import extract
    s = {x.name: x for x in extract(_msft_shaped(), "10-K")}
    assert s["risk_factors"].status == "ok"
    assert len(s["risk_factors"].text) > 8000, f"only {len(s['risk_factors'].text or '')} chars"
    assert "Page 13 point 3" in s["risk_factors"].text, "the last page must survive"
    assert "ITEM 1A. RISK FACTORS" not in s["risk_factors"].text, "the real heading is still stripped"


def test_repeated_short_lines_go_but_real_headings_stay():
    from app.sections import _strip_running
    t = "\n".join(["PART I", "Item 1A", "Real content here that is long enough to matter."] * 6
                  + ["ITEM 1A. RISK FACTORS", "A unique sentence that appears only once in the filing."])
    out = _strip_running(t)
    assert "PART I" not in out and "\nItem 1A\n" not in out
    assert "ITEM 1A. RISK FACTORS" in out, "a heading appearing once must survive"


def test_rare_repeats_are_left_alone():
    from app.sections import _strip_running
    t = "\n".join(["None.", "Some other line.", "None."])
    assert _strip_running(t) == t


def test_the_fuller_extraction_wins():
    """edgartools truncates on some filers and the regex split on others; take whichever
    found more of the section."""
    from app.sections import extract
    s = {x.name: x for x in extract(_msft_shaped(), "10-K")}
    assert s["risk_factors"].method == "regex_fallback"
    assert len(s["risk_factors"].text) > 8000
