"""Plain text, Markdown, CSV and standalone image parsing."""

from __future__ import annotations

import csv
import io
import re

from PIL import Image, ImageOps

from .base import Element, ParsedDocument, clean_rows, markdown_rows, rows_to_markdown
from .ocr import ocr_image

_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*$")
_BULLET = re.compile(r"^\s*(?:[-*+\u2022]|\d{1,3}[.)])\s+(.*)")
_INLINE = re.compile(r"(\*\*|__|`)(.+?)\1")


def _decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
        except UnicodeDecodeError:
            continue
        if enc != "utf-16" or raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
            return text
    return raw.decode("utf-8", errors="replace")


def parse_text(path: str) -> ParsedDocument:
    with open(path, "rb") as f:
        text = _decode(f.read()).replace("\r\n", "\n").replace("\r", "\n")
    elements: list[Element] = []
    blocks: list[dict] = []
    section: str | None = None
    title: str | None = None
    buf: list[str] = []  # lines for the current retrieval element
    para: list[str] = []  # lines of the current paragraph

    def add_block(kind: str, content: str = "", **extra) -> int:
        blocks.append({"id": len(blocks), "kind": kind, "text": content, "page": None, **extra})
        return len(blocks) - 1

    def end_para():
        if para:
            content = _INLINE.sub(r"\2", " ".join(" ".join(para).split()))
            add_block("para", content)
            buf.append(content)
            buf.append("")
            para.clear()

    def flush():
        end_para()
        content = "\n".join(buf).strip()
        if content:
            elements.append(Element("text", content, section=section))
        buf.clear()

    def add_table(rows: list[list[str]]):
        flush()
        rows = clean_rows(rows)
        if rows:
            block = add_block("table", rows=rows)
            elements.append(Element("table", rows_to_markdown(rows), section=section,
                                    metadata={"rows": len(rows), "cols": len(rows[0]), "block": block}))

    if path.lower().endswith(".csv"):
        try:
            dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel
        add_table(list(csv.reader(io.StringIO(text), dialect)))
        return ParsedDocument(elements, blocks=blocks)

    lines = text.split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        following = lines[i + 1] if i + 1 < len(lines) else ""
        heading = _HEADING.match(line)
        underlined = bool(line.strip()) and not para and re.match(r"^(=+|-{3,})\s*$", following)
        if heading or underlined:
            flush()
            section = heading.group(2) if heading else line.strip()
            level = len(heading.group(1)) if heading else (1 if following.startswith("=") else 2)
            if title is None and level == 1:
                title = section
                add_block("title", section)
            else:
                add_block("heading", section, level=max(1, level - 1))
            buf.append(section)
            buf.append("")
            i += 2 if underlined else 1
            continue
        if line.strip().startswith("|") and re.match(r"^\s*\|?[\s:|-]+\|[\s:|-]*$", following) and "-" in following:
            end = i
            while end < len(lines) and lines[end].strip().startswith("|"):
                end += 1
            add_table(markdown_rows("\n".join(l.strip() for l in lines[i:end])))
            i = end
            continue
        bullet = _BULLET.match(line)
        if bullet:
            end_para()
            content = _INLINE.sub(r"\2", bullet.group(1).strip())
            add_block("bullet", content)
            buf.append(f"- {content}")
        elif not line.strip():
            end_para()
        else:
            para.append(line.strip())
        i += 1
    flush()
    return ParsedDocument(elements, title=title, blocks=blocks)


def parse_image(path: str, *, enable_ocr: bool = True, ocr_backend: str = "auto") -> ParsedDocument:
    img = ImageOps.exif_transpose(Image.open(path))
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    img.thumbnail((2400, 2400))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    png = buf.getvalue()
    result = ParsedDocument([], num_pages=1)
    if enable_ocr:
        read = ocr_image(png, backend=ocr_backend)
        if read.text.strip():
            result.ocr_words[1] = read.words
            result.elements.append(Element("ocr", read.text, page=1,
                                           metadata={"ocr_confidence": round(read.confidence, 3), "source": "image"}))
    # The image is also a figure, described by the vision model when one is available.
    result.elements.append(Element("figure", "", page=1, image_bytes=png, metadata={
        "width": img.width, "height": img.height, "bbox": [0, 0, 1, 1], "skip_ocr": True}))
    if not result.ocr_words:
        result.warnings.append("No text was recognised in the image")
    return result
