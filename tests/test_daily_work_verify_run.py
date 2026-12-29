"""Regression checks for a heartbeat ending without a saved report and accepted email."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock

from daily_work.extract import digest
from daily_work.verify_run import content_hash, verify


class VerifyRunTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.manifest = {"account": "owner", "date": "2026-09-23", "snapshot_id": "snapshot",
                         "start": "2026-09-22T08:00:00+08:00", "cutoff": "2026-09-23T08:00:00+08:00",
                         "message_count": 0, "batches": []}
        self.write("manifest.json", self.manifest)
        self.checkpoint = {"manifest": str(self.root / "manifest.json"),
                           "report": str(self.root / "report.json"), "stage": "complete"}
        self.report = {"account": "owner", "date": "2026-09-23", "snapshot_id": "snapshot",
                       "summary": "No new tasks.", "context_hash": digest({}), "reviewed_batches": {}, "items": []}
        self.stored = {**self.report, "coverage_start": self.manifest["start"],
                       "coverage_end": self.manifest["cutoff"], "inserted_ids": [], "skipped_titles": []}
        self.row = {"id": 9, "snapshot_id": "snapshot", "coverage_end": self.manifest["cutoff"],
                    "message_count": 0, "report_json": json.dumps(self.stored)}
        self.conn = MagicMock()
        self.conn.cursor.return_value.__enter__.return_value.fetchone.return_value = self.row
        self.receipt = {"account": "owner", "date": "2026-09-23", "snapshot_id": "snapshot", "report_id": 9,
                        "coverage_start": self.manifest["start"], "coverage_end": self.manifest["cutoff"],
                        "inserted_ids": [], "skipped_titles": [], "readback_verified": True}
        self.mail = {"account": "owner", "date": "2026-09-23", "recipient": "owner@example.test",
                     "content_hash": content_hash(self.stored), "status": "accepted", "message_id": "<test>"}

    def write(self, name, data):
        (self.root / name).write_text(json.dumps(data), encoding="utf-8")

    def run_check(self):
        return verify(self.checkpoint, "owner", "owner@example.test", self.conn, self.root)

    def ready(self):
        self.write("report.json", self.report)
        self.write("pending-snapshot.json", {"report": self.stored, "receipt": self.receipt, "body": "full report"})
        self.write("2026-09-23-test.json", self.mail)

    def test_checkpoint_complete_cannot_hide_missing_report(self):
        self.assertEqual(self.run_check()["next_step"], "review")

    def test_report_without_commit_is_unfinished(self):
        self.ready()
        self.conn.cursor.return_value.__enter__.return_value.fetchone.return_value = None
        self.assertEqual(self.run_check()["next_step"], "save_or_reconcile")

    def test_changed_database_report_is_rejected(self):
        self.ready()
        self.row["coverage_end"] = "older"
        with self.assertRaisesRegex(ValueError, "differs"):
            self.run_check()

    def test_missing_payload_does_not_claim_success(self):
        self.ready()
        (self.root / "pending-snapshot.json").unlink()
        self.assertEqual(self.run_check()["next_step"], "persist_mail_payload")

    def test_pending_failed_and_foreign_mail_are_not_success(self):
        self.ready()
        for change, step in [({"status": "sending"}, "reconcile_mail"),
                             ({"status": "failed"}, "send_mail"),
                             ({"recipient": "other@example.test"}, "send_mail"),
                             ({"content_hash": "other"}, "send_mail")]:
            with self.subTest(change=change):
                self.write("2026-09-23-test.json", {**self.mail, **change})
                result = self.run_check()
                self.assertFalse(result["complete"])
                self.assertEqual(result["next_step"], step)

    def test_verified_database_and_accepted_mail_complete_without_writes(self):
        self.ready()
        self.assertTrue(self.run_check()["complete"])
        self.conn.commit.assert_not_called()
        calls = self.conn.cursor.return_value.__enter__.return_value.execute.call_args_list
        self.assertTrue(all(call.args[0].startswith("SELECT") for call in calls))

    def test_metadata_only_change_does_not_change_mail_hash(self):
        self.assertEqual(content_hash(self.stored), content_hash({**self.stored, "coverage_end": "later"}))


if __name__ == "__main__":
    unittest.main()
