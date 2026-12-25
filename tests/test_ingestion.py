from documind.ingestion import UnsupportedFileType, file_kind, parse_document

import pytest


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
    assert figure.image_bytes and figure.page == 2
    ocr = next(e for e in parsed.elements if e.type == "ocr")
    assert ocr.page == 3 and "Nausea" in ocr.text and "12%" in ocr.text
    # Reading order: the table comes after the sentence introducing it.
    intro = next(i for i, e in enumerate(parsed.elements) if "Table 1 summarises" in e.text)
    assert intro < t.index("table")


def test_docx_headings_tables_lists_and_images(samples_dir):
    parsed = parse_document(samples_dir / "course_handbook.docx")
    sections = {e.section for e in parsed.elements}
    assert {"Course overview", "Assessment", "Learning outcomes"} <= sections
    table = next(e for e in parsed.elements if e.type == "table")
    assert "| Final exam | 40% | Week 13 |" in table.text
    assert any(e.type == "figure" and e.image_bytes for e in parsed.elements)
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
