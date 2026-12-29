"""Read-only completion check: conversation completion is not a saved and mailed report."""

import argparse
import json
from pathlib import Path
import sys

from . import storage
from .__main__ import configured_account
from .extract import digest, load_snapshot
from .report import validate


def content_hash(report):
    """Ignore coverage metadata when comparing substantive daily-report items."""
    return digest([{k: item[k] for k in ("category", "title", "description")}
                   for item in report["items"]])


def verify(checkpoint, account, recipient, conn, mail_dir):
    """Check actual artifacts and committed rows; checkpoint stage alone proves nothing."""
    manifest, messages = load_snapshot(checkpoint["manifest"])
    if manifest["account"] != account:
        raise ValueError("Snapshot does not belong to the configured account.")
    report_path = Path(checkpoint["report"])
    if not report_path.exists():
        return {"complete": False, "next_step": "review", "reason": "Validated report is missing."}
    report = json.loads(report_path.read_text(encoding="utf-8"))
    items = validate(report, manifest, messages)
    with conn.cursor() as cursor:
        cursor.execute("SELECT id,coverage_end,snapshot_id,message_count,report_json FROM wecom_daily_report "
                       "WHERE account_id=%s AND report_date=%s", (account, manifest["date"]))
        row = cursor.fetchone()
    if not row or row["snapshot_id"] != manifest["snapshot_id"]:
        return {"complete": False, "next_step": "save_or_reconcile", "reason": "Matching committed report is missing."}
    stored = json.loads(row["report_json"])
    if (row["coverage_end"] != manifest["cutoff"] or row["message_count"] != manifest["message_count"]
            or stored.get("coverage_start") != manifest["start"]
            or stored.get("coverage_end") != manifest["cutoff"]
            or stored.get("items") != items
            or any(stored.get(k) != report.get(k) for k in
                   ("account", "date", "snapshot_id", "summary", "context_hash", "reviewed_batches"))):
        raise ValueError("Committed report differs from the validated local report.")
    pending = Path(mail_dir) / f"pending-{manifest['snapshot_id']}.json"
    if not pending.exists():
        return {"complete": False, "next_step": "persist_mail_payload", "reason": "Durable mail payload is missing."}
    payload = json.loads(pending.read_text(encoding="utf-8"))
    receipt = payload.get("receipt", {})
    # A stale payload or an invented readback must not authorize a success claim.
    expected = {"account": account, "date": manifest["date"], "snapshot_id": manifest["snapshot_id"],
                "report_id": row["id"], "coverage_start": manifest["start"], "coverage_end": manifest["cutoff"],
                "inserted_ids": stored["inserted_ids"], "skipped_titles": stored["skipped_titles"]}
    if (payload.get("report") != stored or not payload.get("body")
            or any(receipt.get(k) != v for k, v in expected.items())
            or receipt.get("readback_verified") is not True):
        raise ValueError("Durable mail payload/readback receipt does not match the database.")
    with conn.cursor() as cursor:
        for work_id in stored["inserted_ids"]:
            cursor.execute("SELECT daily_work_id FROM wecom_work_link WHERE account_id=%s AND daily_work_id=%s",
                           (account, work_id))
            if not cursor.fetchone():
                raise ValueError("A recorded inserted task has no account-bound source link.")
    matched = []
    for path in Path(mail_dir).glob(f"{manifest['date']}-*.json"):
        mail = json.loads(path.read_text(encoding="utf-8"))
        if (mail.get("account") == account and mail.get("date") == manifest["date"]
                and mail.get("recipient") == recipient and mail.get("content_hash") == content_hash(stored)):
            matched.append(mail)
    # An uncertain attempt requires human reconciliation, even if another receipt is accepted.
    if any(mail.get("status") == "sending" for mail in matched):
        return {"complete": False, "next_step": "reconcile_mail", "reason": "Mail result is uncertain; do not resend."}
    if not any(mail.get("status") == "accepted" and mail.get("message_id") for mail in matched):
        return {"complete": False, "next_step": "send_mail", "reason": "No matching SMTP accepted receipt."}
    return {"complete": True, **expected, "mail_status": "accepted"}


def main():
    """Exit 2 for unfinished work, 1 for verification failure, and 0 only when complete."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", required=True)
    parser.add_argument("--recipient", required=True)
    args = parser.parse_args()
    checkpoint = json.loads(Path(args.checkpoint).read_text(encoding="utf-8-sig"))
    account = configured_account()
    conn = storage.connect()
    try:
        result = verify(checkpoint, account, args.recipient, conn, storage.config_path().parent / "mail-receipts")
    finally:
        conn.close()
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["complete"] else 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)
