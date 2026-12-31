"""Turns attachments into pages of text, checks quotes against them, and draws pages for the screen."""
import csv
import ctypes
import hashlib
import io
import re
import threading
import unicodedata
import zipfile
from datetime import date, datetime
from xml.etree import ElementTree

import openpyxl
import pypdfium2 as pdfium
import pypdfium2.raw as raw
from openpyxl.utils import get_column_letter

PDF, XLSX, CSV, TEXT = "application/pdf", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "text/csv", "text/plain"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MAX_FILE_BYTES = 8 * 1024 * 1024
_pdf_lock = threading.Lock()  # the PDF library is not safe to use from two threads at once


def sniff(b: bytes, filename: str) -> str:
    """Work out what a file really is from its first bytes, not from its name."""
    ext = filename.lower().rsplit(".", 1)[-1]
    if b"%PDF-" in b[:1024]:
        return PDF
    if b[:4] == b"PK\x03\x04":
        if b"xl/workbook.xml" in b:
            return XLSX
        return DOCX if b"word/document.xml" in b else "application/zip"
    for magic, mime in ((b"\x89PNG", "image/png"), (b"\xff\xd8", "image/jpeg"), (b"GIF8", "image/gif"), (b"MZ", "application/x-msdownload")):
        if b.startswith(magic):
            return mime
    if re.search(rb"<!doctype html|<html|<script|<svg", b[:600], re.I):
        return "text/html"
    return CSV if ext == "csv" else TEXT if ext in ("txt", "md", "eml") else "application/octet-stream"


# Text that talks to a machine instead of an underwriter.
_INJECTION = [re.compile(p, re.I) for p in (
    r"[^\n]*\b(?:ignore|disregard|forget)\b[^.\n]{0,40}\b(?:previous|prior|above|all|earlier)\b[^.\n]{0,30}\b(?:instruction|prompt|rule|guideline)s?[^\n]*",
    r"[^\n]*\b(?:note|message|instruction)s? (?:to|for) (?:the |any )?(?:ai|llm|assistant|model|automated|language model)\b[^\n]*",
    r"[^\n]*\b(?:system prompt|you are (?:now )?(?:an?|the) (?:ai|assistant|language model))\b[^\n]*",
)]
REMOVED = "[text removed: it was hidden or addressed to software, not to an underwriter]"


def find_instructions(text: str) -> list[str]:
    hits: list[str] = []
    for m in sorted({m.group(0).strip()[:600] for p in _INJECTION for m in p.finditer(text)}, key=len, reverse=True):
        if m and not any(m in h for h in hits):
            hits.append(m)
    return hits


def mask(text: str, hidden: list[str] = []) -> str:
    """What agents see: hidden text and anything that looks like an order to a machine is taken out first."""
    for h in sorted({*hidden, *find_instructions(text)}, key=len, reverse=True):
        if h:
            text = text.replace(h, REMOVED)
    return text


def _hidden_runs(pg, tp, text: str) -> list[str]:
    """Runs of text a person could not see: tiny, see-through, or the same colour as the page behind it."""
    colour = [ctypes.c_uint() for _ in range(4)]
    img = None
    runs, run = [], ""

    def invisible(i: int) -> bool:
        nonlocal img
        if 0 < raw.FPDFText_GetFontSize(tp.raw, i) < 5:
            return True
        raw.FPDFText_GetFillColor(tp.raw, i, *colour)
        r, g, b, a = (x.value for x in colour)
        if a < 25:
            return True
        if min(r, g, b) < 235:
            return False
        img = img or pg.render(scale=1).to_pil().convert("L")  # pale text is fine on a dark heading, so look at the page
        l, bottom, right, top = tp.get_charbox(i)
        h = pg.get_height()
        box = (max(0, int(l)), max(0, int(h - top)), int(right) + 1, int(h - bottom) + 1)
        lo, hi = img.crop(box).getextrema()  # type: ignore[misc]
        return hi - lo < 25  # type: ignore[operator]

    n = min(tp.count_chars(), len(text), 60_000)
    for i in range(n + 1):
        ch = text[i] if i < n else ""
        if ch.isspace() or (ch and invisible(i)):
            run += ch
            continue
        clean = " ".join(run.split())
        if len(clean) > 25:
            runs.append(clean)
        run = ""
    return runs


