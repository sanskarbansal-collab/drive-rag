"""Turn file bytes into structural blocks: headings, text and tables."""
import io
import logging
import re
import threading
from collections import Counter
from functools import lru_cache

import docx
import pdfplumber
from docx.table import Table
from pdfminer.pdfdocument import PDFPasswordIncorrect

from app.models import Block, ParsedDoc
from app.processing.cleaning import decode_text, normalize, strip_injection

log = logging.getLogger(__name__)
MARGIN = 50  # points; running headers and footers live in this band

# python-docx and pdfium keep global state that is not thread-safe: parsing two
# files at once sometimes makes a valid file look corrupt.
_parse_lock = threading.Lock()


class ParseError(RuntimeError):
    """The file cannot be read. The message is shown to the user."""


def parse(data: bytes, file_type: str, ocr: bool = True) -> ParsedDoc:
    with _parse_lock:
        return _parse(data, file_type, ocr)


def _parse(data: bytes, file_type: str, ocr: bool) -> ParsedDoc:
    warnings: list[str] = []
    if file_type == "pdf":
        blocks = _parse_pdf(data, ocr, warnings)
    elif file_type in ("docx", "gdoc"):
        blocks = _parse_docx(data)
    else:
        blocks = _parse_txt(data)

    clean: list[Block] = []
    dropped = 0
    for b in blocks:
        if b.kind == "table":
            rows = []
            for row in b.rows:
                cells = [strip_injection(normalize(c)) for c in row]
                dropped += sum(n for _, n in cells)
                rows.append([" ".join(t.split()) for t, _ in cells])
            b.rows = rows
            clean.append(b)
        else:
            b.text, n = strip_injection(normalize(b.text))
            dropped += n
            if b.text:
                clean.append(b)
    if dropped:
        warnings.append(f"Removed {dropped} line(s) that look like a prompt injection")

    # The title comes from the content, never the file name, so a rename does not
    # change what was embedded.
    title = ""
    if clean and clean[0].kind == "heading":
        title = clean.pop(0).text
    elif clean and file_type == "txt" and "\n" in clean[0].text:
        first = clean[0].text.split("\n")[0]
        title = first if len(first) <= 100 else ""
    return ParsedDoc(title=title, blocks=clean, warnings=warnings)


# --- PDF -------------------------------------------------------------------

def _parse_pdf(data: bytes, ocr: bool, warnings: list[str]) -> list[Block]:
    try:
        pdf = pdfplumber.open(io.BytesIO(data))
    except Exception as e:
        if any(isinstance(a, PDFPasswordIncorrect) for a in (e, *e.args)):
            raise ParseError("PDF is password protected") from e
        raise ParseError("PDF is corrupt or unreadable") from e

    with pdf:
        try:
            pages = [(p.page_number, *_page_items(p)) for p in pdf.pages]
        except Exception as e:
            raise ParseError("PDF is corrupt or unreadable") from e
        # Body size is the most common character size, table text included.
        sizes = Counter(round(c["size"], 1) for p in pdf.pages for c in p.chars)
        body = sizes.most_common(1)[0][0] if sizes else 10
        blocks: list[Block] = []
        for (number, lines, tables), page in zip(pages, pdf.pages):
            if not lines and not tables:
                if page.images:
                    blocks += _ocr_page(page, number, ocr, warnings)
                continue
            lines = [ln for ln in lines if not _is_margin_noise(ln, page.height, body)]
            _append_page(blocks, number, lines, tables, body)
    return blocks


def _page_items(page):
    tables = page.find_tables()
    boxes = [t.bbox for t in tables]

    def outside(obj):
        y = (obj["top"] + obj["bottom"]) / 2
        x = (obj["x0"] + obj["x1"]) / 2
        return not any(x0 <= x <= x1 and t <= y <= b for x0, t, x1, b in boxes)

    lines = []
    for ln in page.filter(lambda o: o["object_type"] != "char" or outside(o)).extract_text_lines():
        first = ln["chars"][0]
        lines.append({"text": ln["text"], "top": ln["top"], "bottom": ln["bottom"],
                      "size": first["size"], "bold": "bold" in first["fontname"].lower()})
    found = []
    for t in tables:
        rows = [[c or "" for c in row] for row in t.extract()]
        if len(rows) > 1:
            found.append((t.bbox[1], rows))
    return lines, found


