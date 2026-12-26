import io

import numpy as np
import pymupdf
import pytest
from PIL import Image

from documind.ingestion import UnsupportedFileType, file_kind, parse_document
from documind.ingestion.pictures import MAX_SIDE, compress, from_file
from documind.viewer import PageNotFound, page_sizes, render_page


def types(parsed):
    return [e.type for e in parsed.elements]


def test_pdf_text_tables_figures_and_scanned_page(samples_dir):
    parsed = parse_document(samples_dir / "clinical_trial_report.pdf")
    assert parsed.num_pages == 3
    assert parsed.title == "GLUCORA-2 Clinical Trial Report"
    t = types(parsed)
    assert {"text", "table", "figure", "ocr"} <= set(t)
    table = next(e for e in parsed.elements if e.type == "table")
    assert "HbA1c change (%)" in table.text and "-1.6" in table.text
    assert table.section == "3. Results"
    figure = next(e for e in parsed.elements if e.type == "figure")
    assert figure.image.stat().st_size > 1000 and figure.page == 2
    ocr = next(e for e in parsed.elements if e.type == "ocr")
    assert ocr.page == 3 and "Nausea" in ocr.text and "12%" in ocr.text
    # Reading order: the table comes after the sentence introducing it.
    intro = next(i for i, e in enumerate(parsed.elements) if "Table 1 summarises" in e.text)
    assert intro < t.index("table")


def photo(seed: int, size=(1800, 1200)) -> bytes:
    """Something like a phone photo: smooth colors with grain."""
    rng = np.random.default_rng(seed)
    smooth = Image.fromarray(rng.integers(0, 255, (12, 18, 3), dtype=np.uint8)).resize(size, Image.BICUBIC)
    grain = rng.integers(-6, 6, (size[1], size[0], 1), dtype=np.int16)
    buf = io.BytesIO()
    Image.fromarray(np.clip(np.asarray(smooth) + grain, 0, 255).astype(np.uint8)).save(buf, "JPEG", quality=80)
    return buf.getvalue()


def make_pdf(path, pages) -> str:
    """Each page is (text, picture)."""
    with pymupdf.open() as doc:
        for text, picture in pages:
            page = doc.new_page()
            if picture:
                page.insert_image(page.rect if not text else pymupdf.Rect(60, 60, 540, 380), stream=picture)
            if text:
                page.insert_textbox(pymupdf.Rect(60, 400, 540, 780), text)
        doc.save(path)
    return str(path)


def test_pictures_in_a_long_pdf_stay_small_and_out_of_memory(tmp_path):
    text = "The site was visited in spring and the state of every wall was written down."
    logo = photo(99, (300, 300))
    path = make_pdf(tmp_path / "photos.pdf", [(text, photo(n)) for n in range(6)] + [(text, logo)] * 3)
    parsed = parse_document(path, enable_ocr=False)
    figures = [e for e in parsed.elements if e.type == "figure"]
    assert [f.page for f in figures] == [1, 2, 3, 4, 5, 6, 7]  # the logo counts once
    assert all(f.image.suffix == ".jpg" and f.image.stat().st_size < 900_000 for f in figures)
    folder = figures[0].image.parent
    parsed.pictures.close()
    assert not folder.exists()


def test_photos_become_jpeg_and_drawings_stay_png():
    assert from_file(photo(1), min_size=5000) is None
    data, width, height = from_file(photo(1, (3000, 1500)))
    assert data[:2] == b"\xff\xd8" and (width, height) == (MAX_SIDE, MAX_SIDE // 2)
    drawing = Image.new("RGB", (900, 600), "white")
    drawing.paste("navy", (100, 100, 400, 500))
    assert compress(drawing)[1:4] == b"PNG"


def test_only_the_first_scanned_pages_are_read(tmp_path):
    text = "This page has a text layer, so it needs no text recognition at all."
    path = make_pdf(tmp_path / "scans.pdf", [("", photo(n, (300, 400))) for n in range(3)] + [(text, None)])
    parsed = parse_document(path, max_scans=2)
    assert "Only the first 2 of 3 scanned pages were read" in parsed.warnings
    assert any(e.page == 4 and "text layer" in e.text for e in parsed.elements)
    assert "Only the first 1 of 4 pages were read" in parse_document(path, max_pages=1).warnings


def test_a_huge_picture_is_left_out(tmp_path, monkeypatch):
    drawing = io.BytesIO()
    Image.new("RGB", (900, 600), "teal").save(drawing, "PNG")
    text = "The wall was painted in one color, as the picture shows."
    path = make_pdf(tmp_path / "huge.pdf", [(text, drawing.getvalue()), ("", drawing.getvalue())])
    monkeypatch.setattr("documind.ingestion.pdf.MAX_UNPACKED", 1_000_000)
    parsed = parse_document(path)
    assert types(parsed) == ["text"] and len(parsed.warnings) == 2
    with pytest.raises(PageNotFound):
        render_page(path, "pdf", 1)


def test_a_photo_taken_sideways_is_turned(tmp_path):
    exif = Image.Exif()
    exif[0x0112] = 6
    path = tmp_path / "sideways.jpg"
    Image.new("RGB", (600, 400), "teal").save(path, exif=exif)
    assert page_sizes(str(path), "image") == [(400.0, 600.0)]
    assert Image.open(io.BytesIO(render_page(path, "image", 1))).size == (400, 600)
    figure = next(e for e in parse_document(path, enable_ocr=False).elements if e.type == "figure")
    assert figure.metadata["width"] == 400


def test_docx_headings_tables_lists_and_images(samples_dir):
    parsed = parse_document(samples_dir / "course_handbook.docx")
    sections = {e.section for e in parsed.elements}
    assert {"Course overview", "Assessment", "Learning outcomes"} <= sections
    table = next(e for e in parsed.elements if e.type == "table")
    assert "| Final exam | 40% | Week 13 |" in table.text
    assert any(e.type == "figure" and e.image for e in parsed.elements)
    assert any("- Implement gradient descent" in e.text for e in parsed.elements)


def test_pptx_slides_tables_charts_and_notes(samples_dir):
    parsed = parse_document(samples_dir / "quarterly_review.pptx")
    assert parsed.num_pages == 4
    text = "\n".join(e.text for e in parsed.elements)
    assert "Speaker notes: Emphasise" in text
    table = next(e for e in parsed.elements if e.type == "table")
    assert table.page == 3 and "Asia Pacific" in table.text
    chart = next(e for e in parsed.elements if e.type == "figure")
    assert "Q3 2026: 360" in chart.text and chart.section == "Headcount trend"


def test_image_ocr(samples_dir):
    parsed = parse_document(samples_dir / "prescription_label.png")
    ocr = next(e for e in parsed.elements if e.type == "ocr")
    # OCR can confuse 0/o between platforms, so check words rather than exact digits.
    assert "Amoxicillin" in ocr.text and "mg capsules" in ocr.text
    assert ocr.metadata["ocr_confidence"] > 0.6


def test_markdown_sections(samples_dir):
    parsed = parse_document(samples_dir / "it_policy.md")
    assert [e.section for e in parsed.elements][1:] == ["Devices", "Passwords and MFA", "Reporting incidents", "Travel"]


def test_unsupported_type():
    with pytest.raises(UnsupportedFileType):
        file_kind("archive.zip")
    assert file_kind("Scan.JPG") == "image"
