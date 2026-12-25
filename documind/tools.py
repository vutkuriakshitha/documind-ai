"""Tools that work on whole documents: brief, compare, extract, timeline, quiz, flashcards, privacy check.

Like the answers, their results are assembled from the documents themselves. Nothing is made up, and
every item says which passage it came from. Each tool is a generator: it yields partial results while
it works, then a final event {"type": "result", "result": {...}}.
"""

from __future__ import annotations

import calendar
import hashlib
import random
import re
from collections.abc import Iterator
from dataclasses import dataclass, field

import numpy as np

from .chunking import split_sentences
from .generation import (DATE_RE, NAME_RE, VALUE_RE, YEAR_RE, Candidate, best_column, by_centrality, clean_heading, number_in, row_sentence, similar)
from .ingestion.base import markdown_rows
from .pipeline import DocuMind
from .retrieval import RetrievedChunk
from .store import ChunkRecord
from .words import STOPWORDS, tokenize

MAX_CELLS = 48  # documents x fields in one table


class ToolError(ValueError):
    """A request the tool can't carry out, with a message for the person."""


@dataclass
class Sources:
    """Numbers the passages a result refers to, in order of first use."""

    names: dict[str, str]
    items: list[dict] = field(default_factory=list)
    _numbers: dict[str, int] = field(default_factory=dict)

    def cite(self, chunk: ChunkRecord) -> int:
        if chunk.id not in self._numbers:
            self._numbers[chunk.id] = len(self.items) + 1
            self.items.append({"n": len(self.items) + 1, "chunk_id": chunk.id, "doc_id": chunk.doc_id, "filename": self.names[chunk.doc_id],
                               "type": chunk.type, "page": chunk.page, "section": chunk.section, "text": chunk.text[:600]})
        return self._numbers[chunk.id]


