# DocuMind AI

**Multimodal RAG system for document intelligence.** Upload reports, scans, slides and spreadsheets, ask in plain language, and get answers that link to the exact sentence, table row, chart bar or scanned line they came from.

**Live site: <https://documind-ai-6uhz.onrender.com>** (free hosting, so the first visit after a quiet spell takes about a minute to wake up)

[![Tests](https://github.com/vutkuriakshitha/documind-ai/actions/workflows/tests.yml/badge.svg)](https://github.com/vutkuriakshitha/documind-ai/actions/workflows/tests.yml)

![The hero animation: a scan line passes over three pages, a table, a chart and a paragraph lift out and join into one cited answer](docs/hero.gif)

## What it does

- **Reads documents the way people do.** PDF, scanned PDF, images, Word, PowerPoint, text, Markdown and CSV. It rebuilds tables, measures the values in charts, follows two-column layouts and runs OCR on scans.
- **Answers with evidence.** Every statement carries a numbered citation. Press it and the source slides open at the right page while a highlight sweeps across the passage.
- **Explains itself.** Each source shows how closely it matched on meaning and on keywords. When the documents don't cover a question, it says so instead of guessing.
- **Costs nothing to run.** The embedding model (23 MB) ships in this repository and answers are assembled from exact passages, so no API key, GPU or paid service is needed. It fits in 512 MB of memory.
- **Keeps visitors apart.** In public mode every browser gets its own private workspace, uploads are deleted after 24 hours, and rate limits apply.

| The workspace | Use cases, with real answers |
| --- | --- |
| ![Document library on the left, chat in the middle, source viewer with a highlighted passage on the right](docs/app.png) | ![Tabs for education, healthcare, research and enterprise](docs/landing-use-cases.png) |

## Architecture

```mermaid
flowchart LR
    subgraph Browser
        L[Landing page]
        W[Workspace<br/>library, chat, source viewer]
    end

    subgraph Server[FastAPI server]
        API[REST and server-sent events<br/>private workspaces, rate limits]

        subgraph Ingest[1. Understand]
            P[Parsers<br/>PDF, DOCX, PPTX, text, CSV]
            O[OCR<br/>scans and photos]
            T[Tables and chart values]
            C[Chunker<br/>sentence and row aware]
        end

        subgraph Retrieve[2. Retrieve]
            D[Dense search<br/>MiniLM, 8-bit ONNX]
            B[Keyword search<br/>BM25]
            F[Rank fusion, relevance gate,<br/>diversity]
        end

        subgraph Answer[3. Answer]
            G[Answer builder<br/>exact passages with citations]
            X[Locator<br/>finds the words on the page]
        end

        S[(SQLite and files<br/>chunks, vectors, layouts, page images)]
    end

    W -- upload --> API
    API --> P --> C
    P --> O --> C
    P --> T --> C
    C --> S
    W -- question --> API
    API --> D & B
    S --> D & B
    D & B --> F --> G
    G -- streamed answer --> W
    W -- press a citation --> X
    X -- page and highlight --> W
```

**From a question to a highlight**

1. The question is embedded and compared with every passage the visitor can see. BM25 scores the same passages on exact words.
2. Reciprocal rank fusion merges both lists. A relevance gate drops weak matches, so unrelated questions return nothing. Maximal marginal relevance removes near-duplicates.
3. The answer builder ranks sentences, table rows and chart points inside the best passages, quotes the strongest one first and cites it.
4. When a citation is pressed, the locator finds the claim on the page: line boxes for text, the row for a table, the bar for a chart, OCR word boxes for a scan.

An optional language model can write the answers instead of quoting (set `ANTHROPIC_API_KEY`). It uses a paid API, so it is off by default and the hosted site does not use it.

## Run it

**With Docker**

```bash
docker compose up --build
```

**With Python 3.10 or newer**

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m documind
```

Open <http://localhost:8000>. Six sample documents are indexed on first start. If [Tesseract](https://tesseract-ocr.github.io/) is installed it is used for OCR, otherwise RapidOCR takes over.

**Command line**

```bash
python -m documind.cli ingest report.pdf slides.pptx
python -m documind.cli ask "What were the main risks?"
```

Every setting is optional and listed in [.env.example](.env.example). The interactive API reference is at `/docs`.

## Host it for free

[render.yaml](render.yaml) describes the service for [Render](https://render.com): one Docker web service on the free plan. The sample library is indexed while the image is built, so a new container answers straight away. Free services sleep after 15 minutes without visitors, and the first visit after that takes about a minute. Free services have no permanent disk either, so uploads are cleared when the service restarts.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

Latest run: **99 passed, 0 failed** (Python 3.12, about 10 seconds). The same suite runs on GitHub for every push.

| File | Covers | Result |
| --- | --- | --- |
| `test_answers.py` | End to end answers: right fact, right file, right highlight, honest refusals, follow-ups | 26 passed |
| `test_viewer.py` | Evidence location for text, tables, charts, scans, Word and slides | 6 passed |
| `test_api.py` | Upload to answer flow, private workspaces, limits, expiry, security headers | 9 passed |
| `test_ingestion.py` | Parsing of every file type, OCR, tables, charts | 6 passed |
| `test_retrieval.py` | Search quality, filters, diversity | 10 passed |
| `test_generation.py` | Citations, follow-up queries, optional language model and its fallback | 7 passed |
| `test_chunking.py` | Sentence, table and overlap handling | 5 passed |
| `test_frontend.py` | No missing or external assets, landing page demos match live answers | 30 passed |

## Project layout

```
documind/            Python package
  ingestion/         parsers, OCR, tables, chart values
  chunking.py        sentence and row aware chunks
  embeddings.py      bundled MiniLM model on ONNX Runtime
  retrieval.py       hybrid search
  generation.py      cited answers
  viewer.py          page images and evidence locations
  pipeline.py        the service that ties it together
  api.py             HTTP API, workspaces, limits
frontend/            landing page and workspace, no build step
samples/             fictional documents used by the demos and tests
scripts/             make_samples.py, record_demo.py
tests/
```

## Credits

[Manrope](https://github.com/sharanda/manrope) (SIL Open Font License), [all-MiniLM-L6-v2](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2) (Apache 2.0), [PyMuPDF](https://pymupdf.readthedocs.io/) (AGPL), [Tesseract](https://github.com/tesseract-ocr/tesseract) (Apache 2.0), [ONNX Runtime](https://onnxruntime.ai/) (MIT). The people, companies and results in the sample documents are fictional.
