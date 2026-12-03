import json
import sqlite3
import subprocess
import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from parallax.tracing import SQLiteEventStore
from parallax.tracing import sqlite as trace_sqlite


class TraceExportTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.database = self.directory / "trace #1.sqlite3"
        self.output = self.directory / "trace.jsonl"
        self.writer = SQLiteEventStore(self.database)
        self.writer.create_run(
            "notes", generation_id=None, policy_version="v1", config={"语言": "中文"}
        )
        self.reader = SQLiteEventStore(self.database, read_only=True)

    def read_output(self):
        return [json.loads(line) for line in self.output.read_text(encoding="utf-8").splitlines()]

    def test_preserves_jsonl_format_and_filters_other_runs(self):
        payload = {"call_id": "c1", "attempt_id": "a1", "trace_id": "t1", "text": "第一行\n第二行"}
        self.writer.record("notes", "document.read", "ok", payload)
        self.writer.create_run("other", generation_id=None, policy_version="v1", config={})
        self.writer.record("other", "skip", "ok")
        self.writer.record("notes", "document.checked", "error", {"reason_code": "invalid-text"})
        self.writer.finish_run("notes", "completed")
        self.reader.export_jsonl("notes", self.output)
        expected = [{"record_type": "run", "data": self.reader.run("notes")}]
        expected.extend(
            {"record_type": "event", "data": event} for event in self.reader.events("notes")
        )
        raw = self.output.read_bytes()
        expected_jsonl = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in expected)
        self.assertEqual(raw, expected_jsonl.encode("utf-8"))
        self.assertEqual([row["data"]["sequence"] for row in self.read_output()[1:]], [1, 2])

    def test_empty_and_unknown_runs(self):
        self.reader.export_jsonl("notes", self.output)
        self.assertEqual(len(self.read_output()), 1)
        unknown = self.directory / "unknown.jsonl"
        with self.assertRaisesRegex(ValueError, "unknown run"):
            self.reader.export_jsonl("missing", unknown)
        self.assertFalse(unknown.exists())

    def test_export_keeps_header_and_events_on_one_snapshot(self):
        self.writer.record("notes", "before", "ok")
        original = trace_sqlite._write_record

        def write_while_exporting(stream, kind, data):
            original(stream, kind, data)
            if kind == "run":
                # A separate WAL connection commits after the export has read the header.
                self.writer.record("notes", "after", "ok")
                self.writer.finish_run("notes", "completed")

        with patch.object(trace_sqlite, "_write_record", write_while_exporting):
            self.reader.export_jsonl("notes", self.output)
        header, event = self.read_output()
        self.assertEqual(header["data"]["status"], "running")
        self.assertEqual(event["data"]["event"], "before")
        self.assertEqual(self.reader.run("notes")["status"], "completed")
        self.assertEqual(len(self.reader.events("notes")), 2)

    def test_invalid_record_cleans_partial_export_and_allows_retry(self):
        self.writer.record("notes", "good", "ok")
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute(
                """INSERT INTO events
                   (run_id, sequence, timestamp, event_type, status, trace_id, data_json)
                   VALUES ('notes', 2, 'now', 'broken', 'error', 'notes', 'invalid json')"""
            )
        with self.assertRaises(json.JSONDecodeError):
            self.reader.export_jsonl("notes", self.output)
        self.assertFalse(self.output.exists())
        self.writer.create_run("clean", generation_id=None, policy_version="v1", config={})
        self.reader.export_jsonl("clean", self.output)
        self.assertEqual(self.read_output()[0]["data"]["run_id"], "clean")

    def test_concurrent_exports_never_overwrite_the_winner(self):
        gate = threading.Barrier(2)

        def export():
            gate.wait(timeout=5)
            try:
                self.reader.export_jsonl("notes", self.output)
            except FileExistsError:
                return "exists"
            return "created"

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(export) for _ in range(2)]
            results = [future.result(timeout=10) for future in futures]
        self.assertCountEqual(results, ["created", "exists"])
        self.assertEqual(self.read_output()[0]["data"]["run_id"], "notes")

    def test_read_only_cli_does_not_create_missing_database(self):
        missing = self.directory / "absent" / "trace.db"
        result = subprocess.run(
            [sys.executable, "-m", "parallax.cli", "logs", "export", "notes",
             "--database", str(missing), "--output", str(self.output)],
            capture_output=True, check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"unable to open database", result.stderr)
        self.assertFalse(missing.parent.exists())
        self.assertFalse(self.output.exists())

    def test_cli_show_and_export_agree_and_preserve_existing_output(self):
        self.writer.record("notes", "document.read", "ok", {"bytes": 10})
        cli = [sys.executable, "-X", "utf8", "-m", "parallax.cli", "logs"]
        args = ["notes", "--database", str(self.database)]
        shown = subprocess.run([*cli, "show", *args], capture_output=True, check=True)
        exported = [*cli, "export", *args, "--output", str(self.output)]
        subprocess.run(exported, capture_output=True, check=True)
        header, event = self.read_output()
        expected = {"run": header["data"], "events": [event["data"]]}
        self.assertEqual(json.loads(shown.stdout), expected)
        self.output.write_bytes(b"existing contents")
        self.assertNotEqual(subprocess.run(exported, capture_output=True).returncode, 0)
        self.assertEqual(self.output.read_bytes(), b"existing contents")
