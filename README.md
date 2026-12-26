# DocuMind AI

**Multimodal RAG system for document intelligence.** Upload reports, scans, slides and spreadsheets, ask in plain language, and get answers that link to the exact sentence, table row, chart bar or scanned line they came from.

**Live site: <https://documind-ai-6uhz.onrender.com>** (free hosting: awake from 6 am to 2 am Indian time; at night the first visit takes about a minute to wake it up)

[![Tests](https://github.com/vutkuriakshitha/documind-ai/actions/workflows/tests.yml/badge.svg)](https://github.com/vutkuriakshitha/documind-ai/actions/workflows/tests.yml)

![The hero animation: a scan line passes over three pages, a table, a chart and a paragraph lift out and join into one cited answer](docs/hero.gif)

## What it does

- **Reads documents the way people do.** PDF, scanned PDF, images, Word, PowerPoint, text, Markdown and CSV. It rebuilds tables, reads the values in bar charts, follows two-column layouts and runs OCR on scans.
- **Answers with evidence.** Every statement carries a numbered citation. Press it and the source slides open at the right page while a highlight sweeps across the passage.
- **Explains itself.** Each source shows how closely it matched on meaning and on keywords. When the documents don't cover a question, it says so instead of guessing.
- **Runs seven document tools.** Brief, compare, extract to table, timeline, quiz, flashcards and privacy check. Every line in their results has a source too.
- **Works as a public website.** Start as a guest, sign up to keep your files and chats, sort documents into collections, share a chat with a link, and use an API key from your own programs.
- **Costs nothing to run.** The embedding model (23 MB) ships in this repository and answers are assembled from exact passages, so no API key, GPU or paid service is needed. A server uses between 150 and 280 MB of memory, also while it reads a 400-page file.

| Ask and check the source | Seven tools, such as a timeline |
| --- | --- |
| ![Document library on the left, chat in the middle, source viewer with a highlighted passage on the right](docs/app.png) | ![A timeline built from several documents, with a source for every date](docs/tools.png) |

## Architecture

```mermaid
flowchart LR
    B[Browser<br/>landing page, app, account pages]
    K[Your program<br/>with an API key]
    N[Load balancer]

    subgraph Web[Web servers, any number of them]
        A[FastAPI<br/>accounts, limits, streaming]
        R[Hybrid search<br/>meaning + keywords, rank fusion]
        G[Answers and tools<br/>exact passages with citations]
        J[Background worker<br/>parse, OCR, tables, charts, embed]
    end

    subgraph PG[PostgreSQL with pgvector]
        U[(Accounts, sessions, chats)]
        Q[(Document queue)]
        V[(Passages, words, vectors)]
        F[(Files and page images)]
    end

    B --> N
    K --> N
    N --> A
    A -- question --> R --> G -- streamed answer --> A
    A -- upload --> Q
    Q --> J --> V
    J --> F
    R <--> V
    A <--> U
```

**From a question to a highlight**

1. The question becomes a vector (384 numbers that stand for its meaning). PostgreSQL compares it with every passage in the visitor's own library, and scores the same passages on exact words with BM25.
2. Reciprocal rank fusion merges both lists. A relevance gate drops weak matches, so unrelated questions return nothing. Maximal marginal relevance removes near-duplicates.
3. The answer builder ranks sentences, table rows and chart points inside the best passages, quotes the strongest one first and cites it.
4. When a citation is pressed, the locator finds the claim on the page: line boxes for text, the row for a table, the bar for a chart, OCR word boxes for a scan.

[docs/architecture.md](docs/architecture.md) explains each choice, what it costs and what I would change at a larger size.

## Does it scale?

The web servers keep nothing that another server would need, so capacity grows by adding servers. Measured with [scripts/load_test.py](scripts/load_test.py) on one 4-core machine that also ran PostgreSQL, nginx and the simulated visitors:

| 40 people asking at the same time, no repeated questions | 1 server | 3 servers |
| --- | --- | --- |
| Answers per second | 152 | 469 |
| Median time to a full answer | 258 ms | 81 ms |
| 95% of answers arrive within | 290 ms | 124 ms |
| Failed requests | 0 | 0 |

- One of the three servers was killed in the middle of a run: no visitor got an error.
- A search in a library of 500 passages takes 8 ms, whether the database holds 500 or 50,000 passages in total. In a library of 7,000 passages, about what a full account holds, it takes 54 ms.

Long documents were measured in a copy of the free live server, with 512 MB of memory and 0.15 of a CPU core. Memory hardly grows with the number of pages, because pages are read one at a time and pictures wait on disk:

| One document | Most memory used | Time on the free live site |
| --- | --- | --- |
| 40 pages of text | 145 MB | 1.5 minutes |
| 400 pages of text | 180 MB | 17 minutes |
| 40 pages with a large photo on each | 206 MB | 3.5 minutes |
| 100 scanned pages | 279 MB | about 45 minutes, estimated from 20 pages |

Everybody else can use the site meanwhile. In the copy, another person's 40-page file was ready in 2 minutes while the 100-page scan was being read. The live site accepts 400 pages per file, 100 of them scanned.

The speeds in the first table are for quoted answers. The free live site has only 0.15 of a CPU core, so it is much slower than this.

## Run it

**The complete site with Docker:** PostgreSQL, two web servers and nginx in front of them.

```bash
docker compose up --build
docker compose up --build --scale web=4   # more servers
```

**On your own computer with Python 3.10 or newer:** no database to install, everything is kept in a local folder.

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m documind
```

Open <http://localhost:8000>. Six sample documents are ready from the start. If [Tesseract](https://tesseract-ocr.github.io/) is installed it is used for OCR, otherwise RapidOCR takes over.

**Command line**

```bash
python -m documind.cli ingest report.pdf slides.pptx
python -m documind.cli ask "What were the main risks?"
```

**API**

```bash
curl https://documind-ai-6uhz.onrender.com/api/ask \
  -H "Authorization: Bearer YOUR_API_KEY" -H "Content-Type: application/json" \
  -d '{"question": "How much did Glucora 20 mg reduce HbA1c?"}'
```

The [API guide](https://documind-ai-6uhz.onrender.com/developers) has examples in curl, Python and JavaScript, and `/docs` lists every endpoint. Every setting is optional and explained in [.env.example](.env.example).

## Host it for free

[render.yaml](render.yaml) describes the web service for [Render](https://render.com). The database can be any PostgreSQL with the pgvector extension: set `DOCUMIND_DATABASE_URL` and the tables are created on first start. The live site uses the free plan of [Neon](https://neon.com), which is hosted PostgreSQL. Accounts, files and chats stay in the database when the web service restarts.

Free web services sleep after 15 minutes without visitors, and the next visitor waits about a minute or sees a 502 error. So the server visits its own address every 10 minutes during `DOCUMIND_AWAKE_HOURS`, and an [hourly check](.github/workflows/uptime.yml) wakes it in the morning and reports when the site is down. The hours are limited because Render's free plan has 750 hours a month for all services of an account: 20 hours a day use 620.

Forgotten passwords are reset with a link by email. Free web services can't use the normal email ports, so messages go through the web API of [Brevo](https://www.brevo.com), which has a free plan: set `BREVO_API_KEY`. Without it, people get a recovery code when they sign up.

Answers quote the documents word for word. To have a language model write them instead, still with citations, set `LLM_API_KEY` for any service that speaks the OpenAI format. If the model is busy, the quoted answer is used.

## Security and privacy

- Passwords are stored as scrypt hashes. Session tokens, API keys and password reset links are stored only as SHA-256 hashes. A reset link works once, for 30 minutes.
- Every query is limited to the visitor's own workspace, and tests check that nobody can reach another person's documents, pages or chats.
- Guest files are deleted after 24 hours. Deleting an account deletes its files, chats, links and keys at once.
- Rate limits cover sign-in attempts, uploads and questions. The pages load nothing from other sites.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
DOCUMIND_TEST_DATABASE_URL=postgresql://user:password@localhost/test python -m pytest   # the same tests on PostgreSQL
```

Latest run: **257 passed on PostgreSQL, 255 passed on SQLite and 2 skipped because they need PostgreSQL** (Python 3.12, about 20 seconds). GitHub runs both for every push.

| File | Covers | Tests |
| --- | --- | --- |
| `test_answers.py` | End to end answers: right fact, right file, right highlight, honest refusals, follow-ups | 26 |
| `test_mail.py` | Password reset by email: one use, expiry, no hints about who has an account, failures | 15 |
| `test_hosting.py` | Staying awake on free hosting | 6 |
| `test_accounts.py` | Sign-up, log-in, recovery, sessions, API keys, separate workspaces, deletion | 19 |
| `test_tools.py` | All seven document tools and their sources | 14 |
| `test_retrieval.py` | Search quality, filters, diversity, same scores in PostgreSQL and in memory | 12 |
| `test_api.py` | Upload to answer flow, limits, expiry, security headers | 9 |
| `test_generation.py`, `test_llm.py` | Citations, follow-up queries, optional language models and the fallback | 12 |
| `test_viewer.py`, `test_ingestion.py` | Every file type, OCR, tables, charts, large pictures, page limits, and where the evidence is on the page | 17 |
| `test_chats.py`, `test_queue.py`, `test_chunking.py` | Saved and shared chats, two servers sharing one queue, taking turns, passages | 19 |
| `test_frontend.py` | Links, icons, no outside assets, landing page demos match live answers | 108 |

## Project layout

```
documind/            Python package
  api/               HTTP API, pages, sign-in, rate limits, streaming
  ingestion/         parsers, OCR, tables, chart values
  chunking.py        sentence and row aware passages
  embeddings.py      bundled MiniLM model on ONNX Runtime
  retrieval.py       hybrid search, in PostgreSQL or in memory
  generation.py      cited answers
  tools.py           brief, compare, extract, timeline, quiz, flashcards, privacy check
  viewer.py          page images and evidence locations
  accounts.py        accounts, sessions, API keys
  chats.py           saved and shared chats
  jobs.py            background worker
  db.py              one interface for PostgreSQL and SQLite
frontend/            pages, styles and scripts, no build step
deploy/              nginx configuration for the Docker setup
samples/             fictional documents used by the demos and tests
scripts/             load_test.py, record_demo.py, make_samples.py
tests/
```

## Credits

[Manrope](https://github.com/sharanda/manrope) (SIL Open Font License), [all-MiniLM-L6-v2](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2) (Apache 2.0), [PyMuPDF](https://pymupdf.readthedocs.io/) (AGPL), [Tesseract](https://github.com/tesseract-ocr/tesseract) (Apache 2.0), [ONNX Runtime](https://onnxruntime.ai/) (MIT), [pgvector](https://github.com/pgvector/pgvector) (PostgreSQL License). The people, companies and results in the sample documents are fictional.
