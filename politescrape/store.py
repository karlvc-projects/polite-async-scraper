"""SQLite checkpoint store: what's done, what each record hashed to, and run history.

Interrupt a backfill at any point and rerun it: finished URLs are skipped, so the run
continues where it stopped instead of starting over.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS fetched (
    url TEXT PRIMARY KEY,
    site TEXT NOT NULL,
    content_hash TEXT,
    status TEXT NOT NULL,            -- done | skipped | failed
    fetched_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS records (
    site TEXT NOT NULL,
    record_key TEXT NOT NULL,        -- adapter-defined natural key (e.g. citation, UPC)
    content_hash TEXT NOT NULL,
    data TEXT NOT NULL,
    first_seen TEXT DEFAULT CURRENT_TIMESTAMP,
    last_changed TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (site, record_key)
);
"""


def content_hash(record: dict) -> str:
    """Stable hash of a record's content (key order doesn't matter)."""
    canonical = json.dumps(record, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


class Store:
    def __init__(self, path: str | Path = ":memory:"):
        self.db = sqlite3.connect(str(path))
        self.db.executescript(SCHEMA)

    def is_done(self, url: str) -> bool:
        row = self.db.execute("SELECT status FROM fetched WHERE url = ?", (url,)).fetchone()
        return row is not None and row[0] in ("done", "skipped")

    def mark(self, url: str, site: str, status: str, content_hash: str | None = None) -> None:
        self.db.execute(
            "INSERT INTO fetched (url, site, status, content_hash) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(url) DO UPDATE SET status = excluded.status, "
            "content_hash = excluded.content_hash, fetched_at = CURRENT_TIMESTAMP",
            (url, site, status, content_hash),
        )
        self.db.commit()

    def upsert_record(self, site: str, key: str, record: dict) -> str:
        """Returns 'new', 'changed' or 'unchanged' (so amended records are caught)."""
        digest = content_hash(record)
        row = self.db.execute(
            "SELECT content_hash FROM records WHERE site = ? AND record_key = ?", (site, key)
        ).fetchone()
        if row and row[0] == digest:
            return "unchanged"
        self.db.execute(
            "INSERT INTO records (site, record_key, content_hash, data) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(site, record_key) DO UPDATE SET content_hash = excluded.content_hash, "
            "data = excluded.data, last_changed = CURRENT_TIMESTAMP",
            (site, key, digest, json.dumps(record, ensure_ascii=False, default=str)),
        )
        self.db.commit()
        return "changed" if row else "new"

    def count(self, table: str) -> int:
        assert table in ("fetched", "records")
        return self.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