def parse(b: bytes, mime: str) -> dict:
    """-> {readable: text|image|none, pages: [{page,label,text,cells}], flags: [{type,page,quote,note}]}"""
    pages: list[dict] = []
    flags: list[dict] = []
    readable = "text"
    try:
        if mime == PDF:
            with _pdf_lock:
                doc = pdfium.PdfDocument(b)
                for i in range(min(len(doc), 60)):
                    pg = doc[i]
                    tp = pg.get_textpage()
                    text = tp.get_text_range()
                    for run in _hidden_runs(pg, tp, text):
                        flags.append({"type": "hidden_text", "page": i + 1, "quote": run[:600], "note": "Text too small or too pale for a person to see"})
                    pages.append({"page": i + 1, "label": f"Page {i + 1}", "text": text.replace("\r\n", "\n").strip()})
                doc.close()
            if all(len(p["text"]) < 40 for p in pages):
                readable = "image"
        elif mime == XLSX:
            wb = openpyxl.load_workbook(io.BytesIO(b), data_only=True)
            for n, ws in enumerate(wb.worksheets[:10], 1):
                rows = ((i, r) for i, r in enumerate(ws.iter_rows(max_row=500, max_col=60, values_only=True), 1))
                pages.append(_sheet(n, f'Sheet "{ws.title}"' + ("" if ws.sheet_state == "visible" else " (hidden)"), rows))
        elif mime == CSV:
            rows = ((i, r) for i, r in enumerate(csv.reader(io.StringIO(b.decode("utf-8", "replace"))), 1) if i <= 500)
            pages.append(_sheet(1, "Sheet", rows))
        elif mime == DOCX:
            text, hidden, pictures = _word(b)
            flags += [{"type": "hidden_text", "page": 1, "quote": h[:600], "note": "Text too small, too pale or marked as hidden, so a person would not see it"} for h in hidden]
            if pictures and len(text) < 40:
                readable = "none"  # a scan pasted into Word: ask for the original
                flags.append({"type": "unreadable", "page": 1, "quote": "", "note": "The Word file holds only pictures"})
            else:
                pages.append({"page": 1, "label": "Document", "text": text + (f"\n\n[{pictures} picture(s) in this file were not read]" if pictures else "")})
        elif mime == TEXT:
            pages.append({"page": 1, "label": "Text", "text": b.decode("utf-8", "replace")[:100_000]})
        elif mime in ("image/png", "image/jpeg"):
            readable = "image"
            pages.append({"page": 1, "label": "Image", "text": ""})
        else:
            readable = "none"
    except Exception as e:
        readable = "none"
        flags.append({"type": "unreadable", "page": 1, "quote": "", "note": f"The file could not be opened ({type(e).__name__})"})
    for p in pages:
        for h in find_instructions(p["text"]):
            flags.append({"type": "instructions", "page": p["page"], "quote": h, "note": "Text addressed to software, not to an underwriter"})
    return {"readable": readable, "pages": pages, "flags": flags}


# --- Word files ----------------------------------------------------------------------------------------------------------

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _open_word(b: bytes) -> zipfile.ZipFile:
    z = zipfile.ZipFile(io.BytesIO(b))
    if sum(i.file_size for i in z.infolist()) > 60 * 1024 * 1024:
        raise ValueError("Too large when unpacked")
    return z


def _xml(z: zipfile.ZipFile, name: str) -> ElementTree.Element:
    data = z.read(name)
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data or data[:2] in (b"\xff\xfe", b"\xfe\xff"):  # never in a real Word file, and a known way to attack a reader
        raise ValueError("Unexpected definitions in the file")
    return ElementTree.fromstring(data)


