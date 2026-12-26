"""Accounts, sign-in sessions and API keys.

Passwords are stored as scrypt hashes. Session tokens, API keys, reset links and recovery codes are long random
strings, so a SHA-256 hash is enough for those; the originals are never stored.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import threading
import time
import uuid

from .db import Database

SESSION_DAYS = 30
RESET_MINUTES = 30
API_KEY_PREFIX = "dm_"
MAX_API_KEYS = 5
_EMAIL = re.compile(r"[^@\s]{1,64}@[^@\s.]+(\.[^@\s.]+)+")
# Passwords that attackers try first. Length matters more, but these are guessed within seconds.
_COMMON = set("password password1 password123 passw0rd 12345678 123456789 1234567890 qwertyui qwerty123 qwertyuiop iloveyou 11111111 "
              "00000000 abcd1234 abc12345 1q2w3e4r letmein1 welcome1 admin123 football sunshine princess trustno1 documind".split())

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    password TEXT NOT NULL,
    recovery TEXT NOT NULL,
    workspace TEXT NOT NULL UNIQUE,
    created_at {real} NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    token TEXT NOT NULL UNIQUE,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    device TEXT NOT NULL,
    created_at {real} NOT NULL,
    seen_at {real} NOT NULL,
    expires_at {real} NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_by_user ON sessions(user_id);
CREATE TABLE IF NOT EXISTS api_keys (
    id TEXT PRIMARY KEY,
    key TEXT NOT NULL UNIQUE,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    hint TEXT NOT NULL,
    created_at {real} NOT NULL,
    used_at {real}
);
CREATE INDEX IF NOT EXISTS api_keys_by_user ON api_keys(user_id);
CREATE TABLE IF NOT EXISTS password_resets (
    token TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at {real} NOT NULL
);
CREATE INDEX IF NOT EXISTS password_resets_by_user ON password_resets(user_id);
"""


class AccountError(ValueError):
    """Something the person can fix, with a message for them. `field` names the form field."""

    def __init__(self, message: str, field: str | None = None):
        super().__init__(message)
        self.field = field


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


_hashing = threading.BoundedSemaphore(2)  # each hash takes 16 MB on purpose, so only two run at once


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    with _hashing:
        key = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return "$".join(("scrypt", "14", "8", "1", base64.b64encode(salt).decode(), base64.b64encode(key).decode()))


def check_password(password: str, stored: str) -> bool:
    _, n, r, p, salt, key = stored.split("$")
    with _hashing:
        found = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=2 ** int(n), r=int(r), p=int(p))
    return hmac.compare_digest(found, base64.b64decode(key))


def _recovery_code() -> str:
    """Twenty characters without lookalikes, about 100 bits: K7PQ2-..."""
    letters = "".join(secrets.choice("ABCDEFGHJKMNPQRSTUVWXYZ23456789") for _ in range(20))
    return "-".join(letters[i : i + 5] for i in range(0, 20, 5))


