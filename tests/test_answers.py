"""End-to-end answer quality on the sample library: right fact, right file, right highlight."""

import pytest

from documind.pipeline import DocuMind
from tests.conftest import SAMPLES_DIR, make_settings

CASES = [
    # question, fact in the answer, file, kind of passage, words in the highlighted quote
    ("How much did Glucora 20 mg reduce HbA1c?", "1.6 percentage points", "clinical_trial_report.pdf", "text", "largest reduction in HbA1c"),
    ("How common was nausea in the trial?", "12%", "clinical_trial_report.pdf", "ocr", "Nausea was reported by 12%"),
    ("How many adults were randomised?", "912", "clinical_trial_report.pdf", "text", "912 adults"),
    ("How much cooler were streets with high tree cover?", "2.8 °C", "urban_heat_study.pdf", "text", "30% tree cover"),
    ("Which district was hottest?", "Harbour", "urban_heat_study.pdf", "text", "Harbour was the hottest"),
    ("What were the limitations of the study?", "single summer", "urban_heat_study.pdf", "text", "single summer in one city"),
    ("How much revenue came from Asia Pacific?", "$6.6M", "quarterly_review.pptx", "table", "Asia Pacific"),
    ("How many employees were there in Q3 2026?", "360", "quarterly_review.pptx", "figure", "Q3 2026: 360"),
    ("Why did customer churn improve?", "onboarding", "quarterly_review.pptx", "text", "new onboarding flow"),
    ("What weight does the final exam carry?", "40%", "course_handbook.docx", "table", "Final exam"),
    ("What is the penalty for late coursework?", "10%", "course_handbook.docx", "text", "Late coursework loses 10%"),
    ("Who teaches the course?", "Dr. Amara Okafor", "course_handbook.docx", "text", "taught by Dr. Amara Okafor"),
    ("How long must passwords be?", "14 characters", "it_policy.md", "text", "at least 14 characters"),
    ("What should I do if I lose my laptop?", "within 1 hour", "it_policy.md", "text", "reported to the IT service desk"),
    ("How often should amoxicillin be taken?", "three times daily", "prescription_label.png", "ocr", "three times daily"),
]


@pytest.mark.parametrize("question, fact, filename, kind, quote", CASES, ids=[c[0] for c in CASES])
def test_answer_cites_the_exact_evidence(indexed, question, fact, filename, kind, quote):
    result = indexed.ask(question)
    answer = result["answer"]
    lead = answer.split("\n\n")[0]
    assert fact in lead.replace("**", "")
    assert result["citations"][0] == 1 and "[1]" in lead
    source = result["sources"][0]
    assert (source["filename"], source["type"]) == (filename, kind)

    chunk, doc = indexed.get_chunk(source["chunk_id"])
    place = indexed.locate(chunk, doc, lead.replace("[1]", "").replace("**", ""))
    assert quote.lower() in " ".join(place["quote"].split()).lower()
    assert place["exact"]


def test_citations_are_numbered_in_reading_order(indexed):
    result = indexed.ask("How much did Glucora 20 mg reduce HbA1c?")
    assert result["citations"] == list(range(1, len(result["citations"]) + 1))
    assert [s["n"] for s in result["sources"]] == list(range(1, len(result["sources"]) + 1))


@pytest.mark.parametrize("question", ["Who won the 1998 football world cup?", "capital city of France", "How do I bake sourdough bread?"])
def test_says_so_when_the_documents_do_not_cover_it(indexed, question):
    result = indexed.ask(question)
    assert result["sources"] == [] and result["citations"] == []
    assert result["confidence_label"] == "low" and "couldn't find" in result["answer"]


def test_summary_of_a_named_document(indexed):
    result = indexed.ask("Summarise the trial report")
    assert result["answer"].count("\n- ") >= 3
    assert {s["filename"] for s in result["sources"]} == {"clinical_trial_report.pdf"}


@pytest.mark.parametrize("follow_up, fact", [("and what about body weight?", "3.9"), ("what about the 10 mg dose?", "1.1"), ("how was it at placebo?", "0.3")])
def test_follow_up_uses_the_previous_question(indexed, follow_up, fact):
    history = [{"role": "user", "content": "How much did Glucora 20 mg reduce HbA1c?"}, {"role": "assistant", "content": "By 1.6 points [1]."}]
    result = indexed.ask(follow_up, history=history)
    assert result["sources"][0]["filename"] == "clinical_trial_report.pdf"
    assert fact in result["answer"].split("\n\n")[0].replace("**", "")


def test_suggested_questions_can_be_answered(indexed):
    suggestions = indexed.suggestions(limit=12)
    assert len({s["filename"] for s in suggestions}) == 6  # every document is represented
    for s in suggestions:
        result = indexed.ask(s["question"], [s["doc_id"]])
        assert result["sources"] and result["sources"][0]["filename"] == s["filename"], s


def test_questions_are_suggested_for_uploads(tmp_path):
    dm = DocuMind(make_settings(tmp_path))
    (tmp_path / "cities.csv").write_text("City,Population,Area km2\nOslo,709000,454\nBergen,291000,465\n")
    trial = dm.ingest_path(SAMPLES_DIR / "clinical_trial_report.pdf")
    cities = dm.ingest_path(tmp_path / "cities.csv")
    assert "What is the population for Oslo?" in [s["question"] for s in dm.suggestions([cities["id"]])]
    questions = [s["question"] for s in dm.suggestions([trial["id"]], limit=6)]
    assert questions[:3] == ["Summarise the key points", "What is the HbA1c change for Glucora 20 mg?", "What does it say about background?"]
    assert "-1.6" in dm.ask(questions[1])["answer"].split("\n\n")[0]
    assert "709000" in dm.ask("What is the population for Oslo?")["answer"].replace("**", "")


def test_suggested_questions_drop_appendix_labels(tmp_path):
    dm = DocuMind(make_settings(tmp_path))
    (tmp_path / "notes.md").write_text("# Survey\n\nForty wells were tested.\n\n## Appendix B: Inspection dates\n\nThe Orchard Lane well was closed on 14 May.\n")
    doc = dm.ingest_path(tmp_path / "notes.md")
    assert "What does it say about inspection dates?" in [s["question"] for s in dm.suggestions([doc["id"]])]
