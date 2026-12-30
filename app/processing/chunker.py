"""Structure-aware chunking.

1. A document that fits in one chunk stays whole: short policies answer
   "what is our X policy?" best when nothing is cut away.
2. Longer documents are split at headings, so a chunk never mixes sections.
3. Sections that are too long are split at paragraph, line, then sentence ends,
   with a small overlap.
4. Table rows are written as "Column: value" pairs, so each row still makes
   sense when the table is split.
"""
import re
from dataclasses import dataclass

from app.models import Block, ParsedDoc


@dataclass
class Piece:
    text: str
    heading: str
    page: int | None


def table_lines(rows: list[list[str]]) -> list[str]:
    header, *body = rows
    if not body:
        return [" | ".join(c for c in header if c)]
    return [" | ".join(f"{h}: {c}" if h else c for h, c in zip(header, row) if c) for row in body]


def _block_text(b: Block) -> str:
    if b.kind == "heading":
        return f"## {b.text}"  # lets the LLM see the sections of a document kept whole
    return "\n".join(table_lines(b.rows)) if b.kind == "table" else b.text


def _units(text: str, limit: int) -> list[str]:
    """Split into lines, then sentences, then words, only as far as needed."""
    units = []
    for line in text.split("\n"):
        if len(line) <= limit:
            units.append(line + "\n")
            continue
        for sentence in re.split(r"(?<=[.!?])\s+", line):
            while len(sentence) > limit:
                cut = sentence.rfind(" ", 0, limit)
                cut = cut if cut > 0 else limit
                units.append(sentence[:cut] + " ")
                sentence = sentence[cut:].lstrip()
            units.append(sentence + " ")
    return units


def _split(text: str, limit: int, overlap: int) -> list[str]:
    parts, current = [], []
    for unit in _units(text, limit):
        if current and sum(map(len, current)) + len(unit) > limit:
            parts.append("".join(current).strip())
            tail, size = [], 0
            for u in reversed(current):
                if size + len(u) > overlap:
                    break
                tail.insert(0, u)
                size += len(u)
            current = tail if size + len(unit) <= limit else []
        current.append(unit)
    if "".join(current).strip():
        parts.append("".join(current).strip())
    return parts


def chunk(doc: ParsedDoc, limit: int = 1200, overlap: int = 150) -> list[Piece]:
    if not any(b.kind != "heading" for b in doc.blocks):
        return []
    whole = "\n".join(_block_text(b) for b in doc.blocks)
    if len(whole) <= limit:
        return [Piece(whole, "", doc.blocks[0].page)]

    sections: list[tuple[str, list[Block]]] = [("", [])]
    for b in doc.blocks:
        if b.kind == "heading":
            sections.append((b.text, []))
        else:
            sections[-1][1].append(b)

    pieces = []
    for heading, blocks in sections:
        buffer: list[Block] = []

        def flush():
            if buffer:
                text = "\n".join(_block_text(b) for b in buffer)
                pieces.extend(Piece(t, heading, buffer[0].page) for t in _split(text, limit, overlap))
                buffer.clear()

        for b in blocks:
            # Tables and page changes start a new chunk, so page citations are exact.
            if buffer and (b.kind == "table" or buffer[-1].kind == "table" or b.page != buffer[-1].page):
                flush()
            buffer.append(b)
        flush()
    return pieces
