"""TLS-only MySQL persistence with DPAPI credentials and transactional deduplication."""

import json
import os
from pathlib import Path
import re
import ssl

from .extract import digest


def config_path():
    return Path(os.environ["LOCALAPPDATA"]) / "wecom-agent" / "daily-work" / "mysql.dpapi"


def write_config(config):
    """Encrypt connection settings outside source control using Windows user credentials."""
    from decrypt.windows.key_cache import _dpapi

    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_dpapi(json.dumps(config).encode(), protect=True))


def read_config():
    from decrypt.windows.key_cache import _dpapi

    return json.loads(_dpapi(config_path().read_bytes(), protect=False))


def connect():
    """Refuse downgrade before authentication, even when a driver silently allows it."""
    import pymysql
    from pymysql.constants import CLIENT

    class TLSConnection(pymysql.connections.Connection):
        def _request_authentication(self):
            if not self.server_capabilities & CLIENT.SSL:
                raise RuntimeError("RDS TLS is disabled. Enable SSL before transmitting credentials or work data.")
            return super()._request_authentication()

    cfg = read_config()
    context = ssl.create_default_context(cafile=cfg.get("ssl_ca"))
    conn = TLSConnection(host=cfg["host"], port=cfg.get("port", 3306), user=cfg["user"],
                         password=cfg["password"], database=cfg["database"], charset="utf8mb4",
                         ssl=context, connect_timeout=10, read_timeout=30, write_timeout=30,
                         cursorclass=pymysql.cursors.DictCursor, autocommit=False)
    with conn.cursor() as cursor:
        cursor.execute("SHOW SESSION STATUS LIKE 'Ssl_cipher'")
        if not cursor.fetchone()["Value"]:
            conn.close()
            raise RuntimeError("An encrypted MySQL session is required.")
    return conn


def context(conn, account):
    """This is the user's personal work table; preserve all statuses, including NULL."""
    with conn.cursor() as cursor:
        cursor.execute("SELECT id, `标题`, `描述`, `状态` FROM daily_work ORDER BY id")
        tasks = cursor.fetchall()
        cursor.execute("SELECT work_key,daily_work_id,evidence_json FROM wecom_work_link WHERE account_id=%s ORDER BY id", (account,))
        links = cursor.fetchall()
    data = {"tasks": tasks, "links": links}
    return {**data, "context_hash": digest(data)}


def initialize(conn):
    """Create only the two approved auxiliary tables after TLS is available."""
    sql = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
    with conn.cursor() as cursor:
        for statement in sql.split(";"):
            if statement.strip():
                cursor.execute(statement)
    conn.commit()


def latest_report(conn, account):
    """Read only this account's committed watermark, not extraction or mail attempts."""
    with conn.cursor() as cursor:
        cursor.execute("SELECT coverage_end,snapshot_id FROM wecom_daily_report WHERE account_id=%s ORDER BY coverage_end DESC LIMIT 1", (account,))
        return cursor.fetchone()


def _title(value):
    return re.sub(r"\s+", "", value or "").casefold()


def save(conn, report, manifest, items):
    """Serialize this personal-table writer and atomically save tasks, links and the report."""
    lock = "wecom_daily_work_writer"
    with conn.cursor() as cursor:
        cursor.execute("SELECT GET_LOCK(%s,10) AS acquired", (lock,))
        if cursor.fetchone()["acquired"] != 1:
            raise RuntimeError("Another daily-work writer is active.")
    try:
        conn.begin()
        current = context(conn, manifest["account"])
        if report.get("context_hash") != current["context_hash"]:
            raise ValueError("Review current database tasks before saving; context is absent or changed.")
        if manifest.get("coverage_mode") == "since_last_success":
            # The writer lock makes watermark validation and advancement one transaction.
            last = latest_report(conn, manifest["account"])
            if not last or (last["coverage_end"] != manifest["start"]
                            and last["snapshot_id"] != manifest["snapshot_id"]):
                raise ValueError("Successful coverage changed; extract and review the remaining interval again.")
        linked = {row["work_key"] for row in current["links"]}
        titles = {_title(row["标题"]) for row in current["tasks"]}
        inserted, skipped = [], []
        with conn.cursor() as cursor:
            cursor.execute("SELECT coverage_end FROM wecom_daily_report WHERE account_id=%s AND report_date=%s FOR UPDATE",
                           (manifest["account"], manifest["date"]))
            old = cursor.fetchone()
            if old and old["coverage_end"] > manifest["cutoff"]:
                raise ValueError("An older snapshot cannot overwrite a later daily report.")
            for item in items:
                if item["category"] != "todo":
                    continue
                if item["work_key"] in linked or _title(item["title"]) in titles:
                    skipped.append(item["title"])
                    continue
                # No task number, priority, label, status or supplementary field is written.
                cursor.execute("INSERT INTO daily_work (`标题`,`描述`) VALUES (%s,%s)",
                               (item["title"], item["description"]))
                work_id = cursor.lastrowid
                cursor.execute("INSERT INTO wecom_work_link (account_id,work_key,daily_work_id,report_date,evidence_json) VALUES (%s,%s,%s,%s,%s)",
                               (manifest["account"], item["work_key"], work_id, manifest["date"], json.dumps(item["evidence"], ensure_ascii=False)))
                inserted.append(work_id)
                titles.add(_title(item["title"]))
                linked.add(item["work_key"])
            # Persist the validated preview items, never arbitrary fields from model output.
            payload = {field: report[field] for field in
                       ("account", "date", "snapshot_id", "reviewed_batches", "summary", "context_hash")}
            payload.update(items=items, inserted_ids=inserted, skipped_titles=skipped,
                           limitations=manifest["limitations"])
            if "start" in manifest:
                payload.update(coverage_start=manifest["start"], coverage_end=manifest["cutoff"])
            cursor.execute("INSERT INTO wecom_daily_report (account_id,report_date,coverage_end,snapshot_id,message_count,report_json) VALUES (%s,%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE coverage_end=VALUES(coverage_end),snapshot_id=VALUES(snapshot_id),message_count=VALUES(message_count),report_json=VALUES(report_json)",
                           (manifest["account"], manifest["date"], manifest["cutoff"], manifest["snapshot_id"], manifest["message_count"], json.dumps(payload, ensure_ascii=False)))
        conn.commit()
        return {"inserted_ids": inserted, "skipped_titles": skipped}
    except BaseException:
        conn.rollback()
        raise
    finally:
        with conn.cursor() as cursor:
            cursor.execute("SELECT RELEASE_LOCK(%s)", (lock,))
