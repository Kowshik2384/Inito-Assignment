"""SQLite persistence: processed files, issues, their signature keys, and reports.

Everything the program knows lives in one SQLite file, so state survives
restarts and `reset` is simply deleting it. Statuses and statistics are never
stored; they are derived from the reports on demand, so they cannot drift.
"""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass
from typing import Iterable

SCHEMA_VERSION = "1"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS files (
    seq             INTEGER PRIMARY KEY,   -- 1, 2, 3... in processing order
    name            TEXT NOT NULL,
    sha256          TEXT NOT NULL,
    imported_at     TEXT NOT NULL,
    blocks          INTEGER NOT NULL,
    added           INTEGER NOT NULL,
    duplicates      INTEGER NOT NULL,
    invalid         INTEGER NOT NULL,
    invalid_reasons TEXT NOT NULL,          -- JSON {reason: count}
    new_issues      INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS issues (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    title       TEXT NOT NULL,
    root_type   TEXT NOT NULL,
    created_seq INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS issue_keys (
    key         TEXT PRIMARY KEY,           -- signature key; an issue may have several (aliases)
    issue_id    INTEGER NOT NULL REFERENCES issues(id),
    root_type   TEXT NOT NULL,
    frames      TEXT NOT NULL,              -- JSON list of method-level app frames
    words       TEXT NOT NULL,              -- JSON list of stable message words
    has_app     INTEGER NOT NULL,
    created_seq INTEGER NOT NULL,
    matched_by  TEXT NOT NULL               -- 'new', 'same-type-rename' or 'type-change'
);
CREATE TABLE IF NOT EXISTS reports (
    report_id TEXT PRIMARY KEY,
    issue_id  INTEGER NOT NULL REFERENCES issues(id),
    file_seq  INTEGER NOT NULL REFERENCES files(seq),
    time      TEXT NOT NULL,
    release   TEXT NOT NULL,
    user      TEXT,
    device    TEXT NOT NULL,
    crashed   INTEGER NOT NULL,
    sig_key   TEXT NOT NULL,
    trace     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS reports_by_issue ON reports(issue_id, file_seq);
CREATE INDEX IF NOT EXISTS reports_by_file ON reports(file_seq, issue_id);
"""


@dataclass
class FileRecord:
    seq: int
    name: str
    sha256: str
    imported_at: str
    blocks: int
    added: int
    duplicates: int
    invalid: int
    invalid_reasons: dict[str, int]
    new_issues: int


@dataclass
class KeyRecord:
    key: str
    issue_id: int
    root_type: str
    frames: tuple[str, ...]
    words: frozenset[str]
    has_app: bool
    created_seq: int
    matched_by: str


class Store:
    def __init__(self, path: str):
        self.path = path
        directory = os.path.dirname(os.path.abspath(path))
        os.makedirs(directory, exist_ok=True)
        self.conn = sqlite3.connect(path, isolation_level=None)  # explicit transactions only
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(_SCHEMA)
        self.conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)", (SCHEMA_VERSION,))

    def close(self) -> None:
        self.conn.close()

    # --- transactions ------------------------------------------------------------------

    def begin(self) -> None:
        self.conn.execute("BEGIN IMMEDIATE")

    def commit(self) -> None:
        self.conn.execute("COMMIT")

    def rollback(self) -> None:
        if self.conn.in_transaction:
            self.conn.execute("ROLLBACK")

    # --- files -------------------------------------------------------------------------

    def next_file_seq(self) -> int:
        return (self.conn.execute("SELECT COALESCE(MAX(seq), 0) FROM files").fetchone()[0]) + 1

    def latest_file_seq(self) -> int:
        return self.next_file_seq() - 1

    def add_file(self, record: FileRecord) -> None:
        self.conn.execute(
            "INSERT INTO files VALUES (?,?,?,?,?,?,?,?,?,?)",
            (record.seq, record.name, record.sha256, record.imported_at, record.blocks, record.added,
             record.duplicates, record.invalid, json.dumps(record.invalid_reasons, sort_keys=True),
             record.new_issues),
        )

    def set_new_issues(self, seq: int, count: int) -> None:
        self.conn.execute("UPDATE files SET new_issues = ? WHERE seq = ?", (count, seq))

    def files(self) -> list[FileRecord]:
        rows = self.conn.execute("SELECT * FROM files ORDER BY seq").fetchall()
        return [FileRecord(r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7], json.loads(r[8]), r[9]) for r in rows]

    def file_with_hash(self, sha256: str) -> FileRecord | None:
        for record in self.files():
            if record.sha256 == sha256:
                return record
        return None

    # --- issues and keys ---------------------------------------------------------------

    def create_issue(self, title: str, root_type: str, created_seq: int) -> int:
        cursor = self.conn.execute(
            "INSERT INTO issues(title, root_type, created_seq) VALUES (?,?,?)", (title, root_type, created_seq)
        )
        return cursor.lastrowid

    def add_key(self, record: KeyRecord) -> None:
        self.conn.execute(
            "INSERT INTO issue_keys VALUES (?,?,?,?,?,?,?,?)",
            (record.key, record.issue_id, record.root_type, json.dumps(list(record.frames)),
             json.dumps(sorted(record.words)), int(record.has_app), record.created_seq, record.matched_by),
        )

    def keys(self) -> list[KeyRecord]:
        rows = self.conn.execute("SELECT * FROM issue_keys ORDER BY created_seq, key").fetchall()
        return [
            KeyRecord(r[0], r[1], r[2], tuple(json.loads(r[3])), frozenset(json.loads(r[4])), bool(r[5]), r[6], r[7])
            for r in rows
        ]

    def issue_releases(self) -> dict[int, set[str]]:
        result: dict[int, set[str]] = {}
        for issue_id, release in self.conn.execute("SELECT DISTINCT issue_id, release FROM reports"):
            result.setdefault(issue_id, set()).add(release)
        return result

    def issues(self) -> list[tuple[int, str, str, int]]:
        return self.conn.execute("SELECT id, title, root_type, created_seq FROM issues ORDER BY id").fetchall()

    # --- reports -----------------------------------------------------------------------

    def existing_report_ids(self, report_ids: Iterable[str]) -> set[str]:
        ids = list(report_ids)
        found: set[str] = set()
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            marks = ",".join("?" * len(chunk))
            found.update(r[0] for r in self.conn.execute(f"SELECT report_id FROM reports WHERE report_id IN ({marks})", chunk))
        return found

    def add_reports(self, rows: list[tuple]) -> None:
        self.conn.executemany("INSERT INTO reports VALUES (?,?,?,?,?,?,?,?,?,?)", rows)

    def issue_of_reports(self, report_ids: Iterable[str]) -> dict[str, int]:
        ids = list(report_ids)
        result: dict[str, int] = {}
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            marks = ",".join("?" * len(chunk))
            result.update(self.conn.execute(f"SELECT report_id, issue_id FROM reports WHERE report_id IN ({marks})", chunk))
        return result