def _is_margin_noise(ln: dict, height: float, body: float) -> bool:
    in_margin = ln["bottom"] < MARGIN or ln["top"] > height - MARGIN
    page_number = re.fullmatch(r"(page\s*)?\d+(\s*(of|/)\s*\d+)?", ln["text"].strip(), re.I)
    return in_margin and (ln["size"] < body - 0.5 or bool(page_number))


def _append_page(blocks: list[Block], number: int, lines: list[dict], tables: list, body: float):
    items = sorted([(ln["top"], "line", ln) for ln in lines]
                   + [(top, "table", rows) for top, rows in tables], key=lambda i: i[0])
    prev_bottom = None
    for _, kind, item in items:
        if kind == "table":
            blocks.append(Block("table", page=number, rows=item))
            prev_bottom = None
            continue
        heading = item["size"] > body + 1 or (item["bold"] and len(item["text"]) < 80)
        if heading:
            blocks.append(Block("heading", item["text"], number))
            prev_bottom = None
            continue
        last = blocks[-1] if blocks else None
        # Join wrapped lines, also across a page break, so sentences stay whole.
        page_break = prev_bottom is None and last is not None and last.page != number
        near = prev_bottom is not None and item["top"] - prev_bottom < item["size"] * 0.9
        if last and last.kind == "text" and (
                near or (page_break and not last.text.endswith((".", ":", "!", "?")))
                or (page_break and item["text"][:1].islower())):
            joiner = "\n" if re.match(r"(\d+[.)]|[-•*])\s", item["text"]) else " "
            last.text += joiner + item["text"]
        else:
            blocks.append(Block("text", item["text"], number))
        prev_bottom = item["bottom"]


# --- OCR -------------------------------------------------------------------

@lru_cache
def _ocr_engine():
    from rapidocr import RapidOCR
    engine = RapidOCR()
    logging.getLogger("RapidOCR").setLevel(logging.WARNING)
    return engine


def _ocr_page(page, number: int, enabled: bool, warnings: list[str]) -> list[Block]:
    if not enabled:
        warnings.append(f"Page {number} is a scan and OCR is disabled")
        return []
    import numpy as np
    image = np.array(page.to_image(resolution=200).original.convert("RGB"))
    result = _ocr_engine()(image)
    lines = [t for t, score in zip(result.txts or (), result.scores or ()) if score >= 0.6]
    warnings.append(f"Page {number} was read with OCR")
    return [Block("text", "\n".join(lines), number)] if lines else []


# --- DOCX / Google Docs / TXT ----------------------------------------------

def _parse_docx(data: bytes) -> list[Block]:
    try:
        document = docx.Document(io.BytesIO(data))
    except Exception as e:
        raise ParseError("Word document is corrupt or unreadable") from e
    blocks = []
    for item in document.iter_inner_content():
        if isinstance(item, Table):
            rows = [[c.text for c in r.cells] for r in item.rows]
            if rows:
                blocks.append(Block("table", rows=rows))
        elif item.text.strip():
            style = (item.style.name if item.style else "") or ""
            is_list = "list" in style.lower() or (
                item._p.pPr is not None and item._p.pPr.numPr is not None)
            if style.startswith(("Heading", "Title")):
                blocks.append(Block("heading", item.text))
            elif is_list and blocks and blocks[-1].kind == "text":
                blocks[-1].text += f"\n- {item.text}"
            else:
                blocks.append(Block("text", f"- {item.text}" if is_list else item.text))
    return blocks


def _parse_txt(data: bytes) -> list[Block]:
    return [Block("text", p) for p in re.split(r"\n\s*\n", decode_text(data).replace("\r\n", "\n"))
            if p.strip()]
