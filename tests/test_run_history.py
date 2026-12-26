"""Regression tests for the run list and the unfinished-run lookup."""
import sqlite3
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from parallax.tracing.sqlite import SQLiteEventStore


class RunHistoryTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "history.sqlite"
        self.store = SQLiteEventStore(self.path)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executemany(
                """INSERT INTO runs(run_id, created_at, status, policy_version, config_json)
                   VALUES (?, ?, ?, 'v1', '{}')""",
                [
                    ("b", "2026-02-02", "running"),
                    ("c", "2026-02-02", "done"),
                    ("a", "2026-02-02", "done"),
                    ("z", "2026-01-01", "running"),
                ],
            )

    def test_ties_have_a_stable_order_across_limits(self):
        for limit in (1, 2, 3, 5):
            rows = self.store.recent_runs(limit)
            self.assertEqual([r["run_id"] for r in rows], list("cbaz")[:limit])
        with self.assertRaises(ValueError):
            self.store.recent_runs(0)

    def test_legacy_archive_upgrades_without_changing_records(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("DROP INDEX IF EXISTS runs_recent")
            db.execute("DROP INDEX IF EXISTS runs_unfinished")
        store = SQLiteEventStore(self.path)
        self.assertEqual(len(store.recent_runs()), 4)
        self.assertCountEqual(store.unfinished_runs(), ["b", "z"])
        store.finish_run("b", "done")
        self.assertEqual(list(store.unfinished_runs()), ["z"])
        with closing(sqlite3.connect(self.path)) as db:
            indexes = {r[1] for r in db.execute("PRAGMA index_list(runs)")}
            self.assertTrue({"runs_recent", "runs_unfinished"} <= indexes)

    def test_history_queries_skip_unrelated_rows(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executemany(
                """INSERT INTO runs(run_id, created_at, status, policy_version, config_json)
                   VALUES (?, '2025-01-01', 'done', 'v1', '{}')""",
                ((str(i),) for i in range(10000)),
            )
        # Interrupt a full scan, without asserting machine-specific wall time.
        connect = self.store._connect

        @contextmanager
        def bounded():
            with connect() as db:
                db.set_progress_handler(lambda: 1, 5000)
                yield db

        self.store._connect = bounded
        self.assertEqual(self.store.recent_runs(1)[0]["run_id"], "c")
        self.assertCountEqual(self.store.unfinished_runs(), ["b", "z"])
