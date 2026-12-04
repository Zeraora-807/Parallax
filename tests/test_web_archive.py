import http.client
import json
import sqlite3
import threading
import unittest
from contextlib import closing
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode

from parallax.web.server import WebApplication, make_handler


class WebArchiveTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.app = WebApplication(root, root / "skills")
        self.first_id = f"{1:032x}"
        self.last_id = f"{405:032x}"
        stamp = "2026-01-01T00:00:00+00:00"
        with closing(sqlite3.connect(self.app.store.path)) as db, db:
            db.executemany(
                "INSERT INTO conversations VALUES (?, ?, ?, ?, ?)",
                ((f"{i:032x}", "课程笔记", json.dumps([self.first_id]) if i == 405 else "[]",
                  stamp, stamp) for i in range(1, 406)),
            )
            db.executemany(
                "INSERT INTO messages VALUES (?, ?, 'user', ?, 'done', ?)",
                ((f"{1000+i:032x}", self.first_id, str(i), stamp) for i in range(405)),
            )
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.app))
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.port = server.server_port

    def get(self, path, **params):
        if params:
            path = f"{path}?{urlencode(params)}"
        with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)) as client:
            client.request("GET", path)
            response = client.getresponse()
            return response.status, json.loads(response.read())

    def test_tied_conversation_titles_page_by_id_and_keep_cursor_boundary(self):
        status, page = self.get("/api/conversations", q="课程笔记")
        self.assertEqual(status, 200)
        seen = [row["id"] for row in page["conversations"]]
        with closing(sqlite3.connect(self.app.store.path)) as db, db:
            db.execute("UPDATE conversations SET updated_at=? WHERE conversation_id=?",
                       ("2026-02-01T00:00:00+00:00", seen[-1]))
        sizes = [len(seen)]
        while page["has_more"]:
            status, page = self.get("/api/conversations", q="课程笔记", before=page["next_cursor"])
            self.assertEqual(status, 200)
            sizes.append(len(page["conversations"]))
            seen.extend(row["id"] for row in page["conversations"])
            self.assertLessEqual(len(sizes), 3)
        self.assertEqual(sizes, [200, 200, 5])
        self.assertEqual(seen, [f"{i:032x}" for i in range(405, 0, -1)])

    def test_search_treats_punctuation_literally_and_folds_unicode(self):
        target = self.app.store.create_conversation("Straße · +&?#_%", [])
        for query in ("STRASSE", "_", "%", "+&?#_%"):
            with self.subTest(query=query):
                status, page = self.get("/api/conversations", q=query)
                self.assertEqual(status, 200)
                self.assertEqual([item["id"] for item in page["conversations"]], [target])
        self.assertEqual(self.get("/api/conversations", q="课程笔记", before="bad")[0], 400)

    def test_history_and_reference_titles_beyond_recent_window(self):
        _, state = self.get("/api/state")
        self.assertEqual(len(state["conversations"]), 200)
        self.assertNotIn(self.first_id, [item["id"] for item in state["conversations"]])
        _, referring = self.get(f"/api/conversations/{self.last_id}")
        self.assertEqual(referring["reference_titles"], {self.first_id: "课程笔记"})
        detail = f"/api/conversations/{self.first_id}"
        _, latest = self.get(detail)
        cursor = latest["older_messages_before"]
        _, middle = self.get(detail + "/messages", before=cursor)
        _, oldest = self.get(detail + "/messages", before=middle["older_messages_before"])
        self.assertIsNone(oldest["older_messages_before"])
        all_messages = oldest["messages"] + middle["messages"] + latest["messages"]
        self.assertEqual([row["content"] for row in all_messages], list(map(str, range(405))))
        _, other = self.get(f"/api/conversations/{self.last_id}/messages", before=cursor)
        self.assertEqual(other["messages"], [])
