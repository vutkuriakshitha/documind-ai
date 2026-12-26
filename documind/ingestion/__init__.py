"""Document parsers. `parse_document` picks the right parser by file extension."""

from __future__ import annotations

from pathlib import Path

from .base import Element, ParsedDocument, Progress, no_progress

SUPPORTED_EXTENSIONS = {
    ".pdf": "pdf",
    ".docx": "docx",
    ".pptx": "pptx",
    ".txt": "text",
    ".md": "text",
    ".markdown": "text",
    ".csv": "text",
    ".png": "image",
    ".jpg": "image",
    ".jpeg": "image",
    ".tif": "image",
    ".tiff": "image",
    ".bmp": "image",
    ".webp": "image",
}


class UnsupportedFileType(ValueError):
    pass


def file_kind(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise UnsupportedFileType(
            f"Unsupported file type '{ext or filename}'. Supported: {', '.join(sorted(SUPPORTED_EXTENSIONS))}"
        )
    return SUPPORTED_EXTENSIONS[ext]


def parse_document(path: str | Path, *, enable_ocr: bool = True, ocr_backend: str = "auto", min_text_chars: int = 40,
                   min_image_size: int = 120, max_pages: int = 0, max_scans: int = 0,
                   progress: Progress = no_progress) -> ParsedDocument:
    path = str(path)
    kind = file_kind(path)
    if kind == "pdf":
        from .pdf import parse_pdf

        return parse_pdf(path, enable_ocr=enable_ocr, ocr_backend=ocr_backend, min_text_chars=min_text_chars,
                         min_image_size=min_image_size, max_pages=max_pages, max_scans=max_scans, progress=progress)
    progress("read", 0, 1, "Running OCR" if kind == "image" and enable_ocr else "")
    if kind == "docx":
        from .office import parse_docx

        parsed = parse_docx(path, min_image_size=min_image_size)
    elif kind == "pptx":
        from .office import parse_pptx

        parsed = parse_pptx(path, min_image_size=min_image_size)
    elif kind == "image":
        from .simple import parse_image

        parsed = parse_image(path, enable_ocr=enable_ocr, ocr_backend=ocr_backend)
    else:
        from .simple import parse_text

        parsed = parse_text(path)
    progress("read", 1, 1, "")
    return parsed


__all__ = ["Element", "ParsedDocument", "SUPPORTED_EXTENSIONS", "UnsupportedFileType", "file_kind", "parse_document"]
