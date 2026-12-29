"""Explicit daily-work steps: extract, inspect context, preview, then approved persistence."""

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import sys

from . import storage
from .extract import SHANGHAI, continuation_window, extract, load_snapshot
from .report import render, validate


def configured_account():
    """Bind each operation to the protected local configuration, not an AI-supplied account."""
    cfg = storage.read_config()
    os.environ["WECOM_DATA_DIR"] = cfg["account_dir"]
    return Path(cfg["account_dir"]).parent.name


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    read = sub.add_parser("extract")
    period = read.add_mutually_exclusive_group()
    period.add_argument("--date")
    period.add_argument("--since-last-success", action="store_true")
    sub.add_parser("check-db")
    sub.add_parser("init-db")
    ctx = sub.add_parser("context")
    ctx.add_argument("--output", required=True)
    for name in ("preview", "save"):
        step = sub.add_parser(name)
        step.add_argument("--manifest", required=True)
        step.add_argument("--report", required=True)
        if name == "preview":
            step.add_argument("--output", required=True)
    args = parser.parse_args()
    account = configured_account()
    if args.command == "extract":
        root = storage.config_path().parent / "work"
        window = None
        now = datetime.now(SHANGHAI)
        if args.since_last_success:
            conn = storage.connect()
            try:
                last = storage.latest_report(conn, account)
                window = continuation_window(last["coverage_end"] if last else None, now)
            finally:
                conn.close()
        print(extract(args.date or now.date().isoformat(), root, window=window))
        return
    if args.command in ("preview", "save"):
        manifest, messages = load_snapshot(args.manifest)
        if manifest["account"] != account:
            raise ValueError("Snapshot belongs to a different configured account.")
        report = json.loads(Path(args.report).read_text(encoding="utf-8"))
        items = validate(report, manifest, messages)
        if args.command == "preview":
            output = Path(args.output)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(render(report, manifest, items), encoding="utf-8")
            print(json.dumps({"preview": str(output), "candidate_todos": sum(i["category"] == "todo" for i in items)}, ensure_ascii=False))
            return
        if not storage.read_config().get("writes_enabled", False):
            raise PermissionError("First preview approval is pending; database writes remain disabled.")
    conn = storage.connect()
    try:
        if args.command == "check-db":
            print("MySQL TLS connection verified.")
        elif args.command == "init-db":
            storage.initialize(conn)
            print("Auxiliary tables ready; daily_work unchanged.")
        elif args.command == "context":
            Path(args.output).write_text(json.dumps(storage.context(conn, account), ensure_ascii=False, indent=2), encoding="utf-8")
            print("Database context saved locally.")
        elif args.command == "save":
            print(json.dumps(storage.save(conn, report, manifest, items), ensure_ascii=False))
    finally:
        conn.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Expected diagnostics contain no connection configuration or raw chat bodies.
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)