class Tools:
    def __init__(self, service: DocuMind):
        self.service = service
        self.generator, self.embed = service.generator, service.embedder.embed

    def run(self, tool: str, docs: list[dict], options: dict) -> Iterator[dict]:
        if tool not in TOOLS:
            raise ToolError("There is no such tool.")
        name, least, most = TOOLS[tool]
        if len(docs) < least:
            raise ToolError("Choose at least two documents to compare." if least == 2 else "Choose a document first.")
        if len(docs) > most:
            raise ToolError(f"Choose up to {most} documents for this tool.")
        sources = Sources({d["id"]: d["filename"] for d in docs})
        result: dict = {}
        for event in getattr(self, tool)(docs, options, sources):
            if event["type"] == "result":
                result = event["result"]
            else:
                yield event
        result = {"tool": tool, "name": name, "documents": [d["filename"] for d in docs], **result, "sources": sources.items}
        yield {"type": "result", "result": result}

    # ------------------------------------------------------------------ shared pieces
    def _candidates(self, chunk: ChunkRecord) -> list[Candidate]:
        """The sentences, table rows or chart values in a passage."""
        return self.generator.candidates([{"n": 0, "type": chunk.type, "section": chunk.section, "text": chunk.text}])

    def _passages(self, docs: list[dict], limit: int = 400) -> list[ChunkRecord]:
        share = max(limit // len(docs), 20)
        return [c for d in docs for c in self.service.get_chunks(d)[:share]]

    def _look_up(self, doc: dict, name: str) -> tuple[Candidate, ChunkRecord] | None:
        """What one document says about something, or None when it isn't covered. The name may be as
        short as "sample size", so it is also looked up in the words and sections documents use for it."""
        aspect = next((a for a in ASPECTS if a.names.search(name)), None)
        fits = _requirement(name, aspect)
        found: dict[str, ChunkRecord] = {}
        for query in filter(None, (name, aspect and aspect.words)):
            for r in self.service.index.search(query, [doc], 6, 20, 0.8, closest=True):
                found.setdefault(r.chunk.id, r.chunk)
        if aspect:
            for c in self.service.get_chunks(doc)[:200]:
                if aspect.sections and aspect.sections.search(c.section or "") or c.idx == 0 and aspect.opening:
                    found.setdefault(c.id, c)
        chunks = dict(enumerate(found.values(), start=1))
        candidates = [c for n, chunk in chunks.items() for c in self.generator.candidates([{"n": n, "type": chunk.type, "section": chunk.section, "text": chunk.text}])]
        fitting = [c for c in candidates if fits(" ".join(c.rows[c.row]) if c.rows else c.text)]

        # A section with that very name is the best place to look.
        asked = _core(set(tokenize(name)))
        for in_section in (lambda x: bool(asked) and asked <= set(tokenize(x)), lambda x: bool(aspect and aspect.sections and aspect.sections.search(x))):
            for pool in (fitting, candidates if aspect and aspect.sections else []):
                there = [c for c in pool if not c.rows and in_section(c.section or "") and len(c.text.split()) >= 5 and not _VAGUE.search(c.text)]
                if there:
                    best = min(there, key=lambda c: (c.n, c.position))
                    return best, chunks[best.n]
        candidates = fitting
        if not candidates:
            return None
        best = self.generator.rank(name, candidates, len(chunks))[0]
        if best.overlap >= 0.99 or best.similarity >= 0.45:
            return best, chunks[best.n]
        if aspect:
            ranked = self.generator.rank(aspect.words, candidates, len(chunks))
            hinted = next((c for c in ranked if aspect.prefer and aspect.prefer.search(c.text)), ranked[0])
            if hinted.similarity >= (0.05 if aspect.value else 0.34):
                return hinted, chunks[hinted.n]
        return (best, chunks[best.n]) if best.match >= 0.56 and best.similarity >= 0.3 else None

    def _topics(self, chunks: list[ChunkRecord], limit: int = 8) -> list[str]:
        """Phrases that describe the documents best: frequent ones whose meaning is close to the whole."""
        end = "."
        counts: dict[str, int] = {}
        shown: dict[str, str] = {}
        for c in chunks:
            if c.type not in ("text", "ocr"):
                continue
            for part in re.split(r"[.,;:()\[\]\n!?\"|]+", c.text):
                run: list[str] = []
                for word in [*part.split(), end]:
                    if re.fullmatch(r"[A-Za-z][A-Za-z0-9'-]+", word) and word.lower() not in STOPWORDS and word.lower() not in _DULL and not re.search(r"[a-z]{2}ly$", word):
                        run.append(word)
                        continue
                    if run and (re.search(r"[a-z]{2}ed$", run[-1]) or (run[-1].endswith("s") and re.fullmatch(r"an?|the|more|less|its|their|his|her|all|every|\d.*", word, re.I) and word != end)):
                        run.pop()  # "hypoglycaemia occurred" and "diabetes affects more" end in a verb
                    if 2 <= len(run) <= 3:
                        phrase = " ".join(run)
                        key = " ".join(tokenize(phrase))
                        counts[key] = counts.get(key, 0) + 1
                        shown.setdefault(key, phrase)
                    run = []
        keys = sorted(counts, key=lambda k: -counts[k])[:40]
        if not keys:
            return []
        vectors = self.embed([shown[k] for k in keys])
        centre = self.embed([c.text[:380] for c in chunks if c.type in ("text", "ocr")][:12]).mean(axis=0)
        scores = vectors @ centre + 0.08 * np.array([min(counts[k], 5) for k in keys])
        picked: list[int] = []
        for i in np.argsort(-scores):
            if all(float(vectors[i] @ vectors[j]) < 0.72 for j in picked):
                picked.append(int(i))
            if len(picked) == limit:
                break
        return [shown[keys[i]] for i in picked]

    # ------------------------------------------------------------------ brief
    def brief(self, docs: list[dict], options: dict, sources: Sources) -> Iterator[dict]:
        chunks = self._passages(docs, 200)
        if not chunks:
            raise ToolError("There is no text to work with in this document.")
        yield {"type": "status", "text": "Finding the key points"}
        points, seen = [], []
        found = self.service.index.representative(docs, 6 if len(docs) == 1 else 1)
        if len(docs) == 1:
            found.sort(key=lambda r: r.chunk.idx)
        sentences = []
        for r in found:
            options_ = [c for c in self._candidates(r.chunk) if len(c.text.split()) >= 5 and not _VAGUE.search(c.text) and not c.rows]
            # Slides have lines rather than sentences.
            if docs[0]["file_type"] != "pptx" and any(c.text.endswith(".") for c in options_):
                options_ = [c for c in options_ if c.text.endswith(".") and len(c.text.split()) >= 7]
            if options_:
                sentences.append((r.chunk.doc_id, (r.chunk, [c.text for c in options_]), self.embed([c.match_text for c in options_])))
        most = max(1, min(4, 6 // max(len(sentences), 1))) if len(docs) == 1 else 1
        for (chunk, texts), order in by_centrality(sentences):
            taken = 0
            for i in order:
                text = texts[i]
                if not any(similar(text, x) for x in seen):
                    seen.append(text)
                    taken += 1
                    points.append({"text": text, "n": sources.cite(chunk), "claim": text,
                                   "lead": clean_heading(chunk.section or "") if len(docs) == 1 else sources.names[chunk.doc_id]})
                if taken == most:
                    break
        yield {"type": "status", "text": "Picking out the numbers"}
        numbers = self._key_numbers(chunks, sources)
        dates = [e for e in self._events(chunks, sources, limit=5)]
        yield {"type": "result", "result": {
            "title": docs[0]["title"] or docs[0]["filename"] if len(docs) == 1 else f"{len(docs)} documents",
            "points": points, "numbers": numbers, "dates": dates, "topics": self._topics(chunks),
            "facts": {"pages": sum(d["num_pages"] or 0 for d in docs), "tables": sum(d["stats"].get("table", 0) for d in docs),
                      "figures": sum(d["stats"].get("figure", 0) for d in docs)}}}

    def _key_numbers(self, chunks: list[ChunkRecord], sources: Sources, limit: int = 4) -> list[dict]:
        """Sentences built around a number with a unit, closest to what the document is about."""
        found, everything = [], " ".join(c.text for c in chunks)
        for c in chunks:
            if c.type not in ("text", "ocr"):
                continue
            for cand in self._candidates(c):
                values = [m.group(1) for m in VALUE_RE.finditer(cand.text)]
                strong = [v for v in values if re.search(r"[%$£€°]|[a-z]", v, re.I)]
                strong.sort(key=everything.count)  # what is repeated everywhere is a name, not a finding
                if strong and 5 <= len(cand.text.split()) <= 34 and not re.match(r"^(table|figure|fig)\b", cand.text, re.I):
                    found.append((strong[0], cand.text, c))
        if not found:
            return []
        vectors = self.embed([text for _, text, _ in found[:80]])
        centre = self.embed([c.text[:380] for c in chunks[:12]]).mean(axis=0)
        out: list[dict] = []
        for i in np.argsort(-(vectors @ centre)):
            value, text, chunk = found[int(i)]
            if any(o["value"] == value or similar(o["text"], text) for o in out):
                continue
            out.append({"value": value, "text": text, "claim": text, "n": sources.cite(chunk)})
            if len(out) == limit:
                break
        return out

    # ------------------------------------------------------------------ compare and extract
    def compare(self, docs: list[dict], options: dict, sources: Sources) -> Iterator[dict]:
        topics = _clean_list(options.get("fields"), 6)
        if not topics:
            yield {"type": "status", "text": "Finding what they have in common"}
            topics = self._common_topics(docs)
            # Documents about different things can still be compared on what every report has.
            for general in _GENERAL:
                if len(topics) < 5 and sum(self._look_up(d, general) is not None for d in docs) >= 2:
                    topics.append(general)
        if not topics:
            raise ToolError("These documents don't seem to share a topic. Type what you want to compare, such as cost or duration.")
        yield from self._grid(docs, topics, sources, short=False)

    def extract(self, docs: list[dict], options: dict, sources: Sources) -> Iterator[dict]:
        fields = _clean_list(options.get("fields"), 8)
        if not fields:
            raise ToolError("Type at least one thing to look for, such as effective date or total amount.")
        if len(docs) * len(fields) > MAX_CELLS:
            raise ToolError(f"That is {len(docs) * len(fields)} values to find. Choose fewer documents or fields, up to {MAX_CELLS} values at a time.")
        yield from self._grid(docs, fields, sources, short=True)

    def _grid(self, docs: list[dict], fields: list[str], sources: Sources, short: bool) -> Iterator[dict]:
        columns, rows = fields, [d["filename"] for d in docs]
        yield {"type": "grid", "fields": columns, "documents": rows}
        cells: list[list[dict | None]] = [[None] * len(fields) for _ in docs]
        for i, doc in enumerate(docs):
            for j, name in enumerate(fields):
                found = self._look_up(doc, name)
                if found:
                    candidate, chunk = found
                    text = row_sentence(candidate, name) if candidate.rows else candidate.text
                    cells[i][j] = {"text": _short_value(name, candidate) if short else text, "claim": text, "n": sources.cite(chunk)}
                yield {"type": "cell", "document": i, "field": j, "cell": cells[i][j]}
        yield {"type": "result", "result": {"fields": columns, "cells": cells}}

    def _common_topics(self, docs: list[dict], limit: int = 5) -> list[str]:
        """Section headings and phrases of one document that the others also write about."""
        per_doc = []
        for d in docs:
            chunks = self.service.get_chunks(d)[:80]
            headings = [clean_heading(re.sub(r"^[\d.\s)]+", "", c.section or "")).strip(" :.-") for c in chunks]
            headings = [h for h in dict.fromkeys(headings) if 3 < len(h) < 50 and not similar(h, d["title"] or "")]
            per_doc.append((headings[:12] + self._topics(chunks, 6), self.embed([c.text[:380] for c in chunks[:40]])))
        names = list(dict.fromkeys(n for topics, _ in per_doc for n in topics))
        if not names:
            return []
        vectors = self.embed(names)
        covered = np.min([(vectors @ passages.T).max(axis=1) for _, passages in per_doc], axis=0)  # by the document that says least about it
        picked: list[int] = []
        for i in np.argsort(-covered):
            if covered[i] < 0.34 or len(picked) == limit:
                break
            if all(float(vectors[i] @ vectors[j]) < 0.6 for j in picked):
                picked.append(int(i))
        return [names[i] for i in picked]

    # ------------------------------------------------------------------ timeline
    def timeline(self, docs: list[dict], options: dict, sources: Sources) -> Iterator[dict]:
        yield {"type": "status", "text": "Looking for dates"}
        events = self._events(self._passages(docs), sources, limit=40)
        yield {"type": "result", "result": {"events": events}}

    def _events(self, chunks: list[ChunkRecord], sources: Sources, limit: int) -> list[dict]:
        found: list[tuple[tuple, str, str, ChunkRecord]] = []
        for c in chunks:
            if c.type == "figure":
                continue
            for cand in self._candidates(c):
                text = row_sentence(cand, "") if cand.rows else cand.text
                for when, label in find_dates(" ".join(cand.rows[cand.row]) if cand.rows else cand.text):
                    if not any(w == when and similar(t, text) for w, _, t, _ in found):
                        found.append((when, label, text, c))
        found = sorted(found, key=lambda e: e[0])
        if len(found) > limit:  # exact dates say more than bare years
            keep = sorted(range(len(found)), key=lambda i: -sum(1 for part in found[i][0] if part))[:limit]
            found = [found[i] for i in sorted(keep)]
        return [{"date": "-".join(f"{p:02d}" for p in when if p), "label": label, "text": text, "claim": text, "n": sources.cite(c)} for when, label, text, c in found]

    # ------------------------------------------------------------------ quiz and flashcards
    def quiz(self, docs: list[dict], options: dict, sources: Sources) -> Iterator[dict]:
        yield {"type": "status", "text": "Writing questions"}
        count = min(max(int(options.get("count") or 5), 3), 10)
        chunks = self._passages(docs)
        dice = random.Random(hashlib.sha256("".join(c.id for c in chunks).encode() + str(options.get("round") or 0).encode()).digest())
        questions = [*self._table_questions(chunks, dice), *self._number_questions(chunks, dice), *self._name_questions(chunks, dice)]
        dice.shuffle(questions)
        picked, used = [], {}
        for q in sorted(questions, key=lambda q: used.get(q["chunk"].id, 0)):
            if used.get(q["chunk"].id, 0) >= 2 or any(similar(q["explanation"], p["explanation"]) for p in picked):
                continue
            used[q["chunk"].id] = used.get(q["chunk"].id, 0) + 1
            picked.append(q)
            if len(picked) == count:
                break
        if not picked:
            raise ToolError("There are too few facts in this document to make a quiz.")
        yield {"type": "result", "result": {"questions": [
            {"question": q["question"], "options": q["options"], "answer": q["options"].index(q["right"]), "explanation": q["explanation"],
             "claim": q["explanation"], "n": sources.cite(q["chunk"])} for q in picked]}}

    @staticmethod
    def _choices(right: str, others: list[str], dice: random.Random) -> list[str] | None:
        """Four options in random order, or None when there aren't enough different ones."""
        others = [o for o in dict.fromkeys(others) if o and o.lower() != right.lower()]
        if len(others) < 3:
            return None
        options = [right, *dice.sample(others, 3)]
        dice.shuffle(options)
        return options

    def _table_questions(self, chunks: list[ChunkRecord], dice: random.Random) -> list[dict]:
        out = []
        for c in chunks:
            chart = c.metadata.get("points") if c.type == "figure" else None
            rows = [["", ""], *[[str(name), str(value)] for name, value in (p[:2] for p in chart)]] if chart else markdown_rows(c.text) if c.type == "table" else []
            if len(rows) < 3:
                continue
            for j in range(1, len(rows[0])):
                for row in rows[1:]:
                    if j >= len(row) or not row[0] or not row[j] or len(row[0]) > 60:
                        continue
                    # Values of the same kind, from the same column or row, make fair wrong answers.
                    others = [r[j] for r in rows[1:] if j < len(r)] + row[1:]
                    options = self._choices(row[j], [o for o in others if _shape(o) == _shape(row[j])] + _nearby(row[j], dice), dice)
                    if options:
                        label = f"{row[0]}, {rows[0][j]}" if rows[0][j] else row[0]
                        out.append({"question": f"What does the {'chart' if chart else 'table'} show for {label}?", "options": options, "right": row[j],
                                    "chunk": c, "explanation": f"{label}: {row[j]}"})
        dice.shuffle(out)
        return out[:12]

    @staticmethod
    def _key_value(text: str, everything: str) -> re.Match | None:
        """The number most worth remembering: not part of a date or a code, and one that the document
        doesn't repeat everywhere, because "20 mg" all over a trial report is a name and not a finding."""
        dates = [m.span() for _, pattern in _DATES for m in pattern.finditer(text)]
        values = [m for m in VALUE_RE.finditer(text) if not YEAR_RE.match(m.group(1)) and len(m.group(1)) > 1
                  and not re.search(r"[\w/]-$|\bweek $", text[: m.start(1)], re.I) and not any(start <= m.start(1) < end for start, end in dates)]
        return min(values, key=lambda m: everything.count(m.group(1)), default=None)

    def _number_questions(self, chunks: list[ChunkRecord], dice: random.Random) -> list[dict]:
        out, everything = [], " ".join(c.text for c in chunks)
        for c in chunks:
            if c.type not in ("text", "ocr"):
                continue
            for cand in self._candidates(c):
                m = self._key_value(cand.text, everything)
                if m and 7 <= len(cand.text.split()) <= 36 and not _VAGUE.search(cand.text):
                    options = self._choices(m.group(1), _nearby(m.group(1), dice), dice)
                    if options:
                        out.append({"question": cand.text[: m.start(1)] + "_____" + cand.text[m.end(1) :], "options": options, "right": m.group(1),
                                    "chunk": c, "explanation": cand.text})
        return out

    def _name_questions(self, chunks: list[ChunkRecord], dice: random.Random) -> list[dict]:
        names: list[tuple[str, str, ChunkRecord]] = []
        for c in chunks:
            if c.type not in ("text", "ocr"):
                continue
            for cand in self._candidates(c):
                for m in re.finditer(r"(?<![.!?] )(?<!^)\b[A-Z][a-z]+(?: [A-Z][a-z]+)+\b", cand.text):
                    names.append((m.group(), cand.text, c))
        every = list(dict.fromkeys(n for n, _, _ in names))
        out = []
        for name, text, c in names:
            options = self._choices(name, every, dice)
            if options and 6 <= len(text.split()) <= 36:
                out.append({"question": text.replace(name, "_____", 1), "options": options, "right": name, "chunk": c, "explanation": text})
        return out

    def flashcards(self, docs: list[dict], options: dict, sources: Sources) -> Iterator[dict]:
        yield {"type": "status", "text": "Making cards"}
        cards: list[dict] = []
        passages, titles = self._passages(docs), [d["title"] or "" for d in docs]
        everything = " ".join(c.text for c in passages)

        def add(front: str, back: str, chunk: ChunkRecord, claim: str = "") -> None:
            if not any(similar(front, x["front"]) for x in cards):
                cards.append({"front": front, "back": back, "chunk": chunk, "claim": claim or back})

        for c in passages:
            if c.type == "table":
                rows = markdown_rows(c.text)
                for row in rows[1:4]:
                    if len(rows[0]) > 1 and row[0] and len(row) > 1 and row[-1] and rows[0][-1]:
                        add(f"{row[0]}, {rows[0][-1]}?", row[-1], c, f"{row[0]}, {rows[0][-1]}: {row[-1]}")
            elif c.type in ("text", "ocr"):
                sentences = [x.text for x in self._candidates(c) if not _VAGUE.search(x.text) and 6 <= len(x.text.split()) <= 40]
                rest = []
                for text in sentences:
                    m = re.match(r"^((?:The |An? )?[A-Z][\w\s-]{2,60}?) (is|are|was|were|means|refers to) (?:an?|the|one of) .{12,}$", text)
                    if m and len(m[1].split()) <= 6:
                        subject = m[1][0].lower() + m[1][1:] if m[1].split()[0] in ("The", "A", "An") else m[1]
                        add(f"What {m[2] if m[2] in ('is', 'are', 'was', 'were') else 'is'} {subject}?", text, c)
                    else:
                        rest.append(text)
                for text in rest[:6]:
                    m = self._key_value(text, everything)
                    if m:  # fill the gap
                        add(text[: m.start(1)] + "_____" + text[m.end(1) :], m.group(1), c, text)
                heading = clean_heading(re.sub(r"^[\d.\s)]+", "", c.section or "")).strip(" :.-")
                if rest and len(heading) > 3 and not any(similar(heading, t) for t in titles) and not any(card["chunk"] is c for card in cards):
                    add(f"What does it say about {heading[0].lower() + heading[1:] if heading[1:].islower() else heading}?", rest[0], c)
        if not cards:
            raise ToolError("There is too little text in this document to make cards.")
        yield {"type": "result", "result": {"cards": [{k: v for k, v in card.items() if k != "chunk"} | {"n": sources.cite(card["chunk"])} for card in cards[:12]]}}

    # ------------------------------------------------------------------ privacy check
    def privacy(self, docs: list[dict], options: dict, sources: Sources) -> Iterator[dict]:
        yield {"type": "status", "text": "Looking for personal details"}
        found, seen = [], set()
        for c in self._passages(docs, 1000):
            taken: list[tuple[int, int]] = []
            for kind, pattern, check in _PERSONAL:  # the most specific first: a card number also looks like a phone number
                for m in pattern.finditer(c.text):
                    value = m.group().strip()
                    if not check(value) or any(m.start() < end and start < m.end() for start, end in taken):
                        continue
                    taken.append(m.span())
                    if (kind, value) in seen:
                        continue
                    seen.add((kind, value))
                    line = next((s for s in split_sentences(c.text) if value in s), value)
                    found.append({"kind": kind, "value": _mask(value), "claim": " ".join(line.split()), "n": sources.cite(c)})
        yield {"type": "result", "result": {"found": found[:100], "passages": sum(d["num_chunks"] for d in docs)}}


TOOLS = {  # name, fewest and most documents
    "brief": ("Brief", 1, 8),
    "compare": ("Compare", 2, 4),
    "extract": ("Extract to table", 1, 12),
    "timeline": ("Timeline", 1, 12),
    "quiz": ("Quiz", 1, 6),
    "flashcards": ("Flashcards", 1, 6),
    "privacy": ("Privacy check", 1, 12),
}
_VAGUE = re.compile(r"^(table|figure|fig\.|appendix|prepared by|written by|it|this|these|those|they|he|she|both|also|such|that)\b|\?$", re.I)
_DULL = set("because whether also many much more most other such very well may one two three first second new used using use per via within between across during each every all any both "
            "however therefore see table figure page section came fell grew rose made took launched improved increased decreased reduced showed shows show found reported "
            "measured based including include includes run runs ran must should can through outside inside even assessed evaluate evaluates evaluated".split())


def _clean_list(value, limit: int) -> list[str]:
    items = value if isinstance(value, list) else re.split(r"[,;\n]", str(value or ""))
    return list(dict.fromkeys(x for i in items if (x := " ".join(str(i).split())[:80])))[:limit]


# ------------------------------------------------------------------ dates
_MONTHS = {name.lower(): i for i, name in enumerate(calendar.month_name) if name} | {name.lower(): i for i, name in enumerate(calendar.month_abbr) if name} | {"sept": 9}
_MONTH = "(" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\.?"
_DATES = [
    ("ymd", re.compile(r"\b((?:19|20)\d\d)-(\d\d)-(\d\d)\b")),
    ("dmy", re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH},?\s+((?:19|20)\d\d)\b", re.I)),
    ("mdy", re.compile(rf"\b{_MONTH}\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+((?:19|20)\d\d)\b", re.I)),
    ("d/m/y", re.compile(r"\b(\d{1,2})[/.](\d{1,2})[/.]((?:19|20)\d\d)\b")),
    ("my", re.compile(rf"\b{_MONTH},?\s+((?:19|20)\d\d)\b", re.I)),
    ("qy", re.compile(r"\bQ([1-4])[\s,-]+((?:19|20)\d\d)\b")),
    ("y", re.compile(r"\b(?:in|since|by|during|from|until|of|before|after)\s+((?:19|20)\d\d)\b", re.I)),
]


def find_dates(text: str) -> list[tuple[tuple[int, int, int], str]]:
    """Dates in a sentence as ((year, month, day), label). Month and day are 0 when not given."""
    out, taken = [], []
    for kind, pattern in _DATES:
        for m in pattern.finditer(text):
            if any(m.start() < end and start < m.end() for start, end in taken):
                continue
            g = m.groups()
            if kind == "ymd":
                y, mo, d = int(g[0]), int(g[1]), int(g[2])
            elif kind == "dmy":
                y, mo, d = int(g[2]), _MONTHS[g[1].lower()], int(g[0])
            elif kind == "mdy":
                y, mo, d = int(g[2]), _MONTHS[g[0].lower()], int(g[1])
            elif kind == "d/m/y":
                y, mo, d = int(g[2]), int(g[1]), int(g[0])
                if mo > 12:  # written month first
                    mo, d = d, mo
            elif kind == "my":
                y, mo, d = int(g[1]), _MONTHS[g[0].lower()], 0
            elif kind == "qy":
                y, mo, d = int(g[1]), int(g[0]) * 3 - 2, 0
            else:
                y, mo, d = int(g[0]), 0, 0
            if mo > 12 or d > 31 or (d and d > calendar.monthrange(y, mo)[1]):
                continue
            taken.append(m.span())
            label = f"Q{g[0]} {y}" if kind == "qy" else f"{d} {calendar.month_name[mo]} {y}" if d else f"{calendar.month_name[mo]} {y}" if mo else str(y)
            out.append(((y, mo, d), label))
    return out


# ------------------------------------------------------------------ short values for tables
_ASKS_DATE = re.compile(r"\b(date|when|deadline|due|expir\w+|start|starts|end|ends|effective|signed|issued)\b", re.I)
_ASKS_NUMBER = re.compile(r"\b(amount|total|price|cost|fee|salary|value|number|rate|percent\w*|size|weight|dose|revenue|budget|penalty|length|duration|count|score|age|change|growth|churn|how many|how much)\b", re.I)
_ASKS_PERSON = re.compile(r"\b(who|names?|authors?|instructor|teacher|lecturer|professor|inspector|manager|contact|signatory|patient|owner|lead|doctor|prescriber)\b", re.I)


_ASKS_CONTACT = re.compile(r"\b(e-?mail|phone|telephone|contact (details|number))\b", re.I)
_CONTACT = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+|\+?\d[\d ()-]{7,}\d")
_NUMBER_WORD = "one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|thirty"
_MONEY = re.compile(r"[$\u00a3\u20ac\u20b9]\s?\d[\d,.]*\d?(?:\s?(?:million|billion|M|bn|k|lakh|crore)\b)?|\b\d[\d,]*(?:\.\d+)?\s*(?:dollars|euros|pounds|rupees|USD|EUR|GBP|INR)\b", re.I)


@dataclass
class Aspect:
    """How documents tend to express something that people look for by a short name."""

    names: re.Pattern
    words: str  # what the sentence probably says
    sections: re.Pattern | None = None  # headings it is found under
    value: re.Pattern | None = None  # what the sentence must contain; the match is the short answer
    prefer: re.Pattern | None = None  # wording that marks the best of several sentences
    opening: bool = False  # often on the first page, whatever its words


def _aspect(names: str, words: str, sections: str = "", value: str | re.Pattern = "", prefer: str = "", opening: bool = False) -> Aspect:
    return Aspect(re.compile(rf"\b({names})\b", re.I), words, re.compile(rf"^[\d.\s)]*(?:{sections})\b", re.I) if sections else None,
                  re.compile(value, re.I) if isinstance(value, str) and value else value or None, re.compile(prefer, re.I) if prefer else None, opening)


ASPECTS = [
    _aspect("sample size|participants?|scale", "a total of people, patients, adults, sites, streets or samples were included, tested or measured", "",
            r"\b\d[\d,]*\s+(?:[a-z-]+\s+)?(?:adults|patients|participants|people|children|students|respondents|volunteers|subjects|women|men|streets|sites|wells|"
            r"samples|schools|hospitals|companies|customers|employees|households|farms|cities|papers|studies|images|records)\b",
            r"\btotal of\b|\b(?:enrolled|recruited|surveyed|sampled|participated)\b"),
    _aspect("duration|length|time period|period|how long", "it ran for a number of weeks, months or years, measured between two dates", "",
            rf"\b(?:\d+|{_NUMBER_WORD})[\s-](?:weeks?|months?|years?|days?|hours?)\b|\b(?:from|between)\s+\w+(?:\s+\d{{4}})?\s+(?:to|and|until)\s+\w+\s+(?:19|20)\d\d\b"),
    _aspect("authors?|who wrote.*|written by|prepared by", "written or prepared by", "",
            re.compile(r"(?:[A-Z]\. ?[A-Z][a-z]+(?:, | and )?){2,}|(?<=[Ww]ritten by )(?:[A-Z][\w.]*\s?){1,4}|(?<=[Pp]repared by )(?:the )?(?:[A-Z][\w.]*\s?){1,4}(?:team)?"
                       r"|(?<=[Aa]uthor: )(?:[A-Z][\w.]*\s?){1,4}|(?<=[Aa]uthors: ).{3,80}"), opening=True),
    _aspect("instructor|teacher|lecturer|professor", "the course is taught by Dr."),
    _aspect("limitations?|weakness(es)?", "limitations of the study, what was not recorded or covered", "limitations?|weaknesses",
            r"\blimit(?:ed|ations?)\b|\bnot (?:been )?(?:recorded|measured|tested|included|assessed|studied)\b"),
    _aspect("side effects?|safety|adverse events?", "adverse events such as nausea were reported by patients", "adverse|safety|side effects?"),
    _aspect("(main |key )?(findings?|results?|conclusions?|outcomes?|points?|message)", "in conclusion, the results show that it improved, reduced or was effective",
            "conclusions?|key (?:findings|points|takeaways)|main findings|findings|highlights|executive summary|summary|abstract"),
    _aspect("recommendations?|advice", "we recommend, it is recommended to", "recommendations?", r"\brecommend\w*|\bshould\b|\badvis\w+"),
    _aspect("methods?|approach|methodology|design", "how it was measured, estimated, compared and tested", "methods?|methodology|study design|approach|design"),
    _aspect("price|cost|fee|total amount|amount|budget", "costs, price to pay, total amount in dollars", "", _MONEY),
    _aspect("next steps?|plans?|future work", "plans to, will, next step", "next steps|outlook|future work", r"\b(?:will|plans? to|planned|next (?:step|quarter|year|month))\b"),
]
_GENERAL = ["Main finding", "Method", "Scale", "Time period", "Recommendation", "Next steps"]


def _core(words: set[str]) -> set[str]:
    """"main limitation" is about limitations."""
    return words - set(tokenize("main key overall total general")) or words


def _requirement(name: str, aspect: Aspect | None):
    """A date column needs a date in the sentence, a price needs an amount, and so on."""
    if aspect and aspect.value:
        return lambda text: bool(aspect.value.search(text))
    if _ASKS_CONTACT.search(name):
        return lambda text: bool(_CONTACT.search(text))
    if _ASKS_DATE.search(name) and re.search(r"\b(date|when|deadline|due|expir\w+|effective)\b", name, re.I):
        return lambda text: bool(find_dates(text) or DATE_RE.search(text))
    if _ASKS_PERSON.search(name):
        return lambda text: bool(NAME_RE.search(text))
    if _ASKS_NUMBER.search(name):
        return lambda text: any(not YEAR_RE.match(m.group(1)) for m in VALUE_RE.finditer(text))
    return lambda text: True


def _short_value(name: str, c: Candidate) -> str:
    """Just the date, number or name that was asked for, or the whole sentence."""
    if c.rows:
        header, row = c.rows[0], c.rows[c.row]
        column = best_column(header, name) or (1 if len(header) == 2 else None)
        if column and column < len(row) and row[column]:
            return row[column]
        return row_sentence(c, name)
    aspect = next((a for a in ASPECTS if a.names.search(name)), None)
    exact = aspect.value if aspect and aspect.value and not aspect.sections else _CONTACT if _ASKS_CONTACT.search(name) else None
    if exact and (m := exact.search(c.text)):
        return m.group().strip(" ,.")
    if _ASKS_DATE.search(name):
        dates = find_dates(c.text)
        if dates:
            return dates[0][1]
        m = DATE_RE.search(c.text)
        if m:
            return m.group()
    if _ASKS_PERSON.search(name):
        m = NAME_RE.search(c.text)
        if m:
            return re.match(r"[\w.]+(?:\s+[A-Z][\w-]+)*", c.text[m.start() :]).group()
    if _ASKS_NUMBER.search(name):
        values = [m.group(1) for m in VALUE_RE.finditer(c.text) if not YEAR_RE.match(m.group(1))]
        if len(values) == 1:
            return values[0]
    return c.text if len(c.text) <= 180 else c.text[:180].rsplit(" ", 1)[0] + "…"


# ------------------------------------------------------------------ wrong answers for quizzes
def _shape(value: str) -> str:
    """What is left without the digits: "%" for "12%", so that like is offered with like."""
    return re.sub(r"[\d.,\s+\u2212-]+", "", value) if number_in(value) is not None else "words"


def _nearby(value: str, dice: random.Random) -> list[str]:
    """Believable numbers in the same format: 1.6 mg -> 0.9 mg, 2.1 mg, ..."""
    m = re.search(r"\d+(?:,\d{3})*(?:\.\d+)?", value)
    if not m:
        return []
    digits = m.group()
    number, places = float(digits.replace(",", "")), len(digits.partition(".")[2])
    out = []
    for factor in dice.sample([0.4, 0.5, 0.65, 0.75, 1.25, 1.4, 1.6, 2.0], 6):
        changed = number * factor
        if places == 0 and number >= 50:  # round numbers stay round
            step = 100 if number >= 1000 and number % 100 == 0 else 10 if number % 10 == 0 else 5 if number % 5 == 0 else 1
            changed = round(changed / step) * step
        text = f"{changed:,.{places}f}" if "," in digits else f"{changed:.{places}f}"
        if text != digits and float(text.replace(",", "")) > 0 and not ("%" in value and changed > 100):
            out.append(value[: m.start()] + text + value[m.end() :])
    return list(dict.fromkeys(out))


# ------------------------------------------------------------------ personal details
def _digits(value: str) -> list[int]:
    return [int(ch) for ch in value if ch.isdigit()]


def _luhn(value: str) -> bool:
    """The check digit that every payment card number has."""
    digits = _digits(value)
    total = sum(d if i % 2 == 0 else (d * 2 - 9 if d > 4 else d * 2) for i, d in enumerate(reversed(digits)))
    return 13 <= len(digits) <= 19 and len(set(digits)) > 1 and total % 10 == 0


def _verhoeff(value: str) -> bool:
    """The check digit that every Aadhaar number has."""
    d = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 2, 3, 4, 0, 6, 7, 8, 9, 5], [2, 3, 4, 0, 1, 7, 8, 9, 5, 6], [3, 4, 0, 1, 2, 8, 9, 5, 6, 7], [4, 0, 1, 2, 3, 9, 5, 6, 7, 8],
         [5, 9, 8, 7, 6, 0, 4, 3, 2, 1], [6, 5, 9, 8, 7, 1, 0, 4, 3, 2], [7, 6, 5, 9, 8, 2, 1, 0, 4, 3], [8, 7, 6, 5, 9, 3, 2, 1, 0, 4], [9, 8, 7, 6, 5, 4, 3, 2, 1, 0]]
    p = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 5, 7, 6, 2, 8, 3, 0, 9, 4], [5, 8, 0, 3, 7, 9, 6, 1, 4, 2], [8, 9, 1, 6, 0, 4, 3, 5, 2, 7],
         [9, 4, 5, 3, 1, 2, 6, 8, 7, 0], [4, 2, 8, 6, 5, 7, 3, 9, 0, 1], [2, 7, 9, 3, 8, 0, 6, 4, 1, 5], [7, 0, 4, 6, 9, 1, 3, 2, 5, 8]]
    check = 0
    for i, digit in enumerate(reversed(_digits(value))):
        check = d[check][p[i % 8][digit]]
    return check == 0


