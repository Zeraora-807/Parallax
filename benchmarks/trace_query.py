"""Compare full CLI output plus client filtering with an indexed CLI event page."""

from __future__ import annotations

import argparse
import json
import platform
import sqlite3
import statistics
import subprocess
import sys
from itertools import islice
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from _trace_fixture import RUN_ID, positive, seed

LIMIT = 10
PAYLOAD_BYTES = 512
ERROR_EVERY = 1000


def read_page(command: str, database: Path, after: int) -> tuple[dict, int]:
    cli = [sys.executable, "-X", "utf8", "-m", "parallax.cli", "logs", command, RUN_ID]
    cli.extend(["--database", str(database)])
    if command == "query":
        cli.extend(["--status", "error", "--after", str(after), "--limit", str(LIMIT)])
    raw = subprocess.check_output(cli)
    result = json.loads(raw)
    if command == "show":
        events = result["events"]
        matches = (
            event for event in events if event["sequence"] > after and event["status"] == "error"
        )
        page = list(islice(matches, LIMIT))
        result = {
            "run_id": RUN_ID,
            "through": events[-1]["sequence"],
            "next_after": page[-1]["sequence"] if next(matches, None) is not None else None,
            "events": page,
        }
    return result, len(raw)


def compare(database: Path, after: int, repeats: int) -> dict:
    samples: dict[str, list[float]] = {"show": [], "query": []}
    sizes = {}
    for trial in range(repeats + 1):
        pages = {}
        commands = ("show", "query") if trial % 2 == 0 else ("query", "show")
        for command in commands:
            started = perf_counter_ns()
            pages[command], sizes[command] = read_page(command, database, after)
            elapsed_ms = (perf_counter_ns() - started) / 1_000_000
            if trial:
                samples[command].append(elapsed_ms)
        if pages["query"] != pages["show"]:
            raise ValueError("the events or page boundaries differ")
    return {
        "returned_sequences": [row["sequence"] for row in pages["query"]["events"]],
        "stdout_bytes": sizes,
        "median_ms": {name: statistics.median(times) for name, times in samples.items()},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", type=positive, default=50_000)
    parser.add_argument("--repeats", type=positive, default=5)
    args = parser.parse_args()
    after = args.events // 2
    with TemporaryDirectory(prefix="parallax-query-bench-") as temp:
        database = Path(temp) / "events.sqlite3"
        seed(database, args.events, PAYLOAD_BYTES, error_every=ERROR_EVERY)
        result = compare(database, after, args.repeats)
    report = {
        "platform": platform.system(),
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "events": args.events,
        "payload_bytes": PAYLOAD_BYTES,
        "error_every": ERROR_EVERY,
        "after": after,
        "limit": LIMIT,
        "repeats": args.repeats,
        **result,
    }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
