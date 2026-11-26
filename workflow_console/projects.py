#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""项目清单、项目上下文与项目级对话线程。"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime
from pathlib import Path

import config


BASE = config.BASE
PROJECTS_FILE = config.PROJECTS_FILE
THREADS_DIR = config.THREADS_DIR


def load_projects() -> list[dict]:
    return json.loads(PROJECTS_FILE.read_text(encoding="utf-8"))


def get_project(project_id: str) -> dict | None:
    return next((item for item in load_projects() if item.get("id") == project_id), None)


def _count_files(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(1 for item in path.rglob("*") if item.is_file())


def _first_files(path: Path, limit: int = 8) -> list[str]:
    if not path.exists():
        return []
    files = sorted(item.name for item in path.rglob("*") if item.is_file())
    return files[:limit]


def project_summary(project: dict) -> dict:
    paths = project.get("paths", {})
    script_dir = Path(paths.get("script_dir", ""))
    asset_dir = Path(paths.get("asset_dir", ""))
    storyboard_dir = Path(paths.get("storyboard_dir", ""))
    deliver_dir = Path(paths.get("deliver_dir", ""))
    return {
        **project,
        "counts": {
            "scripts": _count_files(script_dir),
            "assets": _count_files(asset_dir),
            "storyboards": _count_files(storyboard_dir),
            "deliver": _count_files(deliver_dir),
        },
        "recent": {
            "scripts": _first_files(script_dir),
            "storyboards": _first_files(storyboard_dir),
        },
    }


def project_context(project: dict) -> str:
    paths = project.get("paths", {})
    counts = {
        key: _count_files(Path(paths.get(key, "")))
        for key in ("script_dir", "asset_dir", "storyboard_dir", "deliver_dir")
    }
    blockers = project.get("blockers") or []
    lines = [
        f"项目：{project.get('name')}（{project.get('style')}，{project.get('episodes')} 集）",
        f"状态：{project.get('status')}；阶段：{project.get('stage')}",
        f"摘要：{project.get('summary')}",
        "卡点：" + ("；".join(blockers) if blockers else "无"),
        "路径：",
        f"- 剧本分集：{paths.get('script_dir')}（{counts['script_dir']} 个文件）",
        f"- 资产库：{paths.get('asset_dir')}（{counts['asset_dir']} 个文件）",
        f"- 分镜脚本：{paths.get('storyboard_dir')}（{counts['storyboard_dir']} 个文件）",
        f"- 成片/交付：{paths.get('deliver_dir')}（{counts['deliver_dir']} 个文件）",
    ]
    recent_scripts = _first_files(Path(paths.get("script_dir", "")), 5)
    recent_storyboards = _first_files(Path(paths.get("storyboard_dir", "")), 5)
    if recent_scripts:
        lines.append("最近剧本文件：" + "、".join(recent_scripts))
    if recent_storyboards:
        lines.append("最近分镜文件：" + "、".join(recent_storyboards))
    return "\n".join(lines)


def list_project_files(project_id: str, kind: str, limit: int = 50) -> dict:
    project = get_project(project_id)
    if not project:
        return {"ok": False, "error": "项目不存在"}
    path_key = {
        "script": "script_dir",
        "assets": "asset_dir",
        "storyboard": "storyboard_dir",
        "deliver": "deliver_dir",
    }.get(kind)
    if not path_key:
        return {"ok": False, "error": "kind 必须是 script/assets/storyboard/deliver"}
    root = Path(project.get("paths", {}).get(path_key, ""))
    if not root.exists():
        return {"ok": False, "error": "目录不存在", "path": str(root)}
    files = []
    for item in sorted(root.rglob("*")):
        if item.is_file():
            files.append(
                {
                    "name": str(item.relative_to(root)),
                    "bytes": item.stat().st_size,
                }
            )
        if len(files) >= max(1, min(int(limit or 50), 200)):
            break
    return {"ok": True, "root": str(root), "count": len(files), "files": files}


def read_project_file(
    project_id: str,
    kind: str,
    name: str,
    max_chars: int = 20000,
) -> dict:
    project = get_project(project_id)
    if not project:
        return {"ok": False, "error": "项目不存在"}
    path_key = {
        "script": "script_dir",
        "assets": "asset_dir",
        "storyboard": "storyboard_dir",
        "deliver": "deliver_dir",
    }.get(kind)
    if not path_key:
        return {"ok": False, "error": "kind 必须是 script/assets/storyboard/deliver"}
    root = Path(project.get("paths", {}).get(path_key, "")).resolve()
    target = (root / name).resolve()
    if not target.is_relative_to(root):
        return {"ok": False, "error": "文件不在项目目录内"}
    if not target.exists() or not target.is_file():
        return {"ok": False, "error": "文件不存在", "path": str(target)}
    try:
        text = target.read_text(encoding="utf-8", errors="replace")
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    limit = max(500, min(int(max_chars or 20000), 50000))
    return {
        "ok": True,
        "path": str(target),
        "chars": len(text),
        "truncated": len(text) > limit,
        "text": text[:limit],
    }


def thread_path(project_id: str) -> Path:
    return THREADS_DIR / f"{project_id}.json"


def load_thread(project_id: str) -> dict:
    path = thread_path(project_id)
    if not path.exists():
        return {"messages": [], "updated_at": None}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"messages": [], "updated_at": None}


def save_thread(project_id: str, messages: list[dict]) -> dict:
    THREADS_DIR.mkdir(parents=True, exist_ok=True)
    trimmed = messages[-80:]
    payload = {
        "messages": trimmed,
        "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    target = thread_path(project_id)
    descriptor, temp_name = tempfile.mkstemp(
        dir=str(THREADS_DIR), prefix=f".{project_id}_", suffix=".tmp"
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, target)
    finally:
        if os.path.exists(temp_name):
            os.remove(temp_name)
    return payload


def clear_thread(project_id: str) -> dict:
    return save_thread(project_id, [])
