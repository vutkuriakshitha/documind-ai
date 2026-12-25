from contextlib import contextmanager
from types import SimpleNamespace

from documind import generation
from documind.generation import contextualize_query, parse_citations, score_confidence
from documind.llm import Claude


def test_parse_citations_dedupes_and_validates():
    assert parse_citations("A [2]. B [1, 3][2]. C [9].", 3) == [2, 1, 3]


def test_contextualize_follow_up():
    history = [{"role": "user", "content": "What did the GLUCORA-2 trial find?"}, {"role": "assistant", "content": "..."}]
    assert contextualize_query("What about side effects?", history).startswith("What did the GLUCORA-2 trial find?")
    long_q = "Which regional office reported the largest increase in quarterly revenue last year?"
    assert contextualize_query(long_q, history) == long_q


def test_confidence_low_when_not_found():
    src = [{"explanation": {"fused_score": 0.9, "semantic_rank": 1, "keyword_rank": 1}}]
    assert score_confidence("The documents don't contain this information.", src, [1])[1] == "low"
    assert score_confidence("Value is 5 [1].", src, [1])[1] in ("high", "medium")


def test_extractive_answer_cites_sources(indexed):
    answer = indexed.ask("How long must passwords be?")
    assert answer["mode"] == "extractive"
    assert "14 characters" in answer["answer"].replace("**", "")
    assert answer["citations"] and answer["sources"][answer["citations"][0] - 1]["filename"] == "it_policy.md"
    assert answer["notes"] == []


def test_no_sources_answer(indexed):
    answer = indexed.ask("Who won the 1998 football world cup?")
    assert answer["sources"] == [] and answer["confidence_label"] == "low"


class FakeStream:
    def __init__(self, chunks):
        self.text_stream = iter(chunks)

    def get_final_message(self):
        return SimpleNamespace(model="claude-opus-5-5", stop_reason="end_turn")


def claude(chunks, calls, error=None):
    @contextmanager
    def stream(**kwargs):
        calls.append(kwargs)
        if error:
            raise error
        yield FakeStream(chunks)

    return Claude(SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=stream))), "claude-opus-5-5", "medium", 8000)


def test_language_model_answers_stream_and_cite(indexed, monkeypatch):
    calls = []
    monkeypatch.setattr(generation, "get_model", lambda settings: claude(["Nausea affected ", "12% of patients on 20 mg [1]."], calls))
    events = list(indexed.ask_stream("How common was nausea?", history=[
        {"role": "user", "content": "Tell me about the trial"}, {"role": "assistant", "content": "It tested Glucora [1]."}]))
    kinds = [e["type"] for e in events]
    assert kinds[0] == "sources" and kinds[-1] == "done" and kinds.count("token") == 2
    done = events[-1]
    assert done["mode"] == "llm" and done["model"] == "claude-opus-5-5" and done["citations"] == [1]
    kwargs = calls[0]
    assert kwargs["model"] == "claude-opus-5-5"
    assert kwargs["thinking"] == {"type": "adaptive"}
    assert kwargs["fallbacks"] == "default"
    msgs = kwargs["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    assert "<sources>" in msgs[-1]["content"] and "Nausea was reported" in msgs[-1]["content"]


def test_language_model_failure_falls_back_to_quotes(indexed, monkeypatch):
    monkeypatch.setattr(generation, "get_model", lambda settings: claude([], [], error=RuntimeError("boom")))
    done = indexed.ask("How common was nausea?")
    assert done["mode"] == "extractive" and "12%" in done["answer"]
    assert any("busy" in n for n in done["notes"])
