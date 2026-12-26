"""DOCX and PPTX parsing, keeping paragraphs, headings, tables, images and speaker notes in order.

These formats have no fixed page image, so each parser also returns `blocks`: a light layout the
source viewer renders as a page or slide.
"""

from __future__ import annotations

import logging
from pathlib import Path

from . import pictures
from .base import Element, ParsedDocument, clean_rows, rows_to_markdown

log = logging.getLogger(__name__)


class _Builder:
    """Collects elements (for retrieval) and blocks (for display) side by side."""

    def __init__(self, min_image_size: int) -> None:
        self.elements: list[Element] = []
        self.blocks: list[dict] = []
        self.pictures, self.min_image_size = pictures.Pictures(), min_image_size

    def picture(self, blob: bytes) -> Path | None:
        """Keep an image if it is large enough to be a real figure."""
        try:
            found = pictures.from_file(blob, self.min_image_size)
        except Exception as exc:  # formats such as EMF and WMF can't be read
            log.debug("Could not read a picture: %s", exc)
            return None
        return self.pictures.add(found[0]) if found else None

    def block(self, kind: str, text: str = "", page: int | None = None, **extra) -> int:
        self.blocks.append({"id": len(self.blocks), "kind": kind, "text": text, "page": page, **extra})
        return len(self.blocks) - 1

    def table(self, rows: list[list[str]], page: int | None, section: str | None) -> None:
        markdown = rows_to_markdown(rows)
        if markdown:
            rows = clean_rows(rows)
            block = self.block("table", page=page, rows=rows)
            self.elements.append(Element("table", markdown, page=page, section=section,
                                         metadata={"rows": len(rows), "cols": len(rows[0]), "block": block}))

    def figure(self, image: Path | None, text: str, page: int | None, section: str | None, chart: dict | None = None) -> None:
        metadata: dict = {"block": self.block("figure", page=page, chart=chart)}
        if chart and len(chart["series"]) == 1:
            metadata["points"] = [[c, f"{v:g}", None] for c, v in zip(chart["categories"], chart["series"][0]["values"]) if v is not None]
        self.elements.append(Element("figure", text, page=page, section=section, image=image, metadata=metadata))


def parse_docx(path: str, *, min_image_size: int = 120) -> ParsedDocument:
    import docx
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = docx.Document(path)
    out = _Builder(min_image_size)
    section: str | None = None
    buf: list[str] = []
    title = document.core_properties.title or None

    def flush():
        text = "\n".join(buf).strip()
        if text:
            out.elements.append(Element("text", text, section=section))
        buf.clear()

    for child in document.element.body.iterchildren():
        if child.tag == qn("w:p"):
            para = Paragraph(child, document)
            text = para.text.strip()
            style = ((para.style.name if para.style is not None else "") or "").lower()
            for blip in child.iter(qn("a:blip")):
                rid = blip.get(qn("r:embed"))
                part = document.part.related_parts.get(rid) if rid else None
                if part is not None and getattr(part, "content_type", "").startswith("image/"):
                    image = out.picture(part.blob)
                    if image:
                        flush()
                        out.figure(image, "", None, section)
            if not text:
                continue
            if style.startswith(("heading", "title")):
                flush()
                section = text
                if style.startswith("title"):
                    title = title or text
                    out.block("title", text)
                else:
                    out.block("heading", text, level=int(style[-1]) if style[-1].isdigit() else 1)
                text += "\n"
            elif style.startswith("list"):
                out.block("bullet", text)
                text = f"- {text}"
            else:
                out.block("para", text)
                text += "\n"
            buf.append(text)
        elif child.tag == qn("w:tbl"):
            flush()
            rows = []
            for row in Table(child, document).rows:
                cells, seen = [], set()
                for cell in row.cells:  # merged cells repeat; keep each once
                    if id(cell._tc) not in seen:
                        seen.add(id(cell._tc))
                        cells.append(cell.text)
                rows.append(cells)
            out.table(rows, None, section)
    flush()
    return ParsedDocument(out.elements, title=title, blocks=out.blocks, pictures=out.pictures)


def _chart_data(chart) -> tuple[str, dict]:
    title = chart.chart_title.text_frame.text if chart.has_title and chart.chart_title.has_text_frame else ""
    lines, data = [f"Chart: {title or 'untitled'}"], {"title": title, "categories": [], "series": []}
    try:
        data["categories"] = [str(c) for c in chart.plots[0].categories]
        for series in chart.plots[0].series:
            values = [v for v in series.values]
            data["series"].append({"name": series.name, "values": values})
            pairs = ", ".join(f"{c}: {v:g}" for c, v in zip(data["categories"], values) if v is not None)
            lines.append(f"Series '{series.name}': {pairs}")
    except Exception as exc:
        log.debug("Could not read chart data: %s", exc)
    return "\n".join(lines), data


def parse_pptx(path: str, *, min_image_size: int = 120) -> ParsedDocument:
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    prs = Presentation(path)
    out = _Builder(min_image_size)

    for sno, slide in enumerate(prs.slides, start=1):
        title_shape = slide.shapes.title
        slide_title = title_shape.text_frame.text.strip() if title_shape is not None and title_shape.has_text_frame else ""
        section = slide_title or f"Slide {sno}"
        texts: list[str] = []
        first_element = len(out.elements)

        def walk(shapes):
            for shape in shapes:
                if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
                    walk(shape.shapes)
                elif getattr(shape, "has_table", False) and shape.has_table:
                    out.table([[cell.text for cell in row.cells] for row in shape.table.rows], sno, section)
                elif shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
                    try:
                        image = out.picture(shape.image.blob)
                    except Exception:
                        image = None  # linked, not embedded
                    if image:
                        out.figure(image, "", sno, section)
                elif getattr(shape, "has_chart", False) and shape.has_chart:
                    text, data = _chart_data(shape.chart)
                    out.figure(None, text, sno, section, chart=data)
                elif shape.has_text_frame:
                    is_title = title_shape is not None and shape.shape_id == title_shape.shape_id
                    is_body = shape.is_placeholder and any(k in str(shape.placeholder_format.type) for k in ("BODY", "OBJECT"))
                    for para in shape.text_frame.paragraphs:
                        t = "".join(r.text for r in para.runs).strip()
                        if not t:
                            continue
                        kind = "title" if is_title else "bullet" if is_body or para.level else "para"
                        out.block(kind, t, sno, level=para.level)
                        texts.append(("  " * para.level + "- " + t) if para.level else t)

        walk(slide.shapes)
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                out.block("notes", notes, sno)
                texts.append(f"Speaker notes: {notes}")
        if texts:  # slide text comes before the slide's tables and figures
            out.elements.insert(first_element, Element("text", "\n\n".join(texts), page=sno, section=section))
    return ParsedDocument(out.elements, num_pages=len(prs.slides), title=prs.core_properties.title or None,
                          blocks=out.blocks, pictures=out.pictures)
