"""Pictures found in documents.

A photo that takes 200 KB in a PDF can take 10 MB once it is unpacked, and a long document can hold
hundreds of them. So every picture is made smaller, compressed again, and kept in a temporary file
until it is needed. This keeps the memory for a document of any length about the same.
"""

from __future__ import annotations

import io
import logging
import tempfile
from pathlib import Path

from PIL import Image, ImageOps

log = logging.getLogger(__name__)

MAX_SIDE = 2000  # pixels; enough to read small labels in a chart
MAX_PIXELS = 40_000_000  # larger pictures would need too much memory to unpack
JPEG_QUALITY = 85


class TooLarge(ValueError):
    pass


class Pictures:
    """The pictures of one document, in a temporary folder that is removed on `close`."""

    def __init__(self) -> None:
        self._folder: tempfile.TemporaryDirectory | None = None
        self._count = 0

    def add(self, data: bytes) -> Path:
        if self._folder is None:
            self._folder = tempfile.TemporaryDirectory(prefix="documind-", ignore_cleanup_errors=True)
        self._count += 1
        path = Path(self._folder.name) / f"{self._count}{'.jpg' if data[:2] == JPEG_START else '.png'}"
        path.write_bytes(data)
        return path

    def close(self) -> None:
        if self._folder is not None:
            self._folder.cleanup()
            self._folder = None


JPEG_START = b"\xff\xd8"


def open_picture(source: str | Path | io.BytesIO, max_side: int = MAX_SIDE) -> Image.Image:
    """Open an image file at a reasonable size, the right way up, in color or gray."""
    img = Image.open(source)
    img.draft(None, (max_side, max_side))  # a JPEG can be unpacked at a smaller size straight away
    if img.width * img.height > MAX_PIXELS:
        raise TooLarge(f"This picture is too large. The limit is {MAX_PIXELS // 1_000_000} megapixels.")
    img = ImageOps.exif_transpose(img)
    if img.mode not in ("RGB", "L", "RGBA"):
        img = img.convert("RGB")
    img.thumbnail((max_side, max_side))
    return img


def compress(img: Image.Image) -> bytes:
    """Drawings and screenshots as PNG, which keeps their edges sharp. Photos as JPEG, which is many times smaller."""
    if img.mode == "RGBA" or _is_drawing(img):
        return _encode(img, "PNG")
    return _encode(img, "JPEG", quality=JPEG_QUALITY)


def from_file(data: bytes, min_size: int = 0) -> tuple[bytes, int, int] | None:
    """An embedded image file as (data, width, height), or None if it is only an icon."""
    with Image.open(io.BytesIO(data)) as img:
        if min(img.size) < min_size:
            return None
    img = open_picture(io.BytesIO(data))
    return compress(img), img.width, img.height


def _is_drawing(img: Image.Image) -> bool:
    """Drawings have few colors, or large areas of exactly one color. Photos have neither."""
    small = img.resize((min(img.width, 200), min(img.height, 200)), Image.NEAREST)
    counts = sorted((n for n, _ in small.getcolors(40_000) or []), reverse=True)
    return sum(counts[:8]) > 0.5 * small.width * small.height


def _encode(img: Image.Image, kind: str, **options) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format=kind, **options)
    return buf.getvalue()
