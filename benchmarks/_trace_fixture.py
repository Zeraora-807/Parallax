"""Deterministic local document events used by the trace benchmarks."""

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from parallax.tracing import SQLiteEventStore

RUN_ID = "benchmark"


def positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return value


def seed(database: Path, count: int, payload_bytes: int, *, error_every: int | None = None) -> None:
    SQLiteEventStore(database)
    timestamp = "2026-01-01T00:00:00+00:00"
    payload = json.dumps({"text": "x" * payload_bytes})

    def events():
        for sequence in range(1, count + 1):
            status = "error" if error_every and sequence % error_every == 0 else "ok"
            yield RUN_ID, sequence, timestamp, status, RUN_ID, payload

    with closing(sqlite3.connect(database)) as db, db:
        db.execute(
            "INSERT INTO runs VALUES (?, ?, ?, 'completed', NULL, 'bench', '{}')",
            (RUN_ID, timestamp, timestamp),
        )
        db.executemany(
            """INSERT INTO events
               (run_id, sequence, timestamp, event_type, status, trace_id, data_json)
               VALUES (?, ?, ?, 'document.read', ?, ?, ?)""",
            events(),
        )
