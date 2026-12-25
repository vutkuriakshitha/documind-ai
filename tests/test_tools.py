import json

import numpy as np
import pytest

from documind.generation import by_centrality
from documind.tools import ToolError, Tools, find_dates, result_markdown


@pytest.fixture(scope="module")
def tools(indexed):
    return Tools(indexed)


def run(tools, tool, *names, **options):
    docs = {d["filename"]: d for d in tools.service.ready()}
    result = list(tools.run(tool, [docs[n] for n in names], options))[-1]["result"]
    # Every statement points at a passage, and the passage is in the document it names.
    for source in result["sources"]:
        assert source["filename"] in names and source["text"]
    assert result_markdown(result)
    return result


def test_near_ties_do_not_depend_on_rounding():
    """Two sentences are equally far from their own middle, so tiny differences in the arithmetic must not pick the winner."""
    pair = np.eye(3, dtype=np.float32)[:2]
    for noise in (1e-6, -1e-6):
        assert by_centrality([("a", "passage", pair + np.array([[noise], [0]], dtype=np.float32))]) == [("passage", [0, 1])]


def test_a_short_slide_deck_gets_several_points(tools):
    assert len(run(tools, "brief", "quarterly_review.pptx")["points"]) >= 3


def test_brief(tools):
    brief = run(tools, "brief", "clinical_trial_report.pdf")
    text = " ".join(p["text"] for p in brief["points"])
    assert 4 <= len(brief["points"]) <= 6 and "912 adults" in text and "significantly improved" in text
    assert brief["numbers"] and brief["dates"][-1]["label"] == "2027" and brief["facts"] == {"pages": 3, "tables": 1, "figures": 1}


def test_compare_finds_what_documents_have_in_common(tools):
    result = run(tools, "compare", "clinical_trial_report.pdf", "urban_heat_study.pdf")
    rows = dict(zip(result["fields"], zip(*result["cells"])))
    trial, trees = rows["Main finding"]
    assert "glycaemic control" in trial["text"] and "Street trees" in trees["text"]
    assert result["sources"][trees["n"] - 1]["filename"] == "urban_heat_study.pdf"


def test_extract_gives_short_values_and_admits_gaps(tools):
    result = run(tools, "extract", "clinical_trial_report.pdf", "urban_heat_study.pdf", "course_handbook.docx", fields="sample size, duration, instructor, price")
    values = [[c and c["text"] for c in row] for row in result["cells"]]
    assert values == [["912 adults", "24 weeks", None, None], ["120 streets", "74 days", None, None], [None, "12 weeks", "Dr. Amara Okafor", None]]


def test_timeline_is_in_order(tools):
    events = run(tools, "timeline", "clinical_trial_report.pdf", "urban_heat_study.pdf")["events"]
    assert [e["date"] for e in events] == sorted(e["date"] for e in events) and events[-1]["label"] == "2027"


@pytest.mark.parametrize("name", ["clinical_trial_report.pdf", "course_handbook.docx", "quarterly_review.pptx"])
def test_quiz_answers_are_right_and_repeatable(tools, name):
    quiz = run(tools, "quiz", name, count=6)
    assert len(quiz["questions"]) >= 5
    passages = {s["n"]: s for s in quiz["sources"]}
    for q in quiz["questions"]:
        assert len(set(q["options"])) == 4 and q["n"] in passages
        assert q["options"][q["answer"]] in q["explanation"]
        assert not any(q["question"].count(o) for o in [q["options"][q["answer"]]] if "_____" in q["question"] and len(o) > 3)
    assert run(tools, "quiz", name, count=6)["questions"] == quiz["questions"]
    assert run(tools, "quiz", name, count=6, round=1)["questions"] != quiz["questions"]


def test_flashcards(tools):
    cards = {c["front"]: c["back"] for c in run(tools, "flashcards", "course_handbook.docx")["cards"]}
    assert cards["Final exam, Due?"] == "Week 13" and any("_____" in front for front in cards)


def test_privacy_check(tools, tmp_path):
    path = tmp_path / "contact.txt"
    path.write_text("Write to ravi.kumar@example.com or call +91 98765 43210. Card 4111 1111 1111 1111. PAN ABCPE1234F. SSN 123-45-6789. "
                    "IBAN GB82 WEST 1234 5698 7654 32. Order number 1234 5678 9012 on 12/03/2026. Total 912,000 units, card 4111 1111 1111 1112.")
    doc = tools.service.ingest_path(path)
    try:
        found = {f["kind"]: f["value"] for f in run(tools, "privacy", "contact.txt")["found"]}
    finally:
        tools.service.delete(doc["id"])
    assert found == {"Email address": "r•••@example.com", "Payment card": "•••• •••• •••• 1111", "PAN (India tax number)": "••••••234F",
                     "US Social Security number": "•••-••-6789", "Bank account (IBAN)": "•••• •••• •••• •••• •••4 32", "Phone number": "+•• ••••• •3210"}
    assert run(tools, "privacy", "clinical_trial_report.pdf")["found"] == []


def test_dates():
    assert find_dates("Signed 3 March 2026, due April 5, 2026 or 2026-05-06; Q3 2027, in 2028, on 31/12/2025.") == [
        ((2026, 5, 6), "6 May 2026"), ((2026, 3, 3), "3 March 2026"), ((2026, 4, 5), "5 April 2026"), ((2025, 12, 31), "31 December 2025"),
        ((2027, 7, 0), "Q3 2027"), ((2028, 0, 0), "2028")]
    assert find_dates("Room 2026 has 31/31/2025 chairs") == []


def test_tools_explain_what_is_missing(tools):
    doc = tools.service.ready()[0]
    for tool, options, message in (("compare", {}, "two documents"), ("extract", {}, "at least one thing")):
        with pytest.raises(ToolError, match=message):
            list(tools.run(tool, [doc], options))


def test_tools_over_the_api(public_app):
    from tests.conftest import visitor

    app, _ = public_app
    browser = visitor(app, "10.3.0.1")
    docs = {d["filename"]: d["id"] for d in browser.get("/api/documents").json()}
    with browser.stream("POST", "/api/tools/extract/stream", json={"doc_ids": [docs["course_handbook.docx"]], "options": {"fields": ["instructor"]}}) as r:
        events = [json.loads(line[6:]) for line in r.iter_lines() if line.startswith("data: ")]
    assert [e["type"] for e in events] == ["grid", "cell", "result"]
    chat = browser.get(f"/api/chats/{events[-1]['chat_id']}").json()
    assert chat["title"] == "Extract to table: course_handbook.docx" and chat["messages"][0]["reply"]["cells"][0][0]["text"] == "Dr. Amara Okafor"
    assert "| course_handbook.docx | Dr. Amara Okafor [1] |" in browser.get(f"/api/chats/{chat['id']}/export").text
    assert browser.post("/api/tools/compare", json={"doc_ids": [docs["it_policy.md"]]}).status_code == 400
    assert browser.post("/api/tools/nothing", json={"doc_ids": [docs["it_policy.md"]]}).status_code == 404
