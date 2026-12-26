"""Optical character recognition with word positions.

Tesseract is used when it is installed (it runs as a short-lived process, so its memory is
returned after every page). Otherwise RapidOCR, a pip-only ONNX engine, is used.
"""

from __future__ import annotations

import csv
import io
import logging
import os
import shutil
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image

log = logging.getLogger(__name__)

MIN_WIDTH = 1000  # accuracy drops sharply on smaller images, so they are enlarged
MAX_SIDE = 2400
BAND_HEIGHT = 640  # RapidOCR reads tall pages in bands, which bounds its memory use

_engine = None
_lock = threading.Lock()


class OcrUnavailable(RuntimeError):
    pass


@dataclass
class OcrResult:
    text: str = ""
    confidence: float = 0.0
    # [x0, y0, x1, y1, text] with coordinates as fractions of the image size
    words: list[list] = field(default_factory=list)


def _prepare(img: Image.Image) -> Image.Image:
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        backdrop = Image.new("RGBA", img.size, "white")
        img = Image.alpha_composite(backdrop, img)
    img = img.convert("RGB")
    scale = 1.0
    if img.width < MIN_WIDTH:
        scale = MIN_WIDTH / img.width
    scale = min(scale, MAX_SIDE / max(img.size))
    if abs(scale - 1.0) > 0.01:
        img = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))), Image.LANCZOS)
    return img


def backend_name(preferred: str = "auto") -> str:
    if preferred in ("auto", "tesseract") and shutil.which("tesseract"):
        return "tesseract"
    if preferred == "tesseract":
        raise OcrUnavailable("Tesseract is not installed")
    return "rapidocr"


def ocr_image(image: Image.Image | Path, *, backend: str = "auto", sparse: bool = False, min_confidence: float = 0.4) -> OcrResult:
    """Read the text in an image. `sparse` suits charts and labels with scattered text."""
    img = _prepare(image if isinstance(image, Image.Image) else Image.open(image))
    if backend_name(backend) == "tesseract":
        return _tesseract(img, sparse, min_confidence)
    return _rapidocr(img, min_confidence)


# ------------------------------------------------------------------ Tesseract
def _tesseract(img: Image.Image, sparse: bool, min_confidence: float) -> OcrResult:
    buf = io.BytesIO()
    img.convert("L").save(buf, format="PNG", compress_level=1)
    cmd = ["tesseract", "stdin", "stdout", "--oem", "1", "--psm", "11" if sparse else "3", "-l", "eng", "tsv"]
    env = dict(os.environ, OMP_THREAD_LIMIT="1")
    proc = subprocess.run(cmd, input=buf.getvalue(), capture_output=True, env=env, timeout=300)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.decode(errors="replace").strip()[-300:] or "Tesseract failed")

    w, h = img.size
    lines: dict[tuple, list] = {}
    scores = []
    reader = csv.DictReader(io.StringIO(proc.stdout.decode("utf-8", errors="replace")), delimiter="\t", quoting=csv.QUOTE_NONE)
    for row in reader:
        text = (row.get("text") or "").strip()
        conf = float(row["conf"]) / 100 if row.get("conf") else -1
        if row["level"] != "5" or not text or conf < min_confidence:
            continue
        x, y, ww, hh = (int(row[k]) for k in ("left", "top", "width", "height"))
        if hh > h * 0.4:  # rules and picture edges are sometimes read as giant letters
            continue
        key = (int(row["block_num"]), int(row["par_num"]), int(row["line_num"]))
        lines.setdefault(key, []).append([x / w, y / h, (x + ww) / w, (y + hh) / h, text])
        scores.append(conf)
    if not lines:
        return OcrResult()
    words = [word for line in lines.values() for word in line]
    return OcrResult(_as_text(list(lines.values()), [key[:2] for key in lines]), float(np.mean(scores)), _rounded(words))


