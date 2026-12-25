"""Command-line interface.

  python -m documind.cli ingest FILE [FILE...]
  python -m documind.cli ask "question" [--doc ID]
  python -m documind.cli search "query"
  python -m documind.cli list
  python -m documind.cli delete DOC_ID
  python -m documind.cli prepare           (index the sample library ahead of time)
"""

from __future__ import annotations

import argparse
import json
import logging
import sys

from .pipeline import DocuMind, DuplicateDocument


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="documind")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("ingest", help="Index one or more files")
    p.add_argument("files", nargs="+")
    p = sub.add_parser("ask", help="Ask a question")
    p.add_argument("question")
    p.add_argument("--doc", action="append", dest="doc_ids")
    p.add_argument("--json", action="store_true", help="Print the full JSON response")
    p = sub.add_parser("search", help="Show retrieved chunks with scores")
    p.add_argument("query")
    p.add_argument("-k", type=int, default=5)
    sub.add_parser("list", help="List documents")
    p = sub.add_parser("delete", help="Delete a document")
    p.add_argument("doc_id")
    sub.add_parser("prepare", help="Index the sample library, for example while building an image")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING)

    dm = DocuMind()
    if args.cmd == "ingest":
        for f in args.files:
            try:
                doc = dm.ingest_path(f)
            except DuplicateDocument as dup:
                print(f"skip  {f}: {dup}")
                continue
            except Exception as exc:
                print(f"error {f}: {exc}")
                continue
            print(f"{doc['status']:<6} {doc['filename']}  id={doc['id']} chunks={doc['num_chunks']} {doc['stats']}"
                  + (f"  error={doc['error']}" if doc["error"] else ""))
    elif args.cmd == "prepare":
        for doc_id in dm.missing_samples():
            doc = dm.process(doc_id)
            print(f"{doc['status']:<6} {doc['filename']}  {doc['stats']}")
            if doc["status"] != "ready":
                print(doc["error"])
                return 1
            pages = dm.view(doc).get("pages", [])
            for page in range(1, len(pages) + 1):
                dm.page_image(doc, page)
        dm.store.close()
    elif args.cmd == "list":
        for d in dm.store.list_documents():
            print(f"{d['id']}  {d['status']:<10} {d['num_chunks'] or 0:>4} chunks  {d['filename']}")
    elif args.cmd == "delete":
        print("deleted" if dm.delete(args.doc_id) else "not found")
    elif args.cmd == "search":
        names = dm.doc_names()
        for r in dm.search(args.query, top_k=args.k):
            c = r.chunk
            print(f"{r.score:.3f}  [{c.type}] {names.get(c.doc_id)} p.{c.page or '-'}  {r.explain()['matched_terms']}")
            print("       " + c.text[:200].replace("\n", " "))
    elif args.cmd == "ask":
        answer: dict = {}
        for event in dm.ask_stream(args.question, args.doc_ids):
            if event["type"] == "token":
                sys.stdout.write(event["text"])
                sys.stdout.flush()
            elif event["type"] == "reset":
                sys.stdout.write("\n[retrying]\n")
            elif event["type"] == "done":
                answer = event
        print("\n")
        if args.json:
            print(json.dumps(answer, indent=2, default=str))
        else:
            for n in answer.get("citations", []):
                s = answer["sources"][n - 1]
                print(f"[{n}] {s['filename']}" + (f", page {s['page']}" if s["page"] else "") + f" ({s['type']})")
            print(f"\nConfidence: {answer.get('confidence_label')} ({answer.get('confidence')})  mode={answer.get('mode')}")
            for note in answer.get("notes", []):
                print(f"Note: {note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