def _tidy_code(code: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", code.upper())


def describe_device(user_agent: str) -> str:
    """'Chrome on Windows' from a browser's User-Agent header."""
    browser = next((name for mark, name in (("Edg", "Edge"), ("OPR", "Opera"), ("Firefox", "Firefox"), ("Chrome", "Chrome"), ("CriOS", "Chrome"), ("Safari", "Safari"))
                    if mark in user_agent), "Browser")
    system = next((name for mark, name in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Windows", "Windows"), ("Mac OS", "Mac"), ("Linux", "Linux"))
                   if mark in user_agent), "")
    return f"{browser} on {system}" if system else browser


class Accounts:
    def __init__(self, db: Database):
        self.db = db
        db.create(SCHEMA)
        self._recent: dict[str, tuple[float, dict]] = {}  # sessions checked in the last minute
        self._lock = threading.Lock()
        self._decoy = hash_password(secrets.token_hex(8))

    # ------------------------------------------------------------------ checks
    @staticmethod
    def check_email(email: str) -> str:
        email = email.strip().lower()
        if len(email) > 254 or not _EMAIL.fullmatch(email):
            raise AccountError("Enter an email address like name@example.com.", "email")
        return email

    @staticmethod
    def _name(name: str) -> str:
        name = " ".join(name.split())
        if not 1 <= len(name) <= 80:
            raise AccountError("Enter your name.", "name")
        return name

    @staticmethod
    def _new_password(password: str, email: str) -> str:
        if len(password) < 8:
            raise AccountError("Use at least 8 characters.", "password")
        if len(password) > 200:
            raise AccountError("Use at most 200 characters.", "password")
        if password.lower() in _COMMON or password.lower() == email or len(set(password)) < 4:
            raise AccountError("This password is easy to guess. Try three or four unrelated words.", "password")
        return hash_password(password)

    @staticmethod
    def public(user: dict) -> dict:
        return {k: user[k] for k in ("email", "name", "created_at")}

    # ------------------------------------------------------------------ signing up and in
    def sign_up(self, email: str, name: str, password: str) -> tuple[dict, str]:
        """Create an account and return it with its recovery code."""
        email, name = self.check_email(email), self._name(name)
        hashed, code = self._new_password(password, email), _recovery_code()
        user = {"id": uuid.uuid4().hex, "email": email, "name": name, "password": hashed, "recovery": _digest(_tidy_code(code)),
                "workspace": uuid.uuid4().hex, "created_at": time.time()}
        added = self.db.run("INSERT INTO users(id, email, name, password, recovery, workspace, created_at) VALUES(?,?,?,?,?,?,?) ON CONFLICT(email) DO NOTHING",
                            tuple(user[k] for k in ("id", "email", "name", "password", "recovery", "workspace", "created_at")))
        if not added:
            raise AccountError("There is already an account with this email. Log in instead.", "email")
        return user, code

    def log_in(self, email: str, password: str) -> dict:
        user = self.db.one("SELECT * FROM users WHERE email=?", (email.strip().lower(),))
        # The same work is done for unknown addresses, so timing doesn't reveal who has an account.
        if not check_password(password, user["password"] if user else self._decoy) or not user:
            raise AccountError("That email and password don't match.", "password")
        return user

    def start_session(self, user: dict, user_agent: str = "") -> str:
        token, now = secrets.token_urlsafe(32), time.time()
        self.db.run("INSERT INTO sessions(id, token, user_id, device, created_at, seen_at, expires_at) VALUES(?,?,?,?,?,?,?)",
                    (uuid.uuid4().hex[:16], _digest(token), user["id"], describe_device(user_agent), now, now, now + SESSION_DAYS * 86400))
        return token

    def user_for_session(self, token: str) -> dict | None:
        """The account that a session cookie belongs to. Remembered for a minute to spare the database."""
        key, now = _digest(token), time.time()
        with self._lock:
            checked, user = self._recent.get(key, (0.0, None))
        if user and now - checked < 60:
            return user
        user = self.db.one("SELECT u.*, s.id AS session_id, s.seen_at FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token=? AND s.expires_at > ?", (key, now))
        if user is None:
            return None
        if now - user["seen_at"] > 3600:  # an active session keeps renewing itself
            self.db.run("UPDATE sessions SET seen_at=?, expires_at=? WHERE token=?", (now, now + SESSION_DAYS * 86400, key))
        with self._lock:
            if len(self._recent) > 2000:
                self._recent.clear()
            self._recent[key] = (now, user)
        return user

    def _forget(self, user_id: str) -> None:
        with self._lock:
            self._recent = {k: v for k, v in self._recent.items() if v[1]["id"] != user_id}

    def log_out(self, token: str) -> None:
        self.db.run("DELETE FROM sessions WHERE token=?", (_digest(token),))
        with self._lock:
            self._recent.pop(_digest(token), None)

    # ------------------------------------------------------------------ managing an account
    def sessions(self, user: dict) -> list[dict]:
        rows = self.db.all("SELECT id, device, created_at, seen_at FROM sessions WHERE user_id=? AND expires_at > ? ORDER BY seen_at DESC", (user["id"], time.time()))
        return [{**r, "current": r["id"] == user.get("session_id")} for r in rows]

    def end_session(self, user: dict, session_id: str) -> bool:
        self._forget(user["id"])
        return bool(self.db.run("DELETE FROM sessions WHERE id=? AND user_id=?", (session_id, user["id"])))

    def end_other_sessions(self, user: dict) -> int:
        self._forget(user["id"])
        return self.db.run("DELETE FROM sessions WHERE user_id=? AND id != ?", (user["id"], user.get("session_id") or ""))

    def update_profile(self, user: dict, name: str, email: str, password: str = "") -> None:
        name, email = self._name(name), self.check_email(email)
        if email != user["email"]:
            self.confirm_password(user, password)
            if self.db.one("SELECT id FROM users WHERE email=? AND id != ?", (email, user["id"])):
                raise AccountError("Another account uses this email.", "email")
            self._cancel_resets(user["id"])  # a link in the old mailbox must not open the account
        self.db.run("UPDATE users SET name=?, email=? WHERE id=?", (name, email, user["id"]))
        self._forget(user["id"])

    def confirm_password(self, user: dict, password: str) -> None:
        if not check_password(password, user["password"]):
            raise AccountError("That isn't your current password.", "current")

    def change_password(self, user: dict, current: str, new: str) -> None:
        """Every other device is signed out."""
        self.confirm_password(user, current)
        self.db.run("UPDATE users SET password=? WHERE id=?", (self._new_password(new, user["email"]), user["id"]))
        self._cancel_resets(user["id"])
        self.end_other_sessions(user)

    # ------------------------------------------------------------------ forgotten passwords
    def _cancel_resets(self, user_id: str) -> None:
        self.db.run("DELETE FROM password_resets WHERE user_id=?", (user_id,))

    def start_reset(self, email: str) -> tuple[str, str] | None:
        """The address to write to and the secret part of the link, or None if there is no such account."""
        user = self.db.one("SELECT id, email FROM users WHERE email=?", (email.strip().lower(),))
        if user is None:
            return None
        token = secrets.token_urlsafe(32)
        self.db.run("INSERT INTO password_resets(token, user_id, expires_at) VALUES(?,?,?)", (_digest(token), user["id"], time.time() + RESET_MINUTES * 60))
        return user["email"], token

    def finish_reset(self, token: str, new: str) -> dict:
        """Set a new password with a link from an email. Links work once.

        Whoever gets the link owns the mailbox, but the account may have been opened by somebody else
        with that address. So everything that gave access before ends: sessions, API keys, other links."""
        key, now = _digest(token), time.time()
        user = self.db.one("SELECT u.* FROM password_resets r JOIN users u ON u.id = r.user_id WHERE r.token=? AND r.expires_at > ?", (key, now))
        expired = AccountError("This link has expired or was already used. Ask for a new one.")
        if user is None:
            raise expired
        hashed = self._new_password(new, user["email"])  # a password that is refused doesn't use up the link
        with self.db.tx() as t:
            if not t.run("DELETE FROM password_resets WHERE token=?", (key,)):  # used a moment ago
                raise expired
            t.run("UPDATE users SET password=? WHERE id=?", (hashed, user["id"]))
            for table in ("password_resets", "sessions", "api_keys"):
                t.run(f"DELETE FROM {table} WHERE user_id=?", (user["id"],))
        self._forget(user["id"])
        return user

    def new_recovery_code(self, user: dict, password: str) -> str:
        self.confirm_password(user, password)
        code = _recovery_code()
        self.db.run("UPDATE users SET recovery=? WHERE id=?", (_digest(_tidy_code(code)), user["id"]))
        self._forget(user["id"])
        return code

    def reset_password(self, email: str, code: str, new: str) -> tuple[dict, str]:
        """Set a new password with the recovery code, which is then replaced."""
        email = email.strip().lower()
        user = self.db.one("SELECT * FROM users WHERE email=?", (email,))
        if not hmac.compare_digest(_digest(_tidy_code(code)), user["recovery"] if user else _digest("")) or not user:
            raise AccountError("That email and recovery code don't match.", "code")
        hashed, code = self._new_password(new, email), _recovery_code()
        with self.db.tx() as t:
            t.run("UPDATE users SET password=?, recovery=? WHERE id=?", (hashed, _digest(_tidy_code(code)), user["id"]))
            t.run("DELETE FROM sessions WHERE user_id=?", (user["id"],))
        self._forget(user["id"])
        return user, code

    def delete(self, user: dict) -> None:
        with self.db.tx() as t:
            for table in ("sessions", "api_keys", "password_resets"):
                t.run(f"DELETE FROM {table} WHERE user_id=?", (user["id"],))
            t.run("DELETE FROM users WHERE id=?", (user["id"],))
        self._forget(user["id"])

    # ------------------------------------------------------------------ API keys
    def api_keys(self, user: dict) -> list[dict]:
        return self.db.all("SELECT id, name, hint, created_at, used_at FROM api_keys WHERE user_id=? ORDER BY created_at DESC", (user["id"],))

    def add_api_key(self, user: dict, name: str) -> dict:
        name = " ".join(name.split())[:60] or "API key"
        if len(self.api_keys(user)) >= MAX_API_KEYS:
            raise AccountError(f"You can have up to {MAX_API_KEYS} keys. Delete one you no longer use.")
        key = API_KEY_PREFIX + secrets.token_urlsafe(32)
        row = {"id": uuid.uuid4().hex[:16], "name": name, "hint": f"{key[:7]}…{key[-4:]}", "created_at": time.time(), "used_at": None}
        self.db.run("INSERT INTO api_keys(id, key, user_id, name, hint, created_at) VALUES(?,?,?,?,?,?)",
                    (row["id"], _digest(key), user["id"], name, row["hint"], row["created_at"]))
        return {**row, "key": key}

    def delete_api_key(self, user: dict, key_id: str) -> bool:
        self._forget(user["id"])
        return bool(self.db.run("DELETE FROM api_keys WHERE id=? AND user_id=?", (key_id, user["id"])))

    def user_for_api_key(self, key: str) -> dict | None:
        digest, now = _digest(key), time.time()
        with self._lock:
            checked, user = self._recent.get(digest, (0.0, None))
        if user and now - checked < 60:
            return user
        user = self.db.one("SELECT u.*, k.id AS key_id FROM api_keys k JOIN users u ON u.id = k.user_id WHERE k.key=?", (digest,))
        if user:
            self.db.run("UPDATE api_keys SET used_at=? WHERE id=?", (now, user["key_id"]))
            with self._lock:
                self._recent[digest] = (now, user)
        return user
