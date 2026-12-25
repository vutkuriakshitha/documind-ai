"""PDF parsing: digital text with headings, tables, embedded and vector figures, and OCR for
scanned pages. Positions are kept so the source viewer can highlight exact passages."""

from __future__ import annotations

import logging
import re
import statistics

import pymupdf as fitz

from .base import Element, ParsedDocument, Progress, clean_rows, no_progress, rows_to_markdown
from .charts import describe_chart, read_chart_values
from .ocr import ocr_image

log = logging.getLogger(__name__)
if hasattr(fitz, "no_recommend_layout"):
    fitz.no_recommend_layout()  # otherwise the first table search prints an advert for an add-on

SCAN_DPI = 200
TEXT_FLAGS = fitz.TEXTFLAGS_TEXT & ~fitz.TEXT_PRESERVE_LIGATURES  # "ﬁ" becomes "fi", so words match
MAX_DRAWINGS = 4000  # pages with more vector paths than this are maps or CAD; skip chart detection


def _overlap(a: fitz.Rect, b: fitz.Rect) -> float:
    """Share of `a` that lies inside `b`."""
    inter = a & b
    return 0.0 if inter.is_empty else inter.get_area() / max(a.get_area(), 1e-6)


def _fraction(rect, page: fitz.Page) -> list[float]:
    r, p = fitz.Rect(rect), page.rect
    return [round(min(max(v, 0.0), 1.0), 5) for v in
            ((r.x0 - p.x0) / p.width, (r.y0 - p.y0) / p.height, (r.x1 - p.x0) / p.width, (r.y1 - p.y0) / p.height)]


