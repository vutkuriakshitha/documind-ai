"""The source viewer: where evidence is on the page, and page images."""

import io

import pytest
from PIL import Image

from documind.viewer import PageNotFound


def chunk_of(dm, filename, kind, holding=""):
    doc = next(d for d in dm.visible() if d["filename"] == filename)
    return next(c for c in dm.store.get_chunks(doc["id"]) if c.type == kind and holding in c.text), doc


def inside(box, x, y):
    return box[0] <= x <= box[2] and box[1] <= y <= box[3]


def test_sentence_is_boxed_line_by_line(indexed):
    chunk, doc = chunk_of(indexed, "clinical_trial_report.pdf", "text", "largest reduction")
    place = indexed.locate(chunk, doc, "Glucora 20 mg produced the largest reduction in HbA1c")
    assert place["view"] == "page" and place["page"] == 1
    assert len(place["exact"]) == 2  # the sentence wraps onto a second line
    first, second = place["exact"]
    assert first[1] < second[1] and first[2] > second[2]
    assert all(0 <= v <= 1 for box in place["exact"] for v in box)


def test_table_claim_selects_one_row(indexed):
    chunk, doc = chunk_of(indexed, "clinical_trial_report.pdf", "table")
    weight = indexed.locate(chunk, doc, "Body weight change (kg), Glucora 20 mg: -3.9")
    hba1c = indexed.locate(chunk, doc, "HbA1c change (%), Glucora 20 mg: -1.6")
    assert "Body weight" in weight["quote"] and "HbA1c change" in hba1c["quote"]
    assert hba1c["exact"][0][3] <= weight["exact"][0][1] + 0.002  # rows sit one above the other


def test_chart_claim_selects_one_bar(indexed):
    chunk, doc = chunk_of(indexed, "clinical_trial_report.pdf", "figure")
    place = indexed.locate(chunk, doc, "Glucora 20 mg: 1.6%")
    assert place["page"] == 2 and inside(place["exact"][0], 0.745, 0.35)  # the third bar
    assert not inside(place["exact"][0], 0.52, 0.35)  # not the second


def test_scanned_line_is_boxed_from_ocr(indexed):
    chunk, doc = chunk_of(indexed, "clinical_trial_report.pdf", "ocr")
    place = indexed.locate(chunk, doc, "Nausea was reported by 12% of patients")
    assert place["page"] == 3 and place["exact"][0][1] == pytest.approx(0.22, abs=0.03)


def test_flowing_documents_point_to_blocks(indexed):
    chunk, doc = chunk_of(indexed, "course_handbook.docx", "table")
    place = indexed.locate(chunk, doc, "Final exam, Weight: 40%")
    view = indexed.view(doc)
    block = next(b for b in view["blocks"] if b["id"] == place["exact"]["block"])
    assert place["view"] == "flow" and block["rows"][place["exact"]["row"]][0] == "Final exam"

    chunk, doc = chunk_of(indexed, "it_policy.md", "text", "14 characters")
    place = indexed.locate(chunk, doc, "Passwords must be at least 14 characters long")
    block = next(b for b in indexed.view(doc)["blocks"] if b["id"] == place["exact"]["block"])
    assert "14 characters" in block["text"][place["exact"]["start"] : place["exact"]["end"]]


def test_page_images(indexed):
    doc = next(d for d in indexed.visible() if d["filename"] == "clinical_trial_report.pdf")
    image = Image.open(io.BytesIO(indexed.page_image(doc, 2).read_bytes()))
    size = indexed.view(doc)["pages"][1]
    assert image.format == "WEBP" and image.width / image.height == pytest.approx(size["width"] / size["height"], abs=0.01)
    with pytest.raises(PageNotFound):
        indexed.page_image(doc, 99)
