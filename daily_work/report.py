"""Validate AI summaries against local evidence and render a reviewable report."""

import re

from .extract import digest

CATEGORIES = ("todo", "resolved", "waiting", "uncertain")


def validate(report, manifest, messages):
    """Reject incomplete coverage, foreign evidence and oversized work-log content."""
    for field in ("account", "date", "snapshot_id"):
        if report.get(field) != manifest[field]:
            raise ValueError(f"Report {field} does not match the extracted snapshot.")
    expected = {b["file"]: b["sha256"] for b in manifest["batches"]}
    if report.get("reviewed_batches") != expected:
        raise ValueError("Every extracted batch must be reviewed before saving a report.")
    if not isinstance(report.get("summary"), str) or not report["summary"].strip():
        raise ValueError("A daily summary is required.")
    items = report.get("items")
    if not isinstance(items, list):
        raise ValueError("items must be an array.")
    normalized, seen = [], set()
    for item in items:
        category = item.get("category")
        title, description = item.get("title", ""), item.get("description", "")
        if category not in CATEGORIES or not isinstance(title, str) or not 1 <= len(title.strip()) <= 500:
            raise ValueError("Invalid category or title (1..500 characters).")
        if not isinstance(description, str) or not description.strip():
            raise ValueError("A description is required.")
        if category == "todo" and item.get("assignee_id") != manifest["account"]:
            raise ValueError("Only the explicitly selected owner's tasks can enter daily_work.")
        evidence = item.get("evidence")
        if not isinstance(evidence, list) or not evidence:
            raise ValueError("Every item requires exact supporting message excerpts.")
        refs, quotes, clean_evidence = [], [], []
        for ref in evidence:
            message = messages.get(ref.get("source_id"))
            quote = ref.get("quote")
            if message is None or not isinstance(quote, str) or not quote.strip() or quote not in message["content"]:
                raise ValueError("Evidence is not present in the selected day's messages.")
            if len(quote) > 500:
                raise ValueError("Keep source excerpts within 500 characters.")
            refs.append(ref["source_id"])
            # Keep only reviewed evidence fields; model-added metadata may contain secrets.
            clean_evidence.append({"source_id": ref["source_id"], "quote": quote})
            quotes.append(f"{message['conversation']} | {message['time']} | {message['sender']}：{quote}")
        work_description = description.strip() + "\n\n消息依据：\n" + "\n".join(quotes)
        if len(work_description) > 4000:
            raise ValueError("Description plus evidence exceeds daily_work's 4000-character limit.")
        canonical_title = re.sub(r"\s+", "", title).casefold()
        work_key = digest([manifest["account"], sorted(set(refs)), canonical_title])
        if work_key in seen:
            raise ValueError("Duplicate item in report.")
        seen.add(work_key)
        normalized.append({"category": category, "title": title.strip(), "description": work_description,
                           "work_key": work_key, "evidence": clean_evidence,
                           "assignee_id": item.get("assignee_id")})
    return normalized


def render(report, manifest, items):
    """Render only validated data; preserve coverage limitations and evidence for review."""
    lines = [f"# {manifest['date']} 企业微信工作日报", "",
             f"账号：{manifest['owner']}（{manifest['account']}）",
             f"范围：{manifest['start']} 至 {manifest['cutoff']}",
             f"本机消息：{manifest['message_count']} 条；会话：{manifest['conversation_count']} 个", "",
             "## 今日重点", "", report["summary"], ""]
    for category, label in [("todo", "候选新待办（写入前预览）"), ("resolved", "已解决事项"),
                            ("waiting", "他人跟进／等待反馈"), ("uncertain", "待确认")]:
        lines.extend([f"## {label}", ""])
        matches = [item for item in items if item["category"] == category]
        if not matches:
            lines.append("未识别到有充分依据的事项。")
        for item in matches:
            lines.extend([f"### {item['title']}", "", item["description"], ""])
        lines.append("")
    lines.extend(["## 覆盖范围与限制", ""])
    lines.extend("- " + value for value in manifest["limitations"])
    lines.extend(["- 当前预览不会修改 daily_work，已有人工字段和状态保持不变。",
                  "- 是否重复已有人工事项，需要结合数据库上下文核对。", ""])
    return "\n".join(lines)
