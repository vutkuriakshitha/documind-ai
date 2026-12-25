import pytest


@pytest.mark.parametrize(
    "query, filename, expected_text",
    [
        ("How common was nausea in the trial?", "clinical_trial_report.pdf", "Nausea was reported"),
        ("What weight does the final exam carry?", "course_handbook.docx", "final exam"),
        ("Asia Pacific revenue", "quarterly_review.pptx", "Asia Pacific"),
        ("minimum password length", "it_policy.md", "14 characters"),
        ("amoxicillin dosage", "prescription_label.png", "Amoxicillin"),
        ("when will they file for regulatory approval", "clinical_trial_report.pdf", "2027"),
    ],
)
def test_top_result_is_correct(indexed, query, filename, expected_text):
    names = indexed.doc_names()
    results = indexed.search(query, top_k=3)
    assert results, query
    top = results[0]
    assert names[top.chunk.doc_id] == filename
    assert expected_text.lower() in top.chunk.text.lower()
    assert top.explain()["semantic_rank"] or top.explain()["keyword_rank"]


def test_tables_and_figures_are_retrievable(indexed):
    types = {r.chunk.type for r in indexed.search("HbA1c change by treatment arm table figure", top_k=6)}
    assert "table" in types and "figure" in types


def test_document_filter(indexed):
    docs = {d["filename"]: d["id"] for d in indexed.store.list_documents()}
    only = docs["it_policy.md"]
    results = indexed.search("revenue growth", doc_ids=[only])
    assert all(r.chunk.doc_id == only for r in results)


def test_unrelated_query_returns_nothing(indexed):
    assert indexed.search("capital city of France") == []


def test_results_are_diverse(indexed):
    results = indexed.search("Glucora", top_k=5)
    texts = [r.chunk.text for r in results]
    assert len(set(texts)) == len(texts)
