"""SQLite persistence for work orders and chat turns. One file, survives restarts."""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))

SCHEMA = """
CREATE TABLE IF NOT EXISTS work_orders (
    id INTEGER PRIMARY KEY,  -- not AUTOINCREMENT: ignored duplicates would leave gaps
    created_at TEXT NOT NULL,
    session_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    building_id TEXT NOT NULL,
    sop_id TEXT NOT NULL,
    priority TEXT NOT NULL,
    team TEXT NOT NULL,
    facility_manager TEXT NOT NULL,
    incident_from TEXT NOT NULL,
    description TEXT NOT NULL,
    UNIQUE (building_id, sop_id, incident_from)
);
CREATE TABLE IF NOT EXISTS turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    messages TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS turns_by_session ON turns (session_id, id);
"""


class Store:
    def __init__(self, path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        try:
            with db:  # commit, or roll back on error
                yield db
        finally:
            db.close()

    def create_work_order(self, **fields):
        """Insert, or return the existing order for the same incident. -> (order, created)"""
        fields["created_at"] = datetime.now(IST).isoformat(timespec="seconds")
        cols = ", ".join(fields)
        marks = ", ".join(f":{k}" for k in fields)
        with self._db() as db:
            created = db.execute(
                f"INSERT OR IGNORE INTO work_orders ({cols}) VALUES ({marks})", fields
            ).rowcount == 1
            row = db.execute(
                "SELECT * FROM work_orders WHERE building_id=:building_id"
                " AND sop_id=:sop_id AND incident_from=:incident_from", fields
            ).fetchone()
        return _order(row), created

    def list_work_orders(self):
        with self._db() as db:
            return [_order(r) for r in db.execute("SELECT * FROM work_orders ORDER BY id")]

    def add_turn(self, session_id, messages):
        with self._db() as db:
            db.execute("INSERT INTO turns (session_id, messages) VALUES (?, ?)",
                       (session_id, json.dumps(messages, ensure_ascii=False)))

    def get_turns(self, session_id):
        with self._db() as db:
            rows = db.execute("SELECT messages FROM turns WHERE session_id=? ORDER BY id", (session_id,))
            return [json.loads(r["messages"]) for r in rows]


def _order(row):
    d = dict(row)
    d["id"] = f"WO-{d['id']:04d}"
    return d