def _as_text(lines: list[list[list]], paragraphs: list | None = None) -> str:
    """Join lines of words, with a blank line where one paragraph ends and another starts."""
    right_edge = max(line[-1][2] for line in lines)
    out: list[str] = []
    for i, line in enumerate(lines):
        if i:
            new_paragraph = paragraphs is not None and paragraphs[i] != paragraphs[i - 1]
            # A line that stops well short of the margin was not wrapped.
            stopped_short = lines[i - 1][-1][2] < right_edge - 0.12
            # A line starting in lower case continues the sentence above it, whatever the spacing.
            if (new_paragraph or stopped_short) and not line[0][4][:1].islower():
                out.append("")
        out.append(" ".join(word[4] for word in line))
    return "\n".join(out)


# ------------------------------------------------------------------ RapidOCR
def _rapid_engine():
    global _engine
    if _engine is None:
        try:
            from rapidocr_onnxruntime import RapidOCR
        except ImportError as exc:
            raise OcrUnavailable("No OCR engine found. Install Tesseract or `pip install rapidocr-onnxruntime`.") from exc
        _engine = RapidOCR(rec_batch_num=1)
    return _engine


def _bands(gray: np.ndarray) -> list[tuple[int, int]]:
    """Split a tall page into bands, cutting where a row has the least ink."""
    height = gray.shape[0]
    if height <= BAND_HEIGHT * 1.5:
        return [(0, height)]
    ink = (gray < 160).sum(axis=1)
    cuts, start = [], 0
    while height - start > BAND_HEIGHT * 1.5:
        lo, hi = start + BAND_HEIGHT * 3 // 4, start + BAND_HEIGHT * 5 // 4
        window = ink[lo:hi]
        quiet = np.flatnonzero(window == window.min())
        end = lo + int(quiet[np.argmin(np.abs(quiet - BAND_HEIGHT // 4))])
        cuts.append((start, end))
        start = end
    return cuts + [(start, height)]


def _rapidocr(img: Image.Image, min_confidence: float) -> OcrResult:
    pixels = np.asarray(img)
    h, w = pixels.shape[:2]
    items = []
    with _lock:
        engine = _rapid_engine()
        for y0, y1 in _bands(np.asarray(img.convert("L"))):
            result, _ = engine(pixels[y0:y1])
            for box, text, score in result or []:
                if float(score) >= min_confidence and text.strip():
                    xs, ys = [p[0] for p in box], [p[1] + y0 for p in box]
                    items.append((min(ys), max(ys), min(xs), max(xs), text.strip(), float(score)))
    if not items:
        return OcrResult()

    # Boxes whose vertical centres are close belong to the same line.
    items.sort(key=lambda t: (t[0] + t[1]) / 2)
    lines: list[list[tuple]] = []
    for item in items:
        centre, height = (item[0] + item[1]) / 2, item[1] - item[0]
        if lines:
            last_centre = sum((x[0] + x[1]) / 2 for x in lines[-1]) / len(lines[-1])
            if abs(centre - last_centre) < max(height, 1) * 0.6:
                lines[-1].append(item)
                continue
        lines.append([item])

    word_lines = []
    for line in lines:
        line.sort(key=lambda t: t[2])
        words = []
        for top, bottom, left, right, text, _ in line:
            # The engine reports whole lines; spread the words along the box by length.
            tokens = text.split()
            per_char = (right - left) / max(len(text), 1)
            x = left
            for token in tokens:
                end = x + per_char * len(token)
                words.append([x / w, top / h, min(end, right) / w, bottom / h, token])
                x = end + per_char
        word_lines.append(words)
    return OcrResult(_as_text(word_lines), float(np.mean([t[5] for t in items])), _rounded([w for line in word_lines for w in line]))


def _rounded(words: list[list]) -> list[list]:
    return [[round(min(max(v, 0.0), 1.0), 5) for v in w[:4]] + [w[4]] for w in words]
