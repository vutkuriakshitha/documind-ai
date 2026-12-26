"""Shared data structures for document parsing."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from .pictures import Pictures

ElementType = Literal["text", "table", "figure", "ocr"]

# Called as progress(stage, done, total, detail) while a document is being read.
Progress = Callable[[str, int, int, str], None]


def no_progress(stage: str, done: int, total: int, detail: str = "") -> None:
    """Default progress callback: does nothing."""


@dataclass
class Element:
    """One piece of content pulled out of a document, in reading order.

    `metadata` may carry position information used by the source viewer:
      bbox       figure/table box on its page, as fractions of the page size
      row_boxes  one box per table row, header first
      block      index into ParsedDocument.blocks for documents without fixed pages
    """

    type: ElementType
    text: str
    page: int | None = None
    section: str | None = None
    image: Path | None = None  # for figures: the picture, a file in ParsedDocument.pictures
    metadata: dict = field(default_factory=dict)


@dataclass
class ParsedDocument:
    elements: list[Element]
    num_pages: int | None = None
    title: str | None = None
    warnings: list[str] = field(default_factory=list)
    # Word positions for pages read by OCR: page -> [[x0, y0, x1, y1, text], ...] (fractions).
    ocr_words: dict[int, list[list]] = field(default_factory=dict)
    # Flowing layout for DOCX, PPTX and text files, which have no fixed page image.
    blocks: list[dict] = field(default_factory=list)
    pictures: Pictures = field(default_factory=Pictures)


def clean_rows(rows: list[list[str | None]]) -> list[list[str]]:
    """Trim cells, drop empty rows and pad every row to the same width."""
    clean = [[" ".join((c or "").split()) for c in r] for r in rows]
    clean = [r for r in clean if any(r)]
    width = max((len(r) for r in clean), default=0)
    return [r + [""] * (width - len(r)) for r in clean]


def rows_to_markdown(rows: list[list[str | None]]) -> str:
    """Render a list of table rows (first row = header) as a Markdown table."""
    clean = [[c.replace("|", "\\|") for c in r] for r in clean_rows(rows)]
    if not clean:
        return ""
    header, body = clean[0], clean[1:]
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join(["---"] * len(header)) + " |"]
    lines += ["| " + " | ".join(r) + " |" for r in body]
    return "\n".join(lines)


def markdown_rows(text: str) -> list[list[str]]:
    """Inverse of rows_to_markdown: rows of the first Markdown table in `text`, header first."""
    rows = []
    for line in text.split("\n"):
        line = line.strip()
        if not (line.startswith("|") and line.endswith("|") and len(line) > 1):
            continue
        cells = [c.strip().replace("\\|", "|") for c in _split_cells(line[1:-1])]
        if cells and all(c and set(c) <= set("-: ") for c in cells):
            continue
        rows.append(cells)
    return rows


def _split_cells(row: str) -> list[str]:
    cells, current, i = [], "", 0
    while i < len(row):
        if row[i] == "\\" and i + 1 < len(row) and row[i + 1] == "|":
            current += "\\|"
            i += 2
        elif row[i] == "|":
            cells.append(current)
            current = ""
            i += 1
        else:
            current += row[i]
            i += 1
    return cells + [current]
