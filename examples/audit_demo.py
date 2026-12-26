"""Record a local document check, export its audit trail, and optionally open the WebUI."""

from __future__ import annotations

import argparse
import hashlib
import json
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from parallax.tracing import SQLiteEventStore

RUN_ID = "notes-audit"
NOTES = "课程笔记\nSQLite 保存运行记录。\nJSONL 按顺序保存事件。\n"


def run_demo(directory: Path, output: Path, *, web: bool = False) -> None:
    database = directory / "events.sqlite3"
    store = SQLiteEventStore(database)
    store.create_run(
        RUN_ID, generation_id=None, policy_version="demo", config={"file": "notes.txt"}
    )

    document = directory / "notes.txt"
    document.write_bytes(NOTES.encode("utf-8"))
    content = document.read_bytes()
    lines = len(content.decode("utf-8").splitlines())
    digest = hashlib.sha256(content).hexdigest()
    store.record(RUN_ID, "document.read", "ok", {"bytes": len(content)})
    store.record(RUN_ID, "lines.counted", "ok", {"lines": lines})
    store.record(RUN_ID, "digest.computed", "ok", {"sha256": digest})
    store.finish_run(RUN_ID, "completed")

    SQLiteEventStore(database, read_only=True).export_jsonl(RUN_ID, output)
    with output.open(encoding="utf-8") as stream:
        header = json.loads(next(stream))["data"]
        print(f"{header['run_id']} / {header['status']}")
        for line in stream:
            event = json.loads(line)["data"]
            print(f"{event['sequence']:02d}  {event['event']:<16}  {json.dumps(event['data'])}")

    if web:
        from parallax.web import serve
        from parallax.web.store import WebStore

        archive = WebStore(directory / "webui.sqlite3")
        source = archive.create_conversation("原始笔记", [])
        archive.add_message(source, "user", NOTES)
        report = archive.create_conversation("课程笔记归档", [source])
        archive.add_message(report, "user", "核对 notes.txt 的行数与 SHA-256，并保存运行记录。")
        archive.add_message(
            report,
            "assistant",
            f"### 本地核对结果\n\n文件共 {lines} 行，UTF-8 编码占 {len(content)} 字节。"
            f"\n\nSHA-256\n\n```text\n{digest}\n```\n\n"
            f"运行 {RUN_ID} 的三个事件已按顺序导出到 JSONL。",
        )
        print("在左侧打开「课程笔记归档」。按 Ctrl+C 结束演示。", flush=True)
        serve(directory, directory / "skills", "127.0.0.1", 0)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--web", action="store_true", help="open the demonstration conversations")
    parser.add_argument("--output", type=Path, help="keep the JSONL export at a new file path")
    parser.add_argument(
        "--keep", type=Path, metavar="NEW_DIR", help="keep the demo in a new directory"
    )
    args = parser.parse_args()
    try:
        with ExitStack() as stack:
            if args.keep is None:
                directory = Path(stack.enter_context(TemporaryDirectory(prefix="parallax-demo-")))
            else:
                directory = args.keep
                directory.mkdir(parents=True)
            run_demo(directory, args.output or directory / "trace.jsonl", web=args.web)
    except FileExistsError as error:
        parser.exit(1, f"{error}\n")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
