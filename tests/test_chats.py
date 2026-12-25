from tests.conftest import visitor, wait_ready
from tests.test_accounts import join

QUESTION = "How much did Glucora 20 mg reduce HbA1c?"


def ask(browser, question, **more):
    res = browser.post("/api/ask", json={"question": question, "save": True, **more})
    assert res.status_code == 200, res.text
    return res.json()


def test_a_chat_is_saved_and_continued(public_app):
    app, _ = public_app
    browser = visitor(app, "10.2.0.1")
    first = ask(browser, QUESTION)
    assert first["follow_ups"] and QUESTION not in first["follow_ups"]
    second = ask(browser, "And what about body weight?", chat_id=first["chat_id"])
    assert second["chat_id"] == first["chat_id"] and "3.9" in second["answer"]  # understood from the earlier question

    chat = browser.get(f"/api/chats/{first['chat_id']}").json()
    assert chat["title"] == QUESTION and [m["question"] for m in chat["messages"]] == [QUESTION, "And what about body weight?"]
    assert chat["messages"][0]["reply"]["answer"] == first["answer"]
    assert visitor(app, "10.2.0.2").get(f"/api/chats/{first['chat_id']}").status_code == 404

    assert browser.patch(f"/api/messages/{first['message_id']}", json={"rating": 1}).status_code == 200
    assert browser.get(f"/api/chats/{first['chat_id']}").json()["messages"][0]["rating"] == 1
    browser.patch(f"/api/chats/{first['chat_id']}", json={"title": "Glucora results"})
    text = browser.get(f"/api/chats/{first['chat_id']}/export")
    assert text.text.startswith("# Glucora results") and "clinical_trial_report.pdf, page" in text.text
    assert 'filename="glucora-results.md"' in text.headers["content-disposition"]
    assert browser.delete(f"/api/chats/{first['chat_id']}").status_code == 200 and browser.get("/api/chats").json() == []


def test_someone_elses_chat_cannot_be_continued(public_app):
    app, _ = public_app
    ann, ben = visitor(app, "10.2.1.1"), visitor(app, "10.2.1.2")
    mine = ask(ann, QUESTION)
    theirs = ask(ben, "How long must passwords be?", chat_id=mine["chat_id"])
    assert theirs["chat_id"] != mine["chat_id"]
    assert len(ann.get(f"/api/chats/{mine['chat_id']}").json()["messages"]) == 1


def test_sharing(public_app):
    app, _ = public_app
    guest = visitor(app, "10.2.2.1")
    assert guest.post(f"/api/chats/{ask(guest, QUESTION)['chat_id']}/share").status_code == 401
    browser, _ = join(app, "10.2.2.2", "share@example.com", "Shay Rao")
    chat = ask(browser, QUESTION)["chat_id"]
    token = browser.post(f"/api/chats/{chat}/share").json()["token"]
    ask(browser, "How long must passwords be?", chat_id=chat)

    reader = visitor(app, "10.2.2.3")
    shared = reader.get(f"/api/shared/{token}").json()
    assert len(shared["messages"]) == 1  # what came later stays private
    assert "Shay" not in str(shared) and "share@example.com" not in str(shared)
    reply = shared["messages"][0]["reply"]
    assert "1.6" in reply["answer"] and {s["n"] for s in reply["sources"]} == set(reply["citations"]) and "share@example.com" not in str(shared)
    page = reader.get(f"/s/{token}")
    assert page.status_code == 200
    assert browser.post(f"/api/chats/{chat}/share").json()["token"] == token and len(reader.get(f"/api/shared/{token}").json()["messages"]) == 2
    assert browser.delete(f"/api/chats/{chat}/share").status_code == 200
    assert reader.get(f"/api/shared/{token}").status_code == 404 and reader.get(f"/s/{token}").status_code == 404


def test_collections(public_app):
    app, _ = public_app
    browser, other = visitor(app, "10.2.3.1"), visitor(app, "10.2.3.2")
    folder = browser.post("/api/collections", json={"name": "Garden"}).json()
    res = browser.post("/api/documents/text", json={"title": "Plants: spring", "text": "Tulips are planted in October and bloom in April.", "collection_id": folder["id"]})
    assert res.status_code == 202 and res.json()["filename"] == "Plants spring.txt"
    doc = next(d for d in wait_ready(browser) if not d["sample"])
    assert doc["collection_id"] == folder["id"]
    assert other.patch(f"/api/collections/{folder['id']}", json={"name": "Mine"}).status_code == 404
    stolen = other.post("/api/documents", files=[("files", ("a.txt", b"hello there"))], data={"collection_id": folder["id"]})
    assert stolen.status_code == 404
    browser.patch(f"/api/collections/{folder['id']}", json={"name": "Vegetables"})
    assert browser.get("/api/collections").json()[0]["name"] == "Vegetables"
    assert browser.delete(f"/api/collections/{folder['id']}").status_code == 200
    assert browser.get(f"/api/documents/{doc['id']}").json()["collection_id"] is None


def test_the_same_question_is_answered_from_memory(public_app):
    app, service = public_app
    ask(visitor(app, "10.2.4.1"), "Which district was hottest?")
    searches, search = [], service.index.search
    service.index.search = lambda *a, **k: searches.append(a) or search(*a, **k)
    try:
        assert "Harbour" in ask(visitor(app, "10.2.4.2"), "Which district was hottest?")["answer"]
    finally:
        service.index.search = search
    assert searches == []
