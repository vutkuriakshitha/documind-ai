import json

import httpx
import pytest

from documind import generation, llm
from documind.llm import ChatCompletions, ModelUnavailable, plain_citations


def reply(*pieces, status=200, headers=None):
    lines = [f"data: {json.dumps({'choices': [{'delta': {'content': p}}]})}\n\n" for p in pieces] + ["data: [DONE]\n\n"]
    return httpx.Response(status, text="".join(lines) if status == 200 else "{}", headers=headers)


def server(answers, seen):
    def handle(request):
        body = json.loads(request.content)
        seen.append(body["model"])
        assert request.headers["authorization"] == "Bearer secret" and request.url.path == "/v1/chat/completions"
        return answers[body["model"]].pop(0)

    return ChatCompletions("secret", "https://models.example/v1", list(answers), 500, httpx.MockTransport(handle))


def test_the_next_model_takes_over_when_one_is_at_its_limit():
    seen = []
    model = server({"big": [reply(status=429, headers={"retry-after": "120"})], "small": [reply("Yes ", "[1]."), reply("Again [1].")]}, seen)
    assert list(model.stream("system", [{"role": "user", "content": "?"}])) == [("text", "Yes "), ("text", "[1]."), ("model", "small")]
    list(model.stream("system", [{"role": "user", "content": "?"}]))
    assert seen == ["big", "small", "small"]  # the busy model is left alone until it is ready again


def test_no_model_left():
    model = server({"only": [reply(status=503)]}, [])
    with pytest.raises(ModelUnavailable):
        list(model.stream("system", []))
    assert not model.available


def test_citation_styles_are_made_the_same():
    assert "".join(plain_citations(["It fell 12% 【1†", "source】 and rose", " 【2】."])) == "It fell 12% [1] and rose [2]."
    assert "".join(plain_citations(["An open 【 bracket"])) == "An open 【 bracket"


def test_answers_come_from_the_model_and_fall_back_to_quotes(indexed, monkeypatch):
    model = server({"free": [reply("Nausea affected 12% of patients 【1†L1】."), reply(status=429)]}, [])
    monkeypatch.setattr(generation, "get_model", lambda settings: model)
    written = indexed.ask("How common was nausea during the study?")
    assert written["mode"] == "llm" and written["model"] == "free" and written["answer"].endswith("[1].") and written["citations"] == [1]
    quoted = indexed.ask("How common was nausea in this trial?")
    assert quoted["mode"] == "extractive" and "12%" in quoted["answer"] and "busy" in quoted["notes"][0]
    assert indexed.ask("How common was nausea during the study?", written=False)["mode"] == "extractive"


def test_a_key_turns_written_answers_on(tmp_path, monkeypatch):
    from tests.conftest import make_settings

    assert llm.get_model(make_settings(tmp_path, llm_api_key="k")) is None  # switched off
    monkeypatch.setenv("LLM_API_KEY", "from-the-environment")
    assert llm.get_model(make_settings(tmp_path, llm_enabled=True)).models == ["openai/gpt-oss-120b", "openai/gpt-oss-20b"]