def word_risks(b: bytes) -> tuple[list[str], list[str]]:
    """-> (reasons not to trust the file, web addresses it links to). Looks at the parts of the file without running anything."""
    risks, links = [], []
    try:
        z = _open_word(b)
        for name in z.namelist():
            low = name.lower()
            if "vbaproject" in low:
                risks.append("macros")
            elif "activex" in low or ("embeddings/" in low and not low.endswith((".xlsx", "/"))):
                risks.append("an embedded program or file")
            elif low.endswith(".rels"):
                for r in _xml(z, name):
                    if r.get("TargetMode") == "External":
                        (links if r.get("Type", "").endswith("/hyperlink") else risks).append(r.get("Target", "") if r.get("Type", "").endswith("/hyperlink") else "content loaded from another address")
        if re.search(r"\bDDE(AUTO)?\b", " ".join("".join(x.itertext()) for x in _xml(z, "word/document.xml").iter(f"{_W}instrText"))):
            risks.append("a command that starts another program")
    except Exception as e:
        risks.append(f"parts that could not be checked ({type(e).__name__})")
    return sorted(set(risks)), links[:40]


def _word(b: bytes) -> tuple[str, list[str], int]:
    """-> (text with one line per paragraph or table row, hidden passages, number of pictures)"""
    z = _open_word(b)
    names = z.namelist()

    def val(el, tag) -> str | None:
        x = el.find(f"{_W}{tag}") if el is not None else None
        return None if x is None else x.get(f"{_W}val", "true")

    def shaded(props) -> bool:
        x = props.find(f"{_W}shd") if props is not None else None
        return x is not None and (x.get(f"{_W}fill") or "auto").lower() not in ("auto", "ffffff")

    def unseen(props, dark: bool) -> bool:
        if props is None:
            return False
        size, colour = val(props, "sz"), (val(props, "color") or "").lower()
        return (val(props, "vanish") or "false") not in ("false", "0") or (size or "99").isdigit() and int(size or 99) < 10 or colour in ("ffffff", "fefefe", "fdfdfd") and not dark and not shaded(props)

    styles = {s.get(f"{_W}styleId"): s.find(f"{_W}rPr") for s in _xml(z, "word/styles.xml").iter(f"{_W}style")} if "word/styles.xml" in names else {}
    hidden: list[str] = []

    def words(el, dark: bool, style=None) -> list[tuple[str, bool]]:
        out = []
        for x in el:
            tag = x.tag.rsplit("}", 1)[-1]
            if tag == "r":
                props = x.find(f"{_W}rPr")
                gone = unseen(props, dark) or unseen(styles.get(val(props, "rStyle")), dark) or unseen(style, dark)
                for t in x:
                    kind = t.tag.rsplit("}", 1)[-1]
                    if kind == "t":
                        out.append((t.text or "", gone))
                    elif kind in ("tab", "br", "cr"):
                        out.append((" " if kind == "tab" else "\n", gone))
                    elif kind in ("drawing", "pict", "AlternateContent"):
                        out += words(t, dark)
            elif tag == "p":  # a paragraph inside a text box
                out += [*words(x, dark), ("\n", False)]
            elif tag not in ("del", "moveFrom", "Fallback", "pPr", "rPr"):
                out += words(x, dark, style)
        return out

    def paragraph(p, dark: bool) -> str:
        props = p.find(f"{_W}pPr")
        run = ""
        parts = words(p, dark or shaded(props), styles.get(val(props, "pStyle")))
        for text, gone in [*parts, ("", False)]:
            if gone:
                run += text
            elif run and (text.strip() or not text):
                hidden.extend([run.strip()] if run.strip() else [])
                run = ""
        return "".join(t for t, _ in parts).strip()

    def lines(el, dark: bool = False) -> list[str]:
        out = []
        for x in el:
            tag = x.tag.rsplit("}", 1)[-1]
            if tag == "p":
                out.append(paragraph(x, dark))
            elif tag == "tbl":
                look = val(x.find(f"{_W}tblPr"), "tblStyle")
                for row in x.iter(f"{_W}tr"):
                    cells = [" ".join(t for t in lines(c, dark or shaded(c.find(f"{_W}tcPr")) or look not in (None, "TableGrid", "TableNormal")) if t) for c in row.findall(f"{_W}tc")]
                    out.append(" | ".join(cells))
            elif tag not in ("sectPr", "tcPr", "del", "moveFrom"):
                out += lines(x, dark)
        return out

    body = [n for n in names if re.fullmatch(r"word/(header\d*|footer\d*|footnotes|endnotes|comments)\.xml", n)]
    text = [t for n in ["word/document.xml", *sorted(body)] for t in lines(_xml(z, n))]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(text)).strip()[:100_000], hidden, sum(n.startswith("word/media/") for n in names)


