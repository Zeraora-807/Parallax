"""Transactional event store used by Ganymede for audit and crash recovery."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, TextIO


_EVENT_SELECT = """
    SELECT event_id, sequence, timestamp, event_type, status, trace_id,
           call_id, attempt_id, reason_code, policy_version, data_json
    FROM events WHERE run_id = ?
"""
_MAX_SEQUENCE = (1 << 63) - 1


class SQLiteEventStore:
    def __init__(self, path: Path, *, read_only: bool = False) -> None:
        self.path = path
        self._read_only = read_only
        self._lock = threading.Lock()
        if not read_only:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._initialize()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        if self._read_only:
            uri = self.path.resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=10)) as connection:
                yield connection
        else:
            with closing(sqlite3.connect(self.path, timeout=10)) as connection, connection:
                connection.execute("PRAGMA journal_mode=WAL")
                connection.execute("PRAGMA foreign_keys=ON")
                yield connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    finished_at TEXT,
                    status TEXT NOT NULL,
                    generation_id TEXT,
                    policy_version TEXT NOT NULL,
                    config_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS runs_recent
                    ON runs(created_at DESC, run_id DESC);
                CREATE INDEX IF NOT EXISTS runs_unfinished
                    ON runs(status, run_id) WHERE status='running';
                CREATE TABLE IF NOT EXISTS events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    sequence INTEGER NOT NULL,
                    timestamp TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    trace_id TEXT NOT NULL,
                    call_id TEXT,
                    attempt_id TEXT,
                    reason_code TEXT,
                    policy_version TEXT,
                    data_json TEXT NOT NULL,
                    UNIQUE(run_id, sequence)
                );
                CREATE INDEX IF NOT EXISTS events_run_sequence
                    ON events(run_id, sequence);
                CREATE INDEX IF NOT EXISTS events_run_status_sequence
                    ON events(run_id, status, sequence);
                CREATE INDEX IF NOT EXISTS events_run_type_sequence
                    ON events(run_id, event_type, sequence);
                CREATE TRIGGER IF NOT EXISTS events_no_update
                BEFORE UPDATE ON events BEGIN
                    SELECT RAISE(ABORT, 'events are append-only');
                END;
                CREATE TRIGGER IF NOT EXISTS events_no_delete
                BEFORE DELETE ON events BEGIN
                    SELECT RAISE(ABORT, 'events are append-only');
                END;
                """
            )

    def create_run(
        self,
        run_id: str,
        *,
        generation_id: str | None,
        policy_version: str,
        config: Mapping[str, Any],
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """INSERT INTO runs
                   (run_id, created_at, status, generation_id, policy_version, config_json)
                   VALUES (?, ?, 'running', ?, ?, ?)""",
                (
                    run_id,
                    datetime.now(timezone.utc).isoformat(),
                    generation_id,
                    policy_version,
                    json.dumps(dict(config), ensure_ascii=False, default=str),
                ),
            )

    def finish_run(self, run_id: str, status: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE runs SET status=?, finished_at=? WHERE run_id=?",
                (status, datetime.now(timezone.utc).isoformat(), run_id),
            )

    def record(
        self,
        run_id: str,
        event: str,
        status: str,
        data: Mapping[str, Any] | None = None,
    ) -> None:
        payload = dict(data or {})
        trace_id = str(payload.pop("trace_id", run_id))
        call_id = _optional_string(payload.get("call_id"))
        attempt_id = _optional_string(payload.get("attempt_id"))
        reason_code = _optional_string(payload.get("reason_code"))
        policy_version = _optional_string(payload.get("policy_version"))
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            sequence = connection.execute(
                "SELECT COALESCE(MAX(sequence), 0) + 1 FROM events WHERE run_id=?",
                (run_id,),
            ).fetchone()[0]
            connection.execute(
                """INSERT INTO events
                   (run_id, sequence, timestamp, event_type, status, trace_id,
                    call_id, attempt_id, reason_code, policy_version, data_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    run_id,
                    sequence,
                    datetime.now(timezone.utc).isoformat(),
                    event,
                    status,
                    trace_id,
                    call_id,
                    attempt_id,
                    reason_code,
                    policy_version,
                    json.dumps(payload, ensure_ascii=False, default=str),
                ),
            )

    def events(self, run_id: str) -> list[dict[str, Any]]:
        with self._connect() as connection:
            return list(self._iter_events(connection, run_id))

    @staticmethod
    def _iter_events(connection: sqlite3.Connection, run_id: str) -> Iterator[dict[str, Any]]:
        rows = connection.execute(_EVENT_SELECT + " ORDER BY sequence", (run_id,))
        for row in rows:
            yield _event_from_row(run_id, row)

    def query_events(
        self,
        run_id: str,
        *,
        after: int = 0,
        through: int | None = None,
        status: str | None = None,
        event_type: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        """Read one ordered page. Pass its through value to keep later appends out."""
        if not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        if not 0 <= after <= _MAX_SEQUENCE:
            raise ValueError("after must be a non-negative SQLite integer")
        if through is not None and not after <= through <= _MAX_SEQUENCE:
            raise ValueError("through must be a SQLite integer greater than or equal to after")

        with self._connect() as connection:
            connection.execute("BEGIN")
            boundary = connection.execute(
                """SELECT (SELECT COALESCE(MAX(sequence), 0)
                          FROM events WHERE events.run_id = runs.run_id)
                   FROM runs WHERE run_id = ?""",
                (run_id,),
            ).fetchone()
            if boundary is None:
                raise ValueError(f"unknown run: {run_id}")
            end = boundary[0] if through is None else min(through, boundary[0])
            # A single integer range lets SQLite use the status/type index before ANALYZE.
            query = _EVENT_SELECT + " AND sequence BETWEEN (? + 1) AND ?"
            params: list[str | int] = [run_id, after, end]
            if status is not None:
                query += " AND status = ?"
                params.append(status)
            if event_type is not None:
                query += " AND event_type = ?"
                params.append(event_type)
            rows = connection.execute(query + " ORDER BY sequence LIMIT ?", (*params, limit + 1))
            page = [_event_from_row(run_id, row) for row in islice(rows, limit)]
            next_after = page[-1]["sequence"] if next(rows, None) is not None else None
        return {"run_id": run_id, "through": end, "next_after": next_after, "events": page}

    def run(self, run_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            return self._read_run(connection, run_id)

    @staticmethod
    def _read_run(connection: sqlite3.Connection, run_id: str) -> dict[str, Any] | None:
        row = connection.execute(
            """SELECT run_id, created_at, finished_at, status, generation_id,
                      policy_version, config_json
               FROM runs WHERE run_id=?""",
            (run_id,),
        ).fetchone()
        if row is None:
            return None
        return {
            "run_id": row[0],
            "created_at": row[1],
            "finished_at": row[2],
            "status": row[3],
            "generation_id": row[4],
            "policy_version": row[5],
            "config": json.loads(row[6]),
        }

    def recent_runs(self, limit: int = 5) -> list[dict[str, Any]]:
        if limit <= 0:
            raise ValueError("recent run limit must be positive")
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT run_id, created_at, finished_at, status, generation_id,
                          policy_version
                   FROM runs ORDER BY created_at DESC, run_id DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        return [
            {
                "run_id": row[0],
                "created_at": row[1],
                "finished_at": row[2],
                "status": row[3],
                "generation_id": row[4],
                "policy_version": row[5],
            }
            for row in rows
        ]

    @contextmanager
    def snapshot(
        self, run_id: str
    ) -> Iterator[tuple[dict[str, Any] | None, Iterator[dict[str, Any]]]]:
        """Keep the header and the event iterator on the same SQLite read transaction."""
        with self._connect() as connection:
            connection.execute("BEGIN")
            run = self._read_run(connection, run_id)
            yield run, self._iter_events(connection, run_id)

    def export_jsonl(self, run_id: str, path: Path) -> None:
        with self.snapshot(run_id) as (run, events):
            if run is None:
                raise ValueError(f"unknown run: {run_id}")
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                stream = path.open("x", encoding="utf-8", newline="\n")
            except FileExistsError as error:
                raise FileExistsError(f"trace export destination already exists: {path}") from error
            try:
                with stream:
                    _write_record(stream, "run", run)
                    for event in events:
                        _write_record(stream, "event", event)
            except BaseException:
                path.unlink(missing_ok=True)
                raise

    def unfinished_runs(self) -> Iterable[str]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT run_id FROM runs WHERE status='running' ORDER BY created_at"
            ).fetchall()
        return [row[0] for row in rows]


def _optional_string(value: object) -> str | None:
    return str(value) if value is not None else None


def _event_from_row(run_id: str, row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "event_id": row[0],
        "run_id": run_id,
        "sequence": row[1],
        "timestamp": row[2],
        "event": row[3],
        "status": row[4],
        "trace_id": row[5],
        "call_id": row[6],
        "attempt_id": row[7],
        "reason_code": row[8],
        "policy_version": row[9],
        "data": json.loads(row[10]),
    }


def _write_record(stream: TextIO, kind: str, data: dict[str, Any]) -> None:
    stream.write(json.dumps({"record_type": kind, "data": data}, ensure_ascii=False, default=str))
    stream.write("\n")
