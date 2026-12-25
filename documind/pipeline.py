"""DocuMind service: ties together ingestion, indexing, retrieval, answers and the source viewer."""

from __future__ import annotations

import hashlib
import logging
import re
import shutil
import threading
import time
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

import numpy as np

from .chunking import chunk_elements
from .config import Settings, get_settings
from .embeddings import get_embedder
from .generation import OVERVIEW_RE, Generator, contextualize_query
from .ingestion import SUPPORTED_EXTENSIONS, file_kind, parse_document
from .ingestion.base import Element, Progress, markdown_rows
from .ingestion.charts import describe_chart, read_chart_values
from .ingestion.ocr import ocr_image
from .ingestion.vision import caption_figure
from .llm import get_client
from .retrieval import HybridIndex, RetrievedChunk, tokenize
from .store import LOCAL, SAMPLES, ChunkRecord, Store, new_id
from .viewer import load_layout, locate, page_sizes, render_page, save_layout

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


class DocuMind:
    def __init__(self, settings: Settings | None = None):
        self.settings = s = settings or get_settings()
        self._copy_seed()
        s.ensure_dirs()
        self.store = Store(s.db_path)
        self.embedder = get_embedder(s.embedding_model_dir, s.threads)
        self.index = HybridIndex(self.store, self.embedder)
        self.generator = Generator(self.embedder, s.llm_model, s.llm_effort, s.llm_max_tokens)
        self._progress: dict[str, dict] = {}
        self._processing = threading.Lock()  # one document at a time keeps memory use predictable
        for doc in self.store.list_documents():  # interrupted by a restart
            if doc["status"] == "processing":
                self.store.update_document(doc["id"], status="queued")

    def _copy_seed(self) -> None:
        """Start from the data directory prepared at build time, if there is one."""
        s = self.settings
        if s.seed_dir and s.seed_dir.exists() and not s.db_path.exists():
            shutil.copytree(s.seed_dir, s.data_dir, dirs_exist_ok=True)
            log.info("Copied prepared data from %s", s.seed_dir)

    # ------------------------------------------------------------------ files on disk
    # Paths are stored relative to the data directory so that it can be moved or copied.
    def _path(self, stored: str) -> Path:
        path = Path(stored)
        return path if path.is_absolute() else self.settings.data_dir / path

    def file_path(self, doc: dict) -> Path:
        return self._path(doc["stored_path"])

    def figure_path(self, chunk: ChunkRecord) -> Path | None:
        return self._path(chunk.figure_path) if chunk.figure_path else None

    def _layout_path(self, doc_id: str) -> Path:
        return self.settings.layouts_dir / f"{doc_id}.json"

    # ------------------------------------------------------------------ ingestion
    def add_file(self, filename: str, data: bytes, workspace: str = LOCAL) -> dict:
        """Validate and store an uploaded file. Returns the document record (status 'queued')."""
        filename = Path(filename.replace("\\", "/")).name or "upload"
        kind = file_kind(filename)
        if not data:
            raise ValueError("The file is empty")
        if len(data) > self.settings.max_upload_mb * 1024 * 1024:
            raise ValueError(f"The file is larger than the {self.settings.max_upload_mb} MB limit")
        sha = hashlib.sha256(data).hexdigest()
        visible = self.visible(workspace) if workspace != SAMPLES else []
        existing = self.store.find_by_hash(sha, workspace) or next((d for d in visible if d["sha256"] == sha), None)
        if existing:
            raise DuplicateDocument(existing)
        if self.settings.public_mode and workspace != SAMPLES:
            if sum(d["workspace"] == workspace for d in visible) >= self.settings.max_docs_per_visitor:
                raise LimitReached(f"This demo keeps up to {self.settings.max_docs_per_visitor} documents. Remove one to add another.")
        stored = Path("uploads") / f"{new_id()}{Path(filename).suffix.lower()}"
        (self.settings.data_dir / stored).write_bytes(data)
        return self.store.add_document(filename=filename, file_type=kind, stored_path=stored.as_posix(), sha256=sha,
                                       size_bytes=len(data), workspace=workspace)

    def _report(self, doc_id: str) -> Progress:
        def report(stage: str, done: int, total: int, detail: str = "") -> None:
            start, end = STAGES[stage]
            share = done / total if total else 1.0
            self._progress[doc_id] = {"stage": stage, "progress": round(start + (end - start) * share, 3), "detail": detail}
        return report

    def process(self, doc_id: str) -> dict | None:
        """Parse, enrich, chunk and index a stored document."""
        with self._processing:
            doc = self.store.get_document(doc_id)
            if doc is None:  # deleted while waiting
                return None
            s, report, started = self.settings, self._report(doc_id), time.time()
            self.store.update_document(doc_id, status="processing", error=None)
            report("read", 0, 1)
            try:
                parsed = parse_document(self.file_path(doc), enable_ocr=s.enable_ocr, ocr_backend=s.ocr_backend,
                                        min_text_chars=s.min_text_chars_for_digital_page, min_image_size=s.min_image_size,
                                        max_pages=s.max_pages, progress=report)
                figures = self._enrich_figures(doc_id, parsed.elements, parsed.warnings, report)
                chunks = chunk_elements([e for e in parsed.elements if e.text.strip()], s.chunk_size, s.chunk_overlap)
                title = parsed.title or Path(doc["filename"]).stem.replace("_", " ").replace("-", " ").strip().capitalize()
                kept = [i for i, e in enumerate(parsed.elements) if e.text.strip()]
                rows = [{
                    "id": new_id(), "type": c.type, "text": c.text, "embed_text": c.embed_text(title), "page": c.page,
                    "section": c.section, "metadata": c.metadata,
                    "figure_path": figures.get(kept[c.element_index]) if c.element_index is not None else None,
                } for c in chunks]
                embeddings = np.zeros((len(rows), self.embedder.dimensions), dtype=np.float32)
                for i in range(0, len(rows), 16):
                    report("index", i, len(rows), f"Passage {i + 1} of {len(rows)}")
                    embeddings[i : i + 16] = self.embedder.embed([r["embed_text"] for r in rows[i : i + 16]])
                if not rows:
                    parsed.warnings.append("No text, tables or figures could be read from this document")
                save_layout(self._layout_path(doc_id), parsed.ocr_words, parsed.blocks)
                if self.store.get_document(doc_id) is None:  # deleted while processing
                    self._remove_files(doc)
                    return None
                self.store.replace_chunks(doc_id, rows, embeddings)
                stats = dict(Counter(r["type"] for r in rows), processing_seconds=round(time.time() - started, 2))
                self.store.update_document(doc_id, status="ready", title=title, num_pages=parsed.num_pages,
                                           num_chunks=len(rows), stats=stats, warnings=parsed.warnings)
            except Exception as exc:
                log.exception("Processing failed for %s", doc["filename"])
                self.store.update_document(doc_id, status="failed", error=_friendly_error(exc))
            finally:
                self._progress.pop(doc_id, None)
            return self.store.get_document(doc_id)

    def _enrich_figures(self, doc_id: str, elements: list[Element], warnings: list[str], report: Progress) -> dict[int, str]:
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
            if el.image_bytes:
                stored = Path("figures") / doc_id / f"figure_{i}.png"
                path = s.data_dir / stored
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(el.image_bytes)
                paths[i] = stored.as_posix()
                if vision_on and done < s.max_figures_captioned_per_doc:
                    caption = caption_figure(el.image_bytes, s.llm_model, context)
                    if caption:
                        parts.insert(0, f"Figure description: {caption}")
                        el.metadata["captioned_by"] = "vision model"
                if s.enable_ocr and not el.metadata.pop("skip_ocr", False):
                    try:
                        read = ocr_image(el.image_bytes, backend=s.ocr_backend, sparse=True)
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
    def visible(self, workspace: str = LOCAL) -> list[dict]:
        """Documents a workspace can see, with live progress for those still processing."""
        docs = self.store.visible_documents(workspace)
        for d in docs:
            waiting = {"stage": "queued", "progress": 0.0, "detail": ""}
            d.update(self._progress.get(d["id"], waiting) if d["status"] in ("queued", "processing")
                     else {"stage": d["status"], "progress": 1.0, "detail": ""})
            d["sample"] = d["workspace"] == SAMPLES
        return docs

    def get(self, doc_id: str, workspace: str = LOCAL) -> dict | None:
        return next((d for d in self.visible(workspace) if d["id"] == doc_id), None)

    def get_chunk(self, chunk_id: str, workspace: str = LOCAL) -> tuple[ChunkRecord, dict] | None:
        chunk = self.store.get_chunk(chunk_id)
        doc = self.get(chunk.doc_id, workspace) if chunk else None
        return (chunk, doc) if doc else None

    def delete(self, doc_id: str, workspace: str = LOCAL) -> bool:
        """Delete a document. Samples are shared, so they are hidden for this workspace instead."""
        doc = self.get(doc_id, workspace)
        if doc is None:
            return False
        if doc["sample"]:
            self.store.hide_document(workspace, doc_id)
            return True
        self.store.delete_document(doc_id)
        self._remove_files(doc)
        return True

    def _remove_files(self, doc: dict) -> None:
        self.file_path(doc).unlink(missing_ok=True)
        self._layout_path(doc["id"]).unlink(missing_ok=True)
        for folder in (self.settings.figures_dir, self.settings.pages_dir):
            shutil.rmtree(folder / doc["id"], ignore_errors=True)

    def purge_expired(self, now: float | None = None) -> int:
        """Remove visitors' uploads older than the time limit (public hosting only)."""
        if not self.settings.public_mode:
            return 0
        cutoff = (now or time.time()) - self.settings.upload_ttl_hours * 3600
        expired = [d for d in self.store.list_documents()
                   if d["workspace"] != SAMPLES and d["created_at"] < cutoff and d["status"] != "processing"]
        for d in expired:
            self.store.delete_document(d["id"])
            self._remove_files(d)
        return len(expired)

    # ------------------------------------------------------------------ source viewer
    def view(self, doc: dict) -> dict:
        """Everything the viewer needs to lay out a document."""
        blocks = load_layout(self._layout_path(doc["id"]))["blocks"]
        base = {"id": doc["id"], "filename": doc["filename"], "title": doc["title"], "file_type": doc["file_type"]}
        if blocks:
            figures = {c.metadata["block"]: c.id for c in self.store.get_chunks(doc["id"]) if c.type == "figure" and c.figure_path and "block" in c.metadata}
            return {**base, "view": "flow", "slides": doc["file_type"] == "pptx", "num_pages": doc["num_pages"],
                    "blocks": [{**b, "text": " ".join(b["text"].split()), "figure_chunk": figures.get(b["id"])} for b in blocks]}
        sizes = page_sizes(str(self.file_path(doc)), doc["file_type"])
        return {**base, "view": "page", "num_pages": len(sizes), "pages": [{"width": w, "height": h} for w, h in sizes]}

    def page_image(self, doc: dict, page: int) -> Path:
        return render_page(self.file_path(doc), doc["file_type"], page, self.settings.pages_dir / doc["id"])

    def locate(self, chunk: ChunkRecord, doc: dict, claim: str = "") -> dict:
        layout = load_layout(self._layout_path(doc["id"]))
        found = locate(chunk, doc["file_type"], self.file_path(doc), layout, claim, self.embedder.embed)
        return {**found, "doc_id": doc["id"], "filename": doc["filename"], "type": chunk.type, "section": chunk.section}

    # ------------------------------------------------------------------ querying
    def search(self, query: str, top_k: int | None = None, doc_ids: list[str] | None = None, workspace: str = LOCAL) -> list[RetrievedChunk]:
        s = self.settings
        allowed = {d["id"] for d in self.visible(workspace)}
        if doc_ids:
            allowed &= set(doc_ids)
        return self.index.search(query, top_k=top_k or s.top_k, doc_ids=sorted(allowed), candidate_pool=s.candidate_pool,
                                 mmr_lambda=s.mmr_lambda, min_relevance=s.min_relevance)

    def doc_names(self, workspace: str = LOCAL) -> dict[str, str]:
        return {d["id"]: d["filename"] for d in self.visible(workspace)}

    def ask_stream(self, question: str, doc_ids: list[str] | None = None, history: list[dict] | None = None,
                   top_k: int | None = None, workspace: str = LOCAL) -> Iterator[dict]:
        names = self.doc_names(workspace)
        overview = self._overview_scope(question, doc_ids, workspace) if OVERVIEW_RE.search(question) else None
        if overview:
            results = self.index.representative(overview, 5)
            yield from self.generator.stream(question, results, names, history, retrieval_query=question, overview=True)
            return
        query = contextualize_query(question, history)
        results = self.search(query, top_k, doc_ids, workspace)
        yield from self.generator.stream(question, results, names, history, retrieval_query=query)

    def _overview_scope(self, question: str, doc_ids: list[str] | None, workspace: str) -> list[str]:
        """Which documents a request like "summarise the trial report" is about."""
        docs = [d for d in self.visible(workspace) if d["status"] == "ready" and (not doc_ids or d["id"] in doc_ids)]
        subject = set(tokenize(OVERVIEW_RE.sub(" ", question))) - set(tokenize("document file report paper slides deck library everything all give me please show tell key main"))
        if len(docs) > 1 and subject:
            shared = [len(subject & set(tokenize(re.sub(r"[_.-]", " ", d["filename"]) + " " + (d["title"] or "")))) for d in docs]
            if max(shared):
                return [docs[int(np.argmax(shared))]["id"]]
            return []  # about a topic rather than a document: use normal retrieval
        return [d["id"] for d in docs]

    def ask(self, question: str, doc_ids: list[str] | None = None, history: list[dict] | None = None,
            top_k: int | None = None, workspace: str = LOCAL) -> dict:
        final: dict = {}
        for event in self.ask_stream(question, doc_ids, history, top_k, workspace):
            if event["type"] == "done":
                final = {k: v for k, v in event.items() if k != "type"}
        return final

    def suggestions(self, doc_ids: list[str] | None = None, workspace: str = LOCAL, limit: int = 4) -> list[dict]:
        """Questions the visible documents can answer."""
        docs = [d for d in self.visible(workspace) if d["status"] == "ready" and (not doc_ids or d["id"] in doc_ids)]
        pools = []
        for d in docs:
            questions = SAMPLE_QUESTIONS.get(d["filename"]) if d["sample"] else self._questions_from_content(d)
            pools.append([{"question": q, "doc_id": d["id"], "filename": d["filename"]} for q in questions or []])
        # Take turns between documents so that every one is represented.
        return [pool[i] for i in range(max(map(len, pools), default=0)) for pool in pools if i < len(pool)][:limit]

    def _questions_from_content(self, doc: dict) -> list[str]:
        chunks = self.store.get_chunks(doc["id"])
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
        docs = self.store.list_documents()
        return {
            "documents": len(docs),
            "ready": sum(d["status"] == "ready" for d in docs),
            "chunks": sum(d["num_chunks"] or 0 for d in docs if d["status"] == "ready"),
            "embedder": self.embedder.name,
            "llm_available": self.generator.llm_available,
            "llm_model": self.settings.llm_model if self.generator.llm_available else None,
            "ocr": self.settings.enable_ocr,
            "public_mode": self.settings.public_mode,
            "max_upload_mb": self.settings.max_upload_mb,
            "upload_ttl_hours": self.settings.upload_ttl_hours if self.settings.public_mode else None,
        }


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
