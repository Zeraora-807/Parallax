"""Compare the same two queries before and after adding the run indexes."""
import sqlite3
import statistics
import tempfile
from contextlib import closing
from pathlib import Path
from time import perf_counter_ns

from parallax.tracing.sqlite import SQLiteEventStore


def measure(store):
    results = {}
    for query in (store.recent_runs, store.unfinished_runs):
        expected = list(query())
        samples = []
        for _ in range(21):
            start = perf_counter_ns()
            rows = list(query())
            samples.append((perf_counter_ns() - start) / 1e6)
            assert rows == expected
        print(f"{query.__name__}: {statistics.median(samples):.3f} ms")
        results[query.__name__] = expected
    return results


def main():
    print("SQLite", sqlite3.sqlite_version)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "history.db"
        store = SQLiteEventStore(path)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("DROP INDEX runs_recent")
            db.execute("DROP INDEX runs_unfinished")
            db.executemany(
                """INSERT INTO runs(run_id, created_at, status, policy_version, config_json)
                   VALUES (?, ?, ?, 'v1', '{}')""",
                (
                    (str(i), f"2026-01-01T00:00:00.{i:06}", "running" if i < 3 else "done")
                    for i in range(50_000)
                ),
            )
        print("Unindexed")
        before = measure(store)
        print("Indexed")
        after = measure(SQLiteEventStore(path))
        assert before["recent_runs"] == after["recent_runs"]
        assert sorted(before["unfinished_runs"]) == sorted(after["unfinished_runs"])


if __name__ == "__main__":
    main()
