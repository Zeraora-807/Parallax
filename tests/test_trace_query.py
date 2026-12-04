import json
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from parallax.tracing import SQLiteEventStore


class TraceQueryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.path = self.directory / "trace #1.sqlite3"
        self.writer = SQLiteEventStore(self.path)
        self.writer.create_run("notes", generation_id=None, policy_version="test", config={})
        self.reader = SQLiteEventStore(self.path, read_only=True)

    def test_filtered_pages_keep_the_first_upper_bound(self):
        for name, status in (
            ("read", "ok"), ("read", "error"), ("write", "error"),
            ("read", "error"), ("write", "ok"), ("read", "error"),
        ):
            self.writer.record("notes", name, status, {"text": "笔记"})
        self.writer.create_run("other", generation_id=None, policy_version="test", config={})
        self.writer.record("other", "read", "error")
        original = self.reader.events("notes")
        filters = {"status": "error", "event_type": "read", "limit": 2}
        first = self.reader.query_events("notes", **filters)
        self.assertEqual(first["events"], [original[1], original[3]])
        self.assertEqual((first["through"], first["next_after"]), (6, 4))

        self.writer.record("notes", "read", "error")
        more = self.reader.query_events(
            "notes", **filters, after=first["next_after"], through=first["through"]
        )
        self.assertEqual(more, {
            "run_id": "notes", "through": 6, "next_after": None, "events": [original[5]],
        })
        context = self.reader.query_events("notes", after=4, through=6)
        self.assertEqual(context["events"], original[4:6])
        fresh = self.reader.query_events("notes", **filters, after=6)
        self.assertEqual([event["sequence"] for event in fresh["events"]], [7])

    def test_empty_exact_and_outside_ranges(self):
        empty = self.reader.query_events("notes")
        self.assertEqual(
            empty, {"run_id": "notes", "through": 0, "next_after": None, "events": []}
        )
        self.writer.record("notes", "read_%", "OK")
        self.writer.record("notes", "read", "ok")
        page = self.reader.query_events("notes", limit=2, through=999)
        self.assertEqual(page["through"], 2)
        self.assertIsNone(page["next_after"])
        self.assertEqual(self.reader.query_events("notes", through=empty["through"])["events"], [])
        self.assertEqual(self.reader.query_events("notes", after=999)["events"], [])
        literal = self.reader.query_events("notes", event_type="read_%", status="OK")
        self.assertEqual(literal["events"], page["events"][:1])
        self.assertEqual(self.reader.query_events("notes", status="ok' OR 1=1")["events"], [])

    def test_only_the_returned_payloads_are_decoded(self):
        self.writer.record("notes", "good", "error")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executemany(
                """INSERT INTO events
                   (run_id, sequence, timestamp, event_type, status, trace_id, data_json)
                   VALUES ('notes', ?, 'now', 'broken', ?, 'notes', 'bad json')""",
                [(2, "ok"), (3, "error")],
            )
        # The skipped row and the extra matching row used to detect a next page are malformed.
        page = self.reader.query_events("notes", status="error", limit=1)
        self.assertEqual(page["next_after"], 1)
        self.assertEqual(page["events"][0]["event"], "good")
        with self.assertRaises(json.JSONDecodeError):
            self.reader.query_events("notes", status="error", after=1)

    def test_read_only_legacy_archive_and_index_upgrade(self):
        self.writer.record("notes", "read", "ok")
        new_indexes = {"events_run_status_sequence", "events_run_type_sequence"}
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DROP INDEX events_run_status_sequence")
            db.execute("DROP INDEX events_run_type_sequence")
        legacy = self.reader.query_events("notes", status="ok", event_type="read")
        with closing(sqlite3.connect(self.path)) as db:
            index_names = {row[1] for row in db.execute("PRAGMA index_list(events)")}
            self.assertTrue(new_indexes.isdisjoint(index_names))
        SQLiteEventStore(self.path)
        with closing(sqlite3.connect(self.path)) as db:
            index_names = {row[1] for row in db.execute("PRAGMA index_list(events)")}
            self.assertTrue(new_indexes.issubset(index_names))
        self.assertEqual(self.reader.query_events("notes", status="ok", event_type="read"), legacy)
        self.assertEqual(len(legacy["events"]), 1)

    def test_sparse_filters_seek_directly_to_the_last_sequence(self):
        last = 2**63 - 1
        insert = """INSERT INTO events
                    (run_id, sequence, timestamp, event_type, status, trace_id, data_json)
                    VALUES ('notes', ?, 'now', ?, ?, 'notes', '{}')"""
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executemany(insert, ((n, "normal", "ok") for n in range(1, 6001)))
            db.execute(insert, (last, "rare", "error"))

        for filters in ({"status": "error"}, {"event_type": "rare"}):
            with self.subTest(filters=filters), self.reader._connect() as db:
                # Interrupt a linear scan of 6,000 rows, independent of machine speed.
                db.set_progress_handler(lambda: 1, 2000)
                with patch.object(self.reader, "_connect", return_value=nullcontext(db)):
                    page = self.reader.query_events("notes", **filters)
                self.assertEqual([e["sequence"] for e in page["events"]], [last])
                self.assertEqual((page["through"], page["next_after"]), (last, None))
        self.assertEqual(self.reader.query_events("notes", after=last)["events"], [])
        tail = self.reader.query_events("notes", after=last - 1)
        self.assertEqual([event["sequence"] for event in tail["events"]], [last])

    def test_invalid_bounds_and_unknown_run(self):
        for args in (
            {"limit": 0}, {"limit": 1001}, {"after": -1}, {"after": 2**63},
            {"after": 3, "through": 2}, {"through": -1}, {"through": 2**63},
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.reader.query_events("notes", **args)
        with self.assertRaisesRegex(ValueError, "unknown run"):
            self.reader.query_events("absent")

    def test_demo_database_and_cli_continuation(self):
        demo = Path(__file__).resolve().parents[1] / "examples" / "audit_demo.py"
        directory = self.directory / "kept demo"
        python = [sys.executable, "-X", "utf8"]
        create = [*python, str(demo), "--keep", str(directory)]
        subprocess.run(create, check=True, capture_output=True)
        existing = subprocess.run(create, capture_output=True)
        self.assertNotEqual(existing.returncode, 0)
        cli = [
            *python, "-m", "parallax.cli", "logs", "query", "notes-audit",
            "--database", str(directory / "events.sqlite3"), "--status", "ok", "--limit", "2",
        ]
        first = json.loads(subprocess.check_output(cli))
        self.assertEqual([e["event"] for e in first["events"]], ["document.read", "lines.counted"])
        more = [*cli, "--after", str(first["next_after"]), "--through", str(first["through"])]
        last = json.loads(subprocess.check_output(more))
        self.assertIsNone(last["next_after"])
        self.assertEqual([e["event"] for e in last["events"]], ["digest.computed"])
        filtered = json.loads(subprocess.check_output([*cli, "--event", "lines.counted"]))
        self.assertEqual([e["sequence"] for e in filtered["events"]], [2])