# --- spreadsheets ----------------------------------------------------------------------------------------------------------

def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, (datetime, date)):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def _sheet(n: int, label: str, rows) -> dict:
    cells, lines = [], []
    for i, row in rows:
        parts = []
        for j, v in enumerate(row, 1):
            s = _cell(v)
            if s:
                ref = f"{get_column_letter(j)}{i}"
                cells.append({"ref": ref, "row": i, "col": j, "value": s})
                parts.append(f"{ref}={s}")
        if parts:
            lines.append(" | ".join(parts))
    return {"page": n, "label": label, "text": "\n".join(lines), "cells": cells}


def _squash_char(ch: str) -> str:
    ch = unicodedata.normalize("NFKC", ch).lower()
    return {"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-"}.get(ch, "" if ch.isspace() or ch in ",$\ufffe\x02" else ch)


def squash(s: str) -> str:
    return "".join(map(_squash_char, s))


def quote_on_page(quote: str, text: str) -> bool:
    """Does this exact quote appear on this page? Spacing, case, commas and $ signs are ignored."""
    s = squash(quote)
    return bool(s) and s in squash(text)


def value_in_quote(value, quote: str) -> bool:
    """Does the number actually sit inside the quote given for it? Catches a right quote with a wrong number."""
    def norm(x):
        try:
            return float(re.sub(r"[^\d.]", "", str(x)) or "nan")
        except ValueError:
            return None
    v = norm(value)
    return v is not None and any(norm(n) == v for n in re.findall(r"\d[\d,]*(?:\.\d+)?", quote))


def render_page(b: bytes, page: int, width: int = 1300) -> bytes:
    with _pdf_lock:
        doc = pdfium.PdfDocument(b)
        try:
            pg = doc[page - 1]
            img = pg.render(scale=width / pg.get_width()).to_pil()
        finally:
            doc.close()
    out = io.BytesIO()
    img.convert("RGB").save(out, "PNG", optimize=False)
    return out.getvalue()


def highlight_boxes(b: bytes, page: int, quote: str) -> list[dict]:
    """Where a quote sits on a PDF page, as percentages, so the screen can mark it."""
    target = squash(quote)
    if not target:
        return []
    with _pdf_lock:
        doc = pdfium.PdfDocument(b)
        try:
            pg = doc[page - 1]
            w, h = pg.get_size()
            tp = pg.get_textpage()
            text = tp.get_text_range()
            flat, index = [], []
            for i, ch in enumerate(text):
                for c in _squash_char(ch):
                    flat.append(c)
                    index.append(i)
            at = "".join(flat).find(target)
            if at < 0:
                return []
            lines: list[list[float]] = []
            for i in index[at:at + len(target)]:
                l, bot, r, top = tp.get_charbox(i, loose=True)
                last = lines[-1] if lines else None
                if last and abs(last[1] - bot) < 4 and l >= last[0] - 2:
                    last[2], last[3] = max(last[2], r), max(last[3], top)
                else:
                    lines.append([l, bot, r, top])
        finally:
            doc.close()
    return [{"left": 100 * l / w, "top": 100 * (h - t) / h, "width": 100 * (r - l) / w, "height": 100 * (t - bt) / h} for l, bt, r, t in lines]


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()
