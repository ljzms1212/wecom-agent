"""Daily boundary, evidence, deduplication and transaction checks using synthetic data."""

from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from daily_work.extract import SHANGHAI, batches, cleanup_snapshots, continuation_window, day_window, load_snapshot, select_messages
from daily_work.report import validate
from daily_work import storage


class DailyWorkTests(unittest.TestCase):
    def setUp(self):
        self.manifest = {"account": "owner", "date": "2026-09-16", "snapshot_id": "snapshot",
                         "cutoff": "2026-09-16T18:30:00+08:00", "message_count": 1,
                         "batches": [{"file": "batch-0001.json", "sha256": "hash"}]}
        self.messages = {"source": {"content": "请张三明天确认接口字段", "conversation": "项目群",
                                    "time": "2026-09-16T10:00:00+08:00", "sender": "同事"}}
        self.report = {"account": "owner", "date": "2026-09-16", "snapshot_id": "snapshot",
                       "reviewed_batches": {"batch-0001.json": "hash"}, "summary": "推进接口确认",
                       "items": [{"category": "todo", "assignee_id": "owner", "title": "确认接口字段",
                                  "description": "确认字段并反馈，截止明天。",
                                  "evidence": [{"source_id": "source", "quote": "请张三明天确认接口字段"}]}]}

    def test_shanghai_boundary_and_current_day_cutoff(self):
        start, end = day_window("2026-09-16", datetime(2026, 9, 16, 18, 30, tzinfo=SHANGHAI))
        self.assertEqual(end-start, 18*3600+30*60)
        self.assertEqual(datetime.fromtimestamp(start, SHANGHAI).hour, 0)

    def test_continuation_spans_weekend_and_uses_committed_cutoff(self):
        start, end = continuation_window("2026-09-18T08:00:00+08:00",
                                         datetime(2026, 9, 21, 8, tzinfo=SHANGHAI))
        self.assertEqual(end-start, 72*3600)
        # Retrying extraction uses the same committed start, even after a failed run.
        retried, _ = continuation_window("2026-09-18T08:00:00+08:00",
                                         datetime(2026, 9, 21, 9, tzinfo=SHANGHAI))
        self.assertEqual(start, retried)

    def test_continuation_rejects_missing_naive_and_future_cutoffs(self):
        now = datetime(2026, 9, 17, 8, tzinfo=SHANGHAI)
        for cutoff in (None, "2026-09-16T08:00:00", "2026-09-17T08:00:00+08:00",
                       "2026-09-18T08:00:00+08:00"):
            with self.subTest(cutoff=cutoff), self.assertRaises(ValueError):
                continuation_window(cutoff, now)

    def test_adjacent_cross_day_intervals_have_no_gap_or_duplicate(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE message_table(message_id,conversation_id,sender_id,send_time,content_type,content)")
        start, boundary = continuation_window("2026-09-16T18:54:06+08:00",
                                              datetime(2026, 9, 17, 8, tzinfo=SHANGHAI))
        end = boundary + 86400
        stamps = [start, boundary-1, boundary, end-1, start*1000, boundary*1000-1,
                  boundary*1000, end*1000-1, end, end*1000]
        conn.executemany("INSERT INTO message_table VALUES (?,'conv','sender',?,0,'text')", enumerate(stamps))
        first = {r[0] for r in select_messages(conn, start, boundary)}
        second = {r[0] for r in select_messages(conn, boundary, end)}
        self.assertFalse(first & second)
        self.assertEqual(first | second, set(range(8)))

    def test_latest_report_is_scoped_to_configured_account(self):
        conn = MagicMock()
        storage.latest_report(conn, "owner")
        sql, args = conn.cursor.return_value.__enter__.return_value.execute.call_args.args
        self.assertIn("WHERE account_id=%s", sql)
        self.assertEqual(args, ("owner",))

    def test_changed_watermark_blocks_incremental_save_without_advancing(self):
        conn, cursor = self.database()
        self.report["context_hash"] = "current"
        self.manifest.update(coverage_mode="since_last_success", start="2026-09-15T08:00:00+08:00")
        with patch.object(storage, "context", return_value={"context_hash": "current"}), \
             patch.object(storage, "latest_report", return_value={"coverage_end": "2026-09-16T08:00:00+08:00", "snapshot_id": "other"}):
            with self.assertRaisesRegex(ValueError, "coverage changed"):
                storage.save(conn, self.report, self.manifest, [])
        conn.rollback.assert_called_once()
        conn.commit.assert_not_called()
        self.assertFalse(any(call.args[0].startswith("INSERT") for call in cursor.execute.call_args_list))

    def test_incremental_save_commits_coverage_with_report(self):
        conn, cursor = self.database()
        self.report["context_hash"] = "current"
        self.manifest.update(coverage_mode="since_last_success", start="2026-09-15T08:00:00+08:00", limitations=[])
        with patch.object(storage, "context", return_value={"context_hash": "current", "tasks": [], "links": []}), \
             patch.object(storage, "latest_report", return_value={"coverage_end": self.manifest["start"], "snapshot_id": "previous"}):
            storage.save(conn, self.report, self.manifest, [])
        call = next(call for call in cursor.execute.call_args_list if call.args[0].startswith("INSERT INTO wecom_daily_report"))
        payload = json.loads(call.args[1][-1])
        self.assertEqual(payload["coverage_start"], self.manifest["start"])
        self.assertEqual(payload["coverage_end"], self.manifest["cutoff"])
        conn.commit.assert_called_once()

    def test_seconds_and_milliseconds_exclude_next_day(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE message_table(message_id,conversation_id,sender_id,send_time,content_type,content)")
        start, end = day_window("2026-09-16", datetime(2026, 9, 17, tzinfo=SHANGHAI))
        stamps = [start-1, start, end-1, end, start*1000, end*1000-1, end*1000]
        conn.executemany("INSERT INTO message_table VALUES (?,'conv','sender',?,0,'text')", enumerate(stamps))
        self.assertEqual({r[0] for r in select_messages(conn, start, end)}, {1, 2, 4, 5})

    def test_large_message_is_not_truncated(self):
        rows = [{"content": "x"*100}, {"content": "small"}]
        self.assertEqual([item for batch in batches(rows, 20) for item in batch], rows)

    def test_retention_only_removes_expired_known_snapshots(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, day in [("a"*64, "01"), ("b"*64, "15"), ("c"*64, "01")]:
                folder = root / name
                folder.mkdir()
                (folder / "manifest.json").write_text(json.dumps({
                    "snapshot_id": name, "cutoff": f"2026-09-{day}T17:00:00+08:00"}))
                (folder / "batch-0001.json").write_text("[]")
            # Unknown content means this directory is not safe for automatic cleanup.
            (root / ("c"*64) / "keep.txt").write_text("manual notes")
            cleanup_snapshots(root, datetime(2026, 9, 16, tzinfo=SHANGHAI))
            self.assertFalse((root / ("a"*64)).exists())
            self.assertTrue((root / ("b"*64)).exists())
            self.assertTrue((root / ("c"*64) / "keep.txt").exists())

    def test_schema_initialization_has_only_two_create_statements(self):
        conn = MagicMock()
        storage.initialize(conn)
        calls = conn.cursor.return_value.__enter__.return_value.execute.call_args_list
        self.assertEqual(len(calls), 2)
        for call in calls:
            self.assertIn("CREATE TABLE IF NOT EXISTS wecom_", call.args[0])

    def test_valid_todo_includes_source_in_description(self):
        item = validate(self.report, self.manifest, self.messages)[0]
        self.assertIn("消息依据", item["description"])
        self.assertEqual(len(item["work_key"]), 64)

    def test_other_owner_missing_batch_or_invented_quote_are_rejected(self):
        changes = [lambda r: r.update(account="other"),
                   lambda r: r.update(reviewed_batches={}),
                   lambda r: r["items"][0].update(assignee_id="other"),
                   lambda r: r["items"][0]["evidence"][0].update(quote="不存在的证据")]
        for change in changes:
            with self.subTest(change=change):
                report = deepcopy(self.report)
                change(report)
                with self.assertRaises(ValueError):
                    validate(report, self.manifest, self.messages)

    def test_overlong_description_and_duplicate_items_are_rejected(self):
        report = deepcopy(self.report)
        report["items"][0]["description"] = "x"*4000
        with self.assertRaises(ValueError):
            validate(report, self.manifest, self.messages)
        report = deepcopy(self.report)
        report["items"].append(deepcopy(report["items"][0]))
        with self.assertRaises(ValueError):
            validate(report, self.manifest, self.messages)

    def test_corrupt_batch_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            manifest = deepcopy(self.manifest)
            manifest["batches"][0]["count"] = 1
            (path/"manifest.json").write_text(json.dumps(manifest))
            (path/"batch-0001.json").write_text("[]")
            with self.assertRaises(ValueError):
                load_snapshot(path/"manifest.json")

    def database(self):
        conn = MagicMock()
        cursor = conn.cursor.return_value.__enter__.return_value
        cursor.fetchone.side_effect = [{"acquired": 1}, None]
        cursor.lastrowid = 123
        return conn, cursor

    def test_save_only_inserts_title_and_description(self):
        conn, cursor = self.database()
        self.manifest["limitations"] = []
        self.report["context_hash"] = "current"
        with patch.object(storage, "context", return_value={"context_hash": "current", "tasks": [], "links": []}):
            result = storage.save(conn, self.report, self.manifest, validate(self.report, self.manifest, self.messages))
        self.assertEqual(result["inserted_ids"], [123])
        writes = [call.args[0] for call in cursor.execute.call_args_list if "daily_work" in call.args[0]]
        self.assertIn("INSERT INTO daily_work (`标题`,`描述`) VALUES (%s,%s)", writes)
        self.assertFalse(any("UPDATE daily_work" in sql for sql in writes))
        conn.commit.assert_called_once()

    def test_unreviewed_fields_are_not_persisted(self):
        # Model-added fields must not silently upload data absent from the preview.
        self.report["raw_chat_dump"] = "PRIVATE_TOP_LEVEL"
        self.report["items"][0]["raw_message"] = "PRIVATE_ITEM"
        self.report["items"][0]["evidence"][0]["extra_secret"] = "PRIVATE_EVIDENCE"
        self.report["context_hash"] = "current"
        self.manifest["limitations"] = []
        original = deepcopy(self.report)
        items = validate(self.report, self.manifest, self.messages)
        conn, cursor = self.database()
        with patch.object(storage, "context", return_value={"context_hash": "current", "tasks": [], "links": []}):
            result = storage.save(conn, self.report, self.manifest, items)
        self.assertEqual(result["inserted_ids"], [123])
        link_call = next(call for call in cursor.execute.call_args_list
                         if call.args[0].startswith("INSERT INTO wecom_work_link"))
        report_call = next(call for call in cursor.execute.call_args_list
                           if call.args[0].startswith("INSERT INTO wecom_daily_report"))
        payload = json.loads(report_call.args[1][-1])
        expected_evidence = [{"source_id": "source", "quote": "请张三明天确认接口字段"}]
        self.assertEqual(json.loads(link_call.args[1][-1]), expected_evidence)
        self.assertEqual(payload["items"][0]["evidence"], expected_evidence)
        self.assertEqual(payload["items"][0]["description"], items[0]["description"])
        self.assertEqual(payload["summary"], self.report["summary"])
        for marker in ("PRIVATE_TOP_LEVEL", "PRIVATE_ITEM", "PRIVATE_EVIDENCE"):
            self.assertNotIn(marker, json.dumps(payload))
        self.assertEqual(self.report, original)

    def test_repeated_evidence_or_existing_title_does_not_insert(self):
        item = validate(self.report, self.manifest, self.messages)[0]
        for tasks, links in [([], [{"work_key": item["work_key"]}]), ([{"标题": item["title"]}], [])]:
            conn, cursor = self.database()
            self.report["context_hash"] = "current"
            self.manifest["limitations"] = []
            with patch.object(storage, "context", return_value={"context_hash": "current", "tasks": tasks, "links": links}):
                result = storage.save(conn, self.report, self.manifest, [item])
            self.assertEqual(result["inserted_ids"], [])
            self.assertFalse(any(call.args[0].startswith("INSERT INTO daily_work ") for call in cursor.execute.call_args_list))

    def test_link_failure_rolls_back_task_insert(self):
        conn, cursor = self.database()
        def fail_link(sql, args=None):
            if sql.startswith("INSERT INTO wecom_work_link"):
                raise RuntimeError("simulated failure")
        cursor.execute.side_effect = fail_link
        self.report["context_hash"] = "current"
        with patch.object(storage, "context", return_value={"context_hash": "current", "tasks": [], "links": []}):
            with self.assertRaises(RuntimeError):
                storage.save(conn, self.report, self.manifest, validate(self.report, self.manifest, self.messages))
        conn.rollback.assert_called_once()
        conn.commit.assert_not_called()

    def test_changed_manual_context_blocks_writes(self):
        conn, cursor = self.database()
        self.report["context_hash"] = "old"
        with patch.object(storage, "context", return_value={"context_hash": "new"}):
            with self.assertRaises(ValueError):
                storage.save(conn, self.report, self.manifest, [])
        conn.rollback.assert_called_once()
        self.assertFalse(any(call.args[0].startswith("INSERT") for call in cursor.execute.call_args_list))
