from documind.chunking import chunk_elements, split_sentences
from documind.ingestion.base import Element, rows_to_markdown


def test_split_sentences_keeps_wrapped_lines_together():
    text = "The trial ran at 48 sites in six\ncountries. A total of 912 adults took part.\n- First bullet\n- Second bullet"
    assert split_sentences(text) == [
        "The trial ran at 48 sites in six\ncountries.",
        "A total of 912 adults took part.",
        "- First bullet",
        "- Second bullet",
    ]


def test_long_text_is_split_with_overlap():
    sentences = [f"Sentence number {i} talks about topic {i} in some detail here." for i in range(60)]
    chunks = chunk_elements([Element("text", " ".join(sentences), page=1, section="S")], size=100, overlap=20)
    assert len(chunks) > 3
    assert all(len(c.text.split()) <= 110 for c in chunks)
    # Overlap: each chunk starts with the last sentence(s) of the previous one.
    last_sentence = chunks[0].text.split(". ")[-1]
    assert last_sentence.rstrip(".") in chunks[1].text


def test_tables_and_figures_are_separate_chunks_with_captions():
    elements = [
        Element("text", "Intro paragraph that explains things in a full sentence.", page=1, section="A"),
        Element("text", "Revenue by region", page=2, section="Revenue by region"),
        Element("table", rows_to_markdown([["Region", "Revenue"], ["EU", "$1M"]]), page=2, section="Revenue by region"),
        Element("figure", "Chart: headcount", page=3, section="Headcount"),
    ]
    chunks = chunk_elements(elements)
    assert [c.type for c in chunks] == ["text", "table", "figure"]
    assert chunks[1].text.startswith("Revenue by region\n| Region | Revenue |")
    assert chunks[1].element_index == 2


def test_large_table_split_repeats_header():
    rows = [["Name", "Value"]] + [[f"item {i}", str(i)] for i in range(200)]
    chunks = chunk_elements([Element("table", rows_to_markdown(rows), page=1)], size=60)
    assert len(chunks) > 2
    assert all(c.text.startswith("| Name | Value |\n| --- | --- |") for c in chunks)


def test_embed_text_includes_context():
    chunk = chunk_elements([Element("table", rows_to_markdown([["a", "b"], ["1", "2"]]), section="Results")])[0]
    assert chunk.embed_text("Report").startswith("Document: Report | Section: Results | Content type: table")
