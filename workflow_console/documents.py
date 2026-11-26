#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""登记文档的只读访问与安全写入。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import config

BASE = config.BASE
WORKSPACE = config.WORKSPACE
MANJU = config.MANJU
JIANYING = config.JIANYING
HIGHLIGHT = config.HIGHLIGHT
SAFE_WRITE = config.SAFE_WRITE
EDIT_STAGING = WORKSPACE / "_inbox" / "console_edit"

GOVERNANCE_DOCS = [
    WORKSPACE / "README.md",
    WORKSPACE / "工作流体系梳理清单_2026-11-21.md",
    WORKSPACE / "00_治理" / "状态.md",
    WORKSPACE / "00_治理" / "剧目台账.md",
    WORKSPACE / "00_治理" / "执行边界.md",
    WORKSPACE / "00_治理" / "版本登记表.md",
    MANJU / "_总控" / "剧目总览_20261118.md",
    MANJU / "_总控" / "工作区总览.md",
    MANJU / "_总控" / "下部剧开工清单.md",
    MANJU / "00_流程文档" / "01_提示词" / "提示词台账.md",
    JIANYING / "outputs" / "漫剧配乐工作流手册.md",
    HIGHLIGHT / "漫剧高光剪辑手册.md",
]


def load_workflows() -> list[dict]:
    return json.loads((BASE / "workflows.json").read_text(encoding="utf-8"))


def allowed_docs() -> set[str]:
    paths = set(GOVERNANCE_DOCS)
    for item in load_workflows():
        if item.get("doc"):
            paths.add(Path(item["doc"]))
    return {os.path.normcase(str(path.resolve())) for path in paths}


def resolve_doc(raw: str) -> Path | None:
    if not raw:
        return None
    path = Path(raw)
    if not path.is_absolute():
        path = WORKSPACE / path
    resolved = path.resolve()
    if os.path.normcase(str(resolved)) not in allowed_docs():
        return None
    return resolved


def read_doc(raw: str, max_chars: int = 20000) -> dict:
    path = resolve_doc(raw)
    if not path:
        return {"ok": False, "error": "文档不在允许列表"}
    if not path.exists():
        return {"ok": False, "error": "文档不存在", "path": str(path)}
    text = path.read_text(encoding="utf-8", errors="replace")
    try:
        limit = int(max_chars or 20000)
    except (TypeError, ValueError):
        limit = 20000
    limit = max(500, min(limit, 50000))
    return {
        "ok": True,
        "path": str(path),
        "chars": len(text),
        "truncated": len(text) > limit,
        "text": text[:limit],
    }


def save_doc(raw: str, content: str) -> dict:
    path = resolve_doc(raw)
    if not path:
        return {"ok": False, "error": "文档不在允许列表"}
    if not isinstance(content, str):
        return {"ok": False, "error": "content 必须是字符串"}
    if len(content) > 300000:
        return {"ok": False, "error": "内容超过 300k 字符上限"}
    if not SAFE_WRITE.exists():
        return {"ok": False, "error": "safe_write.py 不存在"}

    newline = "\n"
    if path.exists():
        raw = path.read_bytes()[:8192]
        if b"\r\n" in raw:
            newline = "\r\n"

    EDIT_STAGING.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    temp = EDIT_STAGING / f"edit_{stamp}_{path.name}.txt"
    temp.write_text(content, encoding="utf-8", newline=newline)

    result = subprocess.run(
        [
            sys.executable,
            str(SAFE_WRITE),
            "--target",
            str(path),
            "--content-file",
            str(temp),
            "--mode",
            "replace",
            "--apply",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    return {
        "ok": result.returncode == 0,
        "path": str(path),
        "staging": str(temp),
        "stdout": result.stdout,
        "stderr": result.stderr,
    }
