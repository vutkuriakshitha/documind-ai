"""Measure how DocuMind behaves with many people and many documents.

    python scripts/load_test.py site http://localhost:8000 --people 50 --seconds 20
    python scripts/load_test.py search postgresql://user:password@localhost/test --libraries 200 --passages 500

`site` acts like visitors who open the app and then ask about the sample documents, one question after
another. Start the server with DOCUMIND_QUESTIONS_PER_MINUTE=100000, or its rate limit is what
gets measured. `search` fills an empty database with made-up passages and times searches in it.
"""
from __future__ import annotations

import argparse
import asyncio
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

QUESTIONS = [
    "How much did Glucora 20 mg reduce HbA1c?", "How many adults were randomised?", "How common was nausea in the trial?", "Which district was hottest?",
    "How much cooler were streets with high tree cover?", "What were the limitations of the study?", "How much revenue came from Asia Pacific?",
    "How many employees were there in Q3 2026?", "Why did customer churn improve?", "What weight does the final exam carry?", "What is the penalty for late coursework?",
    "Who teaches the course?", "How long must passwords be?", "What should I do if my laptop is stolen?", "How often should the capsules be taken?",
]


def report(name: str, times: list[float], seconds: float | None = None) -> None:
    times = sorted(times)
    at = lambda share: times[min(len(times) - 1, int(len(times) * share))] * 1000  # noqa: E731
    rate = f"{len(times) / seconds:8.1f} per second" if seconds else ""
    print(f"  {name:<34} {len(times):>6} calls   median {at(0.5):7.0f} ms   95% under {at(0.95):7.0f} ms   slowest {times[-1] * 1000:7.0f} ms {rate}")


async def site(url: str, people: int, seconds: float, repeat: float) -> None:
    import httpx

    answers, pages, failures = [], [], []

    async def visitor(number: int) -> None:
        rng = random.Random(number)
        async with httpx.AsyncClient(base_url=url, timeout=60, headers={"X-Forwarded-For": f"10.{number // 250}.{number % 250}.1"}) as client:
            await asyncio.sleep(rng.random())
            started = time.perf_counter()
            for path in ("/app", "/api/account", "/api/documents", "/api/collections", "/api/chats"):
                await client.get(path)
            pages.append(time.perf_counter() - started)
            while time.perf_counter() < end:
                question = rng.choice(QUESTIONS)
                if rng.random() > repeat:  # a wording nobody used before can't come from the cache
                    question = f"{question[:-1]}, visitor {number}-{rng.randrange(10**6)}?"
                started = time.perf_counter()
                try:
                    reply = await client.post("/api/ask", json={"question": question})
                    reply.raise_for_status()
                    answers.append(time.perf_counter() - started)
                except httpx.HTTPError as error:
                    failures.append(repr(error)[:90])
                    await asyncio.sleep(0.5)

    end = time.perf_counter() + seconds + 1
    await asyncio.gather(*(visitor(n) for n in range(people)))
    print(f"{people} people asking at the same time, {repeat:.0%} repeated questions")
    report("open the app (5 requests)", pages)
    report("answers", answers, seconds)
    print(f"  failures: {len(failures)}", *sorted(set(failures))[:3])


def search(database: str, libraries: int, passages: int) -> None:
    """Time searches in one library while the database around it grows."""
    import numpy as np

    from documind.retrieval import HybridSearch, MemorySearch, PostgresSearch
    from documind.store import Store

    class MadeUpVectors:
        relevance_floor = 0.0

        def embed(self, texts: list[str]) -> np.ndarray:
            vectors = rng.standard_normal((len(texts), 384)).astype(np.float32)
            return vectors / np.linalg.norm(vectors, axis=1, keepdims=True)

    rng, words = np.random.default_rng(1), [f"word{n}" for n in range(5000)]
    store, vectors = Store(database), MadeUpVectors()
    if store.db.kind != "postgres" or store.list_documents():
        sys.exit("Give this an empty PostgreSQL database: it fills it with made-up passages.")
    searcher = HybridSearch(vectors, MemorySearch(store), PostgresSearch(store.db))
    print(f"{passages} passages in each library")
    for number in range(1, libraries + 1):
        doc = store.add_document(filename=f"{number}.txt", file_type="txt", stored_path="", sha256=str(number), size_bytes=1, workspace=f"load-{number}")
        texts = [" ".join(words[i] for i in rng.zipf(1.3, 120) % len(words)) for _ in range(passages)]
        rows = [{"id": f"{doc['id']}-{i}", "type": "text", "text": text, "page": 1} for i, text in enumerate(texts)]
        store.finish_document(doc["id"], rows, vectors.embed(texts), "made up")
        if number in (max(1, libraries // 100), max(1, libraries // 10), libraries):
            store.db.run("ANALYZE chunks")
            times = []
            for _ in range(200):
                docs = store.list_documents(f"load-{rng.integers(1, number + 1)}")
                question = " ".join(words[i] for i in rng.integers(0, 300, 6))
                started = time.perf_counter()
                searcher.search(question, docs)
                times.append(time.perf_counter() - started)
            report(f"{number * passages:,} passages in total", times)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="what", required=True)
    p = sub.add_parser("site")
    p.add_argument("url")
    p.add_argument("--people", type=int, default=50)
    p.add_argument("--seconds", type=float, default=20)
    p.add_argument("--repeat", type=float, default=0.5, help="share of questions that somebody asked before")
    p = sub.add_parser("search")
    p.add_argument("database")
    p.add_argument("--libraries", type=int, default=200)
    p.add_argument("--passages", type=int, default=500)
    args = parser.parse_args()
    if args.what == "site":
        asyncio.run(site(args.url, args.people, args.seconds, args.repeat))
    else:
        search(args.database, args.libraries, args.passages)


if __name__ == "__main__":
    main()
