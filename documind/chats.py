"""Saved conversations and the public links that people make from them."""

from __future__ import annotations

import json
import secrets
import time

from .db import Database
from .store import new_id
from .tools import result_markdown

SCHEMA = """
CREATE TABLE IF NOT EXISTS chats (
    id TEXT PRIMARY KEY,
    workspace TEXT NOT NULL,
    title TEXT NOT NULL,
    created_at {real} NOT NULL,
    updated_at {real} NOT NULL
);
CREATE INDEX IF NOT EXISTS chats_by_workspace ON chats(workspace, updated_at);
CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    question TEXT NOT NULL,
    reply TEXT NOT NULL,
    rating INTEGER NOT NULL DEFAULT 0,
    created_at {real} NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_by_chat ON messages(chat_id, created_at);
CREATE TABLE IF NOT EXISTS shares (
    token TEXT PRIMARY KEY,
    chat_id TEXT NOT NULL UNIQUE,
    workspace TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at {real} NOT NULL
);
CREATE INDEX IF NOT EXISTS shares_by_workspace ON shares(workspace);
"""


def _title(question: str) -> str:
    question = " ".join(question.split())
    return question if len(question) <= 70 else question[:70].rsplit(" ", 1)[0] + "…"


class Chats:
    def __init__(self, db: Database):
        self.db = db
        db.create(SCHEMA)

    def list(self, workspace: str) -> list[dict]:
        return self.db.all("SELECT c.id, c.title, c.created_at, c.updated_at, s.token AS share FROM chats c LEFT JOIN shares s ON s.chat_id = c.id"
                           " WHERE c.workspace=? ORDER BY c.updated_at DESC LIMIT 200", (workspace,))

    def get(self, workspace: str, chat_id: str) -> dict | None:
        chat = self.db.one("SELECT c.id, c.title, c.created_at, c.updated_at, s.token AS share FROM chats c LEFT JOIN shares s ON s.chat_id = c.id"
                           " WHERE c.id=? AND c.workspace=?", (chat_id, workspace))
        if chat:
            chat["messages"] = self._messages(chat_id)
        return chat

    def _messages(self, chat_id: str) -> list[dict]:
        rows = self.db.all("SELECT id, question, reply, rating, created_at FROM messages WHERE chat_id=? ORDER BY created_at, id", (chat_id,))
        return [{**r, "reply": json.loads(r["reply"])} for r in rows]

    def owns(self, workspace: str, chat_id: str) -> bool:
        return self.db.one("SELECT id FROM chats WHERE id=? AND workspace=?", (chat_id, workspace)) is not None

    def history(self, workspace: str, chat_id: str, turns: int = 3) -> list[dict]:
        """The latest exchanges, as the question answering code expects them."""
        rows = self.db.all("SELECT m.question, m.reply FROM messages m JOIN chats c ON c.id = m.chat_id WHERE m.chat_id=? AND c.workspace=?"
                           " ORDER BY m.created_at DESC LIMIT ?", (chat_id, workspace, turns))
        out = []
        for r in reversed(rows):
            answer = json.loads(r["reply"]).get("answer")
            if answer:  # results from the tools aren't part of the conversation
                out += [{"role": "user", "content": r["question"]}, {"role": "assistant", "content": answer}]
        return out

    def add(self, workspace: str, chat_id: str | None, question: str, reply: dict) -> tuple[str, str]:
        """Save an exchange, starting a new chat when there is none. Returns the chat's and the message's id."""
        now, message_id = time.time(), new_id()
        with self.db.tx() as t:
            if not (chat_id and t.run("UPDATE chats SET updated_at=? WHERE id=? AND workspace=?", (now, chat_id, workspace))):
                chat_id = new_id()
                t.run("INSERT INTO chats(id, workspace, title, created_at, updated_at) VALUES(?,?,?,?,?)", (chat_id, workspace, _title(question), now, now))
            t.run("INSERT INTO messages(id, chat_id, question, reply, created_at) VALUES(?,?,?,?,?)",
                  (message_id, chat_id, question, json.dumps(reply, default=str), now))
        return chat_id, message_id

    def rename(self, workspace: str, chat_id: str, title: str) -> bool:
        return bool(self.db.run("UPDATE chats SET title=? WHERE id=? AND workspace=?", (_title(title), chat_id, workspace)))

    def rate(self, workspace: str, message_id: str, rating: int) -> bool:
        return bool(self.db.run("UPDATE messages SET rating=? WHERE id=? AND chat_id IN (SELECT id FROM chats WHERE workspace=?)", (rating, message_id, workspace)))

    def delete(self, workspace: str, chat_id: str) -> bool:
        with self.db.tx() as t:
            if not t.one("SELECT id FROM chats WHERE id=? AND workspace=?", (chat_id, workspace)):
                return False
            t.run("DELETE FROM shares WHERE chat_id=?", (chat_id,))
            t.run("DELETE FROM messages WHERE chat_id=?", (chat_id,))
            t.run("DELETE FROM chats WHERE id=?", (chat_id,))
        return True

    def delete_workspace(self, workspace: str) -> None:
        with self.db.tx() as t:
            t.run("DELETE FROM shares WHERE workspace=?", (workspace,))
            t.run("DELETE FROM messages WHERE chat_id IN (SELECT id FROM chats WHERE workspace=?)", (workspace,))
            t.run("DELETE FROM chats WHERE workspace=?", (workspace,))

    def move(self, source: str, target: str) -> None:
        with self.db.tx() as t:
            t.run("UPDATE chats SET workspace=? WHERE workspace=?", (target, source))
            t.run("UPDATE shares SET workspace=? WHERE workspace=?", (target, source))

    # ------------------------------------------------------------------ public links
    def share(self, workspace: str, chat_id: str, author: str) -> str | None:
        """Make a public link, or update the existing one. The link shows a copy made now, so later
        messages stay private until the person shares again."""
        chat = self.get(workspace, chat_id)
        if chat is None:
            return None
        content = {"title": chat["title"], "author": author, "messages": [{"question": m["question"], "reply": _public_reply(m["reply"])} for m in chat["messages"]]}
        token = chat["share"] or secrets.token_urlsafe(12)
        self.db.run("INSERT INTO shares(token, chat_id, workspace, content, created_at) VALUES(?,?,?,?,?)"
                    " ON CONFLICT(chat_id) DO UPDATE SET content=excluded.content, created_at=excluded.created_at",
                    (token, chat_id, workspace, json.dumps(content), time.time()))
        return token

    def unshare(self, workspace: str, chat_id: str) -> bool:
        return bool(self.db.run("DELETE FROM shares WHERE chat_id=? AND workspace=?", (chat_id, workspace)))

    def shared(self, token: str) -> dict | None:
        row = self.db.one("SELECT content, created_at FROM shares WHERE token=?", (token,))
        return {**json.loads(row["content"]), "shared_at": row["created_at"]} if row else None


def _public_reply(reply: dict) -> dict:
    """An answer with only the passages it cites, which is all that a shared page shows."""
    sources = [{k: s.get(k) for k in ("n", "filename", "type", "page", "section", "text")} for s in reply.get("sources", [])
               if reply.get("tool") or s["n"] in reply.get("citations", [])]
    return {**{k: v for k, v in reply.items() if k not in ("retrieval_query", "follow_ups")}, "sources": sources}


def to_markdown(chat: dict) -> str:
    """A chat as a Markdown file, with numbered sources under each answer."""
    parts = [f"# {chat['title']}"]
    for m in chat["messages"]:
        reply = m["reply"]
        parts.append(f"## {m['question']}\n\n{result_markdown(reply) if reply.get('tool') else reply.get('answer', '')}")
        cited = [s for s in reply.get("sources", []) if reply.get("tool") or s["n"] in reply.get("citations", [])]
        if cited:
            parts.append("\n".join(f"[{s['n']}] {s['filename']}" + (f", page {s['page']}" if s.get("page") else "") for s in cited))
    return "\n\n".join(parts) + "\n"
