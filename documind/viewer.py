"""Source viewer: page images, and finding where a cited passage sits on its page.

PDF pages and images are shown as pictures with highlight boxes. DOCX, PPTX and text files have no
fixed page image, so they are shown as a flowing layout and the highlight is a range in a block.
"""

from __future__ import annotations

import io
import json
import re
import threading
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

import numpy as np
import pymupdf as fitz
from PIL import Image, ImageOps

from .chunking import split_sentences
from .ingestion.base import markdown_rows
from .ingestion.pdf import TEXT_FLAGS
from .retrieval import tokenize
from .store import ChunkRecord

PAGE_WIDTH = 1240  # pixels; sharp on high-density screens at the viewer's size
Box = list[float]  # x0, y0, x1, y1 as fractions of the page

_render_lock = threading.Lock()  # one page at a time keeps memory use predictable
_WORD = re.compile(r"[^\w%$€£.<>+-]+")


class PageNotFound(LookupError):
    pass


# ------------------------------------------------------------------ layouts
def save_layout(path: Path, ocr_words: dict[int, list[list]], blocks: list[dict]) -> None:
    path.write_text(json.dumps({"words": ocr_words, "blocks": blocks}, ensure_ascii=False, default=str), encoding="utf-8")


@lru_cache(maxsize=32)
def _read_layout(path: str, modified: float) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_layout(path: Path) -> dict:
    if not path.exists():
        return {"words": {}, "blocks": []}
    return _read_layout(str(path), path.stat().st_mtime)


# ------------------------------------------------------------------ page images
def render_page(source: Path, kind: str, page: int, cache_dir: Path) -> Path:
    """Return the path of a WebP image of a PDF page or an uploaded picture, rendering it once."""
    out = cache_dir / f"{page}.webp"
    if out.exists():
        return out
    with _render_lock:
        if kind == "pdf":
            with fitz.open(source) as doc:
                if not 1 <= page <= doc.page_count:
                    raise PageNotFound(page)
                p = doc[page - 1]
                zoom = PAGE_WIDTH / p.rect.width
                zoom = min(zoom, 2200 / p.rect.height)
                pix = p.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
                img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        elif kind == "image" and page == 1:
            img = ImageOps.exif_transpose(Image.open(source)).convert("RGB")
            img.thumbnail((PAGE_WIDTH * 1.3, 2200))
        else:
            raise PageNotFound(page)
        buf = io.BytesIO()
        img.save(buf, format="WEBP", quality=86, method=3)
        cache_dir.mkdir(parents=True, exist_ok=True)
        out.write_bytes(buf.getvalue())
    return out


@lru_cache(maxsize=256)
def page_sizes(source: str, kind: str) -> list[tuple[float, float]]:
    """Width and height of every page, for laying out the viewer before images load."""
    if kind == "pdf":
        with fitz.open(source) as doc:
            return [(round(p.rect.width, 1), round(p.rect.height, 1)) for p in doc]
    if kind == "image":
        with Image.open(source) as img:
            size = ImageOps.exif_transpose(img).size
        return [(float(size[0]), float(size[1]))]
    return []


@lru_cache(maxsize=64)
def _pdf_words(source: str, page: int) -> list[list]:
    with fitz.open(source) as doc:
        p = doc[page - 1]
        w, h = p.rect.width, p.rect.height
        return [[x0 / w, y0 / h, x1 / w, y1 / h, text] for x0, y0, x1, y1, text, *_ in p.get_text("words", flags=TEXT_FLAGS)]


# ------------------------------------------------------------------ matching text to words
def _norm(token: str) -> str:
    return _WORD.sub("", token.lower()).strip(".-")


def _norm_tokens(text: str) -> list[str]:
    return [t for t in (_norm(x) for x in text.split()) if t]


