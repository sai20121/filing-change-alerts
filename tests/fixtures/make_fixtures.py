"""Generates synthetic 10-K / 10-Q HTML with known differences. Run: python tests/fixtures/make_fixtures.py"""
from pathlib import Path

H = Path(__file__).parent

RISKS_OLD = [
    "We depend on a limited number of suppliers for key components, and a disruption could adversely affect our results.",
    "We face intense competition in all of the markets in which we operate, which may reduce our margins over time.",
    "Changes in trade policy, including tariffs, could increase our costs or limit our ability to sell in certain regions.",
    "Our products may contain defects that could harm our reputation and result in warranty claims or product recalls.",
    "We are subject to complex and changing laws regarding data privacy, and compliance may be costly or restrict our offerings.",
    "Fluctuations in foreign currency exchange rates could negatively affect our reported revenue and earnings.",
]
RISKS_NEW = [
    # modified: escalation
    "We depend on a limited number of suppliers for key components, and a disruption has in the past and could in the future adversely affect our results.",
    RISKS_OLD[1],
    # modified: tariffs now in effect
    "Changes in trade policy, including tariffs recently imposed on imports from several countries, have increased our costs and could limit our ability to sell in certain regions.",
    # removed: RISKS_OLD[3]
    RISKS_OLD[4],
    # added
    "We have received requests from a regulator regarding our marketing practices, and an adverse outcome could result in fines or changes to our business practices.",
    RISKS_OLD[5],  # moved relative position
]
MDA_OLD = ["Net sales increased 5% compared to the prior year, driven by higher unit volume in the Americas.",
           "Gross margin was 44.1% compared to 43.3% in the prior year."]
MDA_NEW = ["Net sales increased 3% compared to the prior year, driven by higher unit volume in Europe.",
           "Gross margin was 45.0% compared to 44.1% in the prior year."]
LIQ = ["We believe our existing cash, cash equivalents and marketable securities together with cash generated from operations will be sufficient to meet our obligations for at least the next twelve months."]
LEGAL_OLD = ["The Company is subject to various legal proceedings and claims that have arisen in the ordinary course of business and have not been fully resolved."]
LEGAL_NEW = LEGAL_OLD + ["In September, a putative class action was filed against the Company alleging violations of consumer protection laws relating to battery performance."]
BIZ = ["The Company designs, manufactures and markets smartphones, personal computers, tablets, wearables and accessories, and sells a variety of related services."] * 1
FILLER = ["This paragraph contains general background information that does not change between periods and exists to make the section long enough to be realistic. " * 2] * 3


def p(t, bold=False):
    s = ' style="font-weight:bold"' if bold else ""
    return f"<p{s}>{t}</p>"


def toc(items):
    rows = "".join(f'<tr><td><a href="#{i}">{i}</a></td><td>{n}</td><td>{pg}</td></tr>' for pg, (i, n) in enumerate(items, 3))
    return f"<p style='font-weight:bold'>TABLE OF CONTENTS</p><table>{rows}</table>"


def tenk(risks, mda, legal, pages_from=1):
    items = [("Item 1.", "Business"), ("Item 1A.", "Risk Factors"), ("Item 1B.", "Unresolved Staff Comments"), ("Item 3.", "Legal Proceedings"),
             ("Item 7.", "Management's Discussion and Analysis of Financial Condition and Results of Operations"),
             ("Item 7A.", "Quantitative and Qualitative Disclosures About Market Risk"), ("Item 8.", "Financial Statements and Supplementary Data")]
    body = [toc(items), p("PART I", True),
            p("Item 1. Business", True), *map(p, BIZ + FILLER),
            p("Item 1A. Risk Factors", True), *map(p, risks + FILLER),
            p("Item 1B. Unresolved Staff Comments", True), p("None."),
            p("Item 3. Legal Proceedings", True), *map(p, legal + FILLER),
            p("PART II", True),
            p("Item 7. Management's Discussion and Analysis of Financial Condition and Results of Operations", True), *map(p, mda + FILLER),
            p("Liquidity and Capital Resources", True), *map(p, LIQ + FILLER),
            p("Item 7A. Quantitative and Qualitative Disclosures About Market Risk", True), *map(p, ["We are exposed to interest rate and foreign currency risk."] + FILLER),
            p("Item 8. Financial Statements and Supplementary Data", True), p("See consolidated financial statements."),
            ]
    pg = "".join(f"<p>{n} | 2025 Form 10-K | {n}</p>" for n in range(pages_from, pages_from + 3))
    return f"<html><body>{''.join(body)}{pg}</body></html>"


def tenq(risk_text, mda, legal):
    body = [p("PART I — FINANCIAL INFORMATION", True),
            p("Item 1. Financial Statements", True), p("See condensed consolidated financial statements."),
            p("Item 2. Management's Discussion and Analysis of Financial Condition and Results of Operations", True), *map(p, mda + FILLER),
            p("Liquidity and Capital Resources", True), *map(p, LIQ + FILLER),
            p("Item 3. Quantitative and Qualitative Disclosures About Market Risk", True), *map(p, ["There have been no material changes to our market risk."] + FILLER),
            p("PART II — OTHER INFORMATION", True),
            p("Item 1. Legal Proceedings", True), *map(p, legal + FILLER),
            p("Item 1A. Risk Factors", True), *map(p, risk_text),
            p("Item 6. Exhibits", True), p("Exhibit index."),
            ]
    return f"<html><body>{''.join(body)}</body></html>"


if __name__ == "__main__":
    (H / "k_old.htm").write_text(tenk(RISKS_OLD, MDA_OLD, LEGAL_OLD))
    (H / "k_new.htm").write_text(tenk(RISKS_NEW, MDA_NEW, LEGAL_NEW, 40))
    (H / "q_prev.htm").write_text(tenq(["There have been no material changes to the risk factors disclosed in our Annual Report on Form 10-K for the fiscal year ended September 28, 2024."], MDA_OLD, LEGAL_OLD))
    (H / "q_new.htm").write_text(tenq(["There have been no material changes to the risk factors disclosed in our Annual Report on Form 10-K for the fiscal year ended September 28, 2024, except as noted below."] + RISKS_NEW[4:5] + FILLER, MDA_NEW, LEGAL_NEW))
    (H / "k_nomda.htm").write_text("<html><body>" + p("Item 1. Business", True) + "".join(map(p, BIZ + FILLER)) + p("Item 1A. Risk Factors", True) + "".join(map(p, RISKS_OLD + FILLER)) +
                                   p("Item 7. Management's Discussion and Analysis", True) + p("The information required by this Item is incorporated herein by reference to Exhibit 13, the Annual Report to Shareholders.") + "</body></html>")
    print("ok")
