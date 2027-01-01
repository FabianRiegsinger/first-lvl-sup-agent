"""SQLite-Speicher. Eine Verbindung, durch ein Lock geschützt; das genügt für ein lokales Netz."""
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS clients(
  id TEXT PRIMARY KEY, name TEXT NOT NULL, key_hash TEXT UNIQUE NOT NULL, platform TEXT,
  created_at REAL NOT NULL, last_seen REAL, last_ip TEXT, active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS kb(
  id TEXT PRIMARY KEY, category TEXT NOT NULL, title TEXT NOT NULL, answer TEXT NOT NULL,
  questions TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, updated_at REAL NOT NULL,
  source TEXT, draft INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS tickets(
  id TEXT PRIMARY KEY, client_id TEXT NOT NULL REFERENCES clients(id), created_at REAL NOT NULL,
  question TEXT NOT NULL, contact TEXT, meta TEXT NOT NULL,
  category TEXT, category_source TEXT, priority TEXT, kb_id TEXT, confidence REAL, threshold REAL,
  mode TEXT, candidates TEXT, status TEXT NOT NULL, answered INTEGER NOT NULL, reason TEXT, answer TEXT,
  ms_classify REAL, ms_embed REAL, ms_search REAL, ms_total REAL,
  feedback INTEGER, review INTEGER, resolution TEXT, resolved_at REAL);
CREATE INDEX IF NOT EXISTS tickets_time ON tickets(created_at);
CREATE TABLE IF NOT EXISTS outbox(
  id INTEGER PRIMARY KEY, ticket_id TEXT, recipient TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL,
  reply_to TEXT, state TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
  next_try REAL NOT NULL, created_at REAL NOT NULL, sent_at REAL, error TEXT);
CREATE TABLE IF NOT EXISTS eval_runs(
  id INTEGER PRIMARY KEY, created_at REAL NOT NULL, config TEXT NOT NULL, metrics TEXT NOT NULL, details TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events(ts REAL NOT NULL, kind TEXT NOT NULL, message TEXT);
CREATE INDEX IF NOT EXISTS events_time ON events(ts);
CREATE TABLE IF NOT EXISTS samples(ts REAL NOT NULL, cpu REAL, ram REAL, disk REAL);
CREATE TABLE IF NOT EXISTS vectors(model TEXT, text TEXT, vec BLOB, PRIMARY KEY(model, text));
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
"""


class Db:
    def __init__(self, path: str | Path):
        self._con = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._con.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.execute("PRAGMA foreign_keys=ON")
        self._con.executescript(SCHEMA)
        columns = {r["name"] for r in self.all("PRAGMA table_info(kb)")}
        for name, kind in (("source", "TEXT"), ("draft", "INTEGER NOT NULL DEFAULT 0")):
            if name not in columns:  # Datenbank aus Version 0.1.0
                self.run(f"ALTER TABLE kb ADD COLUMN {name} {kind}")

    def run(self, sql: str, *args) -> int:
        with self._lock:
            return self._con.execute(sql, args).rowcount

    def all(self, sql: str, *args) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._con.execute(sql, args)]

    def one(self, sql: str, *args) -> dict | None:
        rows = self.all(sql, *args)
        return rows[0] if rows else None

    @contextmanager
    def transaction(self):
        with self._lock:
            self._con.execute("BEGIN")
            try:
                yield
            except BaseException:
                self._con.execute("ROLLBACK")
                raise
            self._con.execute("COMMIT")

    def insert(self, table: str, **row):
        cols = ",".join(row)
        self.run(f"INSERT INTO {table}({cols}) VALUES({','.join('?' * len(row))})", *row.values())

    def event(self, kind: str, message: str):
        self.insert("events", ts=time.time(), kind=kind, message=message[:500])

    def setting(self, key: str, default=None):
        row = self.one("SELECT value FROM settings WHERE key=?", key)
        return json.loads(row["value"]) if row else default

    def set_setting(self, key: str, value):
        self.run("INSERT OR REPLACE INTO settings VALUES(?,?)", key, json.dumps(value))

    def knowledge(self, active_only=True) -> list[dict]:
        """Entwürfe gelten erst nach der Übernahme als Wissen."""
        rows = self.all("SELECT * FROM kb" + (" WHERE active=1 AND draft=0" if active_only else "") + " ORDER BY category, title")
        for r in rows:
            r["questions"] = json.loads(r["questions"])
        return rows

    def save_entry(self, e: dict):
        self.run(
            "INSERT INTO kb(id,category,title,answer,questions,active,updated_at,source,draft) VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET category=excluded.category,"
            "title=excluded.title,answer=excluded.answer,questions=excluded.questions,active=excluded.active,"
            "updated_at=excluded.updated_at,source=COALESCE(excluded.source,source),draft=excluded.draft",
            e["id"], e["category"], e["title"], e["answer"].strip(),
            json.dumps(e["questions"], ensure_ascii=False), int(e.get("active", True)), time.time(),
            e.get("source"), int(e.get("draft", False)))

    def purge(self, days: int):
        if days <= 0:
            return
        limit = time.time() - days * 86400
        with self.transaction():
            self.run("DELETE FROM outbox WHERE created_at<?", limit)
            self.run("DELETE FROM tickets WHERE created_at<?", limit)
            self.run("DELETE FROM events WHERE ts<?", limit)
            self.run("DELETE FROM samples WHERE ts<?", limit)
