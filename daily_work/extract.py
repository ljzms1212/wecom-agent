"""Extract one account's local daily messages into bounded, auditable analysis batches."""

from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile

SHANGHAI = timezone(timedelta(hours=8))


def digest(value):
    """Hash canonical JSON for stable message, batch and snapshot identifiers."""
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def day_window(day, now=None):
    """Use Shanghai calendar days, capped at the extraction start for the current day."""
    now = now or datetime.now(SHANGHAI)
    start = datetime.combine(date.fromisoformat(day), time.min, SHANGHAI)
    end = min(start + timedelta(days=1), now.astimezone(SHANGHAI))
    if end <= start:
        raise ValueError("Cannot extract a future day.")
    return int(start.timestamp()), int(end.timestamp())


def select_messages(conn, start, end):
    """Handle both seconds and milliseconds; preserve the half-open day boundary."""
    return conn.execute(
        "SELECT message_id, conversation_id, sender_id, send_time, content_type, content "
        "FROM message_table WHERE (send_time >= ? AND send_time < ?) "
        "OR (send_time >= ? AND send_time < ?) ORDER BY conversation_id, send_time, message_id",
        (start, end, start * 1000, end * 1000),
    )


def batches(messages, max_chars=40000):
    """Bound batch size without cutting a message; exceptionally long messages stay intact."""
    batch, size = [], 0
    for message in messages:
        length = len(json.dumps(message, ensure_ascii=False))
        if batch and size + length > max_chars:
            yield batch
            batch, size = [], 0
        batch.append(message)
        size += length
    if batch:
        yield batch


def cleanup_snapshots(root, now=None):
    """Expire seven-day-old snapshots; never follow links or remove unknown files."""
    root = Path(root).resolve()
    cutoff = (now or datetime.now(SHANGHAI)) - timedelta(days=7)
    for directory in root.iterdir():
        # Resolve and validate every target before any deletion, including Windows junctions.
        if not re.fullmatch(r"[0-9a-f]{64}", directory.name) or directory.resolve() != directory:
            continue
        if not directory.is_dir():
            continue
        files = list(directory.iterdir())
        if any(not f.is_file() or f.is_symlink() or f.resolve().parent != directory
               or not re.fullmatch(r"manifest\.json|report\.json|batch-\d{4}\.json", f.name) for f in files):
            continue
        try:
            manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
            expired = datetime.fromisoformat(manifest["cutoff"]) < cutoff
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if expired and manifest.get("snapshot_id") == directory.name:
            for file in files:
                file.unlink()
            directory.rmdir()


def continuation_window(coverage_end, now=None):
    """Resume committed coverage across days/weekends; never silently skip missing history."""
    if not coverage_end:
        raise ValueError("No successful report exists; establish an approved initial coverage first.")
    start = datetime.fromisoformat(coverage_end)
    end = now or datetime.now(SHANGHAI)
    if start.tzinfo is None or end.tzinfo is None or int(end.timestamp()) <= int(start.timestamp()):
        raise ValueError("Coverage must have time zones and advance beyond the last successful cutoff.")
    return int(start.timestamp()), int(end.timestamp())


def extract(day, root, *, window=None):
    """Create a local snapshot; never query another account or persist decrypted DB copies."""
    from decrypt.windows.key_cache import get_key
    from decrypt.windows.wecom_paths import data_dir
    from decrypt.windows import wecom_win as local
    from decrypt.wxwork_crypto import decrypt_database

    account_dir = Path(data_dir())
    account = account_dir.parent.name
    start, end = window if window is not None else day_window(day)
    key = get_key()
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    cleanup_snapshots(root)
    users, conversations = {}, {}
    messages = []
    # Copies live under this run and are deleted after extraction, including on failure.
    with tempfile.TemporaryDirectory(dir=root, prefix="snapshot-") as temporary:
        def snapshot(name):
            src = account_dir / name
            before = src.stat()
            encrypted = Path(temporary) / (name + ".encrypted")
            shutil.copyfile(src, encrypted)
            after = src.stat()
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise RuntimeError("Source database changed during copying; retry extraction.")
            plain = Path(temporary) / name
            decrypt_database(str(encrypted), str(plain), key)
            conn = sqlite3.connect(plain)
            conn.text_factory = lambda b: b.decode("utf-8", "replace")
            return conn

        for name, sql, target in [
            ("user.db", "SELECT id, name FROM user_table", users),
            ("session.db", "SELECT id, name FROM conversation_table", conversations),
        ]:
            conn = snapshot(name)
            try:
                target.update((str(uid), value) for uid, value in conn.execute(sql) if value)
            finally:
                conn.close()
        # Folder/account ID must actually exist in the local contacts; no heuristic owner guess.
        if account not in users:
            raise ValueError("Account identity is not present in user.db; confirm owner mapping before analysis.")
        conn = snapshot("message.db")
        try:
            if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("The copied message database failed integrity checking.")
            for mid, cid, sender, stamp, kind, raw in select_messages(conn, start, end):
                cid, sender = str(cid), str(sender)
                seconds = stamp / 1000 if stamp > 20_000_000_000 else stamp
                messages.append({
                    "source_id": digest([account, cid, str(mid)]),
                    "message_id": str(mid), "conversation_id": cid,
                    "conversation": local.res_conv(cid, conversations, users, account),
                    "sender_id": sender, "sender": users.get(sender, sender),
                    "is_self": sender == account,
                    "time": datetime.fromtimestamp(seconds, SHANGHAI).isoformat(),
                    "type": local.ex.type_name(kind), "content_type": kind,
                    "content": local.ex.render(kind, raw),
                })
        finally:
            conn.close()
    snapshot_id = digest([account, day, start, end, messages])
    destination = root / snapshot_id
    destination.mkdir()
    batch_info = []
    for number, group in enumerate(batches(messages), 1):
        name = f"batch-{number:04d}.json"
        (destination / name).write_text(json.dumps(group, ensure_ascii=False, indent=2), encoding="utf-8")
        batch_info.append({"file": name, "sha256": digest(group), "count": len(group)})
    manifest = {
        "account": account, "owner": users[account], "date": day, "snapshot_id": snapshot_id,
        "start": datetime.fromtimestamp(start, SHANGHAI).isoformat(),
        "cutoff": datetime.fromtimestamp(end, SHANGHAI).isoformat(),
        "message_count": len(messages), "conversation_count": len({m["conversation_id"] for m in messages}),
        "types": dict(Counter(m["type"] for m in messages)), "batches": batch_info,
        "limitations": ["Only locally synchronized main-database messages; WAL is not merged.",
                        "Binary messages use heuristic parsing; images, voice and attachments are not transcribed."],
    }
    if window is not None:
        manifest["coverage_mode"] = "since_last_success"
    path = destination / "manifest.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def load_snapshot(path):
    """Validate local batch integrity before using AI evidence or coverage claims."""
    path = Path(path)
    manifest = json.loads(path.read_text(encoding="utf-8"))
    messages = {}
    for batch in manifest["batches"]:
        filename = batch["file"]
        if Path(filename).name != filename:
            raise ValueError("Invalid batch path.")
        group = json.loads((path.parent / filename).read_text(encoding="utf-8"))
        if digest(group) != batch["sha256"] or len(group) != batch["count"]:
            raise ValueError("Batch content changed after extraction.")
        for message in group:
            if message["source_id"] in messages:
                raise ValueError("Duplicate message identifier.")
            messages[message["source_id"]] = message
    if len(messages) != manifest["message_count"]:
        raise ValueError("Incomplete snapshot.")
    return manifest, messages
