"""Structure-aware chunking.

Text is merged within a page and section up to a target size and split on sentence
boundaries with overlap. Tables and figures become their own chunks so they can be
retrieved and cited on their own; large tables are split by rows with the header repeated.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .ingestion.base import Element

# Sentence ends, blank lines, bullets, and line breaks that don't fall mid-sentence
# (a wrapped PDF line ends in a lowercase letter or comma and is not split).
_SENT_SPLIT = re.compile(
    r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])|\n{2,}|\n(?=\s*[-\u2022*]\s)|(?<=[^a-z,;:\s-])\n(?=[A-Z0-9$\u00a3\u20ac])"
)


@dataclass
class Chunk:
    text: str
    type: str
    page: int | None
    section: str | None
    metadata: dict = field(default_factory=dict)
    element_index: int | None = None  # index of the source element (used for figure images)

    def embed_text(self, doc_title: str) -> str:
        """Text sent to the embedding model: content plus light context for disambiguation."""
        prefix = [f"Document: {doc_title}"]
        if self.section:
            prefix.append(f"Section: {self.section}")
        if self.type in ("table", "figure"):
            prefix.append(f"Content type: {self.type}")
        return " | ".join(prefix) + "\n" + self.text


# "Dr. Okafor", "R. Lindqvist", "4. Body weight" and "vs. placebo" are not sentence ends.
_NOT_AN_END = re.compile(r"(?:^|[\s(])(?:Dr|Mrs?|Ms|Prof|St|Fig|Figs|No|Nos|Eq|vs|al|approx|e\.g|i\.e|cf|[A-Z]|\d{1,2}(?:\.\d{1,2})*)\.$")


def split_sentences(text: str) -> list[str]:
    parts: list[str] = []
    start = 0
    for m in _SENT_SPLIT.finditer(text):
        piece = text[start : m.start()]
        if "\n\n" not in m.group() and _NOT_AN_END.search(piece):
            # A number only labels a heading when nothing precedes it: "in 2.5." does end a sentence.
            if not re.search(r"\d\.$", piece) or re.fullmatch(r"\s*[\d.]+", piece):
                continue
        parts.append(piece)
        start = m.end()
    parts.append(text[start:])
    out: list[str] = []
    for p in (p.strip() for p in parts):
        # Very long "sentences" (lists, run-on OCR) are split on line breaks.
        if len(p.split()) > 80 and "\n" in p:
            out.extend(x.strip() for x in p.split("\n") if x.strip())
        elif p:
            out.append(p)
    return out


def _word_count(s: str) -> int:
    return len(s.split())


def _join(sentences: list[str]) -> str:
    """Join sentences so that splitting the result again gives the same sentences."""
    out = ""
    for s in sentences:
        if out:
            if s.startswith(("- ", "\u2022")):
                out += "\n"
            else:
                out += " " if out.rstrip()[-1:] in ".!?;\"'" else "\n\n"
        out += s
    return out


def _pack_sentences(sentences: list[str], size: int, overlap: int) -> list[str]:
    chunks: list[str] = []
    current: list[str] = []
    count = 0
    for sent in sentences:
        n = _word_count(sent)
        if n > size:  # hard-split a single huge sentence
            words = sent.split()
            for i in range(0, len(words), size - overlap):
                piece = " ".join(words[i : i + size])
                if current:
                    chunks.append(_join(current))
                    current, count = [], 0
                chunks.append(piece)
            continue
        if count + n > size and current:
            chunks.append(_join(current))
            # carry trailing sentences forward as overlap
            carry: list[str] = []
            c = 0
            for s in reversed(current):
                if c + _word_count(s) > overlap:
                    break
                carry.insert(0, s)
                c += _word_count(s)
            current, count = carry, c
        current.append(sent)
        count += n
    if current:
        text = _join(current)
        if not chunks or text not in chunks[-1]:
            chunks.append(text)
    return chunks


def _split_table(md: str, size: int) -> list[tuple[str, int]]:
    """Split a long Markdown table by rows, repeating the header. Returns (text, index of the
    first body row) pairs."""
    lines = md.strip().split("\n")
    if _word_count(md) <= size * 1.5 or len(lines) <= 4:
        return [(md.strip(), 0)]
    header, rows = lines[:2], lines[2:]
    head_words = _word_count(" ".join(header))
    parts: list[tuple[str, int]] = []
    current: list[str] = []
    count, start = head_words, 0
    for i, row in enumerate(rows):
        n = _word_count(row)
        if current and count + n > size:
            parts.append(("\n".join(header + current), start))
            current, count, start = [], head_words, i
        current.append(row)
        count += n
    if current:
        parts.append(("\n".join(header + current), start))
    return parts


def chunk_elements(elements: list[Element], size: int = 160, overlap: int = 30) -> list[Chunk]:
    chunks: list[Chunk] = []
    pending: list[str] = []
    pending_key: tuple | None = None
    pending_meta: dict = {}

    def flush():
        nonlocal pending, pending_key, pending_meta
        if pending and pending_key is not None:
            text = "\n".join(pending).strip()
            page, section, etype = pending_key
            for piece in _pack_sentences(split_sentences(text), size, overlap):
                if piece.strip():
                    chunks.append(Chunk(piece, etype, page, section, dict(pending_meta)))
        pending, pending_key, pending_meta = [], None, {}

    def take_caption(el: Element) -> str:
        """A lone short heading right before a table/figure becomes that item's caption."""
        nonlocal pending, pending_key, pending_meta
        if (len(pending) == 1 and pending_key is not None and pending_key[0] == el.page
                and _word_count(pending[0]) <= 14):
            caption = pending[0].strip()
            pending, pending_key, pending_meta = [], None, {}
            return caption
        return ""

    for idx, el in enumerate(elements):
        if el.type in ("text", "ocr"):
            key = (el.page, el.section, el.type)
            if pending_key is not None and key != pending_key:
                # A heading-only element (e.g. a slide title) merges into the next element.
                if not (len(pending) == 1 and _word_count(pending[0]) <= 14 and key[0] == pending_key[0]):
                    flush()
                else:
                    pending_key = key
            if pending_key is None:
                pending_key = key
            pending.append(el.text)
            pending_meta.update(el.metadata)
        elif el.type == "table":
            caption = take_caption(el)
            flush()
            for piece, row_start in _split_table(el.text, size):
                piece = f"{caption}\n{piece}" if caption else piece
                meta = dict(el.metadata, row_start=row_start)
                chunks.append(Chunk(piece, "table", el.page, el.section, meta, element_index=idx))
        elif el.type == "figure":
            caption = take_caption(el)
            flush()
            if el.text.strip():
                text = f"{caption}\n{el.text.strip()}" if caption else el.text.strip()
                chunks.append(Chunk(text, "figure", el.page, el.section, dict(el.metadata), element_index=idx))
    flush()
    return chunks