def _iban(value: str) -> bool:
    text = re.sub(r"\s", "", value)
    return 15 <= len(text) <= 34 and int("".join(str(int(ch, 36)) for ch in text[4:] + text[:4])) % 97 == 1


def _phone(value: str) -> bool:
    digits = len(_digits(value))
    return 9 <= digits <= 14 if value.startswith("+") else digits == 10 or digits == 11 and value.lstrip("(")[0] in "01"


_PERSONAL = [
    ("Email address", re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b"), lambda v: True),
    ("Payment card", re.compile(r"(?<![\d.])\d(?:[ -]?\d){12,18}(?!\d|\.\d)"), _luhn),
    ("Bank account (IBAN)", re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?\b"), _iban),
    ("Aadhaar number", re.compile(r"(?<!\d)[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}(?!\d)"), _verhoeff),
    ("PAN (India tax number)", re.compile(r"\b[A-Z]{3}[ABCFGHJLPT][A-Z]\d{4}[A-Z]\b"), lambda v: True),
    ("US Social Security number", re.compile(r"(?<![\d-])(?!000|666|9)\d{3}-(?!00)\d{2}-(?!0000)\d{4}(?![\d-])"), lambda v: True),
    ("Phone number", re.compile(r"(?<![\w.,+-])(?:\+\d{1,3}[ -]?)?(?:\(\d{2,5}\)[ -]?)?\d{2,5}(?:[ -]?\d{2,5}){1,4}(?![\w-]|[.,]\d)"), _phone),
]


def _mask(value: str) -> str:
    """Enough to recognise it, not enough to copy it."""
    if "@" in value:
        name, _, domain = value.partition("@")
        return f"{name[0]}•••@{domain}"
    keep = 4 if len(value) >= 8 else 2
    return re.sub(r"[A-Za-z0-9]", "•", value[:-keep]) + value[-keep:]


# ------------------------------------------------------------------ export
def result_markdown(result: dict) -> str:
    """A tool's result as Markdown, for copying and downloading."""
    tool, names = result["tool"], result["documents"]
    cell = lambda text: str(text).replace("|", "\\|").replace("\n", " ")
    lines: list[str] = []
    if tool == "brief":
        lines = [f"- {p['text']} [{p['n']}]" for p in result["points"]]
        if result["numbers"]:
            lines += ["", "**Key numbers**", "", *(f"- **{x['value']}**: {x['text']} [{x['n']}]" for x in result["numbers"])]
        if result["dates"]:
            lines += ["", "**Dates**", "", *(f"- **{x['label']}**: {x['text']} [{x['n']}]" for x in result["dates"])]
        if result["topics"]:
            lines += ["", "**Topics:** " + ", ".join(result["topics"])]
    elif tool in ("compare", "extract"):
        across = names if tool == "compare" else result["fields"]
        lines = ["| " + " | ".join(["", *map(cell, across)]) + " |", "| --- " * (len(across) + 1) + "|"]
        for i, label in enumerate(result["fields"] if tool == "compare" else names):
            row = [r[i] for r in result["cells"]] if tool == "compare" else result["cells"][i]
            lines.append("| " + " | ".join([cell(label), *(f"{cell(c['text'])} [{c['n']}]" if c else "Not found" for c in row)]) + " |")
    elif tool == "timeline":
        lines = [f"- **{e['label']}**: {e['text']} [{e['n']}]" for e in result["events"]] or ["No dates were found."]
    elif tool == "quiz":
        for i, q in enumerate(result["questions"], start=1):
            lines += [f"{i}. {q['question']}", *(f"   - {'ABCD'[j]}. {o}" for j, o in enumerate(q["options"])), f"   - Answer: {'ABCD'[q['answer']]}. {q['explanation']} [{q['n']}]"]
    elif tool == "flashcards":
        lines = [f"- **{c['front']}** {c['back']} [{c['n']}]" for c in result["cards"]]
    elif tool == "privacy":
        lines = [f"- {f['kind']}: {f['value']} [{f['n']}]" for f in result["found"]] or ["No personal details were found."]
    return "\n".join(lines)