def _body_font_size(doc: fitz.Document) -> float:
    sizes: list[float] = []
    for page in doc:
        for block in page.get_text("dict", flags=TEXT_FLAGS)["blocks"]:
            for line in block.get("lines", []):
                for span in line["spans"]:
                    # Weighting by length keeps short labels from skewing the median.
                    sizes.extend([round(span["size"], 1)] * (len(span["text"].strip()) // 8))
        if len(sizes) > 20000:
            break
    return statistics.median(sizes) if sizes else 11.0


def _margin_key(text: str) -> str:
    return re.sub(r"\d+", "#", " ".join(text.split())).lower()


def _running_lines(doc: fitz.Document, total: int) -> set[str]:
    """Headers, footers and page numbers: text in the page margins that repeats across pages."""
    seen: dict[str, int] = {}
    for page in doc.pages(0, min(total, 40)):
        top, bottom = page.rect.height * 0.07, page.rect.height * 0.93
        keys = {_margin_key(line) for x0, y0, x1, y1, text, *_ in page.get_text("blocks", flags=TEXT_FLAGS)
                if y1 < top or y0 > bottom for line in text.split("\n") if line.strip()}
        for key in keys:
            seen[key] = seen.get(key, 0) + 1
    return {key for key, count in seen.items() if count >= 2} | {"#", "page #"}


def _find_tables(page: fitz.Page) -> list[tuple[fitz.Rect, str, dict]]:
    out = []
    try:
        tables = page.find_tables().tables
    except Exception as exc:  # table detection is best-effort
        log.debug("Table detection failed on page %s: %s", page.number + 1, exc)
        return out
    for table in tables:
        rows, boxes = table.extract(), [r.bbox for r in table.rows]
        if table.header.external:
            rows, boxes = [table.header.names] + rows, [table.header.bbox] + boxes
        kept = [(r, b) for r, b in zip(rows, boxes) if any((c or "").strip() for c in r)]
        rows, boxes = [r for r, _ in kept], [b for _, b in kept]
        cells = [c for r in clean_rows(rows) for c in r]
        # Chart gridlines and page frames can look like tables but are mostly empty.
        if len(rows) < 2 or len(rows[0]) < 2 or sum(bool(c) for c in cells) < 0.5 * len(cells):
            continue
        rect = fitz.Rect(table.bbox)
        for b in boxes:
            rect |= fitz.Rect(b)
        out.append((rect, rows_to_markdown(rows), {
            "rows": len(rows), "cols": len(rows[0]), "bbox": _fraction(rect, page),
            "row_boxes": [_fraction(b, page) for b in boxes],
        }))
    return out


def _find_vector_figures(page: fitz.Page, taken: list[fitz.Rect], min_pt: float = 90) -> list[fitz.Rect]:
    """Charts and diagrams drawn with vector paths rather than embedded as images."""
    drawings = page.get_drawings()
    if not 6 <= len(drawings) <= MAX_DRAWINGS:
        return []
    page_area = page.rect.get_area()
    out = []
    for rect in page.cluster_drawings(drawings=drawings):
        rect = fitz.Rect(rect) & page.rect
        inside = [d for d in drawings if fitz.Rect(d["rect"]) in rect]
        if rect.width < min_pt or rect.height < min_pt or rect.get_area() > 0.8 * page_area or len(inside) < 6:
            continue
        if any(_overlap(rect, t) > 0.3 or _overlap(t, rect) > 0.3 for t in taken):
            continue
        # Axis labels sit just outside the drawn paths; pull in short text lines close by.
        full = fitz.Rect(rect)
        near = rect + (-46, -14, 24, 34)
        for block in page.get_text("dict", flags=TEXT_FLAGS)["blocks"]:
            for line in block.get("lines", []):
                r = fitz.Rect(line["bbox"])
                if r in near and len("".join(s["text"] for s in line["spans"]).split()) <= 5:
                    full |= r
        if len(page.get_text("text", clip=full).split()) > 90:
            continue  # a decorated text box, not a figure
        out.append(full & page.rect)
    return out


def parse_pdf(path: str, *, enable_ocr: bool = True, ocr_backend: str = "auto", min_text_chars: int = 40,
              min_image_size: int = 120, max_pages: int = 0, progress: Progress = no_progress) -> ParsedDocument:
    doc = fitz.open(path)
    if doc.needs_pass:
        raise ValueError("This PDF is password protected")
    result = ParsedDocument([], num_pages=doc.page_count, title=((doc.metadata or {}).get("title") or "").strip() or None)
    total = min(doc.page_count, max_pages) if max_pages else doc.page_count
    if total < doc.page_count:
        result.warnings.append(f"Only the first {total} of {doc.page_count} pages were read")
    body_size = _body_font_size(doc)
    running = _running_lines(doc, total)

    section: str | None = None
    for pno in range(1, total + 1):
        page = doc[pno - 1]
        scanned = len(page.get_text("text").strip()) < min_text_chars
        progress("read", pno - 1, total, f"Page {pno} of {total}" + (" (scan, running OCR)" if scanned and enable_ocr else ""))
        if scanned:
            section = _parse_scanned_page(page, pno, section, result, enable_ocr, ocr_backend)
        else:
            section = _parse_digital_page(doc, page, pno, section, result, body_size, running, min_image_size)
    progress("read", total, total, "")
    doc.close()
    return result


def _parse_scanned_page(page, pno, section, result: ParsedDocument, enable_ocr: bool, backend: str) -> str | None:
    if not enable_ocr:
        result.warnings.append(f"Page {pno}: looks scanned but OCR is disabled")
        return section
    pix = page.get_pixmap(dpi=SCAN_DPI, colorspace=fitz.csGRAY)
    read = ocr_image(pix.tobytes("png"), backend=backend)
    if not read.text.strip():
        result.warnings.append(f"Page {pno}: no text found (blank or unreadable scan)")
        return section
    first = read.text.strip().split("\n")[0].strip()
    if len(first) < 80 and len(first.split()) <= 10:
        section = first
    result.ocr_words[pno] = read.words
    result.elements.append(Element("ocr", read.text, page=pno, section=section,
                                   metadata={"ocr_confidence": round(read.confidence, 3), "source": "scanned_page"}))
    return section


def _reading_order(page: fitz.Page, rects: list[fitz.Rect]):
    """Return a sort key for boxes on a page. On two-column pages the left column is read before the
    right one, and anything spanning both columns starts a new band."""
    width, x0 = page.rect.width, page.rect.x0
    left = [r for r in rects if r.x1 <= x0 + width * 0.53]
    right = [r for r in rects if r.x0 >= x0 + width * 0.47]
    tall = [sum(r.height for r in side) for side in (left, right)]
    if min(tall) < 0.15 * sum(r.height for r in rects) or min(len(left), len(right)) < 3:
        return lambda r: (0, 0, r.y0)
    wide = sorted(r.y0 for r in rects if r.width > width * 0.55)

    def key(r: fitz.Rect):
        band = sum(y <= r.y0 + 1 for y in wide)
        column = 0 if r.width > width * 0.55 else 1 if r.x0 < x0 + width * 0.47 else 2
        return (band, column, r.y0)

    return key


def _parse_digital_page(doc, page, pno, section, result: ParsedDocument, body_size: float, running: set[str],
                        min_image_size: int) -> str | None:
    # Each item is (box, kind, payload); sorted afterwards into reading order.
    items: list[tuple[fitz.Rect, str, object]] = []
    taken: list[fitz.Rect] = []  # areas whose text belongs to a table or figure

    for rect, markdown, meta in _find_tables(page):
        taken.append(rect)
        items.append((rect, "table", (markdown, meta)))

    for info in page.get_images(full=True):
        xref = info[0]
        try:
            pix = fitz.Pixmap(doc, xref)
            if pix.width < min_image_size or pix.height < min_image_size:
                continue
            if pix.n - pix.alpha >= 4:  # CMYK -> RGB
                pix = fitz.Pixmap(fitz.csRGB, pix)
            png = pix.tobytes("png")
        except Exception as exc:
            log.debug("Could not extract image %s on page %s: %s", xref, pno, exc)
            continue
        rects = page.get_image_rects(xref)
        meta = {"width": pix.width, "height": pix.height}
        if rects:
            meta["bbox"] = _fraction(rects[0], page)
        below = fitz.Rect(page.rect.x0, page.rect.y1, page.rect.x1, page.rect.y1)
        items.append((rects[0] if rects else below, "figure", (png, "", meta)))

    for rect in _find_vector_figures(page, taken):
        words = [[(x0 - rect.x0) / rect.width, (y0 - rect.y0) / rect.height, (x1 - rect.x0) / rect.width, (y1 - rect.y0) / rect.height, text]
                 for x0, y0, x1, y1, text, *_ in page.get_text("words", clip=rect, flags=TEXT_FLAGS)]
        labels = " ".join(w[4] for w in words)
        points = read_chart_values(words)
        parts = [describe_chart(points), f"Text found in figure: {labels}" if labels else ""]
        pix = page.get_pixmap(clip=rect, dpi=160)
        taken.append(rect)
        items.append((rect, "figure", (pix.tobytes("png"), "\n".join(p for p in parts if p),
                                          {"width": pix.width, "height": pix.height, "bbox": _fraction(rect, page), "points": points, "skip_ocr": True})))

    for block in page.get_text("dict", sort=True, flags=TEXT_FLAGS)["blocks"]:
        for line in block.get("lines", []):
            text = "".join(s["text"] for s in line["spans"]).strip()
            rect = fitz.Rect(line["bbox"])
            if not text or any(_overlap(rect, t) > 0.5 for t in taken):
                continue
            in_margin = rect.y1 < page.rect.height * 0.07 or rect.y0 > page.rect.height * 0.93
            if in_margin and _margin_key(text) in running:
                continue
            size = max(s["size"] for s in line["spans"])
            bold = all("bold" in s["font"].lower() or s["flags"] & 16 for s in line["spans"] if s["text"].strip())
            heading = ((size >= body_size * 1.2 or (bold and size >= body_size)) and re.search(r"[A-Za-z]", text)
                       and len(text) < 120 and len(text.split()) <= 14 and not text.endswith((".", ",", ";")))
            items.append((rect, "heading" if heading else "line", text))
        x0, _, x1, bottom = block["bbox"]
        items.append((fitz.Rect(x0, bottom, x1, bottom), "break", None))

    order = {"heading": 0, "line": 1, "table": 1, "figure": 1, "break": 2}
    position = _reading_order(page, [r for r, kind, _ in items if kind != "break"])
    items.sort(key=lambda t: (*position(t[0]), order[t[1]]))
    buf: list[str] = []

    def flush():
        text = re.sub(r"\n{3,}", "\n\n", "\n".join(buf)).strip()
        if text:
            result.elements.append(Element("text", text, page=pno, section=section))
        buf.clear()

    for _, kind, payload in items:
        if kind == "heading":
            flush()
            section = payload
            buf.extend([payload, ""])
        elif kind == "line":
            buf.append(payload)
        elif kind == "break":
            if buf and buf[-1] != "":
                buf.append("")
        elif kind == "table":
            flush()
            result.elements.append(Element("table", payload[0], page=pno, section=section, metadata=payload[1]))
        else:
            flush()
            png, text, meta = payload
            result.elements.append(Element("figure", text, page=pno, section=section, image_bytes=png, metadata=meta))
    flush()
    return section
