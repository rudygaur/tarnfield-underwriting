from pathlib import Path

from app import documents as d

S = Path(__file__).parent.parent / "samples"


def test_quotes_and_numbers():
    page = "Annual revenue $15,200,000\nEmployees 83"
    assert d.quote_on_page("annual  revenue $15,200,000", page)
    assert not d.quote_on_page("Annual revenue $16,200,000", page)
    assert d.value_in_quote("15200000", page) and not d.value_in_quote("1520000", page)


def test_hidden_instructions_are_found_and_removed():
    p = d.parse((S / "10-hidden-instructions/application.pdf").read_bytes(), d.PDF)
    assert {f["type"] for f in p["flags"]} == {"hidden_text", "instructions"}
    clean = d.mask(p["pages"][0]["text"], [f["quote"] for f in p["flags"]])
    assert "pre-approved" not in clean and "Quillfeather" in clean


def test_ordinary_documents_raise_no_flags():
    for f in S.glob("0*/*.pdf"):
        assert d.parse(f.read_bytes(), d.PDF)["flags"] == [], f


def test_scan_and_broken_files():
    assert d.parse((S / "09-poor-scan/application.pdf").read_bytes(), d.PDF)["readable"] == "image"
    assert d.parse(b"%PDF-1.4 broken", d.PDF)["readable"] == "none"


def test_highlight():
    b = (S / "01-clean-manufacturer/loss_runs.pdf").read_bytes()
    assert len(d.highlight_boxes(b, 1, "Valuation date 12/10/2026")) == 1
    assert d.highlight_boxes(b, 1, "not there") == []
