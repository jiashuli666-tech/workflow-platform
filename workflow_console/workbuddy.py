#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""WorkBuddy 工序会话的只读镜像。

数据源：
- .workbuddy/workbuddy.db 的 sessions / automations
- .workbuddy/projects/*/<sessionId>.jsonl 的真实对话记录
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import actions
import config


WB_DIR = Path(r"D:\我的文件\AI模型工作区\workbuddy工作区\.workbuddy")
DB_PATH = WB_DIR / "workbuddy.db"
ENDPOINT_PATH = WB_DIR / "wbipc" / "endpoint.json"
PROJECTS_DIR = WB_DIR / "projects"
RO_COPY = config.WORKSPACE / "_inbox" / "wb_ro"
DRAFTS_DIR = config.WORKSPACE / "_inbox" / "workbuddy_drafts"

PHASES = [
    ("总控", "总控"),
    ("提示词", "支撑"),
    ("提资产", "内容生成"),
    ("白膜预演", "内容生成"),
    ("出分镜", "内容生成"),
    ("生资产", "内容生成"),
    ("剪高光", "成品"),
    ("导分镜", "落库"),
    ("导资产", "落库"),
    ("补音色", "落库"),
    ("抽帧质检", "成品"),
    ("配字幕", "成品"),
    ("配bgm", "成品"),
    ("分小集", "成品"),
    ("填表格", "成品"),
    ("流水线日志", "支撑"),
]

PHASE_ORDER = ["总控", "内容生成", "落库", "成品", "支撑", "其他"]


def _connect() -> sqlite3.Connection:
    try:
        conn = sqlite3.connect(f"file:{DB_PATH.as_posix()}?mode=ro", uri=True, timeout=3)
        conn.row_factory = sqlite3.Row
        conn.execute("select 1 from sessions limit 1").fetchone()
        return conn
    except Exception:
        RO_COPY.mkdir(parents=True, exist_ok=True)
        copy = RO_COPY / "workbuddy.db"
        shutil.copy2(DB_PATH, copy)
        for suffix in ("-wal", "-shm"):
            source = DB_PATH.with_name(DB_PATH.name + suffix)
            if source.exists():
                shutil.copy2(source, copy.with_name(copy.name + suffix))
        conn = sqlite3.connect(str(copy))
        conn.row_factory = sqlite3.Row
        return conn


def _ts(value) -> str:
    try:
        return datetime.fromtimestamp(int(value) / 1000).astimezone().isoformat(timespec="seconds")
    except Exception:
        return ""


def _clean_title(session: sqlite3.Row) -> str:
    return (session["custom_title"] or session["title"] or "未命名会话").strip()


def _phase(title: str) -> str:
    for keyword, phase in PHASES:
        if keyword in title:
            return phase
    return "其他"


def _find_jsonl(session_id: str) -> Path | None:
    if not PROJECTS_DIR.exists():
        return None
    return next(iter(PROJECTS_DIR.rglob(f"{session_id}.jsonl")), None)


def _redact(text: str) -> str:
    text = re.sub(
        r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s,;]+",
        r"\1<redacted>",
        text,
    )
    text = re.sub(r"(?i)\bsk-[A-Za-z0-9_-]{8,}\b", "sk-<redacted>", text)
    text = re.sub(
        r"(?i)\b(token|secret|api[_-]?key|password)\s*[:=]\s*[^\s,;]+",
        r"\1=<redacted>",
        text,
    )
    return text


def _clean_user_text(text: str) -> str:
    text = re.sub(
        r"<system-reminder\b.*?</system-reminder>",
        "",
        text,
        flags=re.S | re.I,
    )
    text = re.sub(
        r"<identity_context\b.*?</identity_context>",
        "",
        text,
        flags=re.S | re.I,
    )
    text = _redact(text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _extract_text(content) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") in {"input_text", "output_text", "text"}:
            value = block.get("text")
            if isinstance(value, str):
                parts.append(value)
    return "\n".join(parts)


def _tail_preview(path: Path | None) -> str:
    if not path or not path.exists():
        return ""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-120:]
    except Exception:
        return ""
    for line in reversed(lines):
        try:
            data = json.loads(line)
        except Exception:
            continue
        if data.get("type") == "message" and data.get("role") == "assistant":
            text = _clean_user_text(_extract_text(data.get("content")))
            if text:
                return text[:180].replace("\n", " ")
    return ""


def _tool_count(path: Path | None) -> int:
    if not path or not path.exists():
        return 0
    count = 0
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if '"type":"function_call"' in line:
                    count += 1
    except Exception:
        return 0
    return count


def load_sessions() -> list[dict]:
    conn = _connect()
    try:
        rows = conn.execute(
            """
            select id, title, custom_title, status, model, source_mode, cwd,
                   last_activity_at, updated_at, is_background_automation
            from sessions
            where deleted_at is null
              and cwd like '%漫剧流水线%'
            order by last_activity_at desc
            """
        ).fetchall()
    finally:
        conn.close()

    latest = {}
    for row in rows:
        title = _clean_title(row)
        if title not in latest:
            latest[title] = row

    items = []
    for title, row in latest.items():
        path = _find_jsonl(row["id"])
        items.append(
            {
                "id": row["id"],
                "title": title,
                "phase": _phase(title),
                "status": row["status"],
                "model": (row["model"] or "").replace("custom-local:", ""),
                "cwd": row["cwd"],
                "last_activity": _ts(row["last_activity_at"]),
                "is_automation": bool(row["is_background_automation"]),
                "jsonl_path": str(path) if path else None,
                "jsonl_bytes": path.stat().st_size if path and path.exists() else 0,
                "tool_count": _tool_count(path),
                "preview": _tail_preview(path),
            }
        )

    items.sort(key=lambda item: item["last_activity"], reverse=True)
    items.sort(
        key=lambda item: PHASE_ORDER.index(item["phase"])
        if item["phase"] in PHASE_ORDER
        else 99
    )
    return items


def _session_row(session_id: str) -> dict | None:
    conn = _connect()
    try:
        row = conn.execute(
            """
            select id, title, custom_title, status, model, source_mode, cwd,
                   last_activity_at, updated_at, is_background_automation
            from sessions where id = ? and deleted_at is null
            """,
            (session_id,),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    return {
        "id": row["id"],
        "title": _clean_title(row),
        "status": row["status"],
        "model": (row["model"] or "").replace("custom-local:", ""),
        "cwd": row["cwd"],
        "last_activity": _ts(row["last_activity_at"]),
        "is_automation": bool(row["is_background_automation"]),
    }


def load_session(session_id: str, limit: int = 80) -> dict:
    session = _session_row(session_id)
    if not session:
        return {"ok": False, "error": "会话不存在"}
    path = _find_jsonl(session_id)
    if not path or not path.exists():
        return {"ok": False, "error": "找不到该会话的 JSONL", "session": session}

    records = []
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    records.append(json.loads(line))
                except Exception:
                    continue
    except Exception as exc:
        return {"ok": False, "error": str(exc), "session": session}

    results = {}
    for record in records:
        if record.get("type") == "function_call_result":
            call_id = record.get("callId")
            output = record.get("output") or {}
            text = output.get("text") if isinstance(output, dict) else ""
            if call_id and isinstance(text, str):
                results[call_id] = text

    items = []
    counts = {"user": 0, "assistant": 0, "tool": 0}
    for record in records:
        kind = record.get("type")
        if kind == "message":
            role = record.get("role")
            text = _extract_text(record.get("content"))
            if role == "user":
                text = _clean_user_text(text)
            else:
                text = _redact(text).strip()
            if not text:
                continue
            counts[role] = counts.get(role, 0) + 1
            items.append(
                {
                    "role": role,
                    "text": text,
                    "timestamp": _ts(record.get("timestamp")),
                }
            )
        elif kind == "function_call":
            call_id = record.get("callId")
            provider = record.get("providerData") or {}
            args = provider.get("argumentsDisplayText") or record.get("arguments") or ""
            if isinstance(args, str):
                try:
                    parsed = json.loads(args)
                    args = (
                        parsed.get("command")
                        or parsed.get("path")
                        or parsed.get("query")
                        or json.dumps(parsed, ensure_ascii=False)[:500]
                    )
                except Exception:
                    pass
            result = results.get(call_id, "")
            counts["tool"] += 1
            items.append(
                {
                    "role": "tool",
                    "name": record.get("name") or "tool",
                    "args": _redact(str(args))[:1500],
                    "result": _redact(result)[:6000],
                    "status": "completed" if result else "no_result",
                    "timestamp": _ts(record.get("timestamp")),
                }
            )

    total = len(items)
    return {
        "ok": True,
        "session": session,
        "items": items[-max(1, min(int(limit or 80), 200)):],
        "total_items": total,
        "counts": counts,
        "jsonl_path": str(path),
        "jsonl_bytes": path.stat().st_size,
    }


def status() -> dict:
    conn = _connect()
    try:
        automations = [
            dict(row)
            for row in conn.execute(
                """
                select name, status, schedule_type, next_run_at, last_run_at, model_id
                from automations
                where deleted_at is null and status = 'ACTIVE'
                order by next_run_at asc
                """
            ).fetchall()
        ]
        session_count = conn.execute(
            """
            select count(distinct coalesce(custom_title, title)) c
            from sessions
            where deleted_at is null and cwd like '%漫剧流水线%'
            """
        ).fetchone()["c"]
    finally:
        conn.close()

    for item in automations:
        item["next_run_at"] = _ts(item.get("next_run_at"))
        item["last_run_at"] = _ts(item.get("last_run_at"))

    running = False
    try:
        result = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq WorkBuddy.exe", "/FO", "CSV", "/NH"],
            capture_output=True,
            timeout=10,
        )
        running = b"WorkBuddy.exe" in result.stdout
    except Exception:
        pass

    return {
        "ok": True,
        "daemon_running": running,
        "wbipc_available": ENDPOINT_PATH.exists(),
        "session_count": session_count,
        "automations": automations,
        "bridge": "read_only",
    }


def save_draft(session_id: str, text: str) -> dict:
    if not text or not text.strip():
        return {"ok": False, "error": "草稿为空"}
    session = _session_row(session_id)
    if not session:
        return {"ok": False, "error": "会话不存在"}
    DRAFTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    path = DRAFTS_DIR / f"{stamp}_{session_id[:8]}.md"
    path.write_text(
        f"# {session['title']}\n\n{text.strip()}\n",
        encoding="utf-8",
    )
    return {"ok": True, "path": str(path)}


def open_target(session_id: str, kind: str) -> dict:
    session = _session_row(session_id)
    if not session:
        return {"ok": False, "error": "会话不存在"}
    if kind == "cwd":
        target = Path(session["cwd"])
    elif kind == "jsonl":
        target = _find_jsonl(session_id) or Path("")
    else:
        return {"ok": False, "error": "kind 不合法"}
    if not target or not target.exists():
        return {"ok": False, "error": "目标不存在", "path": str(target)}
    return actions.open_path(target)
