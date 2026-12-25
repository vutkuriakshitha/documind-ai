import json
import time

import pytest
from fastapi.testclient import TestClient

from documind.api import create_app
from documind.pipeline import DocuMind
from tests.conftest import make_settings


def wait_ready(client, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        docs = client.get("/api/documents").json()
        if docs and all(d["status"] in ("ready", "failed") for d in docs):
            return docs
        time.sleep(0.1)
    raise AssertionError("documents did not finish processing")


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    service = DocuMind(make_settings(tmp_path_factory.mktemp("api")))
    with TestClient(create_app(service)) as c:
        yield c


@pytest.fixture(scope="module")
def public_app(tmp_path_factory):
    """The hosted setup: samples for everyone, private workspaces, limits."""
    settings = make_settings(tmp_path_factory.mktemp("public"), seed_samples=True, public_mode=True, max_docs_per_visitor=2, max_upload_mb=1, uploads_per_hour=8, questions_per_minute=6)
    service = DocuMind(settings)
    for doc_id in service.missing_samples():
        service.process(doc_id)
    app = create_app(service)
    with TestClient(app):
        yield app, service


def visitor(app, address):
    return TestClient(app, headers={"x-forwarded-for": address})


def test_full_flow(client, samples_dir):
    assert client.get("/api/health").json()["status"] == "ok"
    files = [("files", (p.name, p.read_bytes())) for p in sorted(samples_dir.iterdir())]
    files.append(("files", ("notes.zip", b"PK")))
    res = client.post("/api/documents", files=files)
    assert res.status_code == 202
    body = res.json()
    assert len(body["accepted"]) == 6 and body["rejected"][0]["filename"] == "notes.zip"
    assert "stored_path" not in body["accepted"][0]

    docs = wait_ready(client)
    assert all(d["status"] == "ready" for d in docs), docs
    pdf = next(d for d in docs if d["filename"] == "clinical_trial_report.pdf")
    assert pdf["num_pages"] == 3 and pdf["stats"]["table"] == 1 and pdf["stats"]["ocr"] == 1

    # The same file under another name is recognised
    dup = client.post("/api/documents", files=[("files", ("copy.pdf", (samples_dir / "clinical_trial_report.pdf").read_bytes()))])
    assert dup.status_code == 400 and dup.json()["detail"]["rejected"][0]["existing_id"] == pdf["id"]

    chunks = client.get(f"/api/documents/{pdf['id']}/chunks").json()
    figure = next(c for c in chunks if c["has_image"])
    image = client.get(f"/api/chunks/{figure['id']}/image")
    assert image.status_code == 200 and image.headers["content-type"] == "image/png"
    assert client.get(f"/api/documents/{pdf['id']}/file").status_code == 200
    assert client.get(f"/api/documents/{pdf['id']}/view").json()["num_pages"] == 3
    assert client.get(f"/api/documents/{pdf['id']}/pages/1.webp").headers["content-type"] == "image/webp"
    assert client.get(f"/api/documents/{pdf['id']}/pages/9.webp").status_code == 404

    hits = client.post("/api/search", json={"query": "nausea adverse events"}).json()
    assert hits[0]["filename"] == "clinical_trial_report.pdf" and hits[0]["chunk"]["type"] == "ocr"

    answer = client.post("/api/ask", json={"question": "What weight does the final exam carry?"}).json()
    assert "40%" in answer["answer"] and answer["citations"]
    source = answer["sources"][0]
    place = client.post(f"/api/chunks/{source['chunk_id']}/locate", json={"claim": "Final exam, Weight: 40%"}).json()
    assert "Final exam" in place["quote"]

    assert client.post("/api/ask", json={"question": ""}).status_code == 422

    assert client.delete(f"/api/documents/{pdf['id']}").status_code == 200
    assert client.get(f"/api/documents/{pdf['id']}").status_code == 404
    hits = client.post("/api/search", json={"query": "nausea adverse events"}).json()
    assert all(h["filename"] != "clinical_trial_report.pdf" for h in hits)


def test_answers_stream_as_events(client):
    with client.stream("POST", "/api/ask/stream", json={"question": "How long must passwords be?"}) as r:
        assert r.headers["content-type"].startswith("text/event-stream")
        events = [json.loads(line[6:]) for line in r.iter_lines() if line.startswith("data: ")]
    kinds = [e["type"] for e in events]
    assert kinds[0] == "sources" and kinds[-1] == "done" and kinds.count("token") > 5
    assert "".join(e["text"] for e in events if e["type"] == "token") == events[-1]["answer"]
    assert "14 characters" in events[-1]["answer"].replace("**", "")


def test_unreadable_file_fails_with_a_clear_message(client):
    assert client.post("/api/documents", files=[("files", ("broken.pdf", b"%PDF-1.4 not really"))]).status_code == 202
    doc = next(d for d in wait_ready(client) if d["filename"] == "broken.pdf")
    assert doc["status"] == "failed" and doc["error"] and "Traceback" not in doc["error"]
    client.delete(f"/api/documents/{doc['id']}")


def test_visitors_have_private_workspaces(public_app):
    app, _ = public_app
    ann, ben = visitor(app, "10.0.0.1"), visitor(app, "10.0.0.2")
    first = ann.get("/api/documents")
    assert len(first.json()) == 6 and all(d["sample"] for d in first.json())
    cookie = first.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie.replace("Lax", "lax")

    ann.post("/api/documents", files=[("files", ("secret.txt", b"The launch code word is marmalade and it changes on Friday."))])
    mine = next(d for d in wait_ready(ann) if d["filename"] == "secret.txt")
    assert "marmalade" in ann.post("/api/ask", json={"question": "What is the launch code word?"}).json()["answer"]

    assert all(d["filename"] != "secret.txt" for d in ben.get("/api/documents").json())
    assert "marmalade" not in ben.post("/api/ask", json={"question": "What is the launch code word?"}).json()["answer"]
    for path in ("", "/chunks", "/file", "/view"):
        assert ben.get(f"/api/documents/{mine['id']}{path}").status_code == 404
    assert ben.delete(f"/api/documents/{mine['id']}").status_code == 404
    chunk = ann.get(f"/api/documents/{mine['id']}/chunks").json()[0]
    assert ben.post(f"/api/chunks/{chunk['id']}/locate", json={"claim": ""}).status_code == 404


def test_samples_are_read_only_and_can_be_restored(public_app):
    app, _ = public_app
    ann, ben = visitor(app, "10.0.1.1"), visitor(app, "10.0.1.2")
    sample = ann.get("/api/documents").json()[0]
    ben.get("/api/documents")
    assert ann.post(f"/api/documents/{sample['id']}/reprocess").status_code == 403
    assert ann.delete(f"/api/documents/{sample['id']}").status_code == 200
    assert len(ann.get("/api/documents").json()) == 5 and len(ben.get("/api/documents").json()) == 6
    assert ann.post("/api/documents/restore-samples").json() == {"restored": 1}
    assert len(ann.get("/api/documents").json()) == 6


def test_public_limits(public_app):
    app, _ = public_app
    ann = visitor(app, "10.0.2.1")
    too_big = ann.post("/api/documents", files=[("files", ("big.txt", b"a" * (1024 * 1024 + 1)))])
    assert too_big.status_code == 400 and "1 MB" in too_big.json()["detail"]["rejected"][0]["error"]
    texts = [("files", (f"n{i}.txt", f"Note number {i} is about topic {i}.".encode())) for i in range(3)]
    body = ann.post("/api/documents", files=texts).json()
    assert len(body["accepted"]) == 2 and "Remove one" in body["rejected"][0]["error"]
    many = ann.post("/api/documents", files=[("files", (f"m{i}.txt", b"x")) for i in range(6)])
    assert many.status_code == 429 and many.headers["retry-after"]
    codes = [ann.post("/api/ask", json={"question": "How long must passwords be?"}).status_code for _ in range(7)]
    assert codes == [200] * 6 + [429]


def test_uploads_expire(public_app):
    app, service = public_app
    ann = visitor(app, "10.0.3.1")
    ann.get("/api/documents")
    ann.post("/api/documents", files=[("files", ("old.txt", b"This note should not stay for long."))])
    doc = next(d for d in wait_ready(ann) if d["filename"] == "old.txt")
    stored = service.file_path(service.store.get_document(doc["id"]))
    assert stored.exists()
    assert service.purge_expired(now=time.time() + 3600) == 0
    assert service.purge_expired(now=time.time() + 25 * 3600) >= 1
    assert not stored.exists() and len(ann.get("/api/documents").json()) == 6


def test_prepared_data_is_copied_on_first_start(public_app, tmp_path):
    _, service = public_app
    copy = DocuMind(make_settings(tmp_path / "fresh", seed_samples=True, seed_dir=service.settings.data_dir))
    assert copy.missing_samples() == []
    assert "14 characters" in copy.ask("How long must passwords be?")["answer"].replace("**", "")


def test_pages_and_security_headers(client):
    landing, app = client.get("/"), client.get("/app")
    assert "Answers from your documents" in landing.text and 'id="docs"' in app.text
    for res in (landing, app):
        assert res.headers["x-content-type-options"] == "nosniff"
        assert "script-src 'self'" in res.headers["content-security-policy"]
    assert "cdn.jsdelivr.net" in client.get("/docs").headers["content-security-policy"]
    script = client.get("/static/js/app.js")
    assert script.status_code == 200 and script.headers["cache-control"] == "no-cache"
    assert client.get("/static/../documind/config.py").status_code == 404
