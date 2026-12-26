import threading

import pymupdf
import pytest

from documind import store as store_module
from documind.pipeline import DocuMind, LimitReached
from documind.store import MAX_ATTEMPTS, Store
from tests.conftest import fresh_database, make_settings


@pytest.fixture
def store(tmp_path):
    made = Store(fresh_database() or tmp_path / "queue.sqlite3")
    yield made
    made.close()


def add(store, workspace, name):
    return store.add_document(filename=name, file_type="text", stored_path=f"uploads/{name}", sha256=name, size_bytes=1, workspace=workspace)["id"]


def test_workspaces_take_turns(store):
    batch = [add(store, "busy", f"b{i}") for i in range(4)]
    single = add(store, "patient", "p")
    order = []
    while doc := store.claim_next():
        order.append(doc["id"])
        store.update_document(doc["id"], status="ready")
    assert order[:2] == [batch[0], single] and order[2:] == batch[1:]


def test_a_long_document_holds_up_only_its_owner(store):
    long_scan, next_one = add(store, "owner", "long"), add(store, "owner", "next")
    assert store.claim_next()["id"] == long_scan
    other = add(store, "other", "short")
    assert store.claim_next()["id"] == other and store.claim_next() is None
    store.update_document(long_scan, status="ready")
    assert store.claim_next()["id"] == next_one


def test_two_servers_never_take_the_same_document(store):
    ids = {add(store, f"w{i}", f"d{i}") for i in range(24)}
    taken, lock = [], threading.Lock()

    def server():
        while doc := store.claim_next():
            with lock:
                taken.append(doc["id"])

    threads = [threading.Thread(target=server) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(taken) == 24 and set(taken) == ids


def test_work_is_picked_up_when_a_server_stops(store, monkeypatch):
    doc_id = add(store, "w", "d")
    assert store.claim_next()["id"] == doc_id and store.claim_next() is None
    clock = store_module.time.time()
    for attempt in range(2, MAX_ATTEMPTS + 1):
        clock += store_module.LEASE + 1
        monkeypatch.setattr(store_module.time, "time", lambda: clock)
        assert store.claim_next()["attempts"] == attempt
    clock += store_module.LEASE + 1
    assert store.claim_next() is None
    failed = store.get_document(doc_id)
    assert failed["status"] == "failed" and "could not be processed" in failed["error"]


def test_a_document_deleted_while_it_is_read_leaves_nothing_behind(tmp_path, monkeypatch):
    dm = DocuMind(make_settings(tmp_path))
    doc = dm.add_file("gone.txt", b"This sentence will never be found.")
    embed = dm.embedder.embed
    monkeypatch.setattr(dm.embedder, "embed", lambda texts: dm.delete(doc["id"]) and None or embed(texts))
    assert dm.process_next()
    assert dm.store.get_chunks(doc["id"]) == [] and dm.store.list_documents() == []
    assert [p for p in (tmp_path).rglob("*") if doc["id"] in str(p) and p.is_file()] == []
    dm.close()


def test_reading_stops_when_the_document_is_deleted(tmp_path, monkeypatch):
    dm = DocuMind(make_settings(tmp_path))
    with pymupdf.open() as pdf:
        for n in range(30):
            pdf.new_page().insert_text((72, 72), f"Page {n + 1} describes the thirty steps of the plan in detail.")
        doc = dm.add_file("plan.pdf", pdf.tobytes())
    pages, monotonic = [], iter(range(1000))
    monkeypatch.setattr("documind.pipeline.time.monotonic", lambda: next(monotonic))  # every page reports its progress
    monkeypatch.setattr("documind.ingestion.pdf._parse_digital_page", lambda page, pno, *_: pages.append(pno) or (pno == 3 and dm.delete(doc["id"]) and None))
    assert dm.process_next()
    assert pages == [1, 2, 3] and dm.store.list_documents() == []
    assert [p for p in tmp_path.rglob("*") if doc["id"] in str(p) and p.is_file()] == []
    dm.close()


def test_a_long_document_says_how_long_it_will_take(store, monkeypatch):
    doc_id, clock = add(store, "w", "long.pdf"), iter([100, 110, 140])
    store.claim_next()
    monkeypatch.setattr("documind.pipeline.time.monotonic", lambda: next(clock))
    report, seen = DocuMind._reporter(None, store, doc_id), []
    for page in (0, 1, 4):
        report("read", page, 100, f"Page {page + 1} of 100 (scan, running OCR)")
        seen.append(store.get_document(doc_id)["detail"])
    assert seen[1] == "Page 2 of 100 (scan, running OCR)" and seen[2] == "Page 5 of 100, 16 min left"


def test_another_server_can_open_every_file(tmp_path, samples_dir):
    """With PostgreSQL, servers share documents and files. Each has its own local folder."""
    url = fresh_database()
    if not url:
        pytest.skip("needs PostgreSQL")
    one = DocuMind(make_settings(tmp_path / "one", database_url=url))
    two = DocuMind(make_settings(tmp_path / "two", database_url=url))
    doc = one.ingest_path(samples_dir / "clinical_trial_report.pdf")
    seen = two.get(doc["id"])
    assert two.file_path(seen).read_bytes() == (samples_dir / "clinical_trial_report.pdf").read_bytes()
    assert "912" in two.ask("How many adults were randomised?")["answer"]
    figure = next(c for c in two.get_chunks(seen) if c.figure_path)
    assert two.figure_path(figure, seen).stat().st_size > 1000 and two.page_image(seen, 1).exists()
    two.files.cache_mb = 0
    assert two.files.trim() == 0  # recently used files are left alone
    one.close(), two.close()


def test_uploads_stop_when_the_storage_is_full(tmp_path):
    """Passages count too: a short file full of text takes more room as passages than as a file."""
    dm = DocuMind(make_settings(tmp_path, total_storage_mb=1))
    doc = dm.add_file("first.txt", b"Water boils at 100 degrees Celsius at sea level.")
    assert dm.process(doc["id"])["status"] == "ready"
    dm.store.update_document(doc["id"], num_chunks=300)  # more than 1 MB
    with pytest.raises(LimitReached, match="storage is full"):
        dm.add_file("second.txt", b"Ice melts at 0 degrees Celsius.")
    dm.delete(doc["id"])
    assert dm.add_file("second.txt", b"Ice melts at 0 degrees Celsius.")["status"] == "queued"
    dm.close()
