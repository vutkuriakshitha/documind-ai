"""Record the answers, passages and page images shown on the landing page.

Everything the landing page shows comes from DocuMind itself: this script asks the questions,
looks up the evidence and saves the results. Run it again after changing the samples or the
answering code:

    python scripts/record_demo.py
"""
from __future__ import annotations

import io
import json
import re
import sys
import tempfile
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from documind.config import Settings  # noqa: E402
from documind.pipeline import DocuMind  # noqa: E402
from documind.store import SAMPLES  # noqa: E402

IMAGES = ROOT / "frontend" / "img" / "pages"
OUTPUT = ROOT / "frontend" / "demo.json"

DOMAINS = {
    "education": ("course_handbook.docx", ["What weight does the final exam carry?", "What is the penalty for late coursework?", "Who teaches the course?"]),
    "healthcare": ("clinical_trial_report.pdf", ["How common was nausea in the trial?", "How much did Glucora 20 mg reduce HbA1c?", "How many adults were randomised?"]),
    "research": ("urban_heat_study.pdf", ["How much cooler were streets with high tree cover?", "Which district was hottest?", "What were the limitations of the study?"]),
    "enterprise": ("quarterly_review.pptx", ["How much revenue came from Asia Pacific?", "How many employees were there in Q3 2026?", "Why did customer churn improve?"]),
}

# One claim for each kind of evidence, used by the citation showcase.
PROOF = [
    ("text", "clinical_trial_report.pdf", 1, "Glucora 20 mg produced the largest reduction in HbA1c, a mean of 1.6 percentage points"),
    ("table", "clinical_trial_report.pdf", 1, "Body weight change (kg), Glucora 20 mg: -3.9"),
    ("figure", "clinical_trial_report.pdf", 2, "Glucora 20 mg: 1.6%"),
    ("ocr", "clinical_trial_report.pdf", 3, "Nausea was reported by 12% of patients on Glucora 20 mg and 4% of patients on placebo."),
]


def main() -> None:
    IMAGES.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        app = DocuMind(Settings(data_dir=Path(tmp), seed_samples=True, seed_dir=None, _env_file=None))
        for doc_id in app.missing_samples():
            app.process(doc_id)
        by_name = {d["filename"]: d for d in app.visible(SAMPLES)}

        docs, answers = {}, {}
        for domain, (filename, questions) in DOMAINS.items():
            doc = by_name[filename]
            view = app.view(doc)
            stem = Path(filename).stem
            docs[filename] = {**view, "id": filename, "images": []}
            for page in range(1, len(view.get("pages") or []) + 1):
                image = Image.open(io.BytesIO(app.page_image(doc, page).read_bytes()))
                image.thumbnail((1100, 1600))
                image.save(IMAGES / f"{stem}-{page}.webp", quality=82, method=6)
                docs[filename]["images"].append(f"{stem}-{page}.webp")
            for block in view.get("blocks") or []:
                if block["figure_chunk"]:
                    figure = Image.open(app.figure_path(app.store.get_chunk(block["figure_chunk"])))
                    figure.thumbnail((1100, 1600))
                    figure.save(IMAGES / f"{stem}-figure.webp", quality=82, method=6)
                    block["figure_chunk"] = f"{stem}-figure.webp"
            answers[domain] = []
            for question in questions:
                result = app.ask(question, [doc["id"]], workspace=SAMPLES)
                cited = [s for s in result["sources"] if s["n"] in result["citations"]]
                answers[domain].append({"question": question, "answer": result["answer"], "filename": filename, "confidence": result["confidence_label"],
                                        "sources": [{"n": s["n"], "type": s["type"], "page": s["page"], "section": s["section"], "filename": filename} for s in cited],
                                        "places": {s["n"]: locate(app, doc, s["chunk_id"], claim_for(result["answer"], s["n"])) for s in cited}})

        proof = []
        for kind, filename, page, claim in PROOF:
            chunk = next(c for c in app.store.get_chunks(by_name[filename]["id"]) if c.type == kind and c.page == page and key_figure(claim) in c.text)
            proof.append({"kind": kind, "filename": filename, "page": page, "place": locate(app, by_name[filename], chunk.id, claim)})

    OUTPUT.write_text(json.dumps({"docs": docs, "answers": answers, "proof": proof}, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    print(f"Wrote {OUTPUT.relative_to(ROOT)} ({OUTPUT.stat().st_size // 1024} KB) and {len(list(IMAGES.iterdir()))} page images")


def key_figure(claim: str) -> str:
    """The last number in a claim, which tells its passage from others on the page."""
    return re.findall(r"\d+(?:\.\d+)?", claim)[-1]


def claim_for(answer: str, n: int) -> str:
    """The sentence of an answer that carries citation n."""
    marker = f"[{n}]"
    line = next(part for part in answer.split("\n") if marker in part)
    return line.split(marker)[0].split("] ")[-1].replace("**", "").lstrip("- ")


def locate(app: DocuMind, doc: dict, chunk_id: str, claim: str) -> dict:
    place = app.locate(app.store.get_chunk(chunk_id), doc, claim)
    return {k: v for k, v in place.items() if k in {"view", "page", "quote", "passage", "exact"}}


if __name__ == "__main__":
    main()
