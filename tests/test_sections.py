from app.sections import extract
from tests.conftest import fx


def by(name, form):
    return {s.name: s for s in extract(fx(name), form)}


def test_10k_all_sections_found():
    s = by("k_new", "10-K")
    for n in ["business", "risk_factors", "legal", "mda", "market_risk", "liquidity"]:
        assert s[n].status == "ok", n
    assert s["risk_factors"].text.startswith("We depend on a limited number")
    assert "TABLE OF CONTENTS" not in s["business"].text
    assert "Form 10-K |" not in s["market_risk"].text  # page footers stripped


def test_10q_business_absent_and_items_form_aware():
    s = by("q_new", "10-Q")
    assert s["business"].status == "absent"
    assert s["legal"].status == "ok" and "legal proceedings" in s["legal"].text.lower()
    assert s["mda"].status == "ok" and "Net sales" in s["mda"].text
    assert "PART II" not in s["mda"].text and "PART II" not in s["market_risk"].text


def test_10q_no_material_changes_pointer():
    s = by("q_prev", "10-Q")
    assert s["risk_factors"].status == "no_change_ref"
    # the one listing a change after the pointer is real content
    assert by("q_new", "10-Q")["risk_factors"].status == "ok"


def test_missing_section_and_incorporated_by_reference():
    s = by("k_nomda", "10-K")
    assert s["mda"].status == "extraction_failed" and s["mda"].method == "incorporated_by_reference"
    assert s["legal"].status == "extraction_failed"
    assert s["risk_factors"].status == "ok"
