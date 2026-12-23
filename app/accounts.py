"""Optional accounts: a name and a password, so that a customer sees the same chats on every device.

Postgres when DATABASE_URL is set, otherwise a local SQLite file. Passwords are stored only as salted scrypt
hashes and session tokens only as SHA-256 hashes, so a leaked database lets nobody in.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path

FILE = Path(__file__).resolve().parent.parent / "data" / "accounts.db"
SESSION_DAYS = 30
MAX_CHATS = 50
MAX_WRONG, LOCK = 8, 300  # wrong passwords in a row, then seconds of waiting
TABLES = [
    "CREATE TABLE IF NOT EXISTS users (id TEXT PRIMARY KEY, name TEXT NOT NULL, folded TEXT NOT NULL UNIQUE, password TEXT NOT NULL,"
    " wrong INTEGER NOT NULL DEFAULT 0, locked DOUBLE PRECISION NOT NULL DEFAULT 0, created DOUBLE PRECISION NOT NULL)",
    "CREATE TABLE IF NOT EXISTS logins (token TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,"
    " expires DOUBLE PRECISION NOT NULL)",
    "CREATE TABLE IF NOT EXISTS chats (owner TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, id TEXT NOT NULL,"
    " at DOUBLE PRECISION NOT NULL, body TEXT NOT NULL, PRIMARY KEY (owner, id))",
]


class AccountError(Exception):
    """The text is safe to show."""


def hashed(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    return salt.hex() + ":" + hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1).hex()


def matches(password: str, stored: str) -> bool:
    return hmac.compare_digest(hashed(password, bytes.fromhex(stored.split(":")[0])), stored)


NOBODY = hashed(secrets.token_hex(8))  # checked for unknown names, so that they take as long as known ones
digest = lambda token: hashlib.sha256(token.encode()).hexdigest()  # noqa: E731


class Accounts:
    def __init__(self, url: str = "", file: Path | str = FILE):
        self.url, self.file, self.lock, self.db = url, file, threading.Lock(), None

    @classmethod
    def from_env(cls) -> Accounts | None:
        url = os.getenv("DATABASE_URL", "").strip()
        return None if not url and os.getenv("VERCEL") else cls(url)  # Vercel keeps no files, so there it needs a database

    def _connect(self):
        if self.url:
            import psycopg
            db = psycopg.connect(self.url, autocommit=True, connect_timeout=10, prepare_threshold=None)
        else:
            db = sqlite3.connect(self.file, check_same_thread=False, isolation_level=None)
            db.execute("PRAGMA foreign_keys = ON")
        for table in TABLES:
            db.execute(table)
        return db

    def run(self, sql: str, *values) -> list[tuple]:
        with self.lock:
            for attempt in (1, 2):
                try:
                    self.db = self.db or self._connect()
                    cursor = self.db.execute(sql.replace("?", "%s") if self.url else sql, values)
                    return cursor.fetchall() if cursor.description else []
                except Exception as e:
                    # A sleeping database drops its connections; every statement here can safely run twice.
                    if attempt == 2 or not self.url or type(e).__name__ not in ("OperationalError", "InterfaceError", "AdminShutdown"):
                        raise
                    self.db = None

    # --- people ----------------------------------------------------------------
    def register(self, name: str, password: str) -> tuple[str, str]:
        name = re.sub(r"\s+", " ", name).strip()
        if not re.fullmatch(r"[\w.@+ -]{3,40}", name):
            raise AccountError("Нэр 3–40 тэмдэгттэй, үсэг, тооноос бүрдэнэ.")
        if len(password) < 8:
            raise AccountError("Нууц үг дор хаяж 8 тэмдэгттэй байна.")
        if password.casefold() == name.casefold():
            raise AccountError("Нууц үг нэртэй ижил байж болохгүй.")
        user = secrets.token_hex(12)
        made = self.run("INSERT INTO users (id, name, folded, password, created) VALUES (?, ?, ?, ?, ?) ON CONFLICT (folded) DO NOTHING RETURNING id",
                        user, name, name.casefold(), hashed(password), time.time())
        if not made:
            raise AccountError("Ийм нэртэй бүртгэл байна. Өөр нэр сонгоно уу.")
        return name, self._login(user)

    def login(self, name: str, password: str) -> tuple[str, str]:
        user, shown = self._check(name, password)
        return shown, self._login(user)

    def _check(self, name: str, password: str) -> tuple[str, str]:
        found = self.run("SELECT id, name, password, wrong, locked FROM users WHERE folded = ?", re.sub(r"\s+", " ", name).strip().casefold())
        user, shown, stored, wrong, locked = found[0] if found else ("", "", NOBODY, 0, 0)
        if locked > time.time():
            raise AccountError("Нууц үгийг олон удаа буруу оруулсан байна. 5 минутын дараа дахин оролдоно уу.")
        if not matches(password, stored) or not user:
            if user:
                self.run("UPDATE users SET wrong = ?, locked = ? WHERE id = ?", (wrong + 1) % MAX_WRONG,
                         time.time() + LOCK if wrong + 1 >= MAX_WRONG else 0, user)
            raise AccountError("Нэр эсвэл нууц үг буруу байна.")
        if wrong:
            self.run("UPDATE users SET wrong = 0 WHERE id = ?", user)
        return user, shown

    def _login(self, user: str) -> str:
        token = secrets.token_urlsafe(32)
        self.run("DELETE FROM logins WHERE expires < ?", time.time())
        self.run("INSERT INTO logins (token, owner, expires) VALUES (?, ?, ?) ON CONFLICT (token) DO NOTHING",
                 digest(token), user, time.time() + SESSION_DAYS * 86400)
        return token

    def who(self, token: str | None) -> tuple[str, str] | None:
        """(id, name) of the person a session cookie belongs to."""
        found = token and self.run("SELECT users.id, users.name FROM logins JOIN users ON users.id = logins.owner"
                                   " WHERE logins.token = ? AND logins.expires > ?", digest(token), time.time())
        return tuple(found[0]) if found else None

    def logout(self, token: str) -> None:
        self.run("DELETE FROM logins WHERE token = ?", digest(token))

    def erase(self, user: str, name: str, password: str) -> None:
        """Deletes the account with its chats and sessions."""
        if self._check(name, password)[0] == user:
            self.run("DELETE FROM users WHERE id = ?", user)

    # --- chats: every statement names the owner --------------------------------
    def chats(self, user: str) -> list[dict]:
        return [json.loads(body) for body, in self.run("SELECT body FROM chats WHERE owner = ? ORDER BY at DESC LIMIT ?", user, MAX_CHATS)]

    def save(self, user: str, chat: dict) -> None:
        self.run("INSERT INTO chats (owner, id, at, body) VALUES (?, ?, ?, ?)"
                 " ON CONFLICT (owner, id) DO UPDATE SET at = excluded.at, body = excluded.body",
                 user, chat["id"], float(chat["at"]), json.dumps(chat, ensure_ascii=False).replace("\\u0000", ""))
        self.run("DELETE FROM chats WHERE owner = ? AND id NOT IN (SELECT id FROM chats WHERE owner = ? ORDER BY at DESC LIMIT ?)",
                 user, user, MAX_CHATS)

    def remove(self, user: str, chat: str) -> None:
        self.run("DELETE FROM chats WHERE owner = ? AND id = ?", user, chat)
