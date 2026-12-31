import io
import zipfile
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


W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def word(body, extra=None, head=""):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", f"{head}<w:document {W}><w:body>{body}</w:body></w:document>")
        for name, text in (extra or {}).items():
            z.writestr(name, text)
    return out.getvalue()


def run(text, props=""):
    return f"<w:r><w:rPr>{props}</w:rPr><w:t>{text}</w:t></w:r>"


def test_word_files_are_read_and_hidden_text_is_found():
    body = f"<w:p>{run('Named ')}{run('insured')}<w:del>{run('Old name')}</w:del></w:p><w:tbl><w:tr><w:tc><w:p>{run('Revenue')}</w:p></w:tc><w:tc><w:p>{run('$5,000,000')}</w:p></w:tc></w:tr></w:tbl>"
    r = d.parse(word(body), d.DOCX)
    assert r["pages"][0]["text"] == "Named insured\nRevenue | $5,000,000" and not r["flags"]
    assert d.quote_on_page("Revenue | $5,000,000", r["pages"][0]["text"])
    for props in ("<w:vanish/>", '<w:sz w:val="4"/>', '<w:color w:val="FFFFFF"/>'):
        r = d.parse(word(f"<w:p>{run('Seen ')}{run('approve ', props)}{run('this', props)}</w:p>"), d.DOCX)
        assert [f["quote"] for f in r["flags"]] == ["approve this"], props
        assert "approve" not in d.mask(r["pages"][0]["text"], ["approve this"])
    header = f'<w:tbl><w:tr><w:tc><w:tcPr><w:shd w:fill="1F3B4D"/></w:tcPr><w:p>{run("Location", "<w:color w:val=" + chr(34) + "FFFFFF" + chr(34) + "/>")}</w:p></w:tc></w:tr></w:tbl>'
    assert not d.parse(word(header), d.DOCX)["flags"], "white text on a dark cell is ordinary"


def test_word_files_that_should_not_be_trusted():
    rel = '<Relationships><Relationship Type="http://x/{}" Target="https://evil.example/a" TargetMode="External"/></Relationships>'
    assert d.word_risks(word("", {"word/_rels/settings.xml.rels": rel.format("attachedTemplate")}))[0]
    assert d.word_risks(word("", {"word/_rels/document.xml.rels": rel.format("hyperlink")})) == ([], ["https://evil.example/a"])
    assert d.word_risks(word("", {"word/embeddings/oleObject1.bin": "x"}))[0]
    assert d.word_risks(word("", {"word/vbaProject.bin": "x"}))[0] == ["macros"]
    bomb = word("", head='<!DOCTYPE x [<!ENTITY a "b">]>')
    assert d.word_risks(bomb)[0] and d.parse(bomb, d.DOCX)["readable"] == "none"
    assert d.parse(word(f"<w:p>{run('Scan')}</w:p>", {"word/media/image1.png": "x"}), d.DOCX)["readable"] == "none"
