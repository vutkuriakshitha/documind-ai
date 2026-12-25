import numpy as np
import pytest

from documind.retrieval import MemorySearch, PostgresSearch, _read_vector
from documind.store import Store
from documind.words import tokenize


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


def test_postgresql_scores_like_the_in_memory_search(indexed, tmp_path):
    """Samples are searched in memory and uploads in PostgreSQL. Their scores are merged, so they must mean the same."""
    if indexed.db.kind != "postgres":
        pytest.skip("needs PostgreSQL")
    docs, copy = indexed.visible(), Store(tmp_path / "copy.db")
    for doc in docs:
        rows = indexed.db.all("SELECT *, vector_send(embedding) AS vector FROM chunks WHERE doc_id=? ORDER BY idx", (doc["id"],))
        copy.add_document(doc_id=doc["id"], **{k: doc[k] for k in ("filename", "file_type", "stored_path", "sha256", "size_bytes")})
        copy.finish_document(doc["id"], rows, np.stack([_read_vector(r["vector"]) for r in rows]), "same")
    database, memory = PostgresSearch(indexed.db), MemorySearch(copy)
    for query in ("How common was nausea in the trial?", "revenue revenue Asia Pacific", "what's the 20 mg dose", "?"):
        terms, vector = list(dict.fromkeys(tokenize(query))), indexed.embedder.embed([query])[0]
        corpus = database.corpus(docs, terms)
        assert corpus == memory.corpus(copy.list_documents(), terms)
        found, expected = ({h.chunk.id: (h.dense, h.bm25) for h in side.candidates(d, vector, terms, corpus, 1000)}
                           for side, d in ((database, docs), (memory, copy.list_documents())))
        assert found.keys() == expected.keys()
        for chunk_id, scores in found.items():
            assert scores == pytest.approx(expected[chunk_id], abs=1e-4)


def test_a_text_always_gets_the_same_vector(indexed):
    embedder, text = indexed.embedder, "Nausea was the most common side effect."
    alone = embedder.embed([text])[0]
    embedder._recent.clear()
    assert np.array_equal(alone, embedder.embed(["A short one.", text, "A much longer neighbour, " * 20])[1])
