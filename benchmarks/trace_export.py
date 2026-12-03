"""Compare JSONL export against the original exporter on the same SQLite database."""

from __future__ import annotations

import argparse
import filecmp
import gc
import hashlib
import json
import platform
import runpy
import sqlite3
import statistics
import subprocess
import tracemalloc
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from parallax.tracing import SQLiteEventStore

BASELINE = "95c8fdec56ea50c1a47c71a7c37b2e7e22a60e2c"
ROOT = Path(__file__).resolve().parents[1]
RUN_ID = "benchmark"


def load_baseline(directory: Path):
    source = directory / "baseline_sqlite.py"
    with source.open("wb") as stream:
        subprocess.run(
            ["git", "show", f"{BASELINE}:src/parallax/tracing/sqlite.py"],
            cwd=ROOT, stdout=stream, check=True,
        )
    return runpy.run_path(str(source))["SQLiteEventStore"]


def seed(database: Path, count: int, payload_bytes: int) -> None:
    SQLiteEventStore(database)
    timestamp = "2026-01-01T00:00:00+00:00"
    payload = json.dumps({"text": "x" * payload_bytes})
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(
            "INSERT INTO runs VALUES (?, ?, ?, 'completed', NULL, 'bench', '{}')",
            (RUN_ID, timestamp, timestamp),
        )
        db.executemany(
            """INSERT INTO events
               (run_id, sequence, timestamp, event_type, status, trace_id, data_json)
               VALUES (?, ?, ?, 'document.read', 'ok', ?, ?)""",
            ((RUN_ID, index, timestamp, RUN_ID, payload) for index in range(1, count + 1)),
        )


def measure(store, destination: Path) -> int:
    gc.collect()
    tracemalloc.start()
    try:
        store.export_jsonl(RUN_ID, destination)
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
        gc.collect()


def compare(directory: Path, count: int, payload_bytes: int, repeats: int, baseline) -> dict:
    directory.mkdir()
    database = directory / "events.sqlite3"
    seed(database, count, payload_bytes)
    stores = {
        "baseline": baseline(database),
        "streaming": SQLiteEventStore(database, read_only=True),
    }
    peaks = {name: [] for name in stores}
    paths = {name: directory / f"{name}.jsonl" for name in stores}
    for index in range(repeats):
        order = ("baseline", "streaming") if index % 2 == 0 else ("streaming", "baseline")
        for name in order:
            paths[name].unlink(missing_ok=True)
            peaks[name].append(measure(stores[name], paths[name]))
        filecmp.clear_cache()
        if not filecmp.cmp(paths["baseline"], paths["streaming"], shallow=False):
            raise ValueError("exported files differ")
    with paths["streaming"].open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return {
        "events": count,
        "baseline_peak_bytes": statistics.median(peaks["baseline"]),
        "streaming_peak_bytes": statistics.median(peaks["streaming"]),
        "output_bytes": paths["streaming"].stat().st_size,
        "sha256": digest,
    }


def positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return value


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", nargs="+", type=positive, default=[2_000, 20_000])
    parser.add_argument("--payload-bytes", type=positive, default=512)
    parser.add_argument("--repeats", type=positive, default=3)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="parallax-bench-") as temp:
        directory = Path(temp)
        baseline = load_baseline(directory)
        results = [
            compare(directory / str(index), count, args.payload_bytes, args.repeats, baseline)
            for index, count in enumerate(args.events)
        ]
    report = {
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "platform": platform.system(),
        "baseline": BASELINE,
        "payload_bytes": args.payload_bytes,
        "repeats": args.repeats,
        "results": results,
    }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
