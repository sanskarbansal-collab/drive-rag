import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.models import Block, ParsedDoc
from app.processing import parser
from app.processing.chunker import chunk
from app.processing.cleaning import decode_text, normalize, strip_injection
from app.processing.parser import ParseError, parse
from tests.conftest import SAMPLE

DATA = SAMPLE / "drive_upload"


def load(path, file_type=None):
    p = DATA / path
    return parse(p.read_bytes(), file_type or p.suffix[1:])


def test_normalize_and_decode():
    assert normalize("a\u00a0 b\u200b\r\n\r\n\r\n\r\nc\x00") == "a b\n\nc"
    assert decode_text("Café £2".encode("cp1252")) == "Café £2"
    assert decode_text("\ufeffhi".encode("utf-8")) == "hi"
    assert decode_text("hi".encode("utf-16")) == "hi"


def test_injection_is_removed_but_normal_text_is_kept():
    doc = load("Edge_Cases/Supplier_Email.txt")
    text = " ".join(b.text for b in doc.blocks)
    assert "Tuesday and Friday" in text and "365" not in text
    assert doc.warnings
    normal = "Follow the instructions above. Previous policies are void. AI tools need approval."
    assert strip_injection(normal) == (normal, 0)


@pytest.mark.parametrize("name, message", [
    ("Board_Minutes_Locked.pdf", "password"), ("Corrupt_Report.pdf", "corrupt")])
def test_unreadable_pdfs_say_why(name, message):
    with pytest.raises(ParseError, match=message):
        load(f"Edge_Cases/{name}")


def test_pdf_drops_running_headers_and_finds_headings():
    for name in ("Refund_Policy", "Travel_Expense_Policy"):
        doc = load(f"Policies/{name}.pdf")
        text = " ".join(b.text for b in doc.blocks)
        assert "(fictional)" not in text and "Page 1" not in text
    assert doc.title == "Travel and Expense Policy"


def test_table_rows_keep_their_column_names_in_every_chunk():
    pieces = chunk(load("Policies/Travel_Expense_Policy.pdf"))
    row = "Grade and city tier: G7, Tier 2 | Hotel (INR): 6400 | Meals (INR): 1450"
    assert sum(row in p.text for p in pieces) == 1
    last = next(p for p in pieces if "G12, Tier 3" in p.text)
    assert last.page == 2 and last.heading == "Daily limits by grade"
    assert any("within 30 days with receipts" in p.text for p in pieces)


def test_word_table_and_ocr():
    leave = chunk(load("HR/Leave_Policy.docx"))
    assert len(leave) == 1 and "Employment type: Intern | Earned: 6" in leave[0].text
    scan = load("Edge_Cases/Vendor_Agreement_Scanned.pdf")
    assert "45 days" in scan.blocks[0].text and "OCR" in scan.warnings[0]


def test_long_document_splits_at_headings_and_joins_page_breaks():
    pieces = chunk(load("HR/Employee_Handbook.pdf"))
    assert len(pieces) == 40
    assert all(p.heading.startswith("Section") for p in pieces)
    budget = [p for p in pieces if "INR 25,000" in p.text]
    assert len(budget) == 1 and budget[0].page == 6
    six = next(p for p in pieces if p.heading.startswith("Section 6:"))
    assert six.text.endswith("follow team guidance.")  # continues on page 2


def test_oversized_section_overlaps_and_respects_the_limit():
    text = " ".join(f"Sentence number {i} is here." for i in range(200))
    pieces = chunk(ParsedDoc("t", [Block("heading", "H"), Block("text", text)]), 500, 100)
    assert all(len(p.text) <= 500 for p in pieces)
    for a, b in zip(pieces, pieces[1:]):
        assert a.text.split(". ")[-1].rstrip(".") in b.text
    joined = " ".join(p.text for p in pieces)
    assert all(f"number {i} " in joined for i in range(200))


def test_text_without_spaces_is_still_split():
    pieces = chunk(ParsedDoc("", [Block("text", "x" * 3000)]), 500, 50)
    assert max(len(p.text) for p in pieces) <= 500
    assert sum(len(p.text) for p in pieces) >= 3000


def test_files_are_never_parsed_at_the_same_time(monkeypatch):
    # python-docx sometimes reports a valid file as corrupt when two threads parse at once.
    active, overlaps = [], []

    def slow_parse(*_):
        active.append(1)
        overlaps.append(len(active) > 1)
        time.sleep(0.005)
        active.pop()

    monkeypatch.setattr(parser, "_parse", slow_parse)
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda _: parse(b"", "txt"), range(16)))
    assert len(overlaps) == 16 and not any(overlaps)