def align(words: list[str], text: str, start_near: int = 0) -> list[int]:
    """Indexes of `words` (normalised page words) that spell out `text`, or [] when it isn't there.

    Tolerates a few missing or extra words, which happens around hyphenation and OCR noise."""
    target = _norm_tokens(text)
    if not target or not words:
        return []
    heads = set(target[:3])
    best, best_score = [], 0.0
    for start in sorted((i for i, w in enumerate(words) if w in heads), key=lambda i: (i < start_near, i)):
        i, t, hits, misses = start, target.index(words[start]), [], 0
        misses = t
        while t < len(target) and i < len(words):
            if words[i] == target[t]:
                hits.append(i)
                i, t = i + 1, t + 1
                continue
            step = next(((di, dt) for di, dt in ((1, 0), (0, 1), (1, 1), (2, 0), (0, 2), (2, 1), (1, 2))
                         if i + di < len(words) and t + dt < len(target) and words[i + di] == target[t + dt]), None)
            if step is None:
                break
            i, t, misses = i + step[0], t + step[1], misses + max(step)
        score = len(hits) / len(target)
        if score > best_score:
            best, best_score = hits, score
            if score == 1.0:
                break
    return best if best_score >= 0.6 else []


def _line_boxes(words: list[list], indexes: list[int]) -> list[Box]:
    """One box per text line covering the given words."""
    lines: list[Box] = []
    for i in indexes:
        x0, y0, x1, y1 = words[i][:4]
        if lines:
            last = lines[-1]
            centre, height = (y0 + y1) / 2, last[3] - last[1]
            if last[1] <= centre <= last[3] and x0 >= last[0] - 0.01 and x0 - last[2] < max(height * 3, 0.04):
                lines[-1] = [last[0], min(last[1], y0), max(last[2], x1), max(last[3], y1)]
                continue
        lines.append([x0, y0, x1, y1])
    return [[round(v, 5) for v in b] for b in lines]


def _merge_paragraphs(lines: list[Box]) -> list[Box]:
    """Join line boxes that sit directly under each other into paragraph boxes."""
    out: list[Box] = []
    for b in sorted(lines, key=lambda b: (b[1], b[0])):
        for o in out:
            gap, height = b[1] - o[3], b[3] - b[1]
            if gap < height * 1.9 and min(b[2], o[2]) - max(b[0], o[0]) > 0:
                o[:] = [min(o[0], b[0]), min(o[1], b[1]), max(o[2], b[2]), max(o[3], b[3])]
                break
        else:
            out.append(list(b))
    return out


# ------------------------------------------------------------------ choosing the exact evidence
def best_match(candidates: list[str], claim: str, embed: Callable[[list[str]], np.ndarray] | None = None) -> int:
    """Index of the candidate sentence or row that best supports a claim. Numbers weigh most,
    because they are what a reader wants to check."""
    wanted = set(tokenize(claim))
    if not wanted or not candidates:
        return 0

    def weight(terms) -> float:
        return sum(3.0 if any(ch.isdigit() for ch in t) else 1.0 for t in terms)

    scores = np.array([weight(wanted & set(tokenize(c))) / weight(wanted) for c in candidates])
    if embed is not None and scores.max() < 0.95:
        vectors = embed(candidates + [claim])
        scores = scores + 0.6 * (vectors[:-1] @ vectors[-1])
    return int(np.argmax(scores))


def _table_evidence(chunk: ChunkRecord, claim: str, embed) -> tuple[int, str]:
    """Row index within the whole table (0 = header) and the row's text."""
    rows = markdown_rows(chunk.text)
    if len(rows) < 2:
        return 0, ""
    best = best_match([" ".join(r) for r in rows[1:]], claim, embed)
    return chunk.metadata.get("row_start", 0) + best + 1, " · ".join(c for c in rows[best + 1] if c)


def _chart_evidence(chunk: ChunkRecord, claim: str) -> int | None:
    """Index of the chart column a claim is about."""
    points = chunk.metadata.get("points") or []
    wanted = set(tokenize(claim))
    scores = [len(wanted & set(tokenize(f"{label} {value}"))) / max(len(set(tokenize(f"{label} {value}"))), 1) for label, value, _ in points]
    return int(np.argmax(scores)) if scores and max(scores) >= 0.5 else None


