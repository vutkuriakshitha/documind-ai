"""DocuMind service: ties together ingestion, indexing, retrieval, answers and the source viewer.

There are two libraries. The samples come with the program, are the same for everybody and live in
a small SQLite file next to it. People's own documents live in the main database."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import threading
import time
from collections import Counter, OrderedDict
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .chunking import chunk_elements
from .config import Settings, get_settings
from .db import SQLite, connect
from .embeddings import get_embedder
from .files import Files
from .generation import OVERVIEW_RE, Generator, contextualize_query
from .ingestion import SUPPORTED_EXTENSIONS, file_kind, parse_document
from .ingestion.base import Element, Progress, markdown_rows
from .ingestion.charts import describe_chart, read_chart_values
from .ingestion.ocr import ocr_image
from .ingestion.vision import caption_figure
from .llm import get_client
from .retrieval import HybridSearch, MemorySearch, PostgresSearch, RetrievedChunk
from .store import LOCAL, SAMPLES, ChunkRecord, Store, new_id
from .viewer import layout_json, load_layout, locate, page_sizes, render_page
from .words import tokenize

log = logging.getLogger(__name__)

# Processing stages in order, with the share of the progress bar each one covers.
STAGES = {"queued": (0.0, 0.0), "read": (0.02, 0.6), "extract": (0.6, 0.8), "index": (0.8, 0.98), "ready": (1.0, 1.0)}

# Questions offered for the bundled samples; other documents get questions from their own content.
SAMPLE_QUESTIONS = {
    "clinical_trial_report.pdf": ["How much did Glucora 20 mg reduce HbA1c?", "How common was nausea in the trial?", "How many adults were randomised?"],
    "urban_heat_study.pdf": ["How much cooler were streets with high tree cover?", "What were the limitations of the study?", "Which district was hottest?"],
    "quarterly_review.pptx": ["How much revenue came from Asia Pacific?", "Why did customer churn improve?", "How many employees were there in Q3 2026?"],
    "course_handbook.docx": ["What weight does the final exam carry?", "What is the penalty for late coursework?", "Who teaches the course?"],
    "it_policy.md": ["How long must passwords be?", "What should I do if I lose my laptop?"],
    "prescription_label.png": ["How often should amoxicillin be taken?"],
}


class DuplicateDocument(Exception):
    def __init__(self, existing: dict):
        super().__init__(f"'{existing['filename']}' is already in your library")
        self.existing = existing


class LimitReached(ValueError):
    """A public-hosting limit was hit."""


class Withdrawn(Exception):
    """The document was deleted, or sent back to the queue, while it was being read."""


@dataclass
class Library:
    store: Store
    files: Files


class DocuMind:
    def __init__(self, settings: Settings | None = None):
        self.settings = s = settings or get_settings()
        samples_dir = s.data_dir / "samples"
        if s.seed_dir and s.seed_dir.is_dir() and not samples_dir.exists():
            shutil.copytree(s.seed_dir, samples_dir)
            log.info("Copied the prepared samples from %s", s.seed_dir)
        self.db = connect(s.database, s.database_pool)
        self.store = Store(self.db)
        self.files = Files(s.data_dir, self.db if self.db.kind == "postgres" else None, s.file_cache_mb)
        self.own = Library(self.store, self.files)
        self.shared = Library(Store(SQLite(samples_dir / "library.sqlite3")), Files(samples_dir))
        self.embedder = get_embedder(s.embedding_model_dir, s.threads)
        self.index = HybridSearch(self.embedder, MemorySearch(self.shared.store),
                                  PostgresSearch(self.db) if self.db.kind == "postgres" else MemorySearch(self.store))
        self.generator = Generator(self.embedder, s)
        self._answers: OrderedDict[str, list[dict]] = OrderedDict()
        self._answers_lock = threading.Lock()
        for library in (self.shared, self.own):
            library.store.requeue_outdated(self.embedder.name)

    def _library(self, doc: dict) -> Library:
        return self.shared if doc["workspace"] == SAMPLES else self.own

    # ------------------------------------------------------------------ ingestion
    def add_file(self, filename: str, data: bytes, workspace: str = LOCAL, max_docs: int | None = None,
                 max_bytes: int | None = None, collection_id: str | None = None) -> dict:
        """Validate and store an uploaded file. Returns the document record (status 'queued')."""
        filename = Path(filename.replace("\\", "/")).name[:200] or "upload"
        kind = file_kind(filename)
        if not data:
            raise ValueError("The file is empty")
        if len(data) > self.settings.max_upload_mb * 1024 * 1024:
            raise ValueError(f"The file is larger than the {self.settings.max_upload_mb} MB limit")
        sha = hashlib.sha256(data).hexdigest()
        store, files, doc_id = self.store, self.files, new_id()
        if workspace == SAMPLES:
            store, files = self.shared.store, self.shared.files
            doc_id = hashlib.sha256(f"{filename}:{sha}".encode()).hexdigest()[:16]  # the same in every build, so saved chats keep working
        existing = store.find_by_hash(sha, workspace) or next((d for d in self.samples(workspace) if d["sha256"] == sha), None)
        if existing:
            raise DuplicateDocument(existing)
        if max_docs or max_bytes:
            used = store.usage(workspace)
            if max_docs and used["documents"] >= max_docs:
                raise LimitReached(f"You can keep up to {max_docs} documents. Remove one to add another.")
            if max_bytes and used["bytes"] + len(data) > max_bytes:
                raise LimitReached(f"This file doesn't fit in your {max_bytes // 1048576} MB of storage. Remove a document to make room.")
        room = self.settings.total_storage_mb * 1048576
        if room and files.total_bytes() + store.passage_bytes() + len(data) > room:
            raise LimitReached("DocuMind's storage is full at the moment. Please try again later.")
        key = f"uploads/{doc_id}{Path(filename).suffix.lower()}"
        files.save(key, data)
        return store.add_document(filename=filename, file_type=kind, stored_path=key, sha256=sha, size_bytes=len(data),
                                  workspace=workspace, doc_id=doc_id, collection_id=collection_id)

    def _reporter(self, store: Store, doc_id: str) -> Progress:
        """Saves progress where any server can read it, at most about once a second."""
        last = {"stage": "", "at": 0.0, "began": 0.0}

        def report(stage: str, done: int, total: int, detail: str = "") -> None:
            now = time.monotonic()
            if stage == last["stage"] and now - last["at"] < 0.8:
                return
            last.update(stage=stage, at=now, began=last["began"] if stage == last["stage"] else now)
            passed = now - last["began"]
            left = passed / done * (total - done) if done else 0
            if passed > 15 and left > 90:  # long enough to be worth knowing, and to make a fair guess
                detail = f"{detail.split(' (')[0]}, {round(left / 60)} min left"
            start, end = STAGES[stage]
            if not store.report_progress(doc_id, stage, round(start + (end - start) * (done / total if total else 1.0), 3), detail):
                raise Withdrawn(doc_id)
        return report

    def process_next(self) -> bool:
        """Process the next waiting document. False when there is none."""
        for library in (self.shared, self.own):
            doc = library.store.claim_next()
            if doc:
                self._process(library, doc)
                return True
        return False

    def process(self, doc_id: str) -> dict | None:
        """Process waiting documents until this one is done."""
        while True:
            doc = self.store.get_document(doc_id) or self.shared.store.get_document(doc_id)
            if doc is None or doc["status"] in ("ready", "failed"):
                return doc
            if not self.process_next():
                time.sleep(0.05)  # another thread or server has it

    def _process(self, library: Library, doc: dict) -> None:
        """Parse, enrich, chunk and index a stored document."""
        s, store, files, doc_id, started = self.settings, library.store, library.files, doc["id"], time.time()
        report, parsed = self._reporter(store, doc_id), None
        try:
            parsed = parse_document(files.path(doc["stored_path"]), enable_ocr=s.enable_ocr, ocr_backend=s.ocr_backend,
                                    min_text_chars=s.min_text_chars_for_digital_page, min_image_size=s.min_image_size,
                                    max_pages=s.max_pages, max_scans=s.max_ocr_per_doc, progress=report)
            figures = self._enrich_figures(doc_id, files, parsed.elements, parsed.warnings, report)
            chunks = chunk_elements([e for e in parsed.elements if e.text.strip()], s.chunk_size, s.chunk_overlap)
            title = parsed.title or Path(doc["filename"]).stem.replace("_", " ").replace("-", " ").strip().capitalize()
            kept = [i for i, e in enumerate(parsed.elements) if e.text.strip()]
            rows = [{
                # The same text in the same place keeps its id when a document is processed again.
                "id": hashlib.sha256(f"{doc_id}:{i}:{c.text}".encode("utf-8", "ignore")).hexdigest()[:16],
                "type": c.type, "text": c.text, "page": c.page, "section": c.section, "metadata": c.metadata,
                "figure_path": figures.get(kept[c.element_index]) if c.element_index is not None else None,
            } for i, c in enumerate(chunks)]
            embeddings = np.zeros((len(rows), self.embedder.dimensions), dtype=np.float32)
            for i in range(0, len(rows), 16):
                report("index", i, len(rows), f"Passage {i + 1} of {len(rows)}")
                embeddings[i : i + 16] = self.embedder.embed([c.embed_text(title) for c in chunks[i : i + 16]])
            if not rows:
                parsed.warnings.append("No text, tables or figures could be read from this document")
            layout = f"layouts/{doc_id}/{new_id()}.json"
            files.delete(f"layouts/{doc_id}/")
            files.save(layout, layout_json(parsed.ocr_words, parsed.blocks))
            stats = dict(Counter(r["type"] for r in rows), processing_seconds=round(time.time() - started, 2), layout=layout)
            if not store.finish_document(doc_id, rows, embeddings, self.embedder.name, title=title, num_pages=parsed.num_pages,
                                         stats=stats, warnings=parsed.warnings):
                self._remove_files(library, doc)  # deleted while it was being processed
        except Withdrawn:
            if store.get_document(doc_id) is None:
                self._remove_files(library, doc)
        except Exception as exc:
            log.exception("Processing failed for document %s", doc_id)
            store.update_document(doc_id, status="failed", error=_friendly_error(exc))
        finally:
            if parsed:
                parsed.pictures.close()

    def _enrich_figures(self, doc_id: str, files: Files, elements: list[Element], warnings: list[str], report: Progress) -> dict[int, str]:
        """OCR each figure, describe it with the vision model when available, and save its image.
        Returns stored image paths by element index."""
        s = self.settings
        paths: dict[int, str] = {}
        figures = [(i, e) for i, e in enumerate(elements) if e.type == "figure"]
        vision_on = s.enable_vision_captions and get_client() is not None
        for done, (i, el) in enumerate(figures):
            report("extract", done, len(figures), f"Figure {done + 1} of {len(figures)}")
            context = next((e.text for e in reversed(elements[:i]) if e.type == "text" and e.text.strip()), "")
            parts = [el.text.strip()] if el.text.strip() else []
            if el.image:
                paths[i] = f"figures/{doc_id}/figure_{i}{el.image.suffix}"
                files.save(paths[i], el.image.read_bytes())
                if vision_on and done < s.max_figures_captioned_per_doc:
                    caption = caption_figure(el.image, s.llm_model, context)
                    if caption:
                        parts.insert(0, f"Figure description: {caption}")
                        el.metadata["captioned_by"] = "vision model"
                if s.enable_ocr and not el.metadata.pop("skip_ocr", False) and done < s.max_ocr_per_doc:
                    try:
                        read = ocr_image(el.image, backend=s.ocr_backend, sparse=True)
                        if read.text.strip():
                            points = read_chart_values(read.words)
                            if points:
                                el.metadata["points"] = points
                                parts.append(describe_chart(points))
                            parts.append(f"Text found in figure: {' '.join(read.text.split())}")
                            el.metadata["ocr_confidence"] = round(read.confidence, 3)
                    except Exception as exc:
                        warnings.append(f"OCR failed on a figure: {exc}")
            if not parts and any(e.type == "ocr" and e.page == el.page for e in elements):
                el.text = ""  # a photographed page: its text is already indexed, so skip the bare image
                continue
            where = f" on page {el.page}" if el.page else ""
            label = f"Figure{where}" + (f' in section "{el.section}"' if el.section else "")
            if context:
                parts.append(f"Context near figure: {' '.join(context.split())[-200:]}")
            el.text = "\n".join([label, *parts])
        report("extract", 1, 1)
        return paths

    def ingest_path(self, path: str | Path, workspace: str = LOCAL) -> dict:
        path = Path(path)
        return self.process(self.add_file(path.name, path.read_bytes(), workspace)["id"])

    def missing_samples(self) -> list[str]:
        """Register bundled sample files that aren't stored yet. Returns the ids to process."""
        ids = []
        if self.settings.seed_samples and self.settings.samples_dir.is_dir():
            files_now = {f.name for f in self.settings.samples_dir.iterdir()}
            for old in self.shared.store.list_documents(SAMPLES):
                if old["filename"] not in files_now:
                    self.shared.store.delete_document(old["id"])
            # Oldest first in the list means last on screen, so add them in reverse.
            order = {name: i for i, name in enumerate(SAMPLE_QUESTIONS)}
            files = [f for f in self.settings.samples_dir.iterdir() if f.suffix.lower() in SUPPORTED_EXTENSIONS]
            for f in sorted(files, key=lambda f: order.get(f.name, 99), reverse=True):
                try:
                    ids.append(self.add_file(f.name, f.read_bytes(), SAMPLES)["id"])
                except DuplicateDocument:
                    pass
        return ids

    # ------------------------------------------------------------------ library
    def samples(self, workspace: str) -> list[dict]:
        """The samples that a workspace hasn't removed."""
        if not self.settings.seed_samples or workspace == SAMPLES:
            return []
        docs = self.shared.store.list_documents(SAMPLES)
        hidden = self.store.hidden(workspace) if docs else set()
        return [{**d, "sample": True} for d in docs if d["id"] not in hidden]

    def visible(self, workspace: str = LOCAL) -> list[dict]:
        """A workspace's own documents, then the samples."""
        if workspace == SAMPLES:
            return [{**d, "sample": True} for d in self.shared.store.list_documents(SAMPLES)]
        return [{**d, "sample": False} for d in self.store.list_documents(workspace)] + self.samples(workspace)

    def get(self, doc_id: str, workspace: str = LOCAL) -> dict | None:
        doc = self.store.get_document(doc_id)
        if doc:
            return {**doc, "sample": False} if doc["workspace"] == workspace else None
        return next((d for d in (self.samples(workspace) or self.visible(workspace)) if d["id"] == doc_id), None)

    def get_chunk(self, chunk_id: str, workspace: str = LOCAL) -> tuple[ChunkRecord, dict] | None:
        chunk = self.store.get_chunk(chunk_id) or self.shared.store.get_chunk(chunk_id)
        doc = self.get(chunk.doc_id, workspace) if chunk else None
        return (chunk, doc) if doc else None

    def get_chunks(self, doc: dict) -> list[ChunkRecord]:
        return self._library(doc).store.get_chunks(doc["id"])

    def file_path(self, doc: dict) -> Path:
        return self._library(doc).files.path(doc["stored_path"])

    def figure_path(self, chunk: ChunkRecord, doc: dict) -> Path | None:
        return self._library(doc).files.path(chunk.figure_path) if chunk.figure_path else None

    def delete(self, doc_id: str, workspace: str = LOCAL) -> bool:
        """Delete a document. Samples are shared, so they are hidden for this workspace instead."""
        doc = self.get(doc_id, workspace)
        if doc is None:
            return False
        if doc["sample"]:
            self.store.hide_document(workspace, doc_id)
            return True
        self.store.delete_document(doc_id)
        self._remove_files(self.own, doc)
        return True

    def delete_workspace(self, workspace: str) -> int:
        docs = self.store.list_documents(workspace)
        for doc in docs:
            self.store.delete_document(doc["id"])
            self._remove_files(self.own, doc)
        with self.db.tx() as t:
            t.run("DELETE FROM hidden WHERE workspace=?", (workspace,))
            t.run("DELETE FROM collections WHERE workspace=?", (workspace,))
        return len(docs)

    @staticmethod
    def _remove_files(library: Library, doc: dict) -> None:
        library.files.delete(doc["stored_path"], *(f"{folder}/{doc['id']}/" for folder in ("figures", "layouts", "pages")))

    # ------------------------------------------------------------------ source viewer
    def _layout(self, doc: dict) -> dict:
        key = doc["stats"].get("layout")
        return load_layout(self._library(doc).files.path(key)) if key else {"words": {}, "blocks": []}

    def view(self, doc: dict) -> dict:
        """Everything the viewer needs to lay out a document."""
        blocks = self._layout(doc)["blocks"]
        base = {"id": doc["id"], "filename": doc["filename"], "title": doc["title"], "file_type": doc["file_type"]}
        if blocks:
            figures = {c.metadata["block"]: c.id for c in self.get_chunks(doc) if c.type == "figure" and c.figure_path and "block" in c.metadata}
            return {**base, "view": "flow", "slides": doc["file_type"] == "pptx", "num_pages": doc["num_pages"],
                    "blocks": [{**b, "text": " ".join(b["text"].split()), "figure_chunk": figures.get(b["id"])} for b in blocks]}
        sizes = page_sizes(str(self.file_path(doc)), doc["file_type"])
        return {**base, "view": "page", "num_pages": len(sizes), "pages": [{"width": w, "height": h} for w, h in sizes]}

    def page_image(self, doc: dict, page: int) -> Path:
        files, key = self._library(doc).files, f"pages/{doc['id']}/{page}.webp"
        return files.cached(key) or files.cache(key, render_page(self.file_path(doc), doc["file_type"], page))

    def locate(self, chunk: ChunkRecord, doc: dict, claim: str = "") -> dict:
        found = locate(chunk, doc["file_type"], self.file_path(doc), self._layout(doc), claim, self.embedder.embed)
        return {**found, "doc_id": doc["id"], "filename": doc["filename"], "type": chunk.type, "section": chunk.section}

    # ------------------------------------------------------------------ querying
    def ready(self, workspace: str = LOCAL, doc_ids: list[str] | None = None) -> list[dict]:
        return [d for d in self.visible(workspace) if d["status"] == "ready" and (not doc_ids or d["id"] in doc_ids)]

    def search(self, query: str, top_k: int | None = None, doc_ids: list[str] | None = None, workspace: str = LOCAL) -> list[RetrievedChunk]:
        return self._search(query, self.ready(workspace, doc_ids), top_k)

    def _search(self, query: str, docs: list[dict], top_k: int | None = None) -> list[RetrievedChunk]:
        s = self.settings
        return self.index.search(query, docs, top_k or s.top_k, s.candidate_pool, s.mmr_lambda, s.min_relevance)

    def doc_names(self, workspace: str = LOCAL) -> dict[str, str]:
        return {d["id"]: d["filename"] for d in self.visible(workspace)}

    def ask_stream(self, question: str, doc_ids: list[str] | None = None, history: list[dict] | None = None,
                   top_k: int | None = None, workspace: str = LOCAL, written: bool = True) -> Iterator[dict]:
        """Yield the answer as events. The same question about the same documents is answered from memory."""
        docs = self.ready(workspace, doc_ids)
        written = written and self.generator.llm_available
        about = [question.strip().lower(), sorted((d["id"], d["indexed_at"]) for d in docs), (history or [])[-6:], top_k, written]
        key = hashlib.sha256(json.dumps(about).encode()).hexdigest()
        with self._answers_lock:
            known = self._answers.get(key)
            if known:
                self._answers.move_to_end(key)
        if known:
            yield from known
            return
        events = []
        for event in self._answer(question, docs, history, top_k, written):
            events.append(event)
            yield event
        if self.settings.answer_cache and events and events[-1]["type"] == "done" and not events[-1]["notes"]:
            with self._answers_lock:
                self._answers[key] = events
                while len(self._answers) > self.settings.answer_cache:
                    self._answers.popitem(last=False)

    def _answer(self, question: str, docs: list[dict], history: list[dict] | None, top_k: int | None, written: bool) -> Iterator[dict]:
        names = {d["id"]: d["filename"] for d in docs}
        overview = self._overview_scope(question, docs) if OVERVIEW_RE.search(question) else None
        if overview:
            results = self.index.representative(overview, 5)
            return self.generator.stream(question, results, names, history, retrieval_query=question, overview=True, written=written)
        query = contextualize_query(question, history)
        return self.generator.stream(question, self._search(query, docs, top_k), names, history, retrieval_query=query, written=written)

    @staticmethod
    def _overview_scope(question: str, docs: list[dict]) -> list[dict]:
        """Which documents a request like "summarise the trial report" is about."""
        subject = set(tokenize(OVERVIEW_RE.sub(" ", question))) - set(tokenize("document file report paper slides deck library everything all give me please show tell key main"))
        if len(docs) > 1 and subject:
            shared = [len(subject & set(tokenize(re.sub(r"[_.-]", " ", d["filename"]) + " " + (d["title"] or "")))) for d in docs]
            if max(shared):
                return [docs[int(np.argmax(shared))]]
            return []  # about a topic rather than a document: use normal retrieval
        return docs

    def ask(self, question: str, doc_ids: list[str] | None = None, history: list[dict] | None = None,
            top_k: int | None = None, workspace: str = LOCAL, written: bool = True) -> dict:
        final: dict = {}
        for event in self.ask_stream(question, doc_ids, history, top_k, workspace, written):
            if event["type"] == "done":
                final = {k: v for k, v in event.items() if k != "type"}
        return final

    def suggestions(self, doc_ids: list[str] | None = None, workspace: str = LOCAL, limit: int = 4) -> list[dict]:
        """Questions the visible documents can answer."""
        pools = []
        for d in self.ready(workspace, doc_ids):
            questions = SAMPLE_QUESTIONS.get(d["filename"]) if d["sample"] else self._questions_from_content(d)
            pools.append([{"question": q, "doc_id": d["id"], "filename": d["filename"]} for q in questions or []])
        # Take turns between documents so that every one is represented.
        return [pool[i] for i in range(max(map(len, pools), default=0)) for pool in pools if i < len(pool)][:limit]

    def follow_ups(self, reply: dict, asked: list[str], workspace: str = LOCAL, limit: int = 3) -> list[str]:
        """What someone could ask next: other questions that the cited documents can answer."""
        cited = [s["doc_id"] for s in reply.get("sources", []) if s["n"] in reply.get("citations", [])]
        said = [set(tokenize(q)) for q in asked]
        out = []
        for s in self.suggestions(list(dict.fromkeys(cited)), workspace, 12) if cited else []:
            words = set(tokenize(s["question"]))
            if not any(words and len(words & x) / len(words) > 0.6 for x in said) and s["question"] not in out:
                out.append(s["question"])
        return out[:limit]

    def _questions_from_content(self, doc: dict) -> list[str]:
        chunks = self.get_chunks(doc)
        questions = []
        for c in chunks:
            rows = markdown_rows(c.text) if c.type == "table" else []
            if len(rows) > 1 and len(rows[0]) > 1 and rows[0][1] and rows[1][0] and len(rows[1][0].split()) <= 8 and not rows[1][0][0].isdigit():
                measure, subject = rows[0][1], rows[1][0]
                if any(re.search(r"[(%]", r[0]) for r in rows[1:] if r[0]):  # the rows are the measures
                    measure, subject = re.sub(r"\s*\([^)]*\)", "", rows[1][0]), rows[0][-1]
                questions.append(f"What is the {_in_sentence(measure)} for {subject}?")
                break
        title = set(tokenize(doc["title"] or ""))
        sections = []
        for c in chunks:
            name = re.sub(r"^(?:(?:appendix|annex|chapter|section|part)\b[^:]{0,6}:|[\d.\s)]+)\s*", "", c.section or "", flags=re.I).strip(" :.-")
            if 3 < len(name) < 60 and name not in sections and not (title and title <= set(tokenize(name))) and "?" not in name:
                sections.append(name)
        questions += [f"What does it say about {_in_sentence(n)}?" for n in sections[:3]]
        return ["Summarise the key points"] + questions if chunks else []

    def status(self) -> dict:
        s = self.settings
        return {
            "samples": sum(d["status"] == "ready" for d in self.shared.store.list_documents(SAMPLES)),
            "database": self.db.kind,
            "embedder": self.embedder.name,
            "written_answers": self.generator.llm_available,
            "ocr": s.enable_ocr,
            "public_mode": s.public_mode,
            "max_upload_mb": s.max_upload_mb,
            "max_pages": s.max_pages,
            "max_scanned_pages": min(s.max_ocr_per_doc, s.max_pages),
            "upload_ttl_hours": s.upload_ttl_hours if s.public_mode else None,
        }

    def close(self) -> None:
        self.shared.store.close()
        self.store.close()


def _in_sentence(label: str) -> str:
    """A heading or column name as it would be written inside a sentence: "Results" but "HbA1c"."""
    first = label.split(" ")[0]
    return label[0].lower() + label[1:] if first.istitle() and first.isalpha() else label


def _friendly_error(exc: Exception) -> str:
    if isinstance(exc, ValueError):
        return str(exc)
    if "cannot open broken document" in str(exc).lower() or type(exc).__name__ in ("FileDataError", "PackageNotFoundError", "BadZipFile", "UnidentifiedImageError"):
        return "This file looks damaged or isn't the type its name suggests"
    return f"{type(exc).__name__}: {exc}"