def locate(chunk: ChunkRecord, kind: str, source: Path, layout: dict, claim: str = "", embed=None) -> dict:
    """Find a chunk on its page. Returns the passage area and the exact evidence inside it."""
    if chunk.type == "table":
        row, quote = _table_evidence(chunk, claim, embed)
    else:
        sentences = [s for s in split_sentences(chunk.text) if s.strip() != (chunk.section or "").strip()] or [chunk.text]
        row, quote = 0, sentences[best_match(sentences, claim, embed)] if claim else sentences[0]
    if layout["blocks"]:
        return _locate_in_flow(chunk, layout["blocks"], quote, row, claim)

    result = {"view": "page", "page": chunk.page or 1, "quote": " ".join(quote.split()), "passage": [], "exact": []}
    meta = chunk.metadata
    if chunk.type in ("table", "figure"):
        if meta.get("bbox"):
            result["passage"] = [meta["bbox"]]
            boxes = meta.get("row_boxes") or []
            result["exact"] = [boxes[row]] if chunk.type == "table" and row < len(boxes) else [meta["bbox"]]
        if chunk.type == "figure":
            result["quote"] = ""
            point = _chart_evidence(chunk, claim)
            if point is not None and meta.get("bbox"):
                label, value, (x0, y0, x1, y1) = meta["points"][point]
                fx, fy, fw, fh = meta["bbox"][0], meta["bbox"][1], meta["bbox"][2] - meta["bbox"][0], meta["bbox"][3] - meta["bbox"][1]
                result["exact"] = [[round(v, 5) for v in (fx + x0 * fw, fy + y0 * fh, fx + x1 * fw, fy + y1 * fh)]]
                result["quote"] = f"{label}: {value}"
        return result

    words = layout["words"].get(str(result["page"])) or (_pdf_words(str(source), result["page"]) if kind == "pdf" else [])
    norm = [_norm(w[4]) for w in words]
    lines, near = [], 0
    for sentence in split_sentences(chunk.text):
        found = align(norm, sentence, near)
        if found:
            near = found[-1]
            lines.extend(_line_boxes(words, found))
    result["passage"] = _merge_paragraphs(lines)
    result["exact"] = _line_boxes(words, align(norm, quote)) or result["passage"][:1]
    return result


def _locate_in_flow(chunk: ChunkRecord, blocks: list[dict], quote: str, row: int, claim: str) -> dict:
    result = {"view": "flow", "page": chunk.page, "quote": " ".join(quote.split()), "passage": [], "exact": None}
    if "block" in chunk.metadata:
        block = chunk.metadata["block"]
        result.update(passage=[block], exact={"block": block, "row": row} if chunk.type == "table" else {"block": block})
        if chunk.type == "figure":
            result["quote"] = ""
            point = _chart_evidence(chunk, claim)
            if point is not None:
                label, value, box = chunk.metadata["points"][point]
                result["quote"] = f"{label}: {value}"
                result["exact"].update({"box": box} if box else {"row": point})
        return result
    on_page = [b for b in blocks if b.get("page") == chunk.page and b.get("text")]
    passage_text = " ".join(_norm_tokens(chunk.text))

    def in_passage(block: dict) -> bool:
        if len(block["text"].split()) <= 3:  # short text repeats across a document; trust only the section heading
            return block["text"] == chunk.section
        return any(" ".join(_norm_tokens(s)) in passage_text for s in [block["text"], *split_sentences(block["text"])] if len(s.split()) > 3)

    result["passage"] = [b["id"] for b in on_page if in_passage(b)]
    wanted = " ".join(re.sub(r"^\s*(?:-|Speaker notes:)\s*", "", quote).split())
    inside = [b for b in on_page if b["id"] in result["passage"]] or on_page
    for block in inside + on_page:
        at = " ".join(block["text"].split()).find(wanted) if wanted else -1
        if at >= 0:
            result["exact"] = {"block": block["id"], "start": at, "end": at + len(wanted)}
            break
    if result["exact"] is None and inside:
        best = best_match([b["text"] for b in inside], quote)
        result["exact"] = {"block": inside[best]["id"], "start": 0, "end": len(inside[best]["text"])}
    return result
