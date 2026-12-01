#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""拖剧本流水线：拆集 → 质检 → 提资产 → 生资产 → 白膜预演 → 出分镜 → 质检。

每一步先产出到 staging，只有用户确认后才写正式目录。
"""

from __future__ import annotations

import csv
import copy
import contextvars
import io
import json
import hashlib
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from xml.etree import ElementTree as ET
from pathlib import Path

import actions
import capabilities
import config
import executors
import hanshuang_import
import internal_flow
import model_registry
import skill_bridge
import world_style
import zizi


RUNS_ROOT = config.WORKSPACE / "_inbox" / "pipelines"
MANJU = config.MANJU
BLUEPRINT_FILE = config.BASE / "workflow_blueprint.json"
# 流水线工具脚本随仓库走（tools/pipeline/），不再依赖 MANJU 下那份外部副本。
# 好处：新机器装上就能用拆集/质检，不用先复制 manju_workspace。
# MANJU 下那份仍保留，是提示词维护的主副本；两边以仓库这份为运行时准绳。
PIPELINE_TOOLS = config.BASE / "tools" / "pipeline"
EXTERNAL_TOOLS = MANJU / "00_流程文档" / "02_规范与手册" / "tools"


def _tool(name: str) -> Path:
    """优先用仓库内的工具脚本，仓库没有再退回 MANJU 的外部副本。"""
    local = PIPELINE_TOOLS / name
    if local.is_file():
        return local
    return EXTERNAL_TOOLS / name


TOOLS = PIPELINE_TOOLS  # 兼容旧引用；实际取脚本请用 _tool()
PREVIZ_TOOLS = config.BASE / "tools" / "previz"
PREVIZ_GEN = PREVIZ_TOOLS / "gen_previs.py"
PREVIZ_BUILD = PREVIZ_TOOLS / "build_previs_all.py"
PREVIZ_ENGINES = {
    "3d": PREVIZ_TOOLS / "engine_3d.py",
    "real": PREVIZ_TOOLS / "engine_real.py",
}
CHECK_PREVIZ = _tool("check_previs_data.py")
SPLIT_SCRIPT = _tool("split_script.py")
CHECK_SPLIT = _tool("check_split.py")
CHECK_STORYBOARD = _tool("check_storyboard.py")
CHECK_STORYBOARD_3D = _tool("check_storyboard_3d.py")
CHECK_STORYBOARD_REAL = _tool("check_storyboard_real_v64.py")
STORYBOARD_LEARNING_FILE = config.BASE / "data" / "storyboard_learning.json"
STYLE_DIRS = {"3d": "3D漫", "real": "仿真人"}
STAGE_LABELS = {
    "split": "拆集",
    "split_check": "拆集质检",
    "assets": "提资产",
    "previz": "白膜预演",
    "storyboard": "出分镜",
    "storyboard_check": "分镜质检",
}
ROLLBACK_STAGE_ORDER = (
    "split",
    "split_check",
    "assets",
    "asset_gen",
    "previz",
    "storyboard",
    "storyboard_check",
)
ROLLBACK_STAGE_LABELS = {
    "split": "拆集",
    "split_check": "拆集质检",
    "assets": "提资产",
    "asset_gen": "生资产",
    "previz": "白膜预演",
    "storyboard": "出分镜",
    "storyboard_check": "分镜质检",
}
PROTECTED_MANUAL_STAGES = {
    "import_storyboard",
    "import_assets",
    "voice",
    "output_check",
    "subtitle",
    "bgm",
    "video_split",
    "highlight",
    "cover",
    "delivery_pack",
    "release",
}
VIEWER_SCOPES = [
    {"id": "split", "label": "分集 TXT"},
    {"id": "assets", "label": "资产清单"},
    {"id": "asset_gen", "label": "字字生图 / 资产"},
    {"id": "asset_gen_flat", "label": "全部候选图"},
    {"id": "previz", "label": "白膜预演"},
    {"id": "previz_all", "label": "批量预演（概览）"},
    {"id": "storyboard", "label": "分镜脚本"},
    {"id": "storyboard_batch", "label": "批量分镜（已完成）"},
    {"id": "prompts_current", "label": "提示词（现行）"},
    {"id": "prompts_archive", "label": "提示词（归档）"},
    {"id": "raw", "label": "原始剧本"},
]
TEXT_SUFFIXES = {
    ".txt", ".md", ".json", ".csv", ".tsv", ".srt", ".log", ".py", ".ps1",
    ".bat", ".cmd", ".html", ".htm", ".css", ".js", ".yaml", ".yml", ".ini", ".cfg",
}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
MANUAL_STAGE_LABELS = {
    "previz": "白膜预演",
    "asset_gen": "生资产",
    "import_storyboard": "导分镜",
    "import_assets": "导资产",
    "voice": "补音色",
    "output_check": "出片质检",
    "subtitle": "字幕校对",
    "bgm": "配乐 BGM",
    "video_split": "视频分集",
    "highlight": "高光剪辑",
    "cover": "剧名与封面",
    "delivery_pack": "交付包",
    "release": "发布物料索引",
}
STYLE_STORE = config.BASE / "data" / "style_presets.json"
STYLE_LIBRARY_FILE = config.BASE / "data" / "style_library.json"
IDENTITY_REVIEW_FILE = "story_identity_review.json"
STYLE_IMAGE_LIBRARY = config.MANJU / "00_流程文档" / "01_提示词" / "_垫图库"
STYLE_TYPES = ("character", "location", "item")
STYLE_TYPE_LABELS = {"character": "人物", "location": "场景", "item": "道具"}
_CURRENT_ACTOR = contextvars.ContextVar("workflow_actor", default=None)


def set_actor(actor: dict | None) -> None:
    _CURRENT_ACTOR.set(actor or None)


def current_actor() -> dict | None:
    return _CURRENT_ACTOR.get()
STYLE_DEFAULT_PROMPTS = {
    "character": {"start_prompt": "", "end_prompt": ""},
    "location": {"start_prompt": "场景背景图，不要出现人物", "end_prompt": ""},
    "item": {"start_prompt": "物品图，使用空白背景", "end_prompt": ""},
}
_STYLE_LOCK = threading.Lock()
_STYLE_LIBRARY_LOCK = threading.Lock()
_STATE_STORE = internal_flow.AtomicJsonStore()
_FLOW = internal_flow.FlowCoordinator(config.BASE / "data" / "flow_jobs.json")
ASSET_JOB_TIMEOUT_SEC = 5 * 60
ASSET_JOB_MAX_ATTEMPTS = 3
ASSET_CONCURRENCY = 5
STORYBOARD_BATCH_CONCURRENCY = 3


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _safe_name(value: str) -> str:
    value = re.sub(r'[<>:"/\\|?*]', "_", (value or "").strip())
    return value[:80] or "未命名"


def _run_dir(run_id: str) -> Path:
    return RUNS_ROOT / run_id


def _state_path(run_id: str) -> Path:
    return _run_dir(run_id) / "run.json"


def _load(run_id: str) -> dict | None:
    # 空 id / None 直接当「没有这条流水线」，不要走到 RUNS_ROOT / None 抛 TypeError。
    # 2026-12-01 Grok 验收时用 {"id": null} 打卡片，这里是 500 堆栈的最后一道出口。
    if not isinstance(run_id, str) or not run_id.strip():
        return None
    return _STATE_STORE.read(_state_path(run_id))


def _save(state: dict) -> None:
    state["updated_at"] = _now()
    path = _state_path(state["id"])
    saved = _STATE_STORE.write(
        path,
        state,
        merge=internal_flow.merge_pipeline_state,
    )
    state.clear()
    state.update(saved)


def _progress_path(run_id: str) -> Path:
    return _run_dir(run_id) / "progress.json"


def _set_progress(
    run_id: str,
    stage: str,
    step: str,
    percent: int,
    message: str,
) -> None:
    path = _progress_path(run_id)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "stage": stage,
            "step": step,
            "percent": max(0, min(100, int(percent))),
            "message": message,
            "updated_at": _now(),
        }
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, path)
    except Exception:
        pass


def _clear_progress(run_id: str) -> None:
    try:
        _progress_path(run_id).unlink(missing_ok=True)
    except Exception:
        pass


def read_progress(run_id: str) -> dict:
    if not isinstance(run_id, str) or not run_id.strip():
        # 同 _load：空 id 直接当「没有这条流水线」，不要拼路径
        return {"ok": False, "error": "流水线不存在"}
    if not _run_dir(run_id).exists():
        return {"ok": False, "error": "流水线不存在"}
    batch = read_storyboard_batch(run_id).get("batch") or {}
    if batch.get("status") == "running":
        total = max(1, int(batch.get("total") or 0))
        completed = int(batch.get("completed") or 0)
        return {
            "ok": True,
            "progress": {
                "stage": "storyboard",
                "step": "model",
                "percent": max(3, min(99, round(completed / total * 100))),
                "message": (
                    f"批量出分镜：{completed}/{total} 集，"
                    f"成功 {batch.get('success', 0)}，失败 {batch.get('failed', 0)}"
                ),
                "updated_at": batch.get("updated_at") or _now(),
            },
        }
    path = _progress_path(run_id)
    if not path.exists():
        return {"ok": True, "progress": None}
    try:
        return {"ok": True, "progress": json.loads(path.read_text(encoding="utf-8"))}
    except Exception:
        return {"ok": True, "progress": None}


def internal_flow_status(run_id: str | None = None) -> dict:
    snapshot = _FLOW.snapshot(run_id or None)
    if run_id and not _run_dir(run_id).exists():
        return {"ok": False, "error": "流水线不存在", "flow": snapshot}
    return {"ok": True, "flow": snapshot}


def _stage(state: dict, name: str) -> dict:
    return state["stages"].setdefault(
        name,
        {"status": "pending", "updated_at": _now(), "result": None, "error": None},
    )


def _ensure_world_profile(
    state: dict,
    script_path: Path | None = None,
) -> dict:
    """锁定本剧年代/题材；同一剧本内容只自动检测一次。"""
    existing = state.get("world_profile") or {}
    if (
        isinstance(existing, dict)
        and existing.get("id")
        and existing.get("source") == "manual"
    ):
        return existing
    if script_path and Path(script_path).is_file():
        path = Path(script_path)
        try:
            mtime = path.stat().st_mtime
        except OSError:
            mtime = 0
        if (
            existing.get("id")
            and existing.get("script_path") == str(path)
            and existing.get("script_mtime") == mtime
        ):
            return existing
        try:
            text = capabilities._read_text_any(path)
        except Exception:
            text = ""
        profile = world_style.detect_profile(text, state.get("style"))
        profile["script_path"] = str(path)
        profile["script_mtime"] = mtime
        profile["detected_at"] = _now()
        state["world_profile"] = profile
        return profile
    if existing.get("id"):
        return existing
    profile = world_style.detect_profile("", state.get("style"))
    profile["detected_at"] = _now()
    state["world_profile"] = profile
    return profile


def _world_profile_block(state: dict) -> str:
    return world_style.profile_block(state.get("world_profile") or {})


def _set_stage(state: dict, name: str, status: str, result=None, error=None) -> None:
    stage = _stage(state, name)
    stage["status"] = status
    stage["updated_at"] = _now()
    stage["error"] = error
    if result is not None:
        stage["result"] = result


def _add_event(
    state: dict,
    role: str,
    text: str,
    *,
    stage: str | None = None,
    kind: str = "message",
    data: dict | None = None,
) -> None:
    events = state.setdefault("events", [])
    event = {
        "at": _now(),
        "role": role,
        "text": text,
        "stage": stage,
        "kind": kind,
        "data": data or {},
    }
    actor = current_actor()
    if actor:
        event["actor"] = actor
    events.append(event)
    if len(events) > 240:
        del events[:-240]


def _tail(text: str | None, limit: int = 4200) -> str:
    value = (text or "").strip()
    return value[-limit:]


def _stage_event_text(state: dict, stage_name: str, stage: dict) -> str:
    label = STAGE_LABELS.get(stage_name, stage_name)
    status = stage.get("status")
    result = stage.get("result") or {}
    error = stage.get("error")

    if status == "running":
        return f"{label}执行中…"
    if status == "error":
        return f"{label}未完成：{error or '执行失败'}"
    if status == "needs_confirmation":
        if stage_name == "split":
            files = result.get("files") or []
            return f"拆集试运行完成，生成 {len(files)} 个文件。确认后才写入正式分集目录。"
        if stage_name == "assets":
            counts = result.get("counts") or {}
            count_text = (
                f"人物 {counts.get('人物', 0)} / 场景 {counts.get('场景', 0)} / "
                f"道具 {counts.get('道具', 0)}（共 {counts.get('total', 0)} 项），"
                if counts
                else ""
            )
            warning = (
                "；模型末尾不完整，已自动补齐 JSON，请重点检查最后一个道具"
                if counts.get("repaired")
                else ""
            )
            return (
                f"资产清单已生成：{count_text}共 {result.get('chars') or 0} 字"
                f"{warning}。可编辑后确认入库。"
            )
        if stage_name == "previz":
            return (
                f"第 {int(result.get('episode') or state.get('selected_episode') or 1):02d} 集白膜预演已生成："
                f"{result.get('scenes', 0)} 场 / {result.get('segs', 0)} 段 / "
                f"{result.get('shots', 0)} 镜 / {result.get('images', 0)} 张 16:9 图。可查看后确认入库。"
            )
        if stage_name == "storyboard":
            if result.get("batch"):
                return (
                    f"批量分镜已生成：成功 {result.get('count') or 0} 集，"
                    f"失败 {result.get('failed') or 0} 集，共 {result.get('chars') or 0} 字。"
                    "可先查看或编辑，再确认入库。"
                )
            return (
                f"第 {int(result.get('episode') or state.get('selected_episode') or 1):02d} 集分镜已生成，"
                f"共 {result.get('chars') or 0} 字。可编辑后确认入库。"
            )
        return f"{label}已产出，等待确认。"
    if status == "done":
        if stage_name == "split":
            files = result.get("files") or []
            return f"拆集已写入正式目录，共 {len(files)} 个文件。"
        if stage_name == "split_check":
            return "拆集质检通过：命名、集号与逐字无损校验均通过。"
        if stage_name == "assets":
            counts = result.get("counts") or {}
            if counts:
                return (
                    "资产清单已确认并写入正式资产库："
                    f"人物 {counts.get('人物', 0)} / 场景 {counts.get('场景', 0)} / "
                    f"道具 {counts.get('道具', 0)}，共 {counts.get('total', 0)} 项。"
                )
            return "资产清单已确认并写入正式资产库。"
        if stage_name == "previz":
            return (
                f"第 {int(result.get('episode') or 1):02d} 集白膜预演已确认并写入正式 _预演 目录，"
                f"共 {result.get('images', 0)} 张 16:9 图。"
            )
        if stage_name == "storyboard":
            if result.get("batch"):
                return (
                    f"批量分镜已确认并写入正式分镜目录："
                    f"{result.get('count') or 0} 集，共 {result.get('chars') or 0} 字。"
                )
            return f"第 {int(result.get('episode') or 1):02d} 集分镜已确认并写入正式分镜目录。"
        if stage_name == "storyboard_check":
            return "分镜质检通过。"
    return f"{label}待开始。"


def _record_stage_event(state: dict, stage_name: str) -> None:
    stage = _stage(state, stage_name)
    status = stage.get("status")
    stamp = stage.get("updated_at")
    key = f"{stage_name}:{status}:{stamp}"
    events = state.setdefault("events", [])
    if any(item.get("data", {}).get("key") == key for item in events[-8:]):
        return
    result = stage.get("result") or {}
    actor = current_actor()
    who = actor.get("display_name") or actor.get("executor_name") if actor else ""
    data = {
        "key": key,
        "status": status,
        "files": result.get("files"),
        "chars": result.get("chars"),
        "episode": result.get("episode"),
        "model": result.get("model"),
        "stdout": _tail(result.get("stdout")),
        "stderr": _tail(result.get("stderr")),
        # 协同：这条工序结果是谁跑出来的。没有署名（本机旧流程）留空。
        "actor_id": (actor or {}).get("id") or "",
        "actor_name": who or "",
    }
    _add_event(
        state,
        "assistant",
        _stage_event_text(state, stage_name, stage),
        stage=stage_name,
        kind="error" if status == "error" else "stage",
        data=data,
    )


def _ensure_events(state: dict) -> None:
    if state.get("events"):
        return
    _add_event(
        state,
        "assistant",
        f"已建立《{state.get('drama')}》独立流水线。先拆集，确认后才会写入正式目录。",
        kind="system",
        data={"run": state.get("id")},
    )
    for stage_name in ("split", "split_check", "assets", "storyboard", "storyboard_check"):
        stage = (state.get("stages") or {}).get(stage_name)
        if not stage:
            continue
        if stage.get("status") == "pending" and not stage.get("result"):
            continue
        _record_stage_event(state, stage_name)
    for note in state.get("notes") or []:
        _add_event(
            state,
            "user",
            note.get("text", ""),
            kind="note",
            data={"model": note.get("model")},
        )


def create_run(drama: str, style: str, filename: str, data: bytes) -> dict:
    drama = _safe_name(drama)
    if style not in STYLE_DIRS:
        raise ValueError("style 必须是 3d 或 real")
    if not filename.lower().endswith((".docx", ".txt")):
        raise ValueError("只支持 .docx 或 .txt 剧本")
    if not data:
        raise ValueError("文件为空")
    if len(data) > 50 * 1024 * 1024:
        raise ValueError("文件超过 50MB")

    run_id = time.strftime("%Y%m%d_%H%M%S") + "_" + re.sub(r"[^\w\u4e00-\u9fff]+", "_", drama)[:24]
    run_dir = _run_dir(run_id)
    input_dir = run_dir / "input"
    staging_dir = run_dir / "staging"
    input_dir.mkdir(parents=True, exist_ok=True)
    staging_dir.mkdir(parents=True, exist_ok=True)
    safe_filename = _safe_name(Path(filename).name)
    script_path = input_dir / safe_filename
    script_path.write_bytes(data)

    style_dir = STYLE_DIRS[style]
    script_dir = MANJU / "01_剧本库" / drama / "分集TXT"
    raw_dir = MANJU / "01_剧本库" / drama / "原始剧本"
    asset_dir = MANJU / "02_资产库" / style_dir / drama
    asset_manifest_dir = asset_dir / "01_资产清单"
    storyboard_dir = MANJU / "03_分镜脚本" / style_dir / drama
    state = {
        "id": run_id,
        "_revision": 0,
        "drama": drama,
        "style": style,
        "style_dir": style_dir,
        "filename": safe_filename,
        "script_path": str(script_path),
        "created_at": _now(),
        "updated_at": _now(),
        "selected_episode": "01",
        "status": "active",
        "notes": [],
        "events": [],
        "manual_stages": {},
        "previz_batch": {},
        "storyboard_batch": {},
        "storyboard_missing": {},
        "paths": {
            "script_dir": str(script_dir),
            "raw_dir": str(raw_dir),
            "asset_dir": str(asset_dir),
            "asset_manifest_dir": str(asset_manifest_dir),
            "asset_json": str(asset_manifest_dir / "资产清单.json"),
            "storyboard_dir": str(storyboard_dir),
        },
        "stages": {},
    }
    _stage(state, "split")
    _stage(state, "split_check")
    _stage(state, "assets")
    _stage(state, "asset_gen")
    _stage(state, "previz")
    _stage(state, "storyboard")
    _stage(state, "storyboard_check")
    _add_event(
        state,
        "assistant",
        f"已接收《{drama}》剧本：{safe_filename}。风格：{style_dir}。拖入后先做拆集试运行，确认后才写入正式目录。",
        kind="system",
        data={"run": run_id, "filename": safe_filename},
    )
    _save(state)
    return state


def list_runs(limit: int = 60) -> list[dict]:
    if not RUNS_ROOT.exists():
        return []
    items = []
    for path in RUNS_ROOT.glob("*/run.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        stages = data.get("stages") or {}
        items.append(
            {
                "id": data.get("id"),
                # 项目级协同：前端靠它把 run 映射到项目卡，才能拿到 my_role/members。
                # 迁移前的 run 没有这个字段，返回空串（前端按「未关联」处理）。
                "project_id": data.get("project_id") or "",
                "drama": data.get("drama"),
                "style": data.get("style"),
                "style_dir": data.get("style_dir"),
                "filename": data.get("filename"),
                "created_at": data.get("created_at"),
                "updated_at": data.get("updated_at"),
                "selected_episode": data.get("selected_episode") or "01",
                "stage_status": {
                    name: (stages.get(name) or {}).get("status", "pending")
                    for name in STAGE_LABELS
                },
                "notes": len(data.get("notes") or []),
            }
        )
    items.sort(key=lambda item: item.get("updated_at") or "", reverse=True)
    return items[:limit]


def add_note(run_id: str, text: str, model: str | None = None) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    value = (text or "").strip()
    if not value:
        return {"ok": False, "error": "备注为空"}
    note = {"text": value[:8000], "at": _now(), "model": model or ""}
    state.setdefault("notes", []).append(note)
    _add_event(
        state,
        "user",
        note["text"],
        kind="note",
        data={"model": note["model"]},
    )
    _save(state)
    return {"ok": True, "state": state}


STATUS_CN = {
    "pending": "待开始",
    "running": "运行中",
    "needs_confirmation": "待确认",
    "done": "已完成",
    "error": "出错",
}


def _chat_context(state: dict) -> str:
    lines = [
        f"剧名：{state.get('drama')}",
        f"风格：{state.get('style_dir')}",
        f"当前集：{state.get('selected_episode') or '01'}",
    ]
    for key, label in STAGE_LABELS.items():
        stage = (state.get("stages") or {}).get(key) or {}
        status = STATUS_CN.get(stage.get("status"), stage.get("status") or "待开始")
        result = stage.get("result") or {}
        detail = ""
        if key == "split" and result.get("files"):
            detail = f"，{len(result['files'])} 个文件"
        elif key == "assets" and result.get("counts"):
            counts = result["counts"]
            detail = f"，人物 {counts.get('人物', 0)} / 场景 {counts.get('场景', 0)} / 道具 {counts.get('道具', 0)}"
        elif key == "previz" and result.get("images"):
            detail = (
                f"，第 {int(result.get('episode') or 1):02d} 集，"
                f"{result.get('scenes', 0)} 场 / {result.get('segs', 0)} 段 / "
                f"{result.get('shots', 0)} 镜 / {result.get('images', 0)} 张图"
            )
        elif key == "storyboard" and result.get("chars"):
            detail = f"，第 {int(result.get('episode') or 1):02d} 集，{result['chars']} 字"
        lines.append(f"- {label}：{status}{detail}")

    asset_stage = (state.get("stages") or {}).get("asset_gen") or {}
    asset_result = asset_stage.get("result") or {}
    asset_status = STATUS_CN.get(
        asset_stage.get("status"),
        asset_stage.get("status") or "待开始",
    )
    counts = asset_result.get("entity_counts") or {}
    lines.append(
        f"- 生资产：{asset_status}，人物 {counts.get('character', 0)} / "
        f"场景 {counts.get('location', 0)} / 道具 {counts.get('item', 0)}，"
        f"运行 {len(asset_result.get('jobs') or [])}，"
        f"排队 {len(asset_result.get('queue') or [])}，"
        f"候选 {len(asset_result.get('candidates') or [])}"
    )
    groups = _asset_group_status(asset_result)
    group_status_cn = {
        "approved": "已通过",
        "ready": "可先通过",
        "pending": "待拍板",
    }
    lines.append(
        "- 资产分组："
        + "；".join(
            f"{info['label']} {group_status_cn.get(info['status'], info['status'])} "
            f"{info['ready']}/{info['total']}"
            for info in groups.values()
        )
    )
    if asset_result.get("last_errors"):
        lines.append(
            "- 最近资产错误：" + "；".join(asset_result["last_errors"][-3:])
        )

    batch = state.get("previz_batch") or {}
    if batch:
        lines.append(
            f"- 批量白膜预演：{STATUS_CN.get(batch.get('status'), batch.get('status'))}，"
            f"{batch.get('completed', 0)}/{batch.get('total', 0)} 集，"
            f"成功 {batch.get('success', 0)}，失败 {batch.get('failed', 0)}"
        )
    storyboard_batch = state.get("storyboard_batch") or {}
    if storyboard_batch:
        batch_state = (
            "已中断，可续跑"
            if storyboard_batch.get("interrupted")
            else STATUS_CN.get(
                storyboard_batch.get("status"), storyboard_batch.get("status")
            )
        )
        lines.append(
            f"- 批量出分镜：{batch_state}，"
            f"{storyboard_batch.get('completed', 0)}/{storyboard_batch.get('total', 0)} 集，"
            f"成功 {storyboard_batch.get('success', 0)}，"
            f"剩余 {storyboard_batch.get('remaining', 0)}"
        )
    manual = state.get("manual_stages") or {}
    done_manual = [
        MANUAL_STAGE_LABELS.get(key, key)
        for key, value in manual.items()
        if (value or {}).get("status") == "done"
    ]
    if done_manual:
        lines.append("- 已人工确认：" + "、".join(done_manual))

    events = (state.get("events") or [])[-8:]
    if events:
        lines.append("最近记录：")
        for event in events:
            text = (event.get("text") or "").replace("\n", " ")
            lines.append(f"  · {text[:160]}")
    return "\n".join(lines)


def _fallback_chat(state: dict, message: str) -> str:
    previz = (state.get("stages") or {}).get("previz") or {}
    batch = state.get("previz_batch") or {}
    if "预演" in message and ("一集" in message or "只" in message or "全部" in message):
        if batch.get("status") == "running":
            return (
                f"白膜预演正在批量生成：{batch.get('completed', 0)}/{batch.get('total', 0)} 集，"
                f"当前第 {batch.get('current') or '-'} 集。完成后在卡片里确认写入。"
            )
        return (
            f"白膜预演目前只记录了第 {int((previz.get('result') or {}).get('episode') or 1):02d} 集。"
            "它是按集生成的；要点白膜预演卡片里的「批量生成全部集」，才会跑 1–80 集。"
        )

    rows = []
    for key, label in STAGE_LABELS.items():
        stage = (state.get("stages") or {}).get(key) or {}
        rows.append(f"{label}：{STATUS_CN.get(stage.get('status'), '待开始')}")
    return "当前流水线：\n" + "\n".join(rows)


CHAT_PENDING_TTL_SEC = 15 * 60


def _chat_is_question(text: str) -> bool:
    if re.search(
        r"(为什么|为何|原因|怎么.{0,8}(没|不|失败|报错)|什么情况|进度|当前状态|结果如何)",
        text,
    ):
        return True
    if re.search(r"(了吗|过了吗|完成了吗|通过没)", text):
        return True
    if (
        _chat_asset_group_from_text(text) or _chat_stage_from_text(text)
    ) and re.search(
        r"(重新|重跑|重做|再生|重生成|通过|拍板|终审|导资产|出分镜|预演|批量)",
        text,
    ):
        return False
    if re.search(r"(怎么|如何)", text) and not re.search(
        r"(帮我|给我|请你|麻烦)", text
    ):
        return True
    if re.search(r"(吗|呢|么)[？?]?\s*$", text):
        return not bool(
            re.search(
                r"(帮我|给我|请你|麻烦).{0,12}(跑|开始|执行|生成|做|补|确认|撤回|改成|切换|批量|同步|出|提)",
                text,
            )
        )
    if re.search(
        r"(少不少|多不多|对不对|好不好|行不行|够不够|缺不缺|准不准|正常吗|对吗|行吗)",
        text,
    ):
        return not bool(
            re.search(
                r"(帮我|给我|请你|麻烦).{0,12}(跑|开始|执行|生成|做|补|确认|撤回|改成|切换|批量|同步|出|提)",
                text,
            )
        )
    if re.search(r"[?？]\s*$", text):
        return not bool(
            re.match(
                r"^(帮我|给我|请)?\s*(确认|开始|执行|生成|运行|跑|撤回|回退|改成|换成|切换到|批量|同步|归档|继续|下一步)",
                text,
            )
        )
    if re.search(r"(多少|有没有|是否|能不能|可不可以)", text):
        return not bool(
            re.search(
                r"(帮我|给我|请你|麻烦).{0,10}(做|跑|生成|执行|确认|撤回|改|切换|批量|同步|出|提)",
                text,
            )
        )
    return False


def _chat_stage_from_text(text: str) -> str | None:
    rules = (
        ("split_check", ("拆集质检", "分集质检")),
        ("storyboard_check", ("分镜质检", "分镜检查")),
        ("asset_gen", ("生资产", "资产图", "人物图", "场景图", "道具图", "字字动画", "字字生图", "终稿")),
        ("previz", ("白膜预演", "预演", "白膜")),
        ("storyboard", ("出分镜", "分镜")),
        ("assets", ("提资产", "资产清单", "提取资产", "资产", "人物", "场景", "道具")),
        ("split", ("拆集", "分集")),
    )
    for stage, words in rules:
        if any(word in text for word in words):
            return stage
    return None


def _chat_style_from_text(text: str) -> str | None:
    if re.search(r"(改成|换成|切换到|切换为|设为|用).{0,8}(3d|3D|三维|3D漫)", text):
        return "3d"
    if re.search(r"(改成|换成|切换到|切换为|设为|用).{0,8}(仿真人|真人|写实)", text):
        return "real"
    if re.search(r"(风格).{0,6}(改成|换成|切换|调整)", text):
        if re.search(r"3d|3D|三维|3D漫", text):
            return "3d"
        if re.search(r"仿真人|真人|写实", text):
            return "real"
    return None


def _chat_asset_group_from_text(text: str) -> str | None:
    if re.search(r"(人物|角色|主角|配角)", text):
        return "character"
    if re.search(r"(场景|环境|地点)", text):
        return "location"
    if re.search(r"(道具|物件|物品)", text):
        return "item"
    return None


def _chat_confirmation_yes(text: str) -> bool:
    return bool(
        re.fullmatch(
            r"(确认|确定|同意|继续|执行|可以|好|是|确认执行|继续执行|确认撤回|确认切换|确认归档)[。！!.\s]*",
            text,
        )
    )


def _chat_confirmation_no(text: str) -> bool:
    return bool(re.fullmatch(r"(取消|算了|不用了|停止|先不|不要)[。！!.\s]*", text))


def _chat_next_stage(state: dict) -> str | None:
    for stage in ("split", "split_check", "assets", "asset_gen", "previz", "storyboard", "storyboard_check"):
        if _stage(state, stage).get("status") != "done":
            return stage
    return None


def _chat_plan_single(state: dict, text: str) -> tuple[list[dict], list[dict]]:
    actions: list[dict] = []
    ui_actions: list[dict] = []
    if re.search(r"(缺资产|缺项|资产缺失)", text):
        return [], [{"type": "open_missing_assets"}]
    asset_group = _chat_asset_group_from_text(text)
    if asset_group and re.search(
        r"(重新|重跑|重做|再生|重生成|重来|再跑|重出一遍|再来一遍|再来一轮)",
        text,
    ):
        return [
            {
                "type": "asset",
                "action": "regenerate_group",
                "group": asset_group,
            }
        ], ui_actions
    if asset_group and re.search(r"(通过|拍板|先过|过一下)", text):
        return [
            {
                "type": "asset",
                "action": "approve_group",
                "group": asset_group,
            }
        ], ui_actions
    if asset_group == "character" and "终审" in text:
        return [], [{"type": "open_asset_gen", "types": ["character"]}]
    style = _chat_style_from_text(text)
    if style:
        return [{"type": "change_style", "style": style}], ui_actions
    if re.search(r"(撤回|回退|退回|撤销)", text):
        stage = _chat_stage_from_text(text)
        if stage in ROLLBACK_STAGE_ORDER:
            return [{"type": "rollback", "stage": stage}], ui_actions
        return [], [{"type": "open_recovery"}]

    stage = _chat_stage_from_text(text)
    confirm = bool(re.search(r"(确认|入库|写入|保存|归档|定稿|应用|提交)", text))
    run = bool(re.search(r"(跑|开始|执行|生成|做|提取|推进|继续|试运行|补|补齐|补全|重做|重跑|重新生成|重新提取|搞|弄|走一遍|过一遍|重来)", text))
    batch = bool(re.search(r"(批量|全部|所有|整本|80集|全部集)", text))
    open_only = bool(re.search(r"(打开|查看|看一下|显示)", text))
    episode_match = re.search(r"第\s*(\d+)\s*集", text)

    if open_only and stage:
        if stage == "asset_gen":
            ui_actions.append({"type": "open_asset_gen"})
        else:
            ui_actions.append({"type": "focus_stage", "stage": stage})
        return actions, ui_actions

    if episode_match and stage:
        actions.append({"type": "set_episode", "episode": episode_match.group(1)})

    if stage == "asset_gen":
        if confirm:
            actions.append({"type": "asset", "action": "confirm"})
        elif re.search(r"(同步终稿|终稿同步)", text):
            actions.append({"type": "asset", "action": "sync_finals"})
        elif re.search(r"(同步|上传|推送).{0,6}(字字|资产)", text):
            actions.append({"type": "asset", "action": "sync"})
        else:
            if "生资产" in text and _stage(state, "asset_gen").get("status") != "done":
                actions.append({"type": "asset", "action": "sync"})
            actions.append({"type": "asset", "action": "open"})
        return actions, ui_actions

    if stage == "assets":
        if confirm:
            actions.append({"type": "confirm_stage", "stage": "assets"})
        elif run or "提资产" in text or "提取资产" in text:
            actions.append({"type": "run_stage", "stage": "assets"})
        return actions, ui_actions

    if stage == "split":
        if confirm:
            actions.append({"type": "run_stage", "stage": "split", "apply": True})
        elif run or re.search(r"^(拆集|分集|开始拆集|开始分集)$", text):
            actions.append({"type": "run_stage", "stage": "split"})
        return actions, ui_actions

    if stage == "split_check":
        if run or "质检" in text:
            actions.append({"type": "run_stage", "stage": "split_check"})
        return actions, ui_actions

    if stage == "previz":
        if batch and confirm:
            actions.append({"type": "previz_batch", "action": "confirm"})
        elif batch:
            actions.append({"type": "previz_batch", "action": "start"})
        elif confirm:
            actions.append({"type": "confirm_stage", "stage": "previz"})
        elif run or "出预演" in text or re.search(r"^(预演|白膜|白膜预演)$", text):
            actions.append({"type": "run_stage", "stage": "previz"})
        return actions, ui_actions

    if stage == "storyboard":
        interrupted = bool((state.get("storyboard_batch") or {}).get("interrupted"))
        if re.search(r"(继续|续跑|接着跑|补齐|恢复|断点)", text) and (
            batch or interrupted
        ):
            actions.append({"type": "storyboard_batch", "action": "resume"})
        elif batch and confirm:
            actions.append({"type": "storyboard_batch", "action": "confirm"})
        elif batch:
            actions.append({"type": "storyboard_batch", "action": "start"})
        elif confirm:
            actions.append({"type": "confirm_stage", "stage": "storyboard"})
        elif run or "出分镜" in text:
            actions.append({"type": "run_stage", "stage": "storyboard"})
        return actions, ui_actions

    if stage == "storyboard_check":
        if run or "质检" in text:
            actions.append({"type": "run_stage", "stage": "storyboard_check"})
        return actions, ui_actions

    if re.fullmatch(
        r"(那|好|行|可以)?[，,\s]*(我)?(就)?(开始|开始吧|好的?开始|来吧|干吧|继续|下一步|接着来|往下走|推进)[。！!.\s]*",
        text,
    ):
        next_stage = _chat_next_stage(state)
        if not next_stage:
            return [], ui_actions
        status = _stage(state, next_stage).get("status")
        if next_stage == "asset_gen":
            if status == "needs_confirmation":
                actions.append({"type": "asset", "action": "confirm"})
            else:
                actions.append({"type": "asset", "action": "open"})
        elif next_stage == "storyboard" and (
            state.get("storyboard_batch") or {}
        ).get("interrupted"):
            actions.append({"type": "storyboard_batch", "action": "resume"})
        elif status == "needs_confirmation":
            if next_stage == "split":
                actions.append({"type": "run_stage", "stage": "split", "apply": True})
            else:
                actions.append({"type": "confirm_stage", "stage": next_stage})
        else:
            actions.append({"type": "run_stage", "stage": next_stage})
        return actions, ui_actions

    if episode_match:
        actions.append({"type": "set_episode", "episode": episode_match.group(1)})
    return actions, ui_actions


def _chat_deterministic_plan(state: dict, text: str) -> tuple[list[dict], list[dict]]:
    if _chat_is_question(text) or re.search(r"(不要|别|先不|暂不|不用)", text):
        return [], []
    parts = [
        part.strip()
        for part in re.split(r"(?:然后|接着|并且|同时|顺便|；|;|\n)", text)
        if part.strip()
    ]
    actions: list[dict] = []
    ui_actions: list[dict] = []
    for part in parts or [text]:
        part_actions, part_ui = _chat_plan_single(state, part)
        actions.extend(part_actions)
        ui_actions.extend(part_ui)
    deduped = []
    seen = set()
    for action in actions:
        key = json.dumps(action, ensure_ascii=False, sort_keys=True)
        if key not in seen:
            seen.add(key)
            deduped.append(action)
    return deduped, ui_actions


def _magpie_text(
    system: str,
    user: str,
    model_id: str,
    *,
    max_tokens: int = 3000,
    temperature: float = 0.2,
    timeout: int = 120,
) -> str:
    endpoint = model_registry.resolve(model_id)
    body = {
        "model": model_id,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    request = urllib.request.Request(
        endpoint["url"],
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + endpoint["api_key"],
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))
    choices = payload.get("choices") or []
    return (
        ((choices[0].get("message") or {}).get("content") or "").strip()
        if choices
        else ""
    )


def _chat_model_plan(state: dict, text: str, model_id: str) -> tuple[list[dict], str]:
    system = (
        "你是工作台动作规划器。只输出 JSON，不要 Markdown。"
        "格式：{\"reply\":\"简短说明\",\"actions\":[...]}。"
        "可用动作："
        "{\"type\":\"run_stage\",\"stage\":\"split|split_check|assets|previz|storyboard|storyboard_check\",\"apply\":false,\"episode\":\"01\"}；"
        "{\"type\":\"confirm_stage\",\"stage\":\"assets|previz|storyboard\"}；"
        "{\"type\":\"previz_batch\",\"action\":\"start|confirm\"}；"
        "{\"type\":\"storyboard_batch\",\"action\":\"start|resume|confirm\"}；"
        "{\"type\":\"asset\",\"action\":\"sync|open|confirm|sync_finals|archive|regenerate_group|approve_group\",\"group\":\"character|location|item\"}；"
        "{\"type\":\"set_episode\",\"episode\":\"02\"}；"
        "{\"type\":\"rollback\",\"stage\":\"split|split_check|assets|asset_gen|previz|storyboard|storyboard_check\"}；"
        "{\"type\":\"change_style\",\"style\":\"3d|real\"}；"
        "{\"type\":\"open_recovery\"}。"
        "不要编造结果。用户只是询问原因或状态时 actions 留空。"
        "危险动作可以规划，后端会再要求用户确认。"
        "用户说法口语化时按语义推断，不要要求固定命令。"
        "例如「人物换提示词重新生一遍」= regenerate_group character；"
        "「场景先过/道具先过」= approve_group；"
        "「人物终审」而未说通过时只打开人物资产。"
    )
    # 本机装了技能库时才把技能动作告诉模型；同事的包没有库，这里什么都不加，
    # 规划器自然只用上面那 12 个内置动作（不报错，只是少这个能力）。
    skills = skill_bridge.list_skills()
    if skills:
        catalog = "；".join(
            f"{item['name']}={item['description']}" for item in skills
        )
        system += (
            "另外本机装了这些技能，用户要「体检/检查/审一下/修复建议」这类事时，"
            '可以用：{"type":"skill","name":"<技能名>","episode":"03"}。'
            "name 只能填下面列出的名字，不许填路径或命令；"
            "episode 从用户话里取（「第三集」=03），用户没说就留空由系统按当前集算。"
            f"可用技能：{catalog}"
        )
    user = f"【当前状态】\n{_chat_context(state)}\n\n【用户指令】\n{text}"
    try:
        raw = _magpie_text(
            system,
            user,
            model_id,
            max_tokens=1600,
            temperature=0,
            timeout=60,
        )
    except Exception:
        return [], ""
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.S)
    match = re.search(r"\{.*\}", raw, re.S)
    if not match:
        return [], ""
    try:
        data = json.loads(match.group(0))
    except Exception:
        return [], ""
    reply = str(data.get("reply") or "").strip()
    actions = []
    allowed = {
        "run_stage",
        "confirm_stage",
        "previz_batch",
        "storyboard_batch",
        "asset",
        "set_episode",
        "rollback",
        "change_style",
        "open_recovery",
        "skill",
    }
    for item in data.get("actions") or []:
        if not isinstance(item, dict) or item.get("type") not in allowed:
            continue
        if item["type"] == "skill" and item.get("name") not in skill_bridge.REGISTRY:
            # 白名单之外的名字直接丢，交给后面的问答分支
            continue
        if item["type"] in {"run_stage", "confirm_stage"} and item.get("stage") not in STAGE_LABELS:
            continue
        if item["type"] == "previz_batch" and item.get("action") not in {
            "start",
            "confirm",
        }:
            continue
        if item["type"] == "storyboard_batch" and item.get("action") not in {
            "start",
            "resume",
            "confirm",
        }:
            continue
        if item["type"] == "asset" and item.get("action") not in {
            "sync",
            "open",
            "confirm",
            "sync_finals",
            "archive",
            "regenerate_group",
            "approve_group",
        }:
            continue
        if item["type"] == "asset" and item.get("action") in {"regenerate_group", "approve_group"} and item.get("group") not in ASSET_GROUP_LABELS:
            continue
        if item["type"] == "rollback" and item.get("stage") not in ROLLBACK_STAGE_ORDER:
            continue
        if item["type"] == "change_style" and item.get("style") not in STYLE_DIRS:
            continue
        if item["type"] == "set_episode" and not re.fullmatch(
            r"\d{1,3}", str(item.get("episode") or "")
        ):
            continue
        actions.append(item)
    return actions[:6], reply[:800]


def _chat_action_label(action: dict) -> str:
    kind = action.get("type")
    stage = action.get("stage")
    stage_label = ROLLBACK_STAGE_LABELS.get(stage) or STAGE_LABELS.get(stage) or stage or ""
    if kind == "run_stage":
        if stage == "split" and action.get("apply"):
            return "确认拆集"
        return f"运行{stage_label}"
    if kind == "confirm_stage":
        return f"确认{stage_label}"
    if kind == "previz_batch":
        return "确认批量预演" if action.get("action") == "confirm" else "开始批量预演"
    if kind == "storyboard_batch":
        return {
            "confirm": "确认批量分镜",
            "resume": "继续未完成的批量分镜",
            "start": "开始批量分镜",
        }.get(action.get("action"), "批量分镜")
    if kind == "asset":
        return {
            "sync": "同步资产到字字",
            "open": "打开生资产",
            "confirm": "确认资产终稿",
            "sync_finals": "同步工作台终稿",
            "archive": "归档资产终稿",
            "regenerate_group": f"按新提示词重跑{ASSET_GROUP_LABELS.get(action.get('group'), '资产')}组",
            "approve_group": f"通过{ASSET_GROUP_LABELS.get(action.get('group'), '资产')}组",
        }.get(action.get("action"), "资产操作")
    if kind == "set_episode":
        return f"切换到第 {int(action.get('episode') or 1):02d} 集"
    if kind == "rollback":
        return f"撤回{stage_label}"
    if kind == "change_style":
        return f"切换风格为{STYLE_DIRS.get(action.get('style'), action.get('style'))}"
    if kind == "open_recovery":
        return "打开撤回面板"
    if kind == "skill":
        spec = skill_bridge.REGISTRY.get(str(action.get("name") or "")) or {}
        return f"运行技能「{spec.get('title') or action.get('name') or '未命名'}」"
    return "执行操作"


def _run_skill_action(state: dict, action: dict) -> dict:
    """执行一个白名单技能。

    模型只允许给「技能名 + 集号」；分镜、资产清单的路径全部在这里从 state 推导，
    模型的输出里出现任何路径字段都会被忽略——否则聊天框就成了任意读文件的入口。
    """
    name = str(action.get("name") or "")
    if name not in skill_bridge.REGISTRY:
        return {"ok": False, "error": "未授权的技能", "state": state}
    episodes = _episode_numbers(state)
    raw_ep = str(action.get("episode") or state.get("selected_episode") or "").strip()
    try:
        episode = int(raw_ep) if raw_ep else (episodes[0] if episodes else 0)
    except ValueError:
        episode = 0
    if not episode:
        return {"ok": False, "error": "没识别出是第几集，请说「第几集」", "state": state}
    if episodes and episode not in episodes:
        return {
            "ok": False,
            "error": f"第 {episode} 集不在当前剧本范围（{episodes[0]}-{episodes[-1]}）",
            "state": state,
        }
    result = skill_bridge.run_skill(
        name,
        storyboard=_storyboard_file(state, episode),
        assets=Path(state["paths"]["asset_manifest_dir"]) / "资产清单.json",
        episode=episode,
    )
    if not result.get("ok"):
        return {
            "ok": False,
            "error": result.get("error")
            or (result.get("stderr_tail") or "")[-300:]
            or "技能执行失败",
            "state": state,
        }
    title = skill_bridge.REGISTRY[name]["title"]
    parts = [f"{title}（第 {episode:02d} 集）：{result.get('summary') or '已完成'}"]
    reports = result.get("report_files") or []
    if reports:
        parts.append("报告：" + "、".join(reports))
    changed = result.get("business_dir_changed") or []
    if changed:
        # 红线第 7 条：不自动删，列出来让人看见
        parts.append("⚠ 业务目录出现变化（请人工确认）：" + "；".join(changed))
    return {"ok": True, "state": state, "summary": "；".join(parts), "ui_actions": []}


def _execute_chat_action(
    run_id: str,
    state: dict,
    action: dict,
    *,
    force: bool = False,
) -> dict:
    kind = action.get("type")
    ui_actions = []
    result = {}
    if kind == "run_stage":
        stage = action.get("stage")
        if stage not in STAGE_LABELS:
            return {"ok": False, "error": "不支持的流水线工序", "state": state}
        result = run_stage(
            run_id,
            stage,
            apply=bool(action.get("apply")),
            episode=action.get("episode") or state.get("selected_episode"),
        )
    elif kind == "confirm_stage":
        stage = action.get("stage")
        if stage == "assets":
            result = confirm_stage(run_id, "assets")
        elif stage == "previz":
            batch = state.get("previz_batch") or {}
            if batch.get("status") == "needs_confirmation":
                result = confirm_previz_batch(run_id)
            else:
                result = confirm_stage(run_id, "previz")
        elif stage == "storyboard":
            batch = read_storyboard_batch(run_id).get("batch") or {}
            if batch.get("status") == "needs_confirmation":
                result = confirm_storyboard_batch(run_id)
            else:
                result = confirm_stage(run_id, "storyboard")
        else:
            return {"ok": False, "error": "不支持确认该工序", "state": state}
    elif kind == "previz_batch":
        result = (
            confirm_previz_batch(run_id)
            if action.get("action") == "confirm"
            else start_previz_batch(run_id)
        )
    elif kind == "storyboard_batch":
        sub = action.get("action")
        if sub == "confirm":
            result = confirm_storyboard_batch(run_id)
        elif sub == "resume":
            result = resume_storyboard_batch(run_id)
        else:
            result = start_storyboard_batch(run_id)
    elif kind == "asset":
        sub = action.get("action")
        if sub == "sync":
            result = asset_gen_sync(run_id)
        elif sub == "confirm":
            result = asset_gen_confirm(run_id, force=force)
        elif sub == "sync_finals":
            result = asset_gen_sync_finals(run_id)
        elif sub == "archive":
            result = asset_gen_archive(run_id)
        elif sub == "regenerate_group":
            result = asset_gen_regenerate_group(
                run_id,
                action.get("group"),
                int(action.get("batch_num") or 1),
            )
        elif sub == "approve_group":
            result = asset_gen_approve_group(run_id, action.get("group"))
        elif sub == "open":
            types = action.get("types")
            ui_actions.append(
                {
                    "type": "open_asset_gen",
                    "types": types if isinstance(types, list) else None,
                }
            )
            result = {"ok": True, "state": state}
        else:
            return {"ok": False, "error": "不支持的资产操作", "state": state}
    elif kind == "set_episode":
        result = set_episode(run_id, str(action.get("episode") or "01"))
    elif kind == "rollback":
        result = rollback_stage(run_id, action.get("stage"), force=force)
    elif kind == "change_style":
        result = change_style(run_id, action.get("style"), force=force)
    elif kind == "open_recovery":
        ui_actions.append(
            {
                "type": "open_recovery",
                "stage": action.get("stage"),
                "style": action.get("style"),
            }
        )
        result = {"ok": True, "state": state}
    elif kind == "skill":
        return _run_skill_action(state, action)
    else:
        return {"ok": False, "error": "不支持的动作", "state": state}
    fresh = result.get("state") or _load(run_id) or state
    if result.get("requires_force"):
        return {
            "ok": False,
            "requires_force": True,
            "error": result.get("error") or "该操作需要二次确认",
            "state": fresh,
            "pending": action,
            "ui_actions": ui_actions,
        }
    if not result.get("ok"):
        return {
            "ok": False,
            "error": result.get("error") or "执行失败",
            "state": fresh,
            "ui_actions": ui_actions,
        }
    return {
        "ok": True,
        "state": fresh,
        "summary": _chat_action_label(action),
        "ui_actions": ui_actions,
    }


def _execute_chat_plan(
    run_id: str,
    state: dict,
    actions: list[dict],
    ui_actions: list[dict],
    *,
    force: bool = False,
) -> dict:
    summaries = []
    final_ui = list(ui_actions)
    for index, action in enumerate(actions[:6]):
        result = _execute_chat_action(run_id, state, action, force=force)
        state = result.get("state") or state
        final_ui.extend(result.get("ui_actions") or [])
        if result.get("requires_force"):
            return {
                "ok": False,
                "requires_force": True,
                "error": result.get("error"),
                "state": state,
                "pending": result.get("pending") or action,
                "remaining_actions": actions[index + 1 :],
                "ui_actions": final_ui,
                "summaries": summaries,
            }
        if not result.get("ok"):
            return {
                "ok": False,
                "error": result.get("error"),
                "state": state,
                "ui_actions": final_ui,
                "summaries": summaries,
                "failed_action": action,
                "remaining_actions": actions[index + 1 :],
            }
        summaries.append(result.get("summary") or _chat_action_label(action))
    return {
        "ok": True,
        "state": state,
        "ui_actions": final_ui,
        "summaries": summaries,
    }


def chat(run_id: str, message: str, model: str | None = None) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    text = (message or "").strip()
    if not text:
        return {"ok": False, "error": "消息为空"}
    text = text[:4000]
    _add_event(state, "user", text, kind="chat")
    _save(state)
    model_id = model or config.MODEL_TASK_DEFAULT_MODEL
    pending = state.get("chat_pending_action") or {}
    pending_fresh = False
    if pending.get("created_at"):
        try:
            pending_fresh = (
                datetime.now().astimezone()
                - datetime.fromisoformat(str(pending["created_at"]))
            ).total_seconds() <= CHAT_PENDING_TTL_SEC
        except Exception:
            pending_fresh = False

    if pending_fresh and pending.get("action") and _chat_confirmation_yes(text):
        action = pending["action"]
        remaining = pending.get("remaining_actions") or []
        state.pop("chat_pending_action", None)
        _save(state)
        executed = _execute_chat_plan(
            run_id,
            state,
            [action],
            [],
            force=True,
        )
        state = executed.get("state") or _load(run_id) or state
        summaries = (
            executed.get("summaries") or [_chat_action_label(action)]
            if executed.get("ok")
            else []
        )
        ui_actions = executed.get("ui_actions") or []
        if not executed.get("ok"):
            answer = f"确认后执行失败：{executed.get('error') or '未知错误'}"
        elif remaining:
            follow = _execute_chat_plan(
                run_id,
                state,
                remaining,
                ui_actions,
                force=False,
            )
            state = follow.get("state") or state
            ui_actions = follow.get("ui_actions") or ui_actions
            summaries.extend(follow.get("summaries") or [])
            if follow.get("requires_force"):
                next_action = follow.get("pending") or remaining[0]
                state["chat_pending_action"] = {
                    "action": next_action,
                    "remaining_actions": follow.get("remaining_actions") or [],
                    "created_at": _now(),
                    "error": follow.get("error"),
                }
                answer = (
                    "已执行：" + "；".join(summaries) + "。"
                    f"下一项「{_chat_action_label(next_action)}」还需要二次确认，"
                    "回复「确认执行」继续，回复「取消」放弃。"
                )
            elif not follow.get("ok"):
                answer = (
                    "已执行：" + "；".join(summaries) + "。"
                    f"后续执行失败：{follow.get('error') or '未知错误'}"
                )
            else:
                answer = "已确认执行：" + "；".join(summaries) + "。"
        else:
            answer = "已确认执行：" + "；".join(summaries) + "。"
        _add_event(state, "assistant", answer, kind="chat")
        _save(state)
        return {
            "ok": True,
            "answer": answer,
            "actions": [action],
            "ui_actions": ui_actions,
            "state": state,
        }

    if pending_fresh and _chat_confirmation_no(text):
        state.pop("chat_pending_action", None)
        answer = "已取消，没有执行该操作。"
        _add_event(state, "assistant", answer, kind="chat")
        _save(state)
        return {"ok": True, "answer": answer, "state": state}

    if pending:
        state.pop("chat_pending_action", None)
        _save(state)

    # 技能类请求先不交给确定性规则：「分镜体检」里的「分镜」会被规则当成
    # 「跑分镜工序」，直接开跑是要跑很久的重活。这类话交给模型规划器，
    # 它能看到技能清单、也能选内置动作。
    skill_first = skill_bridge.available() and any(
        word in text for word in ("体检", "检查", "审一下", "修复建议")
    )
    if skill_first:
        actions, ui_actions = [], []
    else:
        actions, ui_actions = _chat_deterministic_plan(state, text)
    model_reply = ""
    if (
        not actions
        and not ui_actions
        and not _chat_is_question(text)
        and not re.search(r"(不要|别|先不|暂不|不用)", text)
    ):
        # 走模型规划。原来这里要求同时含「工序词」和「请求词」才肯进门，
        # 「把第3集的白膜重跑一下」这种没有「帮我/跑」双词组合的口语会被
        # 挡在门外，只能落到普通问答。模型规划本身有动作白名单兜底，
        # 规划不出动作就自然落到后面的问答分支，不需要在门口卡那么死。
        model_actions, model_reply = _chat_model_plan(state, text, model_id)
        actions = model_actions

    if actions:
        labels = "、".join(_chat_action_label(action) for action in actions[:6])
        _add_event(
            state,
            "assistant",
            f"我理解为：{labels}。正在执行…",
            stage=actions[0].get("stage") if actions else None,
            kind="system",
            data={"plan": actions},
        )
        _save(state)
        executed = _execute_chat_plan(run_id, state, actions, ui_actions)
        state = executed.get("state") or _load(run_id) or state
        if executed.get("requires_force"):
            action = executed.get("pending") or actions[0]
            state["chat_pending_action"] = {
                "action": action,
                "remaining_actions": executed.get("remaining_actions") or [],
                "created_at": _now(),
                "error": executed.get("error"),
            }
            answer = (
                f"「{_chat_action_label(action)}」需要二次确认："
                f"{executed.get('error') or '该操作会修改已产出的数据'}。"
                "回复「确认执行」继续，回复「取消」放弃。"
            )
        elif executed.get("ok"):
            summaries = executed.get("summaries") or [
                _chat_action_label(action) for action in actions
            ]
            answer = "已执行：" + "；".join(summaries) + "。"
            if model_reply:
                answer = f"{model_reply}\n{answer}"
        else:
            failed = executed.get("failed_action") or (actions[0] if actions else {})
            answer = (
                f"执行到「{_chat_action_label(failed)}」失败："
                f"{executed.get('error') or '未知错误'}"
            )
        _add_event(state, "assistant", answer, kind="chat")
        _save(state)
        return {
            "ok": True,
            "answer": answer,
            "actions": actions,
            "ui_actions": executed.get("ui_actions") or ui_actions,
            "state": state,
        }

    if ui_actions:
        answer = "已在工作台打开对应面板。"
        if model_reply:
            answer = model_reply
        _add_event(state, "assistant", answer, kind="chat")
        _save(state)
        return {
            "ok": True,
            "answer": answer,
            "ui_actions": ui_actions,
            "state": state,
        }

    if model_reply:
        answer = model_reply
        _add_event(state, "assistant", answer, kind="chat")
        _save(state)
        return {"ok": True, "answer": answer, "state": state}

    if not _chat_is_question(text) and re.search(
        r"(拆集|分集|资产|人物|场景|道具|预演|白膜|分镜|质检|风格|工序)",
        text,
    ):
        answer = (
            "我没判断出要执行哪一步。你可以直接说："
            "「帮我提资产」「打开生资产」「确认资产终稿」"
            "「跑第3集白膜预演」「批量出分镜」「撤回生资产」「改成仿真人风格」。"
        )
        _add_event(state, "assistant", answer, kind="chat")
        _save(state)
        return {"ok": True, "answer": answer, "state": state}

    context = _chat_context(state)
    system = (
        "你是独立漫剧流水线助手。只根据提供的当前运行状态回答，不要编造不存在的文件或结果。"
        "白膜预演是按集生成的，当前 previz 结果只代表一集；如果要全部集，说明可输入「批量预演全部集」。"
        "工作台已经支持通过对话执行工序；用户是在询问原因、状态或结果时，直接回答，不要声称已经执行。"
        "不要用「需要我现在开始吗」这类无法落到具体工序的追问；如需执行，告诉用户回复「继续」或明确工序名。"
        "用中文回答，简洁，最多 6 行，不要输出 Markdown 表格或代码块。"
    )
    answer = ""
    try:
        answer = _magpie_text(
            system,
            f"【当前流水线状态】\n{context}\n\n【用户问题】\n{text}",
            model_id,
        )
    except Exception:
        answer = ""
    if not answer:
        answer = _fallback_chat(state, text)
    _add_event(state, "assistant", answer, kind="chat")
    _save(state)
    return {
        "ok": True,
        "answer": answer,
        "ui_actions": ui_actions,
        "state": state,
    }


def set_episode(run_id: str, episode: str) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    number = re.sub(r"\D", "", str(episode or ""))
    if not number:
        return {"ok": False, "error": "集号无效"}
    state["selected_episode"] = f"{int(number):02d}"
    _save(state)
    return {"ok": True, "state": state}


def set_manual_stage(
    run_id: str,
    stage: str,
    status: str = "done",
    note: str = "",
) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    if stage not in MANUAL_STAGE_LABELS:
        return {"ok": False, "error": "该工序不是人工确认工序"}
    label = MANUAL_STAGE_LABELS[stage]
    if stage == "previz" and status == "done":
        error = _previz_prereq_error(state)
        if error:
            return {"ok": False, "error": error}
    manual = state.setdefault("manual_stages", {})
    if status == "done":
        manual[stage] = {
            "status": "done",
            "note": (note or "").strip()[:2000],
            "at": _now(),
        }
        text = f"已人工确认「{label}」完成。"
        if note:
            text += f"\n备注：{note.strip()[:2000]}"
        _add_event(state, "user", text, stage=stage, kind="manual", data={"status": "done"})
    else:
        manual.pop(stage, None)
        _add_event(
            state,
            "user",
            f"已撤销「{label}」的完成标记。",
            stage=stage,
            kind="manual",
            data={"status": "pending"},
        )
    _save(state)
    return {"ok": True, "state": state}


def has_executor(stage: str) -> bool:
    """该工序是否已经有自动执行器（新模块，见 workflow_console/executors/）。"""
    return executors.has(stage)


def list_executors() -> list[dict]:
    return executors.stages()


def run_manual_stage(run_id: str, stage: str, **options) -> dict:
    """跑一个「手点工序」的自动执行器。

    和 set_manual_stage 的区别：
    - set_manual_stage 是「人做完了，点一下标记」；
    - 这里是「让程序先干一遍，把结果记进流水线事件」。

    执行成功**不会**自动把工序标成完成 —— 质检类工序（字幕、配乐）
    需要人看过报告再决定。要标记完成仍然走 set_manual_stage。
    """
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    if stage not in MANUAL_STAGE_LABELS:
        return {"ok": False, "error": "该工序不是人工确认工序"}
    if not executors.has(stage):
        return {"ok": False, "error": f"「{MANUAL_STAGE_LABELS[stage]}」还没有接入执行器"}

    label = MANUAL_STAGE_LABELS[stage]
    result = executors.run(stage, run_id, state, **options)

    message = result.get("message") or (
        f"「{label}」执行完成。" if result.get("ok") else f"「{label}」执行失败：{result.get('error')}"
    )
    _add_event(
        state,
        "assistant",
        message,
        stage=stage,
        kind="executor" if result.get("ok") else "error",
        data={k: v for k, v in result.items() if k in {"action", "files_checked", "all_passed", "error_count", "passed", "ready", "error"}},
    )
    _save(state)
    result["state"] = state
    return result


def _active_pipeline_reason(state: dict) -> str | None:
    for stage in ROLLBACK_STAGE_ORDER:
        if _stage(state, stage).get("status") == "running":
            return f"{ROLLBACK_STAGE_LABELS[stage]}正在运行"
    for key, label in (
        ("previz_batch", "批量白膜预演"),
        ("storyboard_batch", "批量出分镜"),
    ):
        if (state.get(key) or {}).get("status") == "running":
            return f"{label}正在运行"
    asset_result = _stage(state, "asset_gen").get("result") or {}
    if (
        asset_result.get("jobs")
        or asset_result.get("queue")
        or asset_result.get("repair_jobs")
    ):
        return "字字生图队列正在运行"
    for progress in (state.get("hanshuang_asset_imports") or {}).values():
        if (progress or {}).get("status") == "running":
            return "寒霜资产导入正在运行"
    return None


def _protected_done_labels(state: dict) -> list[str]:
    manual = state.get("manual_stages") or {}
    return [
        MANUAL_STAGE_LABELS.get(key, key)
        for key in PROTECTED_MANUAL_STAGES
        if (manual.get(key) or {}).get("status") == "done"
    ]


def _rollback_backup_root(run_id: str, action: str) -> Path:
    stamp = time.strftime("%Y%m%d_%H%M%S")
    safe_action = re.sub(r"[^\w\u4e00-\u9fff]+", "_", action)[:40]
    root = (
        config.WORKSPACE
        / "_备份"
        / "撤回"
        / run_id
        / f"{stamp}_{safe_action}_{uuid.uuid4().hex[:6]}"
    )
    root.mkdir(parents=True, exist_ok=False)
    return root


def _archive_rollback_path(
    source: Path,
    backup_root: Path,
    category: str,
    name: str | None = None,
) -> dict | None:
    source = Path(source)
    if not source.exists():
        return None
    target = backup_root / category / (name or source.name)
    if target.exists():
        target = target.with_name(f"{target.stem}_{uuid.uuid4().hex[:6]}{target.suffix}")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(source), str(target))
    return {"source": str(source), "backup": str(target)}


def _archive_stage_staging(run_id: str, stage: str, backup_root: Path) -> list[dict]:
    staging = _run_dir(run_id) / "staging"
    moved = []
    if stage == "split":
        record = _archive_rollback_path(staging / "split_preview", backup_root, "staging")
        if record:
            moved.append(record)
    elif stage == "assets":
        record = _archive_rollback_path(staging / "assets.json", backup_root, "staging")
        if record:
            moved.append(record)
    elif stage == "asset_gen":
        record = _archive_rollback_path(staging / "asset_gen", backup_root, "staging")
        if record:
            moved.append(record)
    elif stage == "previz":
        for source in sorted(staging.glob("previz_ep*")):
            record = _archive_rollback_path(source, backup_root, "staging")
            if record:
                moved.append(record)
    elif stage == "storyboard":
        for source in (
            staging / "storyboard.txt",
            staging / "storyboard_batch",
        ):
            record = _archive_rollback_path(source, backup_root, "staging")
            if record:
                moved.append(record)
        for source in sorted(staging.glob("storyboard_repair_ep*.txt")):
            record = _archive_rollback_path(source, backup_root, "staging")
            if record:
                moved.append(record)
    elif stage == "storyboard_check":
        for source in sorted(staging.glob("storyboard_repair_ep*.txt")):
            record = _archive_rollback_path(source, backup_root, "staging")
            if record:
                moved.append(record)
    return moved


def _archive_stage_official(state: dict, stage: str, backup_root: Path) -> list[dict]:
    moved = []
    if stage == "split":
        record = _archive_rollback_path(
            Path(state["paths"]["script_dir"]),
            backup_root,
            "正式产物",
            "分集TXT",
        )
        if record:
            moved.append(record)
    elif stage == "assets":
        manifest_dir = Path(state["paths"]["asset_manifest_dir"])
        for source in sorted(manifest_dir.glob("资产清单*.json")):
            record = _archive_rollback_path(source, backup_root, "正式产物", "资产清单")
            if record:
                moved.append(record)
    elif stage == "asset_gen":
        manifest_dir = Path(state["paths"]["asset_manifest_dir"])
        record = _archive_rollback_path(
            manifest_dir / "images",
            backup_root,
            "正式产物",
            "资产图",
        )
        if record:
            moved.append(record)
    elif stage == "previz":
        record = _archive_rollback_path(
            Path(state["paths"]["storyboard_dir"]) / "_预演",
            backup_root,
            "正式产物",
            "白膜预演",
        )
        if record:
            moved.append(record)
    elif stage == "storyboard":
        storyboard_dir = Path(state["paths"]["storyboard_dir"])
        for source in sorted(storyboard_dir.glob("*分镜*.txt")):
            record = _archive_rollback_path(source, backup_root, "正式产物", "分镜")
            if record:
                moved.append(record)
    return moved


def _write_rollback_manifest(
    backup_root: Path,
    payload: dict,
    moved: list[dict],
) -> None:
    manifest = {
        "created_at": _now(),
        **payload,
        "items": moved,
        "note": "撤回前的文件均在此备份目录；寒霜数据库不会被工作台自动回滚。",
    }
    (backup_root / "撤回清单.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _reset_pipeline_from(state: dict, start_index: int) -> list[str]:
    reset = list(ROLLBACK_STAGE_ORDER[start_index:])
    manual = state.setdefault("manual_stages", {})
    for stage in reset:
        state.setdefault("stages", {})[stage] = {
            "status": "pending",
            "updated_at": _now(),
            "result": None,
            "error": None,
        }
        manual.pop(stage, None)
    for key in sorted(PROTECTED_MANUAL_STAGES):
        manual.pop(key, None)
    if "previz" in reset:
        state["previz_batch"] = {}
    if "storyboard" in reset:
        state["storyboard_batch"] = {}
        state["storyboard_repair"] = {}
    if "storyboard_check" in reset:
        state["storyboard_repair"] = {}
    for key in (
        "hanshuang_plan",
        "hanshuang_asset_plan",
        "hanshuang_asset_plans",
        "hanshuang_asset_import",
        "hanshuang_asset_imports",
        "voice_plan",
        "voice_group",
        "output_qc",
    ):
        state.pop(key, None)
    return reset


def rollback_stage(run_id: str, stage: str, force: bool = False) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    if stage not in ROLLBACK_STAGE_ORDER:
        return {"ok": False, "error": "不支持撤回该工序"}
    active = _active_pipeline_reason(state)
    if active:
        return {"ok": False, "error": f"{active}，完成后才能撤回"}
    protected = _protected_done_labels(state)
    if protected and not force:
        return {
            "ok": False,
            "requires_force": True,
            "finalized": protected,
            "error": (
                f"检测到已落库/后期工序：{'、'.join(protected)}。"
                "工作台不会回滚寒霜数据库；继续只会撤回工作台本地文件和状态。"
            ),
        }
    start_index = ROLLBACK_STAGE_ORDER.index(stage)
    reset = list(ROLLBACK_STAGE_ORDER[start_index:])
    backup_root = _rollback_backup_root(run_id, f"撤回_{stage}")
    moved = []
    for name in reset:
        moved.extend(_archive_stage_staging(run_id, name, backup_root))
        moved.extend(_archive_stage_official(state, name, backup_root))
    batch_file = _run_dir(run_id) / "storyboard_batch.json"
    if "storyboard" in reset:
        record = _archive_rollback_path(batch_file, backup_root, "staging")
        if record:
            moved.append(record)
    _clear_progress(run_id)
    reset_names = _reset_pipeline_from(state, start_index)
    state["status"] = "active"
    _add_event(
        state,
        "assistant",
        f"已撤回「{ROLLBACK_STAGE_LABELS[stage]}」及后续工序："
        f"{'、'.join(ROLLBACK_STAGE_LABELS[name] for name in reset_names)}。"
        f"旧文件已备份到 {backup_root}。寒霜数据库未自动回滚。",
        stage=stage,
        kind="system",
        data={
            "rollback": True,
            "stage": stage,
            "backup_dir": str(backup_root),
            "reset": reset_names,
            "finalized_reset": protected,
        },
    )
    _save(state)
    _write_rollback_manifest(
        backup_root,
        {
            "action": "rollback_stage",
            "run_id": run_id,
            "drama": state.get("drama"),
            "stage": stage,
            "reset": reset_names,
            "finalized_reset": protected,
        },
        moved,
    )
    return {
        "ok": True,
        "state": state,
        "backup_dir": str(backup_root),
        "reset": reset_names,
        "finalized_reset": protected,
    }


def change_style(run_id: str, style: str, force: bool = False) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    if style not in STYLE_DIRS:
        return {"ok": False, "error": "不支持的风格"}
    if style == state.get("style"):
        return {"ok": True, "state": state, "unchanged": True}
    active = _active_pipeline_reason(state)
    if active:
        return {"ok": False, "error": f"{active}，完成后才能改风格"}
    protected = _protected_done_labels(state)
    if protected and not force:
        return {
            "ok": False,
            "requires_force": True,
            "finalized": protected,
            "error": (
                f"检测到已落库/后期工序：{'、'.join(protected)}。"
                "改风格不会回滚寒霜数据库；继续只会回退工作台并保留备份。"
            ),
        }
    start_index = ROLLBACK_STAGE_ORDER.index("assets")
    reset = list(ROLLBACK_STAGE_ORDER[start_index:])
    backup_root = _rollback_backup_root(
        run_id,
        f"改风格_{state.get('style') or 'unknown'}_{style}",
    )
    moved = []
    for name in reset:
        moved.extend(_archive_stage_staging(run_id, name, backup_root))
        moved.extend(_archive_stage_official(state, name, backup_root))
    record = _archive_rollback_path(
        _run_dir(run_id) / "storyboard_batch.json",
        backup_root,
        "staging",
    )
    if record:
        moved.append(record)
    _clear_progress(run_id)
    old_style = state.get("style")
    style_dir = STYLE_DIRS[style]
    drama = state["drama"]
    asset_dir = MANJU / "02_资产库" / style_dir / drama
    asset_manifest_dir = asset_dir / "01_资产清单"
    storyboard_dir = MANJU / "03_分镜脚本" / style_dir / drama
    state["style"] = style
    state["style_dir"] = style_dir
    state["paths"].update(
        {
            "asset_dir": str(asset_dir),
            "asset_manifest_dir": str(asset_manifest_dir),
            "asset_json": str(asset_manifest_dir / "资产清单.json"),
            "storyboard_dir": str(storyboard_dir),
        }
    )
    reset_names = _reset_pipeline_from(state, start_index)
    state["status"] = "active"
    _add_event(
        state,
        "assistant",
        f"项目风格已从「{STYLE_DIRS.get(old_style, old_style)}」改为「{style_dir}」。"
        f"提资产及后续工序已回退，分集保留；旧文件已备份到 {backup_root}。"
        "风格垫图和提示词仍保留，请在「风格」中重新确认。",
        kind="system",
        data={
            "style_change": True,
            "from": old_style,
            "to": style,
            "backup_dir": str(backup_root),
            "reset": reset_names,
            "finalized_reset": protected,
        },
    )
    _save(state)
    _write_rollback_manifest(
        backup_root,
        {
            "action": "change_style",
            "run_id": run_id,
            "drama": drama,
            "from_style": old_style,
            "to_style": style,
            "reset": reset_names,
            "finalized_reset": protected,
        },
        moved,
    )
    return {
        "ok": True,
        "state": state,
        "backup_dir": str(backup_root),
        "from_style": old_style,
        "to_style": style,
        "reset": reset_names,
        "finalized_reset": protected,
    }


def _asset_gen_dir(run_id: str) -> Path:
    return _run_dir(run_id) / "staging" / "asset_gen"


def _safe_asset_part(value: str) -> str:
    return re.sub(r'[<>:"/\\|?*]', "_", value).strip()[:120] or "未命名"


def _asset_name_map(asset_json: Path) -> dict[str, str]:
    data = json.loads(asset_json.read_text(encoding="utf-8"))
    mapping = {}
    for key, entity_type, field in (
        ("人物设定", "character", "角色名称"),
        ("场景设定", "location", "场景名称"),
        ("道具设定", "item", "道具名称"),
    ):
        for item in data.get(key) or []:
            name = (item.get(field) or "").strip()
            if name:
                mapping[name] = entity_type
    return mapping


def _merge_preserved_asset_rows(
    generated: dict,
    existing: dict,
    preserve: str,
) -> tuple[dict, dict]:
    preserve = str(preserve or "none").strip().lower()
    if preserve not in {"none", "protagonists", "all"}:
        preserve = "none"
    summary = {
        "mode": preserve,
        "kept": 0,
        "replaced": 0,
        "names": [],
    }
    if preserve == "none":
        return generated, summary

    def character_group(row: dict) -> tuple[str, str]:
        standard = str((row or {}).get("标准人物") or "").strip()
        identity_id = str((row or {}).get("人物身份ID") or "").strip()
        name = str((row or {}).get("角色名称") or "").strip()
        if not standard and identity_id.startswith("character:"):
            standard = identity_id.split(":", 1)[1].strip()
        if not standard and name:
            standard = re.split(r"[_（(]", name, maxsplit=1)[0].strip()
        return standard, identity_id

    protagonist_standards = set()
    protagonist_ids = set()
    for row in existing.get("人物设定") or []:
        identity = str((row or {}).get("身份") or "").strip()
        if not (bool((row or {}).get("主角保留")) or "主角" in identity):
            continue
        standard, identity_id = character_group(row or {})
        if standard:
            protagonist_standards.add(standard)
        if identity_id:
            protagonist_ids.add(identity_id)

    section_meta = (
        ("人物设定", "角色名称"),
        ("场景设定", "场景名称"),
        ("道具设定", "道具名称"),
    )
    for section, field in section_meta:
        old_rows = existing.get(section) or []
        new_rows = generated.get(section) or []
        if preserve == "protagonists" and section != "人物设定":
            continue
        selected = []
        for row in old_rows:
            name = str((row or {}).get(field) or "").strip()
            if not name:
                continue
            standard, identity_id = character_group(row or {})
            is_protagonist = (
                standard in protagonist_standards
                or bool(identity_id and identity_id in protagonist_ids)
            )
            if preserve == "all" or is_protagonist:
                selected.append(copy.deepcopy(row))
        if not selected:
            continue
        selected_names = {
            str(row.get(field) or "").strip() for row in selected
        }
        summary["replaced"] += sum(
            1
            for row in new_rows
            if str((row or {}).get(field) or "").strip() in selected_names
        )
        generated[section] = [
            row
            for row in new_rows
            if str((row or {}).get(field) or "").strip() not in selected_names
        ] + selected
        summary["kept"] += len(selected)
        summary["names"].extend(sorted(selected_names))

    if preserve == "all":
        aliases = existing.get("人物别名映射")
        if aliases:
            generated["人物别名映射"] = copy.deepcopy(aliases)
    elif preserve == "protagonists" and existing.get("人物别名映射"):
        aliases = existing.get("人物别名映射")
        if isinstance(aliases, dict):
            generated_aliases = generated.setdefault("人物别名映射", {})
            for alias, standard in aliases.items():
                if str(standard or "").strip() in protagonist_standards:
                    generated_aliases[alias] = copy.deepcopy(standard)
    return generated, summary


def _asset_gen_result(state: dict) -> dict:
    return _stage(state, "asset_gen").get("result") or {}


def _mark_storyboard_assets_dirty(
    state: dict,
    reason: str = "资产终稿更新",
    episodes: list[int] | None = None,
) -> list[int]:
    batch = state.get("storyboard_batch") or {}
    results = batch.get("results") or {}
    if not batch or not results:
        return []
    result_episodes = set()
    for item in results.values():
        try:
            result_episodes.add(int(item.get("episode")))
        except (TypeError, ValueError):
            continue
    report = state.get("storyboard_missing") or {}
    affected = {
        int(episode)
        for episode in (episodes or report.get("affected_episodes") or [])
        if str(episode).strip().lstrip("-").isdigit()
    }
    if not affected:
        affected = result_episodes
    affected &= result_episodes
    if not affected:
        return []
    before = {
        int(episode)
        for episode in (batch.get("asset_dirty_episodes") or [])
    }
    dirty = sorted(before | affected)
    batch["asset_dirty_episodes"] = dirty
    batch["assets_changed_at"] = _now()
    batch["assets_change_reason"] = reason
    if batch.get("status") in {"done", "needs_confirmation"}:
        batch["status"] = "needs_confirmation"
        batch["confirmed"] = False
    state["storyboard_batch"] = batch
    try:
        _write_storyboard_batch(state["id"], batch)
    except Exception:
        pass
    stage = _stage(state, "storyboard")
    if batch.get("status") != "running" and stage.get("status") != "running":
        _set_stage(
            state,
            "storyboard",
            "needs_confirmation",
            _storyboard_batch_summary(batch),
        )
        _set_stage(state, "storyboard_check", "pending")
    previz = state.get("previz_batch") or {}
    if previz:
        prev_dirty = {
            int(episode)
            for episode in (previz.get("asset_dirty_episodes") or [])
        }
        prev_done = {
            int(episode)
            for episode in (previz.get("missing_asset_rerun_done") or [])
        }
        previz_dirty = sorted(prev_dirty | affected)
        previz["asset_dirty_episodes"] = previz_dirty
        if affected:
            previz["missing_asset_rerun_done"] = sorted(prev_done - affected)
        previz["assets_changed_at"] = _now()
        if previz.get("results") and previz.get("status") != "running":
            previz["status"] = "needs_confirmation"
            previz["confirmed"] = False
        state["previz_batch"] = previz
    previz_stage = _stage(state, "previz")
    if previz_stage.get("status") in {"done", "needs_confirmation", "error"}:
        previz_result = previz_stage.get("result") or {}
        previz_result["asset_dirty_episodes"] = sorted(affected)
        previz_result["assets_changed_at"] = _now()
        _set_stage(
            state,
            "previz",
            "needs_confirmation",
            previz_result,
        )
    added = sorted(affected - before)
    if added:
        _add_event(
            state,
            "assistant",
            f"{reason}：{len(added)} 集分镜需要重跑，旧 staging 保留。",
            stage="storyboard",
            kind="stage",
            data={
                "status": "assets_changed",
                "episodes": added,
                "total_dirty": len(dirty),
            },
        )
    return dirty


def _clean_asset_result(result: dict) -> dict:
    for key in ("candidates", "user_final"):
        for item in result.get(key) or []:
            if isinstance(item, dict):
                item.pop("preview_url", None)
    return result


def _asset_flat_dir(run_id: str) -> Path:
    return _asset_gen_dir(run_id) / "zizi" / "全部候选"


def _publish_flat_candidate(run_id: str, candidate: dict) -> str:
    source = Path(candidate.get("path") or "")
    if not source.is_file():
        return ""
    entity_type = str(candidate.get("entity_type") or "")
    name = str(candidate.get("name") or "未命名")
    candidate_id = str(candidate.get("candidate_id") or source.stem)
    type_label = STYLE_TYPE_LABELS.get(entity_type, "资产")
    target = (
        _asset_flat_dir(run_id)
        / (
            f"{type_label}_{_safe_asset_part(name)}_"
            f"{_safe_asset_part(candidate_id)}{source.suffix or '.png'}"
        )
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        try:
            os.link(source, target)
        except OSError:
            shutil.copy2(source, target)
    relative = str(target.relative_to(_asset_gen_dir(run_id))).replace("\\", "/")
    candidate["flat_path"] = str(target)
    candidate["flat_rel"] = relative
    return relative


def _ensure_flat_candidates(run_id: str, result: dict) -> int:
    created = 0
    for candidate in result.get("candidates") or []:
        existing = Path(candidate.get("flat_path") or "")
        if existing.is_file():
            continue
        if _publish_flat_candidate(run_id, candidate):
            created += 1
    return created


ASSET_GROUP_LABELS = {
    "character": "人物",
    "location": "场景",
    "item": "道具",
}


def _asset_group_status(result: dict) -> dict:
    counts = result.get("entity_counts") or {}
    candidates: dict[str, set[str]] = {
        "character": set(),
        "location": set(),
        "item": set(),
    }
    for item in result.get("candidates") or []:
        entity_type = str(item.get("entity_type") or "")
        name = str(item.get("name") or "")
        if entity_type in candidates and name:
            candidates[entity_type].add(name)
    finals: dict[str, set[str]] = {
        "character": set(),
        "location": set(),
        "item": set(),
    }
    for item in result.get("user_final") or []:
        entity_type = str(item.get("entity_type") or "")
        name = str(item.get("name") or "")
        if entity_type in finals and name and item.get("matched"):
            finals[entity_type].add(name)
    saved = result.get("asset_groups") or {}
    groups = {}
    for entity_type, label in ASSET_GROUP_LABELS.items():
        total = int(counts.get(entity_type) or 0)
        ready = len(finals[entity_type]) if entity_type == "character" else len(
            candidates[entity_type] | finals[entity_type]
        )
        status = (saved.get(entity_type) or {}).get("status") or "pending"
        if status != "approved" and total and ready >= total:
            status = "ready"
        groups[entity_type] = {
            "label": label,
            "total": total,
            "ready": min(total, ready) if total else ready,
            "remaining": max(0, total - ready) if total else 0,
            "status": status,
            "approved_at": (saved.get(entity_type) or {}).get("approved_at"),
        }
    result["groups"] = groups
    return groups


def _auto_approve_passthrough_groups(result: dict) -> list[str]:
    groups = _asset_group_status(result)
    saved = result.setdefault("asset_groups", {})
    approved = []
    for group in ("location", "item"):
        info = groups.get(group) or {}
        if info.get("status") != "ready":
            continue
        saved[group] = {
            "status": "approved",
            "approved_at": _now(),
            "ready": info.get("ready", 0),
            "total": info.get("total", 0),
            "auto": True,
        }
        approved.append(group)
    if approved:
        _asset_group_status(result)
    return approved


def asset_gen_approve_group(run_id: str, group: str) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    if group not in ASSET_GROUP_LABELS:
        return {"ok": False, "error": "不支持的资产分组"}
    result = _asset_gen_result(state)
    groups = _asset_group_status(result)
    info = groups[group]
    if not info["total"]:
        return {"ok": False, "error": f"资产清单里没有{info['label']}"}
    if info["status"] == "approved":
        return {
            "ok": True,
            "state": state,
            "result": result,
            "groups": groups,
            "already": True,
        }
    if info["ready"] < info["total"]:
        if group == "character":
            return {
                "ok": False,
                "error": (
                    f"还有 {info['remaining']} 个人物未拍板。"
                    "请先在生资产面板逐个人物设为终稿。"
                ),
                "groups": groups,
            }
        return {
            "ok": False,
            "error": (
                f"还有 {info['remaining']} 个{info['label']}没有回图，"
                "等候选图回齐后再通过。"
            ),
            "groups": groups,
        }
    asset_groups = result.setdefault("asset_groups", {})
    asset_groups[group] = {
        "status": "approved",
        "approved_at": _now(),
        "ready": info["ready"],
        "total": info["total"],
    }
    _asset_group_status(result)
    _auto_approve_passthrough_groups(result)
    result["groups"] = _asset_group_status(result)
    _add_event(
        state,
        "assistant",
        f"{info['label']}组已通过：{info['ready']}/{info['total']}。",
        stage="asset_gen",
        kind="stage",
        data={
            "status": _stage(state, "asset_gen").get("status"),
            "group": group,
            "approved": True,
        },
    )
    _save(state)
    return {
        "ok": True,
        "state": state,
        "result": result,
        "groups": result["groups"],
    }


def asset_gen_regenerate_group(
    run_id: str,
    group: str,
    batch_num: int = 1,
) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    if group not in ASSET_GROUP_LABELS:
        return {"ok": False, "error": "不支持的资产分组"}
    if _stage(state, "assets").get("status") != "done":
        return {"ok": False, "error": "先确认资产清单入库"}
    result = _asset_gen_result(state)
    jobs = [item for item in result.get("jobs") or [] if item.get("entity_type") == group]
    queue = [item for item in result.get("queue") or [] if item.get("entity_type") == group]
    if jobs or queue:
        return {
            "ok": False,
            "error": (
                f"{ASSET_GROUP_LABELS[group]}组还有 {len(jobs) + len(queue)} 个任务在运行或排队，"
                "等这一组完成后再重跑。"
            ),
        }
    if not result.get("entity_counts"):
        synced = asset_gen_sync(run_id)
        if not synced.get("ok"):
            return synced
        state = _load(run_id)
        result = _asset_gen_result(state)
    style_info = _apply_inherited_style(run_id, state, result)
    if style_info.get("errors"):
        result["style_errors"] = style_info["errors"]
    entities = zizi.list_entities(group)
    if not entities:
        return {
            "ok": False,
            "error": f"字字动画里没有找到{ASSET_GROUP_LABELS[group]}实体",
            "state": state,
        }

    stamp = time.strftime("%Y%m%d_%H%M%S")
    backup_root = (
        config.WORKSPACE
        / "_备份"
        / "asset_gen"
        / run_id
        / "regenerate"
        / f"{stamp}_{group}"
    )
    backup_root.mkdir(parents=True, exist_ok=True)
    structured = _asset_gen_dir(run_id) / "zizi" / group
    if structured.exists():
        shutil.move(str(structured), str(backup_root / "structured"))
    for candidate in result.get("candidates") or []:
        if candidate.get("entity_type") != group:
            continue
        flat = Path(candidate.get("flat_path") or "")
        if flat.is_file():
            target = backup_root / "flat" / flat.name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(flat), str(target))

    result["candidates"] = [
        item for item in result.get("candidates") or [] if item.get("entity_type") != group
    ]
    result["user_final"] = [
        item for item in result.get("user_final") or [] if item.get("entity_type") != group
    ]
    _mark_storyboard_assets_dirty(state, f"{ASSET_GROUP_LABELS[group]}资产重新生成")
    result["generated"] = [
        key for key in result.get("generated") or [] if not key.startswith(f"{group}:")
    ]
    result.pop("archive", None)
    state.setdefault("manual_stages", {}).pop("asset_gen", None)
    result.setdefault("asset_groups", {}).pop(group, None)
    result["last_generate_at"] = _now()
    _asset_group_status(result)

    entity_queue = result.setdefault("queue", [])
    batch_num = max(1, min(4, int(batch_num)))
    added = 0
    for entity in entities:
        entity_id = (
            entity.get("id")
            or entity.get("entity_id")
            or entity.get(_asset_id_key(group))
        )
        name = entity.get("name")
        if not entity_id or not name:
            continue
        entity_queue.append(
            {
                "entity_type": group,
                "entity_id": str(entity_id),
                "name": name,
                "attempt": 1,
                "force": True,
                "batch_num": batch_num,
                "queued_at": _now(),
            }
        )
        added += 1
    if not added:
        return {"ok": False, "error": f"没有可重跑的{ASSET_GROUP_LABELS[group]}实体"}
    submitted = _fill_asset_slots(state, result)
    running = len(result.get("jobs") or [])
    queued = len(result.get("queue") or [])
    status = "running" if running or queued else "needs_confirmation"
    _set_stage(state, "asset_gen", status, result)
    _add_event(
        state,
        "assistant",
        f"{ASSET_GROUP_LABELS[group]}组已按当前最新提示词重新排队："
        f"新增 {added} 个，当前运行 {running} 个，排队 {queued} 个。",
        stage="asset_gen",
        kind="stage",
        data={
            "status": status,
            "group": group,
            "regenerated": added,
            "backup_dir": str(backup_root),
        },
    )
    _save(state)
    return {
        "ok": bool(running or queued),
        "state": state,
        "result": result,
        "group": group,
        "submitted": len(submitted),
        "running": running,
        "queued": queued,
        "backup_dir": str(backup_root),
    }


def _style_staging_dir(run_id: str) -> Path:
    return _run_dir(run_id) / "staging" / "style"


def _load_style_store() -> dict:
    if not STYLE_STORE.exists():
        return {"version": 1, "last": None, "dramas": {}, "runs": {}}
    try:
        data = json.loads(STYLE_STORE.read_text(encoding="utf-8"))
    except Exception:
        return {"version": 1, "last": None, "dramas": {}, "runs": {}}
    if not isinstance(data, dict):
        return {"version": 1, "last": None, "dramas": {}, "runs": {}}
    data.setdefault("version", 1)
    data.setdefault("last", None)
    data.setdefault("dramas", {})
    data.setdefault("runs", {})
    return data


def _write_style_store(data: dict) -> None:
    STYLE_STORE.parent.mkdir(parents=True, exist_ok=True)
    temp = STYLE_STORE.with_name(
        f".{STYLE_STORE.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
    )
    try:
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, STYLE_STORE)
    finally:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass


def _load_style_library() -> dict:
    if not STYLE_LIBRARY_FILE.exists():
        return {"version": 1, "character_prompts": []}
    try:
        data = json.loads(STYLE_LIBRARY_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"version": 1, "character_prompts": []}
    if not isinstance(data, dict):
        return {"version": 1, "character_prompts": []}
    data.setdefault("version", 1)
    data.setdefault("character_prompts", [])
    return data


def _write_style_library(data: dict) -> None:
    STYLE_LIBRARY_FILE.parent.mkdir(parents=True, exist_ok=True)
    temp = STYLE_LIBRARY_FILE.with_name(
        f".{STYLE_LIBRARY_FILE.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
    )
    try:
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, STYLE_LIBRARY_FILE)
    finally:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass


def _style_image_library_dir() -> Path:
    STYLE_IMAGE_LIBRARY.mkdir(parents=True, exist_ok=True)
    return STYLE_IMAGE_LIBRARY


def _register_style_image(source: Path | str) -> Path | None:
    source = Path(source)
    if not source.is_file():
        return None
    folder = _style_image_library_dir()
    digest = hashlib.sha1(source.read_bytes()).hexdigest()[:10]
    base_name = re.sub(r"^[0-9a-f]{10}_", "", source.name)
    target = folder / f"{digest}_{_safe_asset_part(base_name)}"
    if not target.exists():
        try:
            shutil.copy2(source, target)
        except OSError:
            return None
    return target


def _style_prompt_seed_items() -> list[tuple[str, str, str]]:
    store = _load_style_store()
    out = []
    seen = set()
    presets = []
    if store.get("last"):
        presets.append(store["last"])
    presets.extend((store.get("dramas") or {}).values())
    presets.extend((store.get("runs") or {}).values())
    for preset in presets:
        prompt = (
            _normalize_style_prompts(preset.get("prompts"))
            .get("character", {})
            .get("start_prompt", "")
            .strip()
        )
        if not prompt or prompt in seen:
            continue
        seen.add(prompt)
        drama = str(preset.get("drama") or "当前剧")
        out.append((f"已保存 · {drama}", prompt, "current"))
    return out


def style_prompts() -> dict:
    with _STYLE_LIBRARY_LOCK:
        library = _load_style_library()
        items = library.get("character_prompts") or []
        hashes = {
            hashlib.sha1(str(item.get("prompt") or "").encode("utf-8")).hexdigest()[:12]
            for item in items
        }
        changed = False
        for name, prompt, source in _style_prompt_seed_items():
            digest = hashlib.sha1(prompt.encode("utf-8")).hexdigest()[:12]
            if digest in hashes:
                continue
            items.append(
                {
                    "id": digest,
                    "name": name,
                    "prompt": prompt,
                    "source": source,
                    "created_at": _now(),
                }
            )
            hashes.add(digest)
            changed = True
        if changed:
            library["character_prompts"] = items[-100:]
            _write_style_library(library)
    ordered = sorted(
        items,
        key=lambda item: str(item.get("created_at") or ""),
        reverse=True,
    )
    return {"ok": True, "items": ordered}


def style_prompt_save(name: str, prompt: str) -> dict:
    text = (prompt or "").strip()
    if not text:
        return {"ok": False, "error": "人物提示词为空"}
    digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]
    with _STYLE_LIBRARY_LOCK:
        library = _load_style_library()
        items = library.get("character_prompts") or []
        existing = next(
            (
                item
                for item in items
                if hashlib.sha1(str(item.get("prompt") or "").encode("utf-8")).hexdigest()[:12]
                == digest
            ),
            None,
        )
        if existing:
            return {"ok": True, "item": existing, "existing": True}
        item = {
            "id": digest,
            "name": (name or "").strip() or f"人物提示词 {len(items) + 1}",
            "prompt": text,
            "source": "user",
            "created_at": _now(),
        }
        items.insert(0, item)
        library["character_prompts"] = items[:100]
        _write_style_library(library)
    return {"ok": True, "item": item}


def style_library_images() -> dict:
    store = _load_style_store()
    for preset in list((store.get("dramas") or {}).values()) + list((store.get("runs") or {}).values()):
        for raw in preset.get("images") or []:
            try:
                _register_style_image(raw)
            except Exception:
                pass
    folder = _style_image_library_dir()
    items = []
    for path in sorted(
        folder.glob("*"),
        key=lambda item: item.stat().st_mtime if item.is_file() else 0,
        reverse=True,
    ):
        if not path.is_file() or path.suffix.lower() not in IMAGE_SUFFIXES:
            continue
        name = re.sub(r"^[0-9a-f]{10}_", "", path.stem)
        items.append(
            {
                "name": path.name,
                "label": name,
                "size": path.stat().st_size,
                "mtime": datetime.fromtimestamp(path.stat().st_mtime)
                .astimezone()
                .isoformat(timespec="seconds"),
            }
        )
    return {"ok": True, "items": items}


def style_library_image_path(name: str) -> Path | None:
    if not name or Path(name).name != name:
        return None
    folder = _style_image_library_dir().resolve()
    target = (folder / name).resolve()
    if not target.is_relative_to(folder) or not target.is_file():
        return None
    if target.suffix.lower() not in IMAGE_SUFFIXES:
        return None
    return target


def style_library_use(run_id: str, library_name: str) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    source = style_library_image_path(library_name)
    if not source:
        return {"ok": False, "error": "历史垫图不存在"}
    folder = _style_staging_dir(run_id)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / source.name
    if not target.exists():
        shutil.copy2(source, target)
    return {
        "ok": True,
        "library_name": library_name,
        "image": {
            "name": target.name,
            "size": target.stat().st_size,
            "original": re.sub(r"^[0-9a-f]{10}_", "", source.name),
        },
    }


def _normalize_style_prompts(payload: dict | None) -> dict:
    payload = payload or {}
    out = {}
    for entity_type in STYLE_TYPES:
        item = payload.get(entity_type) or {}
        if not isinstance(item, dict):
            item = {}
        defaults = STYLE_DEFAULT_PROMPTS[entity_type]
        out[entity_type] = {
            "start_prompt": str(
                item.get("start_prompt", defaults["start_prompt"]) or ""
            ).strip()[:6000],
            "end_prompt": str(
                item.get("end_prompt", defaults["end_prompt"]) or ""
            ).strip()[:6000],
        }
    return out


def _style_preset_summary(preset: dict, images: list[dict]) -> dict:
    prompts = _normalize_style_prompts(preset.get("prompts"))
    return {
        "images": images,
        "prompts": prompts,
        "updated_at": preset.get("updated_at"),
        "inherited_from": preset.get("drama"),
        "prompt_count": sum(
            1
            for item in prompts.values()
            if item.get("start_prompt") or item.get("end_prompt")
        ),
    }


def _materialize_style_images(run_id: str, paths: list[str]) -> list[dict]:
    folder = _style_staging_dir(run_id)
    folder.mkdir(parents=True, exist_ok=True)
    out = []
    for raw in paths[:4]:
        source = Path(str(raw or ""))
        if not source.is_file():
            continue
        try:
            digest = hashlib.sha1(source.read_bytes()).hexdigest()[:10]
        except OSError:
            continue
        target = folder / f"{digest}_{_safe_asset_part(source.name)}"
        if not target.exists():
            try:
                shutil.copy2(source, target)
            except OSError:
                continue
        out.append(
            {
                "name": target.name,
                "original": str(source),
                "size": target.stat().st_size,
            }
        )
    return out


def style_state(run_id: str) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    with _STYLE_LOCK:
        store = _load_style_store()
    preset = (store.get("runs") or {}).get(run_id)
    inherited = False
    if not preset:
        preset = (store.get("dramas") or {}).get(state.get("drama"))
    if not preset:
        preset = store.get("last")
        inherited = bool(preset)
    if not preset:
        preset = {
            "drama": None,
            "images": [],
            "prompts": _normalize_style_prompts(None),
        }
    images = _materialize_style_images(run_id, preset.get("images") or [])
    result = (state.get("stages", {}).get("asset_gen", {}).get("result") or {})
    return {
        "ok": True,
        "style": _style_preset_summary(preset, images),
        "inherited": inherited,
        "applied": result.get("style") or None,
    }


def style_file_path(run_id: str, name: str) -> Path | None:
    if not name or Path(name).name != name:
        return None
    folder = _style_staging_dir(run_id).resolve()
    target = (folder / name).resolve()
    if not target.is_relative_to(folder) or not target.is_file():
        return None
    if target.suffix.lower() not in IMAGE_SUFFIXES:
        return None
    return target


def style_upload(run_id: str, filename: str, data: bytes) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    suffix = Path(filename).suffix.lower()
    if suffix not in IMAGE_SUFFIXES:
        return {"ok": False, "error": "风格垫图只支持图片"}
    if not data:
        return {"ok": False, "error": "图片为空"}
    if len(data) > 25 * 1024 * 1024:
        return {"ok": False, "error": "单张垫图不能超过 25MB"}
    folder = _style_staging_dir(run_id)
    folder.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha1(data).hexdigest()[:10]
    target = folder / f"{digest}_{_safe_asset_part(Path(filename).stem)}{suffix}"
    if not target.exists():
        target.write_bytes(data)
    with _STYLE_LIBRARY_LOCK:
        _register_style_image(target)
    return {
        "ok": True,
        "image": {
            "name": target.name,
            "size": target.stat().st_size,
            "original": filename,
        },
    }


def _style_image_paths(run_id: str, names: list[str]) -> list[str]:
    out = []
    for name in (names or [])[:4]:
        path = style_file_path(run_id, str(name))
        if path:
            out.append(str(path))
    return out


def _apply_style_to_project(state: dict, preset: dict) -> dict:
    project_name = state.get("drama")
    project = zizi.ensure_project(project_name)
    if not project.get("ok"):
        return {"ok": False, "error": "打开字字项目失败", "detail": project}
    images = zizi.ensure_style_images(project_name, preset.get("images") or [])
    prompts = _normalize_style_prompts(preset.get("prompts"))
    applied = {}
    errors = []
    for entity_type in STYLE_TYPES:
        item = prompts[entity_type]
        try:
            response = zizi.save_entity_style(
                entity_type,
                start_prompt=item["start_prompt"],
                end_prompt=item["end_prompt"],
                image_paths=images,
            )
            if response.get("success"):
                applied[entity_type] = True
            else:
                errors.append(
                    f"{STYLE_TYPE_LABELS[entity_type]}："
                    f"{response.get('error') or '保存风格失败'}"
                )
        except Exception as exc:
            errors.append(f"{STYLE_TYPE_LABELS[entity_type]}：{exc}")
    return {
        "ok": not errors,
        "images": images,
        "prompts": prompts,
        "errors": errors,
        "applied": applied,
    }


def style_save(
    run_id: str,
    prompts: dict | None,
    images: list[str] | None,
) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    normalized = _normalize_style_prompts(prompts)
    absolute_images = _style_image_paths(run_id, images or [])
    preset = {
        "drama": state.get("drama"),
        "run_id": run_id,
        "images": absolute_images,
        "prompts": normalized,
        "updated_at": _now(),
    }
    applied = _apply_style_to_project(state, preset)
    if not applied.get("ok") and not applied.get("applied"):
        return {
            "ok": False,
            "error": "写入字字风格失败",
            "detail": applied.get("errors") or applied,
        }
    preset["images"] = applied.get("images") or []
    with _STYLE_LIBRARY_LOCK:
        for image_path in preset["images"]:
            try:
                _register_style_image(image_path)
            except Exception:
                pass
    character_prompt = (normalized.get("character") or {}).get("start_prompt", "")
    if character_prompt:
        style_prompt_save(f"本剧 · {state.get('drama') or '未命名'}", character_prompt)
    with _STYLE_LOCK:
        store = _load_style_store()
        store["last"] = preset
        store.setdefault("dramas", {})[state.get("drama") or ""] = preset
        store.setdefault("runs", {})[run_id] = preset
        _write_style_store(store)
    result = _asset_gen_result(state)
    style_summary = {
        "image_count": len(preset["images"]),
        "prompt_count": sum(
            1
            for item in normalized.values()
            if item.get("start_prompt") or item.get("end_prompt")
        ),
        "applied_at": _now(),
    }
    result["style"] = style_summary
    result["style_hash"] = hashlib.sha256(
        json.dumps(
            {"images": preset["images"], "prompts": normalized},
            ensure_ascii=False,
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()[:16]
    result["style_project"] = state.get("drama")
    current = _stage(state, "asset_gen").get("status") or "pending"
    _set_stage(state, "asset_gen", current, result)
    _add_event(
        state,
        "assistant",
        f"风格锚点已保存：垫图 {len(preset['images'])} 张，提示词 {style_summary['prompt_count']} 类。",
        stage="asset_gen",
        kind="stage",
        data={"status": current, **style_summary},
    )
    _save(state)
    return {
        "ok": True,
        "state": state,
        "style": _style_preset_summary(preset, _materialize_style_images(run_id, preset["images"])),
        "errors": applied.get("errors") or [],
    }


def _apply_inherited_style(run_id: str, state: dict, result: dict) -> dict:
    with _STYLE_LOCK:
        store = _load_style_store()
    preset = (store.get("runs") or {}).get(run_id)
    if not preset:
        preset = (store.get("dramas") or {}).get(state.get("drama"))
    if not preset:
        preset = store.get("last")
    if not preset:
        return {"ok": True, "applied": False}
    payload = {
        "images": preset.get("images") or [],
        "prompts": _normalize_style_prompts(preset.get("prompts")),
    }
    digest = hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:16]
    if (
        result.get("style_hash") == digest
        and result.get("style_project") == state.get("drama")
    ):
        return {"ok": True, "applied": False, "inherited": True}
    applied = _apply_style_to_project(state, {**preset, **payload})
    if applied.get("ok") or applied.get("applied"):
        result["style"] = {
            "image_count": len(applied.get("images") or []),
            "prompt_count": sum(
                1
                for item in payload["prompts"].values()
                if item.get("start_prompt") or item.get("end_prompt")
            ),
            "applied_at": _now(),
            "inherited": True,
        }
        result["style_hash"] = digest
        result["style_project"] = state.get("drama")
    return {"ok": applied.get("ok", False), "applied": True, **applied}


def asset_gen_sync(run_id: str) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    if _stage(state, "assets")["status"] != "done":
        return {"ok": False, "error": "先确认资产清单入库"}
    asset_json = Path(state["paths"]["asset_json"])
    if not asset_json.exists():
        return {"ok": False, "error": "资产清单不存在"}
    try:
        project = zizi.ensure_project(state["drama"])
        if not project.get("ok"):
            return {"ok": False, "error": "字字动画项目打开失败", "detail": project}
        synced = zizi.sync_entities(asset_json)
    except Exception as exc:
        return {"ok": False, "error": f"字字动画连接失败：{exc}"}
    entities = synced.get("entities") or {}
    counts = {key: len(entities.get(key) or []) for key in ("character", "location", "item")}
    result = _asset_gen_result(state)
    result.update(
        {
            "zizi_project": state["drama"],
            "entity_counts": counts,
            "synced_at": _now(),
            "zizi_created": synced.get("created", 0),
            "zizi_errors": synced.get("errors", []),
        }
    )
    style_info = _apply_inherited_style(run_id, state, result)
    if style_info.get("errors"):
        result["style_errors"] = style_info["errors"]
    _asset_group_status(result)
    _auto_approve_passthrough_groups(result)
    _clean_asset_result(result)
    _set_stage(
        state,
        "asset_gen",
        "needs_confirmation",
        result,
    )
    _add_event(
        state,
        "assistant",
        f"已同步资产到字字动画：人物 {counts['character']} / 场景 {counts['location']} / 道具 {counts['item']}。",
        stage="asset_gen",
        kind="stage",
        data={"status": "needs_confirmation", **counts},
    )
    _save(state)
    try:
        missing_report = scan_storyboard_missing_assets(run_id, notify=False)
        state = _load(run_id) or state
    except Exception:
        missing_report = {}
    return {
        "ok": True,
        "state": state,
        "result": result,
        "storyboard_missing": missing_report,
    }


def asset_gen_generate(
    run_id: str,
    types: list[str] | None = None,
    limit: int = 12,
    batch_num: int = 1,
    items: list[dict] | None = None,
) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    if _stage(state, "assets")["status"] != "done":
        return {"ok": False, "error": "先确认资产清单入库"}
    health = zizi.probe()
    if not health.get("ok"):
        # 区分「没启动」和「端口被别的程序占了」：以前两者都报「字字未启动」，
        # 用户按提示打开字字也修不好（2026-12-01 被剪映 gateway 占端口那次）。
        return {"ok": False, "error": health.get("error") or "字字动画服务不可用"}
    selected_types = [item for item in (types or ["character", "location", "item"]) if item in {"character", "location", "item"}]
    if not selected_types:
        return {"ok": False, "error": "至少选择一种资产类型"}
    result = _asset_gen_result(state)
    if not result.get("entity_counts"):
        synced = asset_gen_sync(run_id)
        if not synced.get("ok"):
            return synced
        state = _load(run_id)
        result = _asset_gen_result(state)
    style_info = _apply_inherited_style(run_id, state, result)
    if style_info.get("errors"):
        result["style_errors"] = style_info["errors"]
    _clean_asset_result(result)
    result.pop("last_errors", None)
    batch_num = max(1, min(4, int(batch_num)))
    if items:
        queue = result.setdefault("queue", [])
        queued_keys = {
            f"{item.get('entity_type')}:{item.get('name')}"
            for item in queue
            if item.get("entity_type") and item.get("name")
        }
        added = 0
        for item in items:
            entity_type = item.get("entity_type")
            entity_id = item.get("entity_id")
            name = item.get("name")
            if not entity_type or not entity_id or not name:
                continue
            key = f"{entity_type}:{name}"
            if key in queued_keys:
                continue
            queue.append(
                {
                    "entity_type": entity_type,
                    "entity_id": str(entity_id),
                    "name": name,
                    "attempt": 1,
                    "force": True,
                    "batch_num": batch_num,
                    "queued_at": _now(),
                }
            )
            queued_keys.add(key)
            added += 1
        if not added:
            return {"ok": False, "error": "选中的资产已在队列中或不可用"}
        for entity_type in {
            str(item.get("entity_type"))
            for item in items
            if item.get("entity_type") in ASSET_GROUP_LABELS
        }:
            result.setdefault("asset_groups", {}).pop(entity_type, None)
        _asset_group_status(result)
        submitted = _fill_asset_slots(state, result)
        result["last_generate_at"] = _now()
        running = len(result.get("jobs") or [])
        queued = len(result.get("queue") or [])
        status = "running" if running or queued else "needs_confirmation"
        _set_stage(state, "asset_gen", status, result)
        _add_event(
            state,
            "assistant",
            f"已加入手选资产 {added} 个：当前同时跑 {running} 个（上限 {ASSET_CONCURRENCY}），排队 {queued} 个。",
            stage="asset_gen",
            kind="stage",
            data={"status": status, "running": running, "queued": queued},
        )
        _save(state)
        return {
            "ok": bool(running or queued),
            "state": state,
            "result": result,
            "queued": queued,
            "running": running,
            "submitted": len(submitted),
            "errors": result.get("last_errors") or [],
        }
    generated = set(result.get("generated") or [])
    busy_keys = set(generated)
    busy_keys.update(
        f"{item.get('entity_type')}:{item.get('name')}"
        for item in (result.get("queue") or [])
        if item.get("entity_type") and item.get("name")
    )
    busy_keys.update(
        f"{item.get('entity_type')}:{item.get('name')}"
        for item in (result.get("jobs") or [])
        if item.get("entity_type") and item.get("name")
    )
    pools = {}
    for entity_type in selected_types:
        pools[entity_type] = [
            item
            for item in zizi.list_entities(entity_type)
            if f"{entity_type}:{item.get('name')}" not in busy_keys
        ]
    selected = []
    index = 0
    while len(selected) < max(1, int(limit)) and any(pools.values()):
        entity_type = selected_types[index % len(selected_types)]
        index += 1
        if pools.get(entity_type):
            selected.append(pools[entity_type].pop(0))
    if not selected:
        return {"ok": False, "error": "没有待生成的资产实体"}
    queue = result.setdefault("queue", [])
    for item in selected:
        entity_type = item.get("entity_type")
        entity_id = (
            item.get("id")
            or item.get("entity_id")
            or item.get(_asset_id_key(entity_type))
        )
        name = item.get("name")
        if not entity_type or not entity_id or not name:
            continue
        queue.append(
            {
                "entity_type": entity_type,
                "entity_id": str(entity_id),
                "name": name,
                "attempt": 1,
                "batch_num": batch_num,
                "queued_at": _now(),
            }
        )
    submitted = _fill_asset_slots(state, result)
    result["last_generate_at"] = _now()
    running = len(result.get("jobs") or [])
    queued = len(result.get("queue") or [])
    status = "running" if running or queued else "needs_confirmation"
    _set_stage(state, "asset_gen", status, result)
    _add_event(
        state,
        "assistant",
        f"已入队 {len(selected)} 个资产：当前同时跑 {running} 个（上限 {ASSET_CONCURRENCY}），排队 {queued} 个；单条 5 分钟未出图会自动取消并重跑。",
        stage="asset_gen",
        kind="stage",
        data={"status": status, "running": running, "queued": queued},
    )
    _save(state)
    return {
        "ok": bool(running or queued),
        "state": state,
        "result": result,
        "queued": queued,
        "running": running,
        "submitted": len(submitted),
        "errors": result.get("last_errors") or [],
    }


def _push_asset_error(result: dict, message: str) -> None:
    errors = result.setdefault("last_errors", [])
    if message not in errors:
        errors.append(message)
    if len(errors) > 40:
        del errors[:-40]


def _asset_job_age(job: dict, result: dict) -> float:
    raw = job.get("submitted_at") or result.get("last_generate_at") or ""
    if not raw:
        return 0
    try:
        started = datetime.fromisoformat(str(raw))
    except ValueError:
        return 0
    return max(0.0, (datetime.now().astimezone() - started).total_seconds())


def _forget_generated(result: dict, entity_type: str | None, name: str | None) -> None:
    if not name:
        return
    keys = (
        {f"{entity_type}:{name}"}
        if entity_type
        else {f"{item}:{name}" for item in STYLE_TYPES}
    )
    result["generated"] = [
        item for item in (result.get("generated") or []) if item not in keys
    ]


def _cancel_asset_job(item: dict) -> dict:
    group = None
    if item.get("task_group_id") is not None:
        group = {
            "task_group_id": item.get("task_group_id"),
            "category": item.get("task_category") or "image_plugin",
        }
    if not group:
        try:
            group = zizi.find_job_task_group(item)
        except Exception as exc:
            return {"ok": False, "error": f"查找任务组失败：{exc}"}
    if not group:
        return {"ok": False, "error": "未找到对应的字字任务组"}
    try:
        result = zizi.cancel_generate(
            group.get("task_group_id"),
            group.get("category") or "image_plugin",
        )
    except Exception as exc:
        return {"ok": False, "error": f"取消任务失败：{exc}"}
    return {
        "ok": bool(result.get("success")),
        "detail": result,
        "task_group_id": group.get("task_group_id"),
    }


def _resubmit_asset_job(item: dict) -> dict | None:
    entity_type = item.get("entity_type")
    entity_id = item.get("entity_id")
    name = item.get("name")
    if not entity_type or not entity_id or not name:
        return None
    id_key = {
        "character": "character_id",
        "location": "location_id",
        "item": "item_id",
    }.get(entity_type, "entity_id")
    submitted = zizi.submit_images(
        [
            {
                "entity_type": entity_type,
                "name": name,
                id_key: str(entity_id),
            }
        ],
        batch_num=max(1, int(item.get("batch_num") or 1)),
        candidate_mode=True,
    )
    jobs = submitted.get("jobs") or []
    if not jobs:
        return None
    job = {
        **jobs[0],
        "attempt": int(item.get("attempt") or 1) + 1,
        "submitted_at": _now(),
        "retried_from": item.get("job_id"),
    }
    try:
        zizi.map_job_task_groups(
            [job],
            exclude_group_ids={
                item.get("task_group_id"),
                item.get("cancelled_task_group_id"),
            }
            - {None, ""},
        )
    except Exception:
        pass
    return job


def _asset_id_key(entity_type: str) -> str:
    return {
        "character": "character_id",
        "location": "location_id",
        "item": "item_id",
    }.get(entity_type, "entity_id")


def _fill_asset_slots(state: dict, result: dict) -> list[dict]:
    """在主线程空闲时把队列补到最多 5 个并发。"""
    jobs = result.setdefault("jobs", [])
    queue = result.setdefault("queue", [])
    generated = set(result.get("generated") or [])
    submitted = []
    while queue and len(jobs) < ASSET_CONCURRENCY:
        item = queue.pop(0)
        entity_type = item.get("entity_type")
        entity_id = item.get("entity_id")
        name = item.get("name")
        if not entity_type or not entity_id or not name:
            continue
        attempt = max(1, int(item.get("attempt") or 1))
        key = f"{entity_type}:{name}"
        if key in generated and attempt <= 1 and not item.get("force"):
            continue
        entity = {
            "entity_type": entity_type,
            "name": name,
            _asset_id_key(entity_type): str(entity_id),
        }
        try:
            response = zizi.submit_images(
                [entity],
                batch_num=max(1, int(item.get("batch_num") or 1)),
                candidate_mode=True,
            )
        except Exception as exc:
            _push_asset_error(result, f"{name}: 提交生图失败：{exc}")
            continue
        new_jobs = response.get("jobs") or []
        if not new_jobs:
            detail = "；".join(response.get("errors") or [])
            _push_asset_error(
                result,
                f"{name}: 提交生图失败{f'：{detail}' if detail else ''}",
            )
            continue
        job = {
            **new_jobs[0],
            "attempt": attempt,
            "submitted_at": _now(),
            "batch_num": max(1, int(item.get("batch_num") or 1)),
        }
        try:
            zizi.map_job_task_groups([job])
        except Exception:
            pass
        jobs.append(job)
        generated.add(key)
        submitted.append(job)
    result["jobs"] = jobs
    result["queue"] = queue
    result["generated"] = sorted(generated)
    return submitted


def _poll_repair_jobs(run_id: str, state: dict, result: dict) -> tuple[int, int]:
    repair_jobs = result.get("repair_jobs") or []
    if not repair_jobs:
        return 0, 0
    job_ids = [item.get("job_id") for item in repair_jobs if item.get("job_id")]
    try:
        response = zizi.background_jobs(job_ids)
    except Exception as exc:
        _push_asset_error(result, f"读取返修任务失败：{exc}")
        return len(repair_jobs), 0
    remote_jobs = response.get("jobs") or {}
    if isinstance(remote_jobs, list):
        remote_jobs = {item.get("job_id"): item for item in remote_jobs}
    missing = set(response.get("missing") or [])
    candidates = result.get("candidates") or []
    existing_candidates = {item.get("candidate_id") for item in candidates}
    remaining = []
    completed = 0
    for item in repair_jobs:
        job_id = item.get("job_id")
        job = remote_jobs.get(job_id) or {}
        status = (job.get("status") or "").lower()
        if job_id in missing:
            status = "failed"
        if status in ("running", "pending", "queued", ""):
            item["progress"] = job.get("progress")
            item["text"] = job.get("text")
            remaining.append(item)
            continue
        if status in ("failed", "cancelled", "canceled", "error"):
            _push_asset_error(
                result,
                f"{item.get('name')} 返修失败：{job.get('error') or '任务失败或已结束'}",
            )
            continue
        payload = job.get("result") or {}
        image_path = (
            payload.get("image_path")
            if isinstance(payload, dict)
            else None
        ) or job.get("image_path")
        source = Path(str(image_path or ""))
        if not source.is_file():
            _push_asset_error(
                result,
                f"{item.get('name')} 返修完成但没有找到返回图片。",
            )
            continue
        entity_type = (
            payload.get("entity_type")
            if isinstance(payload, dict)
            else None
        ) or item.get("entity_type") or "character"
        name = item.get("name") or (
            payload.get("name") if isinstance(payload, dict) else ""
        ) or f"entity_{item.get('entity_id')}"
        folder = (
            _asset_gen_dir(run_id)
            / "zizi"
            / _safe_asset_part(entity_type)
            / _safe_asset_part(name)
        )
        folder.mkdir(parents=True, exist_ok=True)
        candidate_id = f"repair_{job_id}"
        target = folder / f"{_safe_asset_part(candidate_id)}{source.suffix or '.png'}"
        try:
            shutil.copy2(source, target)
        except OSError as exc:
            _push_asset_error(result, f"{name} 返修图落盘失败：{exc}")
            continue
        if candidate_id not in existing_candidates:
            candidates.append(
                {
                    "candidate_id": candidate_id,
                    "entity_type": entity_type,
                    "entity_id": item.get("entity_id")
                    or (payload.get("entity_id") if isinstance(payload, dict) else None),
                    "name": name,
                    "job_id": job_id,
                    "path": str(target),
                    "source_path": str(source),
                    "rel": str(target.relative_to(_asset_gen_dir(run_id))).replace("\\", "/"),
                    "source": "repair",
                    "instruction": item.get("instruction"),
                }
            )
            existing_candidates.add(candidate_id)
        completed += 1
        _add_event(
            state,
            "assistant",
            f"返修完成：「{name}」的新图已回到候选区。",
            stage="asset_gen",
            kind="stage",
            data={
                "status": "running",
                "repair": job_id,
                "images": [
                    {
                        "rel": str(target.relative_to(_asset_gen_dir(run_id))).replace("\\", "/"),
                        "name": name,
                        "entity_type": entity_type,
                        "source": "repair",
                    }
                ],
            },
        )
    result["repair_jobs"] = remaining
    result["candidates"] = candidates
    _ensure_flat_candidates(run_id, result)
    return len(remaining), completed


def asset_gen_poll(run_id: str) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    result = _asset_gen_result(state)
    _clean_asset_result(result)
    jobs = result.get("jobs") or []
    repair_jobs = result.get("repair_jobs") or []
    queue = result.get("queue") or []
    if not jobs and not repair_jobs and not queue:
        _ensure_flat_candidates(run_id, result)
        _asset_group_status(result)
        _auto_approve_passthrough_groups(result)
        if _stage(state, "asset_gen").get("status") == "running":
            _set_stage(state, "asset_gen", "needs_confirmation", result)
        _save(state)
        return {"ok": True, "state": state, "result": result}
    remaining = list(jobs)
    new_count = 0
    new_images = []
    if jobs:
        job_ids = [item.get("job_id") for item in jobs if item.get("job_id")]
        try:
            response = zizi.image_jobs(job_ids)
        except Exception as exc:
            return {"ok": False, "error": f"读取字字动画任务失败：{exc}", "state": state}
        remote_jobs = response.get("jobs") or {}
        if isinstance(remote_jobs, list):
            remote_jobs = {item.get("job_id"): item for item in remote_jobs}
        missing_jobs = set(response.get("missing") or [])
        remaining = []
        candidates = result.get("candidates") or []
        existing_candidates = {item.get("candidate_id") for item in candidates}
        for item in jobs:
            job_id = item.get("job_id")
            job = remote_jobs.get(job_id) or {}
            status = (job.get("status") or "").lower()
            if job_id in missing_jobs:
                status = "failed"
            if status in ("running", "pending", "queued", ""):
                if _asset_job_age(item, result) > ASSET_JOB_TIMEOUT_SEC:
                    name = item.get("name") or f"entity_{item.get('entity_id')}"
                    attempt = int(item.get("attempt") or 1)
                    cancel_info = _cancel_asset_job(item)
                    if cancel_info.get("task_group_id") is not None:
                        item["cancelled_task_group_id"] = cancel_info.get(
                            "task_group_id"
                        )
                    if (
                        attempt < ASSET_JOB_MAX_ATTEMPTS
                        and cancel_info.get("ok")
                    ):
                        retry = _resubmit_asset_job(item)
                        if retry:
                            remaining.append(retry)
                            result["last_retry"] = {
                                "name": name,
                                "attempt": retry.get("attempt"),
                                "from_job": job_id,
                                "to_job": retry.get("job_id"),
                                "at": _now(),
                            }
                            _add_event(
                                state,
                                "assistant",
                                f"「{name}」5 分钟未出图，已取消旧任务，正在第 {retry.get('attempt')} 次重跑。",
                                stage="asset_gen",
                                kind="stage",
                                data={
                                    "status": "running",
                                    "retry": retry.get("job_id"),
                                },
                            )
                            continue
                        _push_asset_error(
                            result,
                            f"{name}: 5 分钟未出图，旧任务已取消，但重跑提交失败；可手动重试。",
                        )
                        _forget_generated(
                            result,
                            item.get("entity_type") or job.get("entity_type"),
                            name,
                        )
                        continue
                    if attempt < ASSET_JOB_MAX_ATTEMPTS:
                        detail = cancel_info.get("error") or cancel_info.get("detail")
                        _push_asset_error(
                            result,
                            f"{name}: 5 分钟未出图，取消旧任务失败（{detail}），暂未自动重跑。",
                        )
                    else:
                        _push_asset_error(
                            result,
                            f"{name}: 已自动重跑 {ASSET_JOB_MAX_ATTEMPTS - 1} 次仍无图，已停止；可稍后手动重试。",
                        )
                    _forget_generated(
                        result,
                        item.get("entity_type") or job.get("entity_type"),
                        name,
                    )
                    continue
                item["progress"] = job.get("progress")
                item["text"] = job.get("text")
                remaining.append(item)
                continue
            if status in ("error", "failed", "cancelled", "canceled"):
                _push_asset_error(
                    result,
                    f"{item.get('name')}: {job.get('error') or '生图失败'}",
                )
                _forget_generated(
                    result,
                    item.get("entity_type") or job.get("entity_type"),
                    item.get("name"),
                )
                continue
            entity_type = job.get("entity_type") or item.get("entity_type")
            name = item.get("name") or f"entity_{job.get('entity_id')}"
            folder = (
                _asset_gen_dir(run_id)
                / "zizi"
                / _safe_asset_part(entity_type)
                / _safe_asset_part(name)
            )
            folder.mkdir(parents=True, exist_ok=True)
            for candidate in job.get("candidates") or []:
                candidate_id = (
                    candidate.get("candidate_id")
                    or Path(candidate.get("path") or "").stem
                )
                if not candidate_id or candidate_id in existing_candidates:
                    continue
                source = Path(candidate.get("path") or "")
                if not source.exists():
                    continue
                target = folder / f"{_safe_asset_part(candidate_id)}{source.suffix or '.png'}"
                shutil.copy2(source, target)
                candidates.append(
                    {
                        "candidate_id": candidate_id,
                        "entity_type": entity_type,
                        "entity_id": job.get("entity_id") or item.get("entity_id"),
                        "name": name,
                        "job_id": job_id,
                        "path": str(target),
                        "source_path": candidate.get("source_path") or candidate.get("path"),
                        "rel": str(target.relative_to(_asset_gen_dir(run_id))).replace("\\", "/"),
                    }
                )
                new_images.append(
                    {
                        "rel": str(target.relative_to(_asset_gen_dir(run_id))).replace("\\", "/"),
                        "name": name,
                        "entity_type": entity_type,
                        "source": "zizi",
                    }
                )
                existing_candidates.add(candidate_id)
                new_count += 1
        result["jobs"] = remaining
        result["candidates"] = candidates
        _ensure_flat_candidates(run_id, result)
    repair_remaining, repair_done = _poll_repair_jobs(run_id, state, result)
    topped_up = _fill_asset_slots(state, result)
    _clean_asset_result(result)
    running_now = len(result.get("jobs") or [])
    queued_now = len(result.get("queue") or [])
    status = (
        "running"
        if running_now or queued_now or repair_remaining
        else "needs_confirmation"
    )
    _asset_group_status(result)
    _auto_approve_passthrough_groups(result)
    _set_stage(state, "asset_gen", status, result)
    if new_count:
        _add_event(
            state,
            "assistant",
            f"字字动画已返回 {new_count} 张资产候选图。",
            stage="asset_gen",
            kind="stage",
            data={
                "status": status,
                "candidates": len(result.get("candidates") or []),
                "images": new_images[:10],
            },
        )
    if repair_done and not repair_remaining:
        _add_event(
            state,
            "assistant",
            f"本轮返修完成 {repair_done} 张，已放回候选区等待挑选。",
            stage="asset_gen",
            kind="stage",
            data={"status": status},
        )
    if topped_up:
        _add_event(
            state,
            "assistant",
            f"已补位提交 {len(topped_up)} 个资产，当前同时运行 {running_now} 个（上限 {ASSET_CONCURRENCY}），排队 {queued_now} 个。",
            stage="asset_gen",
            kind="stage",
            data={"status": status, "running": running_now, "queued": queued_now},
        )
    _save(state)
    return {"ok": True, "state": state, "result": result}


def asset_gen_import(run_id: str, filename: str, data: bytes) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    suffix = Path(filename).suffix.lower()
    if suffix not in IMAGE_SUFFIXES:
        return {"ok": False, "error": "只支持图片文件"}
    asset_json = Path(state["paths"]["asset_json"])
    if not asset_json.exists():
        return {"ok": False, "error": "资产清单不存在"}
    mapping = _asset_name_map(asset_json)
    stem = Path(filename).stem
    entity_type = mapping.get(stem)
    name = stem
    if not entity_type:
        entity_type = "_unmatched"
    folder = _asset_gen_dir(run_id) / "final" / _safe_asset_part(entity_type)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{_safe_asset_part(name)}{suffix}"
    if target.exists():
        backup = config.WORKSPACE / "_备份" / "asset_gen" / run_id / "final" / entity_type
        backup.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        shutil.copy2(target, backup / f"{stamp}_{target.name}")
    target.write_bytes(data)
    result = _asset_gen_result(state)
    finals = [
        item
        for item in (result.get("user_final") or [])
        if not (item.get("entity_type") == entity_type and item.get("name") == name)
    ]
    finals.append(
        {
            "entity_type": entity_type,
            "name": name,
            "path": str(target),
            "rel": str(target.relative_to(_asset_gen_dir(run_id))).replace("\\", "/"),
            "matched": entity_type != "_unmatched",
        }
    )
    result["user_final"] = finals
    _mark_storyboard_assets_dirty(state, "导入资产终稿")
    result.setdefault("asset_groups", {}).pop(entity_type, None)
    _asset_group_status(result)
    _auto_approve_passthrough_groups(result)
    _set_stage(state, "asset_gen", "needs_confirmation", result)
    _add_event(
        state,
        "assistant",
        f"已导入你的资产终稿：{filename}" + ("（未匹配到资产名）" if entity_type == "_unmatched" else ""),
        stage="asset_gen",
        kind="stage",
        data={"status": "needs_confirmation"},
    )
    _save(state)
    try:
        missing_report = scan_storyboard_missing_assets(run_id, notify=False)
        state = _load(run_id) or state
    except Exception:
        missing_report = {}
    return {
        "ok": True,
        "state": state,
        "result": result,
        "storyboard_missing": missing_report,
    }


def asset_gen_pick(run_id: str, relative: str) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    result = _asset_gen_result(state)
    candidate = next(
        (item for item in (result.get("candidates") or []) if item.get("rel") == relative),
        None,
    )
    if not candidate:
        return {"ok": False, "error": "候选图不存在"}
    source = Path(candidate.get("path") or "")
    if not source.exists():
        return {"ok": False, "error": "候选图文件已不存在"}
    folder = _asset_gen_dir(run_id) / "final" / _safe_asset_part(candidate["entity_type"])
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{_safe_asset_part(candidate['name'])}{source.suffix or '.png'}"
    shutil.copy2(source, target)
    finals = [
        item
        for item in (result.get("user_final") or [])
        if not (item.get("entity_type") == candidate["entity_type"] and item.get("name") == candidate["name"])
    ]
    finals.append(
        {
            "entity_type": candidate["entity_type"],
            "name": candidate["name"],
            "path": str(target),
            "rel": str(target.relative_to(_asset_gen_dir(run_id))).replace("\\", "/"),
            "matched": True,
            "source": "zizi",
        }
    )
    result["user_final"] = finals
    _mark_storyboard_assets_dirty(state, "资产终稿重新拍板")
    _set_stage(state, "asset_gen", "needs_confirmation", result)
    _add_event(
        state,
        "assistant",
        f"已把字字动画候选设为终稿：{candidate['name']}",
        stage="asset_gen",
        kind="stage",
        data={"status": "needs_confirmation"},
    )
    _save(state)
    try:
        missing_report = scan_storyboard_missing_assets(run_id, notify=False)
        state = _load(run_id) or state
    except Exception:
        missing_report = {}
    return {
        "ok": True,
        "state": state,
        "result": result,
        "storyboard_missing": missing_report,
    }


def asset_gen_pick_many(run_id: str, paths: list[str]) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    requested = []
    for value in paths or []:
        relative = str(value or "").strip()
        if relative and relative not in requested:
            requested.append(relative)
    if not requested:
        return {"ok": False, "error": "没有选择要定稿的候选图"}
    result = _asset_gen_result(state)
    candidates = {
        str(item.get("rel") or ""): item
        for item in (result.get("candidates") or [])
        if item.get("rel")
    }
    finals = {
        f"{item.get('entity_type')}:{item.get('name')}": item
        for item in (result.get("user_final") or [])
        if item.get("matched")
    }
    selected = 0
    skipped = []
    for relative in requested:
        candidate = candidates.get(relative)
        if not candidate:
            skipped.append(f"{relative}：候选图不存在")
            continue
        source = Path(str(candidate.get("path") or ""))
        if not source.is_file():
            skipped.append(f"{candidate.get('name') or relative}：候选图文件已不存在")
            continue
        entity_type = str(candidate.get("entity_type") or "")
        name = str(candidate.get("name") or "")
        if entity_type not in ASSET_GROUP_LABELS or not name:
            skipped.append(f"{relative}：资产信息不完整")
            continue
        folder = _asset_gen_dir(run_id) / "final" / _safe_asset_part(entity_type)
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{_safe_asset_part(name)}{source.suffix or '.png'}"
        if target.exists():
            backup = (
                config.WORKSPACE
                / "_备份"
                / "asset_gen"
                / run_id
                / "final"
                / entity_type
            )
            backup.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%d_%H%M%S")
            shutil.copy2(target, backup / f"{stamp}_{target.name}")
        shutil.copy2(source, target)
        finals[f"{entity_type}:{name}"] = {
            "entity_type": entity_type,
            "name": name,
            "path": str(target),
            "rel": str(target.relative_to(_asset_gen_dir(run_id))).replace("\\", "/"),
            "matched": True,
            "source": "batch_pick",
            "candidate_rel": relative,
        }
        selected += 1
    if not selected:
        return {
            "ok": False,
            "error": skipped[0] if skipped else "没有可定稿的候选图",
            "skipped": skipped,
            "state": state,
        }
    result["user_final"] = list(finals.values())
    _mark_storyboard_assets_dirty(state, "批量重新拍板资产终稿")
    _asset_group_status(result)
    _auto_approve_passthrough_groups(result)
    _set_stage(state, "asset_gen", "needs_confirmation", result)
    _add_event(
        state,
        "assistant",
        f"已批量定稿 {selected} 张候选图"
        + (f"，{len(skipped)} 张未处理。" if skipped else "。"),
        stage="asset_gen",
        kind="stage",
        data={"status": "needs_confirmation", "selected": selected, "skipped": skipped[:20]},
    )
    _save(state)
    try:
        missing_report = scan_storyboard_missing_assets(run_id, notify=False)
        state = _load(run_id) or state
    except Exception:
        missing_report = {}
    return {
        "ok": True,
        "state": state,
        "result": result,
        "selected": selected,
        "skipped": skipped,
        "storyboard_missing": missing_report,
    }


def _asset_archive_root(state: dict) -> Path:
    return Path(state["paths"]["asset_manifest_dir"]) / "历史归档"


def _asset_manifest_row_maps(state: dict) -> dict[str, dict[str, dict]]:
    asset_json = Path(str((state.get("paths") or {}).get("asset_json") or ""))
    maps = {"character": {}, "location": {}, "item": {}}
    if not asset_json.is_file():
        return maps
    try:
        manifest = json.loads(asset_json.read_text(encoding="utf-8-sig"))
    except Exception:
        return maps
    for section, entity_type, field in (
        ("人物设定", "character", "角色名称"),
        ("场景设定", "location", "场景名称"),
        ("道具设定", "item", "道具名称"),
    ):
        for row in manifest.get(section) or []:
            name = str((row or {}).get(field) or "").strip()
            if name:
                maps[entity_type][name] = copy.deepcopy(row)
    return maps


def _write_asset_archive_index(state: dict, entry: dict) -> None:
    root = _asset_archive_root(state)
    root.mkdir(parents=True, exist_ok=True)
    path = root / "归档索引.json"
    data = {"updated_at": _now(), "archives": []}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            pass
    archives = [
        item
        for item in (data.get("archives") or [])
        if item.get("archive_id") != entry.get("archive_id")
    ]
    archives.insert(0, entry)
    data["updated_at"] = _now()
    data["archives"] = archives
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def asset_gen_archive_library(run_id: str) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    root = _asset_archive_root(state)
    items = []
    archives = []
    if not root.is_dir():
        legacy = _bootstrap_legacy_asset_archive(run_id, state)
        if legacy.get("ok") and legacy.get("count"):
            root = _asset_archive_root(state)
        else:
            return {
                "ok": True,
                "root": str(root),
                "archives": [],
                "items": [],
                "empty_reason": legacy.get("error") or "还没有生成过历史版本",
            }
    for manifest_path in sorted(
        root.glob("*/资产归档.json"),
        key=lambda path: path.parent.name,
        reverse=True,
    ):
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
        archive_id = str(data.get("archive_id") or manifest_path.parent.name)
        rows = []
        for row in data.get("items") or []:
            relative = str(row.get("archive_rel") or row.get("rel") or "").replace("\\", "/")
            image_path = (manifest_path.parent / relative).resolve()
            if not relative or not image_path.is_file() or not image_path.is_relative_to(manifest_path.parent.resolve()):
                continue
            item = {
                "archive_id": archive_id,
                "archived_at": data.get("archived_at") or row.get("archived_at") or "",
                "entity_type": row.get("entity_type") or "",
                "name": row.get("name") or "",
                "archive_rel": relative,
                "sha256": row.get("sha256") or "",
                "bytes": int(row.get("bytes") or image_path.stat().st_size),
                "manifest_row": row.get("manifest_row") or {},
            }
            rows.append(item)
            items.append(item)
        archives.append(
            {
                "archive_id": archive_id,
                "archived_at": data.get("archived_at") or "",
                "count": len(rows),
                "note": data.get("note") or "",
            }
        )
    return {
        "ok": True,
        "root": str(root),
        "archives": archives,
        "items": items,
    }


def _bootstrap_legacy_asset_archive(run_id: str, state: dict) -> dict:
    legacy_root = config.WORKSPACE / "_备份" / "asset_gen" / run_id / "archive"
    if not legacy_root.is_dir():
        return {"ok": True, "count": 0, "error": "还没有生成过历史版本"}
    sources = []
    for entity_type in STYLE_TYPES:
        folder = legacy_root / entity_type
        if not folder.is_dir():
            continue
        for path in sorted(folder.iterdir()):
            if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES:
                sources.append((entity_type, path))
    if not sources:
        return {"ok": True, "count": 0, "error": "旧备份目录里没有历史图片"}
    archive_id = "legacy_" + datetime.fromtimestamp(
        max(path.stat().st_mtime for _, path in sources)
    ).strftime("%Y%m%d_%H%M%S")
    snapshot = _asset_archive_root(state) / archive_id
    manifest_rows = _asset_manifest_row_maps(state)
    records = []
    for entity_type, source in sources:
        name = source.stem
        target = snapshot / entity_type / source.name
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            shutil.copy2(source, target)
        records.append(
            {
                "entity_type": entity_type,
                "name": name,
                "file": str(source),
                "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
                "bytes": target.stat().st_size,
                "archived_at": datetime.fromtimestamp(source.stat().st_mtime)
                .astimezone()
                .isoformat(timespec="seconds"),
                "archive_rel": str(target.relative_to(snapshot)).replace("\\", "/"),
                "manifest_row": manifest_rows.get(entity_type, {}).get(name) or {},
            }
        )
    manifest_path = snapshot / "资产归档.json"
    manifest_path.write_text(
        json.dumps(
            {
                "archive_id": archive_id,
                "archived_at": datetime.fromtimestamp(
                    max(path.stat().st_mtime for _, path in sources)
                ).astimezone().isoformat(timespec="seconds"),
                "note": "从旧版资产备份自动迁移，可选择加回候选区",
                "items": records,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    _write_asset_archive_index(
        state,
        {
            "archive_id": archive_id,
            "archived_at": _now(),
            "count": len(records),
            "manifest": str(manifest_path),
            "source": "legacy_backup",
        },
    )
    return {"ok": True, "count": len(records), "archive_id": archive_id}


def asset_gen_archive_image_path(
    run_id: str,
    archive_id: str,
    relative: str,
) -> Path | None:
    state = _load(run_id)
    if not state:
        return None
    root = _asset_archive_root(state).resolve()
    archive = (root / Path(archive_id).name).resolve()
    target = (archive / relative).resolve()
    if not archive.is_relative_to(root) or not target.is_relative_to(archive):
        return None
    if not target.is_file() or target.suffix.lower() not in IMAGE_SUFFIXES:
        return None
    return target


def asset_gen_restore_archive(
    run_id: str,
    selected: list[dict],
    mode: str = "candidate",
) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    mode = "final" if mode == "final" else "candidate"
    requested = {
        (
            str(item.get("archive_id") or ""),
            str(item.get("entity_type") or ""),
            str(item.get("name") or ""),
            str(item.get("archive_rel") or ""),
        )
        for item in selected or []
        if item.get("archive_id") and item.get("name") and item.get("archive_rel")
    }
    if not requested:
        return {"ok": False, "error": "先选择要加回来的历史资产"}
    library = asset_gen_archive_library(run_id)
    available = {
        (
            str(item.get("archive_id") or ""),
            str(item.get("entity_type") or ""),
            str(item.get("name") or ""),
            str(item.get("archive_rel") or ""),
        ): item
        for item in library.get("items") or []
    }
    chosen = [available[key] for key in requested if key in available]
    if not chosen:
        return {"ok": False, "error": "选择的归档资产已不存在"}

    asset_json = Path(state["paths"]["asset_json"])
    try:
        manifest = json.loads(asset_json.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        return {"ok": False, "error": f"资产清单读取失败：{exc}"}
    section_meta = {
        "character": ("人物设定", "角色名称"),
        "location": ("场景设定", "场景名称"),
        "item": ("道具设定", "道具名称"),
    }
    existing = {
        entity_type: {
            str((row or {}).get(field) or "").strip()
            for row in (manifest.get(section) or [])
            if str((row or {}).get(field) or "").strip()
        }
        for entity_type, (section, field) in section_meta.items()
    }
    restored_rows = []
    for item in chosen:
        entity_type = str(item.get("entity_type") or "")
        name = str(item.get("name") or "")
        meta = section_meta.get(entity_type)
        row = item.get("manifest_row") or {}
        if not meta or name in existing.get(entity_type, set()) or not row:
            continue
        section, field = meta
        restored_row = copy.deepcopy(row)
        restored_row[field] = name
        restored_row["从历史归档恢复"] = item.get("archive_id")
        manifest.setdefault(section, []).append(restored_row)
        existing[entity_type].add(name)
        restored_rows.append({"entity_type": entity_type, "name": name})
    if restored_rows:
        written = _safe_write(
            str(asset_json),
            json.dumps(manifest, ensure_ascii=False, indent=2),
            run_id,
        )
        if not written.get("ok"):
            return {
                "ok": False,
                "error": written.get("stdout") or written.get("stderr") or "资产清单恢复失败",
            }

    result = _asset_gen_result(state)
    candidates = result.setdefault("candidates", [])
    candidate_ids = {str(item.get("candidate_id") or "") for item in candidates}
    finals = {
        f"{item.get('entity_type')}:{item.get('name')}": item
        for item in (result.get("user_final") or [])
        if item.get("matched")
    }
    restored = []
    for item in chosen:
        archive_id = str(item.get("archive_id") or "")
        entity_type = str(item.get("entity_type") or "")
        name = str(item.get("name") or "")
        relative = str(item.get("archive_rel") or "")
        source = asset_gen_archive_image_path(run_id, archive_id, relative)
        if not source or entity_type not in ASSET_GROUP_LABELS or not name:
            continue
        digest = str(item.get("sha256") or hashlib.sha256(source.read_bytes()).hexdigest())
        candidate_id = f"archive_{archive_id}_{digest[:12]}"
        folder = (
            _asset_gen_dir(run_id)
            / "zizi"
            / _safe_asset_part(entity_type)
            / _safe_asset_part(name)
        )
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{_safe_asset_part(candidate_id)}{source.suffix or '.png'}"
        if not target.exists():
            shutil.copy2(source, target)
        rel = str(target.relative_to(_asset_gen_dir(run_id))).replace("\\", "/")
        if candidate_id not in candidate_ids:
            candidates.append(
                {
                    "candidate_id": candidate_id,
                    "entity_type": entity_type,
                    "name": name,
                    "path": str(target),
                    "source_path": str(source),
                    "rel": rel,
                    "source": "archive",
                    "archive_id": archive_id,
                }
            )
            candidate_ids.add(candidate_id)
        if mode == "final":
            final_dir = _asset_gen_dir(run_id) / "final" / _safe_asset_part(entity_type)
            final_dir.mkdir(parents=True, exist_ok=True)
            final_path = final_dir / f"{_safe_asset_part(name)}{source.suffix or '.png'}"
            if final_path.exists():
                backup = config.WORKSPACE / "_备份" / "asset_gen" / run_id / "final" / entity_type
                backup.mkdir(parents=True, exist_ok=True)
                shutil.copy2(final_path, backup / f"{time.strftime('%Y%m%d_%H%M%S')}_{final_path.name}")
            shutil.copy2(source, final_path)
            finals[f"{entity_type}:{name}"] = {
                "entity_type": entity_type,
                "name": name,
                "path": str(final_path),
                "rel": str(final_path.relative_to(_asset_gen_dir(run_id))).replace("\\", "/"),
                "matched": True,
                "source": "archive_restore",
                "candidate_rel": rel,
                "archive_id": archive_id,
            }
        restored.append({"entity_type": entity_type, "name": name, "archive_id": archive_id})
    if not restored:
        return {"ok": False, "error": "没有可恢复的归档图片"}
    result["candidates"] = candidates
    if mode == "final":
        result["user_final"] = list(finals.values())
        _mark_storyboard_assets_dirty(state, "历史资产恢复为终稿")
    _ensure_flat_candidates(run_id, result)
    _asset_group_status(result)
    _set_stage(state, "asset_gen", "needs_confirmation", result)
    _add_event(
        state,
        "assistant",
        f"已从历史归档加回 {len(restored)} 个资产"
        + ("并恢复为终稿。" if mode == "final" else "到候选区，可与新版继续对比生图。"),
        stage="asset_gen",
        kind="stage",
        data={"status": "needs_confirmation", "restored": len(restored), "mode": mode},
    )
    _save(state)
    sync_result = {}
    if restored_rows:
        try:
            sync_result = asset_gen_sync(run_id)
            state = _load(run_id) or state
        except Exception as exc:
            sync_result = {"ok": False, "error": str(exc)}
    return {
        "ok": True,
        "state": state,
        "restored": restored,
        "restored_rows": restored_rows,
        "mode": mode,
        "sync": sync_result,
    }


def asset_gen_archive(run_id: str) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    result = _asset_gen_result(state)
    finals = [item for item in (result.get("user_final") or []) if item.get("matched") and Path(item.get("path") or "").exists()]
    if not finals:
        return {"ok": False, "error": "先导入并匹配你的最终资产图"}
    base = Path(state["paths"]["asset_manifest_dir"]) / "images"
    backup_root = config.WORKSPACE / "_备份" / "asset_gen" / run_id / "archive"
    records = []
    manifest_rows = _asset_manifest_row_maps(state)
    archive_id = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    snapshot = _asset_archive_root(state) / archive_id
    for item in finals:
        entity_type = item["entity_type"]
        name = item["name"]
        source = Path(item["path"])
        target = base / entity_type / f"{_safe_asset_part(name)}{source.suffix or '.png'}"
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            backup = backup_root / entity_type / target.name
            backup.parent.mkdir(parents=True, exist_ok=True)
            if not backup.exists():
                shutil.copy2(target, backup)
        shutil.copy2(source, target)
        snapshot_target = snapshot / entity_type / f"{_safe_asset_part(name)}{source.suffix or '.png'}"
        snapshot_target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, snapshot_target)
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        records.append(
            {
                "entity_type": entity_type,
                "name": name,
                "file": str(target),
                "rel": str(target.relative_to(base)).replace("\\", "/"),
                "sha256": digest,
                "bytes": target.stat().st_size,
                "archived_at": _now(),
                "archive_rel": str(snapshot_target.relative_to(snapshot)).replace("\\", "/"),
                "manifest_row": manifest_rows.get(entity_type, {}).get(name) or {},
            }
        )
    snapshot_manifest = snapshot / "资产归档.json"
    snapshot_manifest.write_text(
        json.dumps(
            {
                "archive_id": archive_id,
                "archived_at": _now(),
                "note": "资产终稿版本归档，可从资产库历史归档中选择恢复",
                "items": records,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    _write_asset_archive_index(
        state,
        {
            "archive_id": archive_id,
            "archived_at": _now(),
            "count": len(records),
            "manifest": str(snapshot_manifest),
        },
    )
    manifest = base / "资产图归档.json"
    manifest.write_text(json.dumps({"archived_at": _now(), "items": records}, ensure_ascii=False, indent=2), encoding="utf-8")
    csv_path = base / "资产图归档.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["类型", "资产名", "文件", "SHA256", "字节", "归档时间"])
        for item in records:
            writer.writerow([item["entity_type"], item["name"], item["rel"], item["sha256"], item["bytes"], item["archived_at"]])
    result["archive"] = {
        "dir": str(base),
        "manifest": str(manifest),
        "count": len(records),
        "archive_id": archive_id,
        "snapshot": str(snapshot),
        "snapshot_manifest": str(snapshot_manifest),
    }
    _mark_storyboard_assets_dirty(state, "资产终稿归档更新")
    _asset_group_status(result)
    _auto_approve_passthrough_groups(result)
    _set_stage(state, "asset_gen", "done", result)
    manual = state.setdefault("manual_stages", {})
    manual["asset_gen"] = {
        "status": "done",
        "note": "资产终稿已归档",
        "updated_at": _now(),
    }
    _add_event(
        state,
        "assistant",
        f"资产终稿已归档：{len(records)} 张，清单 {manifest.name}。",
        stage="asset_gen",
        kind="stage",
        data={"status": "done", "archived": len(records)},
    )
    _save(state)
    try:
        report = scan_storyboard_missing_assets(run_id, notify=False)
        state = _load(run_id) or state
    except Exception:
        report = {}
    return {
        "ok": True,
        "state": state,
        "result": result,
        "storyboard_missing": report,
    }


def asset_gen_confirm(run_id: str, force: bool = False) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    result = _asset_gen_result(state)
    if _stage(state, "asset_gen").get("status") == "done":
        return {"ok": True, "state": state, "result": result, "already": True}
    candidates = [
        item
        for item in (result.get("candidates") or [])
        if Path(item.get("path") or "").is_file()
    ]
    finals = [
        item
        for item in (result.get("user_final") or [])
        if item.get("matched") and Path(item.get("path") or "").is_file()
    ]
    if not candidates and not finals:
        return {"ok": False, "error": "还没有可确认的资产图"}
    existing = {
        f"{item.get('entity_type')}:{item.get('name')}" for item in finals
    }
    best = {}
    for candidate in candidates:
        key = f"{candidate.get('entity_type')}:{candidate.get('name')}"
        if key not in best or candidate.get("source") == "repair":
            best[key] = candidate
    counts = result.get("entity_counts") or {}
    total = sum(int(value or 0) for value in counts.values())
    projected_ready = len(existing | set(best))
    if total and projected_ready < total and not force:
        return {
            "ok": False,
            "requires_force": True,
            "ready": projected_ready,
            "total": total,
            "auto_selected": 0,
            "error": f"当前只覆盖 {projected_ready}/{total} 个资产，是否仍确认当前结果并进入下一工序？",
        }
    auto_selected = 0
    for key, candidate in best.items():
        if key in existing:
            continue
        entity_type = candidate.get("entity_type")
        name = candidate.get("name")
        source = Path(candidate.get("path") or "")
        if not entity_type or not name or not source.is_file():
            continue
        folder = _asset_gen_dir(run_id) / "final" / _safe_asset_part(entity_type)
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{_safe_asset_part(name)}{source.suffix or '.png'}"
        if target.exists():
            backup = (
                config.WORKSPACE
                / "_备份"
                / "asset_gen"
                / run_id
                / "final"
                / entity_type
            )
            backup.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%d_%H%M%S")
            shutil.copy2(target, backup / f"{stamp}_{target.name}")
        shutil.copy2(source, target)
        finals.append(
            {
                "entity_type": entity_type,
                "name": name,
                "path": str(target),
                "rel": str(target.relative_to(_asset_gen_dir(run_id))).replace("\\", "/"),
                "matched": True,
                "source": "auto",
                "candidate_rel": candidate.get("rel"),
            }
        )
        existing.add(key)
        auto_selected += 1
    ready = len(existing)
    result["user_final"] = finals
    _mark_storyboard_assets_dirty(state, "资产一键确认更新")
    result["confirm"] = {
        "auto_selected": auto_selected,
        "ready": ready,
        "total": total,
        "confirmed_at": _now(),
    }
    _asset_group_status(result)
    _auto_approve_passthrough_groups(result)
    _set_stage(state, "asset_gen", "needs_confirmation", result)
    _add_event(
        state,
        "assistant",
        f"一键确认：自动选中 {auto_selected} 张当前候选，已准备归档 {len(finals)} 张资产图。",
        stage="asset_gen",
        kind="stage",
        data={
            "status": "needs_confirmation",
            "auto_selected": auto_selected,
            "ready": ready,
            "total": total,
        },
    )
    _save(state)
    archived = asset_gen_archive(run_id)
    if archived.get("ok"):
        archived["auto_selected"] = auto_selected
        archived["ready"] = ready
        archived["total"] = total
    return archived


def asset_gen_sync_finals(run_id: str, items: list[dict] | None = None) -> dict:
    """把候选图同步到工作台本地终稿区；字字动画只负责生图，不写回主图。"""
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    result = _asset_gen_result(state)
    finals = [
        item
        for item in (result.get("user_final") or [])
        if item.get("matched")
    ]
    finals_by_key = {
        f"{item.get('entity_type')}:{item.get('name')}": item for item in finals
    }
    all_candidates = [
        item
        for item in (result.get("candidates") or [])
        if Path(item.get("path") or "").is_file()
    ]
    selected_items = [
        item
        for item in (items or [])
        if item.get("entity_type") and (item.get("name") or item.get("entity_id"))
    ]
    selected_ids = {
        (str(item.get("entity_type")), str(item.get("entity_id")))
        for item in selected_items
        if item.get("entity_id")
    }
    selected_names = {
        (str(item.get("entity_type")), str(item.get("name")))
        for item in selected_items
        if item.get("name")
    }

    def _is_selected(candidate: dict) -> bool:
        if not selected_items:
            return True
        entity_type = str(candidate.get("entity_type") or "")
        if candidate.get("entity_id") is not None and (
            entity_type,
            str(candidate.get("entity_id")),
        ) in selected_ids:
            return True
        return (entity_type, str(candidate.get("name") or "")) in selected_names

    best = {}
    for candidate in all_candidates:
        if not _is_selected(candidate):
            continue
        key = f"{candidate.get('entity_type')}:{candidate.get('name')}"
        previous = best.get(key)
        if previous is None or candidate.get("source") == "repair":
            best[key] = candidate

    if selected_items:
        targets = []
        seen = set()
        for item in selected_items:
            entity_type = str(item.get("entity_type"))
            name = str(item.get("name") or "")
            entity_id = str(item.get("entity_id") or "")
            key = f"{entity_type}:{name}" if name else f"{entity_type}:{entity_id}"
            if key in seen:
                continue
            seen.add(key)
            candidate = best.get(key)
            if candidate is None:
                candidate = next(
                    (
                        row
                        for row in all_candidates
                        if str(row.get("entity_type")) == entity_type
                        and (
                            (
                                entity_id
                                and str(row.get("entity_id") or "") == entity_id
                            )
                            or (name and str(row.get("name") or "") == name)
                        )
                    ),
                    None,
                )
            targets.append((key, entity_type, name, entity_id, candidate))
    else:
        targets = [
            (
                key,
                str(best[key].get("entity_type")),
                str(best[key].get("name")),
                str(best[key].get("entity_id") or ""),
                best[key],
            )
            for key in sorted(best)
        ]

    if not targets:
        return {"ok": False, "error": "没有可同步的候选图"}

    synced = 0
    kept = 0
    errors = []
    for key, entity_type, name, entity_id, candidate in targets:
        existing_final = finals_by_key.get(key)
        if not name and existing_final:
            name = str(existing_final.get("name") or "")
        if not name:
            errors.append(f"{entity_id or key}：资产名称缺失")
            continue
        existing_path = Path(str(existing_final.get("path") or "")) if existing_final else None
        if existing_path and existing_path.is_file():
            is_repair = bool(candidate) and candidate.get("source") == "repair"
            already_same = bool(candidate) and str(
                existing_final.get("candidate_rel") or ""
            ) == str(candidate.get("rel") or "")
            if already_same or not is_repair:
                kept += 1
                continue
        if candidate:
            source = Path(str(candidate.get("path") or ""))
            if not source.is_file():
                fallback = Path(str(candidate.get("source_path") or ""))
                source = fallback if fallback.is_file() else None
            if not source:
                errors.append(f"{name}：候选图文件已不存在")
                continue
        elif existing_final:
            errors.append(f"{name}：终稿文件已不存在")
            continue
        else:
            errors.append(f"{name}：还没有候选图或终稿")
            continue
        try:
            folder = _asset_gen_dir(run_id) / "final" / _safe_asset_part(entity_type)
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / f"{_safe_asset_part(name)}{source.suffix or '.png'}"
            if target.exists():
                backup = (
                    config.WORKSPACE
                    / "_备份"
                    / "asset_gen"
                    / run_id
                    / "final"
                    / entity_type
                )
                backup.mkdir(parents=True, exist_ok=True)
                stamp = time.strftime("%Y%m%d_%H%M%S")
                shutil.copy2(target, backup / f"{stamp}_{target.name}")
            if target.resolve() != source.resolve():
                shutil.copy2(source, target)
        except Exception as exc:
            errors.append(f"{name}：{exc}")
            continue
        finals_by_key[key] = {
            "entity_type": entity_type,
            "name": name,
            "entity_id": entity_id,
            "path": str(target),
            "rel": str(target.relative_to(_asset_gen_dir(run_id))).replace("\\", "/"),
            "matched": True,
            "source": "sync",
            "candidate_rel": candidate.get("rel") if candidate else "",
        }
        synced += 1
    result["user_final"] = list(finals_by_key.values())
    _mark_storyboard_assets_dirty(state, "同步资产终稿")
    result["final_sync"] = {
        "synced": synced,
        "kept": kept,
        "errors": errors,
        "synced_at": _now(),
        "mode": "workspace_only",
    }
    current = _stage(state, "asset_gen").get("status") or "needs_confirmation"
    _set_stage(state, "asset_gen", current, result)
    _add_event(
        state,
        "assistant",
        f"一键同步终稿（仅工作台）：新同步 {synced} 个，保留已有 {kept} 个。"
        "字字动画只负责生图，未修改主图。"
        + (f" {len(errors)} 个未同步。" if errors else ""),
        stage="asset_gen",
        kind="stage",
        data={
            "status": current,
            "synced": synced,
            "kept": kept,
            "errors": errors[:10],
            "mode": "workspace_only",
        },
    )
    _save(state)
    try:
        payload_missing = scan_storyboard_missing_assets(run_id, notify=False)
        state = _load(run_id) or state
    except Exception:
        payload_missing = {}
    payload = {
        "ok": synced + kept > 0,
        "state": state,
        "result": result,
        "synced": synced,
        "kept": kept,
        "errors": errors,
        "mode": "workspace_only",
        "storyboard_missing": payload_missing,
    }
    if not payload["ok"] and errors:
        payload["error"] = errors[0]
    return payload


def asset_gen_share(run_id: str, keys: list[str] | None = None) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    result = _asset_gen_result(state)
    finals = {}
    for item in result.get("user_final") or []:
        if not item.get("matched"):
            continue
        path = Path(str(item.get("path") or ""))
        if not path.is_file():
            continue
        key = f"{item.get('entity_type')}:{item.get('name')}"
        finals[key] = item
    candidates = {}
    for item in result.get("candidates") or []:
        path = Path(str(item.get("path") or ""))
        if not path.is_file():
            continue
        key = f"{item.get('entity_type')}:{item.get('name')}"
        candidates.setdefault(key, []).append(item)
    available = set(finals) | set(candidates)
    requested = [
        str(key).strip()
        for key in (keys or [])
        if str(key).strip()
    ]
    skipped = []
    if requested:
        selected = []
        for key in requested:
            if key in available:
                selected.append(key)
            else:
                skipped.append(f"{key}：没有可用图片")
    else:
        selected = sorted(
            available,
            key=lambda key: (
                STYLE_TYPES.index(key.split(":", 1)[0])
                if key.split(":", 1)[0] in STYLE_TYPES
                else 99,
                key.split(":", 1)[-1],
            ),
        )
    if not selected:
        return {"ok": False, "error": "没有可分享的资产图片", "skipped": skipped}
    targets = []
    for key in selected:
        entity_type, _, name = key.partition(":")
        final = finals.get(key)
        source = final
        source_label = "终稿"
        if not source:
            rows = candidates.get(key) or []
            if rows:
                try:
                    source = max(
                        rows,
                        key=lambda row: Path(str(row.get("path") or "")).stat().st_mtime,
                    )
                except OSError:
                    source = rows[-1]
                source_label = (
                    "返修候选" if source.get("source") == "repair" else "候选图"
                )
        if not source:
            skipped.append(f"{name}：没有可用图片")
            continue
        path = Path(str(source.get("path") or ""))
        if not path.is_file():
            skipped.append(f"{name}：图片文件已不存在")
            continue
        targets.append(
            {
                "entity_type": entity_type,
                "name": name or "未命名",
                "source": source_label,
                "path": path,
                "rel": source.get("rel") or "",
            }
        )
    if not targets:
        return {"ok": False, "error": "没有可分享的资产图片", "skipped": skipped}
    share_dir = _run_dir(run_id) / "分享"
    share_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    base_name = f"{_safe_asset_part(state.get('drama') or run_id)}_{stamp}_资产分享"
    zip_path = share_dir / f"{base_name}.zip"
    suffix = 2
    while zip_path.exists():
        zip_path = share_dir / f"{base_name}_{suffix}.zip"
        suffix += 1
    used_names = set()
    manifest = []
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for target in targets:
            folder = STYLE_TYPE_LABELS.get(target["entity_type"], "资产")
            suffix = target["path"].suffix or ".png"
            name = f"{_safe_asset_part(target['name'])}{suffix}"
            arcname = f"{folder}/{name}"
            index = 2
            while arcname in used_names:
                arcname = f"{folder}/{_safe_asset_part(target['name'])}_{index}{suffix}"
                index += 1
            used_names.add(arcname)
            archive.write(target["path"], arcname)
            manifest.append(
                {
                    "类型": folder,
                    "名称": target["name"],
                    "来源": target["source"],
                    "文件": arcname,
                    "原相对路径": target["rel"],
                }
            )
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(["类型", "名称", "来源", "文件", "原相对路径"])
        for row in manifest:
            writer.writerow(
                [
                    row["类型"],
                    row["名称"],
                    row["来源"],
                    row["文件"],
                    row["原相对路径"],
                ]
            )
        archive.writestr("资产清单.csv", "\ufeff" + buffer.getvalue())
        archive.writestr(
            "资产清单.json",
            json.dumps(
                {
                    "project": state.get("drama") or run_id,
                    "run_id": run_id,
                    "created_at": _now(),
                    "count": len(manifest),
                    "assets": manifest,
                },
                ensure_ascii=False,
                indent=2,
            ),
        )
        archive.writestr(
            "说明.txt",
            (
                f"项目：{state.get('drama') or run_id}\n"
                f"资产数：{len(manifest)}\n"
                f"生成时间：{_now()}\n\n"
                "目录按人物、场景、道具分类；优先包含终稿，没有终稿时包含最新候选图。\n"
                "资产清单.csv / 资产清单.json 可用于交接和核对。\n"
            ),
        )
    return {
        "ok": True,
        "zip_name": zip_path.name,
        "zip_path": str(zip_path),
        "share_dir": str(share_dir),
        "count": len(manifest),
        "skipped": skipped,
    }


def asset_gen_hanshuang_bundle(
    run_id: str,
    keys: list[str] | None = None,
    region: str = "cn",
) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    region = region if region in {"cn", "databao", "wan3"} else "cn"
    requested = {
        str(key).strip()
        for key in (keys or [])
        if str(key).strip()
    }
    result = _asset_gen_result(state)
    finals = []
    skipped = []
    for item in result.get("user_final") or []:
        if not item.get("matched"):
            continue
        key = f"{item.get('entity_type')}:{item.get('name')}"
        if requested and key not in requested:
            continue
        source = Path(str(item.get("path") or ""))
        if not source.is_file():
            skipped.append(f"{item.get('name') or key}：终稿图片不存在")
            continue
        finals.append(
            {
                "key": key,
                "entity_type": str(item.get("entity_type") or ""),
                "name": str(item.get("name") or ""),
                "path": source,
                "rel": str(item.get("rel") or ""),
            }
        )
    found = {item["key"] for item in finals}
    for key in sorted(requested - found):
        skipped.append(f"{key}：没有已拍板终稿")
    if not finals:
        return {
            "ok": False,
            "error": "没有可打包的已拍板终稿；请先给所选资产定稿",
            "skipped": skipped,
        }

    share_dir = _run_dir(run_id) / "分享"
    share_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    package_name = (
        f"{_safe_asset_part(state.get('drama') or run_id)}_{stamp}_寒霜图文导入包"
    )
    package_dir = share_dir / package_name
    suffix = 2
    while package_dir.exists() or package_dir.with_suffix(".zip").exists():
        package_dir = share_dir / f"{package_name}_{suffix}"
        suffix += 1
    package_dir.mkdir(parents=True, exist_ok=True)

    manifest_rows = _asset_manifest_row_maps(state)
    presets = {
        "人物设定": [],
        "场景设定": [],
        "道具设定": [],
    }
    assets = []
    used_files = set()
    for item in finals:
        section, prefix, field = {
            "character": ("人物设定", "role", "角色名称"),
            "location": ("场景设定", "scene", "场景名称"),
            "item": ("道具设定", "prop", "道具名称"),
        }.get(item["entity_type"], ("道具设定", "prop", "道具名称"))
        index = len(presets[section])
        filename = (
            f"{prefix}_{_safe_asset_part(item['name'])}_main_{index}"
            f"{item['path'].suffix or '.png'}"
        )
        relative = Path("images") / filename
        index = 2
        while relative.as_posix() in used_files:
            relative = Path("images") / (
                f"{prefix}_{_safe_asset_part(item['name'])}_main_{len(presets[section])}_{index}"
                f"{item['path'].suffix or '.png'}"
            )
            index += 1
        used_files.add(relative.as_posix())
        target = package_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item["path"], target)
        source_row = copy.deepcopy(
            manifest_rows.get(item["entity_type"], {}).get(item["name"]) or {}
        )
        source_row[field] = item["name"]
        if item["entity_type"] == "character":
            source_row.setdefault("角色映射", f"@{item['name']}")
        source_row["主图"] = relative.as_posix()
        presets[section].append(source_row)
        assets.append(
            {
                "名称": item["name"],
                "类型": STYLE_TYPE_LABELS.get(item["entity_type"], "资产"),
                "实体类型": item["entity_type"],
                "图片": relative.as_posix(),
                "SHA256": hashlib.sha256(target.read_bytes()).hexdigest(),
            }
        )
    payload = {
        "version": "2.0",
        "exportTime": datetime.now().astimezone().isoformat(timespec="milliseconds"),
        "projectName": state.get("drama") or run_id,
        "人物设定": presets["人物设定"],
        "场景设定": presets["场景设定"],
        "道具设定": presets["道具设定"],
        "站位设定": [],
    }
    json_path = package_dir / "presets.json"
    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (package_dir / "说明.txt").write_text(
        (
            "本包由工作流总控台自动生成。\n"
            "格式与寒霜导出的预设包一致：presets.json + images/。\n"
            "每条资产通过「主图」字段绑定 images 内的实际文件。\n"
            f"目标资产库：{region}\n资产数量：{len(assets)}\n"
        ),
        encoding="utf-8",
    )
    zip_path = package_dir.with_suffix(".zip")
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in package_dir.rglob("*"):
            if path.is_file():
                archive.write(path, str(path.relative_to(package_dir)).replace("\\", "/"))
    return {
        "ok": True,
        "package_name": package_dir.name,
        "package_dir": str(package_dir),
        "zip_name": zip_path.name,
        "zip_path": str(zip_path),
        "share_dir": str(share_dir),
        "json_path": str(json_path),
        "format": "hanshuang.presets.v2",
        "count": len(assets),
        "names": [item["名称"] for item in assets],
        "keys": [item["key"] for item in finals],
        "region": region,
        "skipped": skipped,
    }


def asset_gen_import_hanshuang_bundle(
    run_id: str,
    keys: list[str] | None = None,
    region: str = "cn",
    create_project: bool = True,
) -> dict:
    bundle = asset_gen_hanshuang_bundle(run_id, keys, region)
    if not bundle.get("ok"):
        return bundle
    state = _load(run_id)
    result = _asset_gen_result(state or {})
    selected = set(bundle.get("keys") or [])
    base = Path((state or {}).get("paths", {}).get("asset_manifest_dir") or "") / "images"
    needs_archive = False
    for item in result.get("user_final") or []:
        key = f"{item.get('entity_type')}:{item.get('name')}"
        if key not in selected or not item.get("matched"):
            continue
        source = Path(str(item.get("path") or ""))
        target = (
            base
            / str(item.get("entity_type") or "")
            / f"{_safe_asset_part(str(item.get('name') or ''))}{source.suffix or '.png'}"
        )
        if not source.is_file() or not target.is_file():
            needs_archive = True
            break
        if hashlib.sha256(source.read_bytes()).digest() != hashlib.sha256(
            target.read_bytes()
        ).digest():
            needs_archive = True
            break
    archive_result = None
    if needs_archive:
        archive_result = asset_gen_archive(run_id)
        if not archive_result.get("ok"):
            return {
                "ok": False,
                "error": "寒霜图文包已生成，但终稿自动归档失败："
                + str(archive_result.get("error") or "未知错误"),
                "bundle": bundle,
            }

    project = hanshuang_import.ensure_root_project(
        run_id,
        apply=bool(create_project),
    )
    if not project.get("ok"):
        return {
            "ok": False,
            "error": "寒霜图文包已生成，但项目准备失败："
            + str(project.get("error") or "未知错误"),
            "bundle": bundle,
            "archive": archive_result,
            "project": project,
            "state": project.get("state") or _load(run_id),
        }
    if project.get("needs_create"):
        return {
            "ok": False,
            "needs_project": True,
            "error": "寒霜还没有该剧项目，请勾选自动创建项目",
            "bundle": bundle,
            "archive": archive_result,
            "project": project,
            "state": project.get("state") or _load(run_id),
        }
    plan = hanshuang_import.import_assets(
        run_id,
        region=region,
        apply=False,
        require_all_groups=False,
    )
    if not plan.get("ok"):
        return {
            "ok": False,
            "error": "寒霜图文包已生成，但直接导入未开始："
            + str(plan.get("error") or "无法生成导入计划"),
            "bundle": bundle,
            "archive": archive_result,
            "state": plan.get("state") or _load(run_id),
        }
    bundle_names = set(bundle.get("names") or [])
    names = [
        item.get("name")
        for item in plan.get("items") or []
        if item.get("name") in bundle_names and not item.get("existing")
    ]
    imported = {
        "ok": True,
        "count": 0,
        "active": 0,
        "message": "所选资产已在寒霜目标库中；图文包已更新留档",
        "state": plan.get("state") or _load(run_id),
    }
    if names:
        imported = hanshuang_import.import_assets(
            run_id,
            region=region,
            apply=True,
            plan_token=plan.get("plan_token"),
            names=names,
            require_all_groups=False,
        )
        if not imported.get("ok"):
            return {
                "ok": False,
                "error": "寒霜图文包已生成，但图片上传失败："
                + str(imported.get("error") or "未知错误"),
                "bundle": bundle,
                "archive": archive_result,
                "import": imported,
                "state": imported.get("state") or _load(run_id),
            }

    hanshuang_package_dir = None
    try:
        target_root = (
            hanshuang_import.WORKS_ROOT
            / _safe_asset_part(str((state or {}).get("drama") or run_id))
            / "资产导入包"
            / bundle["package_name"]
        )
        target_root.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(Path(bundle["package_dir"]), target_root, dirs_exist_ok=True)
        shutil.copy2(
            Path(bundle["zip_path"]),
            target_root.parent / Path(bundle["zip_path"]).name,
        )
        hanshuang_package_dir = str(target_root)
    except Exception as exc:
        bundle.setdefault("warnings", []).append(f"寒霜工程图文包留档失败：{exc}")
    bundle["hanshuang_package_dir"] = hanshuang_package_dir
    return {
        "ok": True,
        "bundle": bundle,
        "archive": archive_result,
        "project": project,
        "plan": {
            "region": region,
            "new": plan.get("new") or 0,
            "selected": len(names),
        },
        "import": imported,
        "state": imported.get("state") or _load(run_id),
        "message": (
            f"寒霜图文包已生成并直接导入"
            + ("，同时创建了新剧项目" if project.get("created") else "")
            + f"：打包 {bundle['count']} 个，"
            f"本次上传 {len(names)} 个，Active {imported.get('active') or 0} 个"
        ),
    }


def asset_gen_share_dir(run_id: str) -> Path | None:
    directory = _run_dir(run_id) / "分享"
    return directory if directory.is_dir() else None


def asset_gen_share_file(run_id: str, name: str) -> Path | None:
    share_dir = asset_gen_share_dir(run_id)
    if not share_dir:
        return None
    share_dir = share_dir.resolve()
    candidate = (share_dir / Path(name).name).resolve()
    if share_dir not in candidate.parents:
        return None
    if not candidate.is_file() or candidate.suffix.lower() != ".zip":
        return None
    return candidate


def asset_gen_entities(run_id: str, types: list[str] | None = None) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    result = _asset_gen_result(state)
    selected_types = [
        item
        for item in (types or ["character", "location", "item"])
        if item in STYLE_TYPES
    ] or list(STYLE_TYPES)
    errors = []
    candidates = {}
    for item in result.get("candidates") or []:
        key = f"{item.get('entity_type')}:{item.get('name')}"
        candidates.setdefault(key, []).append(item)
    finals_map = {
        f"{item.get('entity_type')}:{item.get('name')}": item.get("rel") or ""
        for item in result.get("user_final") or []
        if item.get("matched")
    }
    finals = set(finals_map)
    active = {
        f"{item.get('entity_type')}:{item.get('name')}"
        for item in (result.get("jobs") or []) + (result.get("queue") or [])
        if item.get("entity_type") and item.get("name")
    }
    local_rows = []
    asset_json = Path(state.get("paths", {}).get("asset_json") or "")
    if asset_json.is_file():
        try:
            manifest = json.loads(asset_json.read_text(encoding="utf-8-sig"))
            for key, entity_type, field in (
                ("人物设定", "character", "角色名称"),
                ("场景设定", "location", "场景名称"),
                ("道具设定", "item", "道具名称"),
            ):
                if entity_type not in selected_types:
                    continue
                for row in manifest.get(key) or []:
                    name = str((row or {}).get(field) or "").strip()
                    if name:
                        identity = str(
                            (row or {}).get("身份")
                            or (row or {}).get("定位")
                            or ""
                        ).strip()
                        role_label = (
                            "主角"
                            if "主角" in identity
                            else "配角"
                            if "配角" in identity
                            else ""
                        )
                        local_rows.append(
                            {
                                "entity_type": entity_type,
                                "name": name,
                                "manifest": True,
                                "identity": identity,
                                "role_label": role_label,
                            }
                        )
        except Exception as exc:
            errors.append(f"本地资产清单：{exc}")
    order = {"character": 0, "location": 1, "item": 2}
    remote: dict[str, dict] = {}
    for entity_type in selected_types:
        try:
            entities = zizi.list_entities(entity_type)
        except Exception as exc:
            errors.append(f"{STYLE_TYPE_LABELS[entity_type]}：{exc}")
            continue
        id_key = _asset_id_key(entity_type)
        for entity in entities:
            name = entity.get("name")
            entity_id = entity.get("id") or entity.get(id_key)
            if not name or not entity_id:
                continue
            remote[f"{entity_type}:{name}"] = {
                "entity_id": str(entity_id),
                "remote": entity,
            }

    items = []
    seen = set()
    for local in local_rows:
        key = f"{local['entity_type']}:{local['name']}"
        if key in seen:
            continue
        seen.add(key)
        matched = remote.get(key) or {}
        entity_candidates = candidates.get(key) or []
        latest = entity_candidates[-1] if entity_candidates else None
        candidate_images = [
            {
                "candidate_id": item.get("candidate_id"),
                "rel": item.get("rel"),
                "source": item.get("source") or "zizi",
            }
            for item in entity_candidates
            if item.get("rel")
        ]
        items.append(
            {
                "entity_type": local["entity_type"],
                "entity_id": matched.get("entity_id") or "",
                "name": local["name"],
                "identity": local.get("identity") or "",
                "role_label": local.get("role_label") or "",
                "synced": bool(matched.get("entity_id")),
                "from_manifest": True,
                "candidate_count": len(entity_candidates),
                "candidate_images": candidate_images,
                "has_candidate": bool(entity_candidates),
                "has_final": key in finals,
                "in_progress": key in active,
                "final_rel": finals_map.get(key, ""),
                "latest_candidate_rel": latest.get("rel") if latest else "",
                "latest_source": latest.get("source") if latest else "",
            }
        )
    items.sort(
        key=lambda item: (
            order.get(item["entity_type"], 9),
            item["name"].lower(),
        )
    )
    synced_count = sum(1 for item in items if item.get("synced"))
    groups = _asset_group_status(result)
    return {
        "ok": bool(items),
        "items": items,
        "errors": errors,
        "local_count": len(local_rows),
        "synced_count": synced_count,
        "pending_sync": max(0, len(local_rows) - synced_count),
        "groups": groups,
        "counts": {
            "character": sum(1 for item in items if item["entity_type"] == "character"),
            "location": sum(1 for item in items if item["entity_type"] == "location"),
            "item": sum(1 for item in items if item["entity_type"] == "item"),
        },
        "world_profile": world_style.profile_summary(
            state.get("world_profile") or {}
        ),
    }


def asset_gen_state(run_id: str) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    result = _asset_gen_result(state)
    groups = _asset_group_status(result)
    _clean_asset_result(result)
    return {
        "ok": True,
        "stage": _stage(state, "asset_gen").get("status") or "pending",
        "result": result,
        "groups": groups,
        "world_profile": world_style.profile_summary(
            state.get("world_profile") or {}
        ),
    }


def _missing_quoted_names(text: str) -> list[str]:
    values = re.findall(r'[“"]([^”"\n]{1,80})[”"]', text or "")
    return [value.strip() for value in values if value.strip()]


def _infer_missing_asset_type(name: str, segment: str) -> str:
    if re.search(r"(道具|物件|饰品|器具)", segment):
        return "item"
    if re.search(
        r"(婆子|嬷嬷|丫鬟|小厮|管家|管事|门房|侍卫|护卫|官员|群臣|臣子|"
        r"皇帝|太子|内侍|太监|太医|御医|大夫|掌柜|伙计|兵士|衙役|同僚|"
        r"路人|刺客|随从|仆从|先生|夫人|小姐|公子|老爷|妇人|女孩|男孩|"
        r"少女|少年|音色|画外|人)",
        name,
    ):
        return "character"
    if "场景" in segment:
        return "location"
    if "·" in name or re.search(
        r"(府|院|楼|堂|厅|厢|廊|街|巷|馆|山|寺|营|帐|场|道|门|庄|"
        r"城|店|铺|房|室|间|园|桥|湖|河|宫|殿|亭|台|舱|车|舟|船|"
        r"门前|窗外|屋内|院中|廊下)",
        name,
    ):
        return "location"
    return "character"


def _parse_storyboard_missing_hints(content: str) -> list[dict]:
    rows = []
    hint_re = re.compile(r"(?m)^[ \t]*【提示[：:](.*?)】[ \t]*$")
    for match in hint_re.finditer(content or ""):
        for segment in re.split(r"[；;]", match.group(1)):
            segment = segment.strip()
            if not segment or "本集不入画" in segment:
                continue
            if "未找到" not in segment and "已用" not in segment:
                continue
            marker = re.search(r"未找到", segment)
            if marker:
                names = _missing_quoted_names(segment[: marker.start()])
            else:
                names = _missing_quoted_names(segment)
                if "已用" in segment and len(names) >= 2:
                    names = names[:1]
            if not names:
                continue
            fallback_match = re.search(
                r'已用[^“"”]*[“"]([^”"]+)[”"]',
                segment,
            )
            fallback = (
                fallback_match.group(1).strip()
                if fallback_match and len(names) == 1
                else ""
            )
            for raw_name in names:
                for name in re.split(r"[、／/]", raw_name):
                    name = re.sub(r"\s+", " ", name).strip()
                    if not name or re.search(r"^(画外声音|旁白|心声|OS)$", name):
                        continue
                    rows.append(
                        {
                            "name": name,
                            "entity_type": _infer_missing_asset_type(
                                name, segment
                            ),
                            "fallback": fallback,
                            "episode": None,
                            "hint": segment[:500],
                        }
                    )
    return rows


def _build_storyboard_missing_report(
    run_id: str,
    state: dict | None = None,
) -> dict:
    state = state or _load(run_id)
    if not state:
        return {}
    batch_path = _storyboard_batch_file(run_id)
    try:
        batch = json.loads(batch_path.read_text(encoding="utf-8"))
    except Exception:
        batch = state.get("storyboard_batch") or {}
    sources = []
    for item in (batch.get("results") or {}).values():
        if not item.get("ok"):
            continue
        try:
            episode = int(item.get("episode"))
        except (TypeError, ValueError):
            continue
        path = Path(str(item.get("staging_path") or ""))
        if path.is_file():
            try:
                sources.append((episode, path.read_text(encoding="utf-8")))
            except OSError:
                continue
    if not sources:
        stage = _stage(state, "storyboard")
        result = stage.get("result") or {}
        path = Path(str(result.get("output_path") or ""))
        if path.is_file():
            try:
                sources.append(
                    (
                        int(
                            result.get("episode")
                            or state.get("selected_episode")
                            or 1
                        ),
                        path.read_text(encoding="utf-8"),
                    )
                )
            except (OSError, TypeError, ValueError):
                pass

    dialogue_names: set[str] = set()
    for _, content in sources:
        for match in re.finditer(r"@([^\s、，,。；;|｜]+?)参考音色", content):
            dialogue_names.add(match.group(1).strip())

    aggregated: dict[str, dict] = {}
    episode_map: dict[str, set[str]] = {}
    for episode, content in sources:
        for row in _parse_storyboard_missing_hints(content):
            name = row["name"]
            item = aggregated.setdefault(
                name,
                {
                    "name": name,
                    "entity_type": row["entity_type"],
                    "fallback": "",
                    "fallbacks": [],
                    "episodes": set(),
                    "hints": [],
                    "type_votes": {},
                    "has_dialogue": name in dialogue_names,
                },
            )
            item["episodes"].add(episode)
            if name in dialogue_names:
                item["has_dialogue"] = True
            item["type_votes"][row["entity_type"]] = (
                int(item["type_votes"].get(row["entity_type"]) or 0) + 1
            )
            if row.get("fallback"):
                if not item["fallback"]:
                    item["fallback"] = row["fallback"]
                if row["fallback"] not in item["fallbacks"]:
                    item["fallbacks"].append(row["fallback"])
            if row.get("hint") and row["hint"] not in item["hints"]:
                item["hints"].append(row["hint"])
            episode_map.setdefault(str(episode), set()).add(name)

    manifest = {}
    asset_json = Path(state.get("paths", {}).get("asset_json") or "")
    if asset_json.is_file():
        try:
            manifest = json.loads(asset_json.read_text(encoding="utf-8-sig"))
        except Exception:
            manifest = {}
    manifest_rows: dict[str, tuple[str, dict]] = {}
    alias_rows: dict[str, dict] = {}
    for key, entity_type, field in (
        ("人物设定", "character", "角色名称"),
        ("场景设定", "location", "场景名称"),
        ("道具设定", "item", "道具名称"),
    ):
        for row in manifest.get(key) or []:
            name = str((row or {}).get(field) or "").strip()
            if name:
                manifest_rows[name] = (entity_type, row)
    for row in manifest.get("人物别名映射") or []:
        alias = str((row or {}).get("alias") or "").strip()
        canonical = str((row or {}).get("canonical") or "").strip()
        if alias and canonical:
            alias_rows[alias] = row
    result = _asset_gen_result(state)
    finals = {
        (str(item.get("entity_type") or ""), str(item.get("name") or ""))
        for item in (result.get("user_final") or [])
        if item.get("matched")
    }

    items = []
    for name, item in aggregated.items():
        type_votes = item.pop("type_votes")
        if type_votes:
            item["entity_type"] = max(
                type_votes,
                key=lambda value: int(type_votes.get(value) or 0),
            )
        manifest_hit = manifest_rows.get(name)
        if manifest_hit:
            item["entity_type"] = manifest_hit[0]
        entity_type = item["entity_type"]
        alias_row = alias_rows.get(name) or {}
        alias_target = str(alias_row.get("canonical") or "").strip()
        if entity_type != "character" and not manifest_hit and alias_target:
            manifest_hit = manifest_rows.get(alias_target)
            if manifest_hit:
                item["entity_type"] = manifest_hit[0]
                entity_type = manifest_hit[0]
        if alias_target:
            item["alias_of"] = alias_target
        identity_resolution = None
        if entity_type == "character" and not manifest_hit:
            identity_resolution = _resolve_missing_character(
                run_id,
                item,
                manifest,
            )
            item["identity_resolution"] = identity_resolution
            if identity_resolution.get("canonical"):
                item["canonical"] = identity_resolution["canonical"]
        canonical_name = alias_target or name
        if identity_resolution and identity_resolution.get("canonical"):
            canonical_name = str(identity_resolution["canonical"])
        has_final = (entity_type, canonical_name) in finals
        in_manifest = bool(manifest_hit)
        added = bool(
            manifest_hit and (manifest_hit[1] or {}).get("分镜补录")
        )
        if identity_resolution and identity_resolution.get("action") in {
            "covered",
            "map",
        }:
            item["status"] = "mapped"
            item["has_final"] = bool(
                ("character", canonical_name) in finals
            )
        elif identity_resolution and identity_resolution.get("action") == "review":
            item["status"] = "identity_review"
        elif has_final:
            item["status"] = "ready"
        elif added:
            item["status"] = "waiting_final"
        elif in_manifest:
            item["status"] = "covered"
        else:
            item["status"] = "pending"
        item["in_manifest"] = in_manifest
        item["added"] = added
        item.setdefault("has_final", has_final)
        item["episodes"] = sorted(item["episodes"])
        item["fallbacks"] = item["fallbacks"][:6]
        item["hints"] = item["hints"][:3]
        items.append(item)
    items.sort(
        key=lambda item: (
            item.get("status") != "pending",
            item.get("status") != "waiting_final",
            item.get("episodes", [9999])[0],
            item["entity_type"],
            item["name"].lower(),
        )
    )
    episode_statuses = {}
    for episode, names in episode_map.items():
        related = [
            next((item for item in items if item["name"] == name), None)
            for name in names
        ]
        episode_statuses[episode] = {
            "names": sorted(names),
            "ready": all(
                item and item.get("status") in {"ready", "covered", "mapped"}
                for item in related
            ),
        }
    affected_episodes = sorted(
        {int(episode) for episode in episode_map if str(episode).isdigit()}
    )
    ready_episodes = sorted(
        int(episode)
        for episode, info in episode_statuses.items()
        if str(episode).isdigit() and info.get("ready")
    )
    counts = {
        "pending": sum(1 for item in items if item["status"] == "pending"),
        "waiting_final": sum(
            1 for item in items if item["status"] == "waiting_final"
        ),
        "ready": sum(1 for item in items if item["status"] == "ready"),
        "covered": sum(1 for item in items if item["status"] == "covered"),
        "mapped": sum(1 for item in items if item["status"] == "mapped"),
        "identity_review": sum(
            1 for item in items if item["status"] == "identity_review"
        ),
    }
    return {
        "ok": True,
        "items": items,
        "counts": {**counts, "total": len(items)},
        "affected_episodes": affected_episodes,
        "ready_episodes": ready_episodes,
        "episode_map": {
            episode: sorted(names) for episode, names in sorted(episode_map.items())
        },
        "source_updated_at": batch.get("updated_at") or "",
        "scanned_at": _now(),
    }


def scan_storyboard_missing_assets(run_id: str, notify: bool = True) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    report = _build_storyboard_missing_report(run_id, state)
    previous = state.get("storyboard_missing") or {}
    previous_counts = previous.get("counts") or {}
    counts = report.get("counts") or {}
    changed = (
        int(previous_counts.get("total") or 0) != int(counts.get("total") or 0)
        or int(previous_counts.get("pending") or 0)
        != int(counts.get("pending") or 0)
    )
    report["notified"] = bool(previous.get("notified") or report.get("notified"))
    if notify and (changed or not previous.get("notified")):
        _add_event(
            state,
            "assistant",
            f"分镜缺资产已汇总：{counts.get('total', 0)} 项，"
            f"影响 {len(report.get('affected_episodes') or [])} 集；"
            f"待补录 {counts.get('pending', 0)}，"
            f"待终稿 {counts.get('waiting_final', 0)}，"
            f"可回归 {len(report.get('ready_episodes') or [])} 集。",
            stage="asset_gen",
            kind="stage",
            data={"status": "missing_assets", **counts},
        )
        report["notified"] = True
    state["storyboard_missing"] = report
    _save(state)
    return report


def _manifest_section(entity_type: str) -> tuple[str, str, str]:
    return {
        "character": ("人物设定", "角色名称", "外观描述"),
        "location": ("场景设定", "场景名称", "场景描述"),
        "item": ("道具设定", "道具名称", "道具描述"),
    }.get(entity_type, ("", "", ""))


def _character_identity_key(row: dict) -> str:
    explicit = str(row.get("人物身份ID") or "").strip()
    if explicit:
        return explicit
    standard = str(row.get("标准人物") or "").strip()
    name = str(row.get("角色名称") or "").strip()
    if standard:
        return f"character:{standard}"
    if "_" in name:
        return f"character:{name.split('_', 1)[0]}"
    return f"character:{name}" if name else ""


def _load_identity_review(run_id: str) -> dict[str, dict]:
    path = _run_dir(run_id) / IDENTITY_REVIEW_FILE
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return {
        str(item.get("name") or "").strip(): item
        for item in (data.get("items") or [])
        if str(item.get("name") or "").strip()
    }


def _manifest_character_index(manifest: dict) -> dict:
    by_name = {}
    by_identity: dict[str, list[dict]] = {}
    for row in manifest.get("人物设定") or []:
        name = str((row or {}).get("角色名称") or "").strip()
        if not name:
            continue
        by_name[name] = row
        identity = _character_identity_key(row)
        if identity:
            by_identity.setdefault(identity, []).append(row)
    return {"by_name": by_name, "by_identity": by_identity}


def _manifest_character_alias_index(manifest: dict) -> dict[str, dict]:
    raw = manifest.get("人物别名映射") or []
    if isinstance(raw, dict):
        rows = []
        for alias, value in raw.items():
            if isinstance(value, dict):
                rows.append({"alias": alias, **value})
            else:
                rows.append({"alias": alias, "canonical": value})
    elif isinstance(raw, list):
        rows = raw
    else:
        rows = []
    return {
        str((row or {}).get("alias") or "").strip(): row
        for row in rows
        if str((row or {}).get("alias") or "").strip()
    }


_CHARACTER_HOUSEHOLD_TOKENS = (
    "陆府",
    "安阳侯府",
    "侯府",
    "镇国公府",
    "国公府",
    "周府",
    "刘府",
    "皇宫",
    "御前",
    "普济寺",
    "韩家",
    "珍宝阁",
    "锦绣坊",
    "珍肴楼",
    "仁济堂",
    "医馆",
    "城西",
)
_CHARACTER_ROLE_TOKENS = (
    "管家",
    "嬷嬷",
    "婆子",
    "丫鬟",
    "小厮",
    "门房",
    "掌柜",
    "账房",
    "大夫",
    "女医",
    "御医",
    "太医",
    "护卫",
    "暗卫",
    "兵士",
    "衙役",
    "内侍",
    "同僚",
    "马夫",
    "赞者",
    "说书",
    "伙计",
    "公子",
    "小姐",
    "夫人",
    "姨娘",
    "皇帝",
    "太子",
    "公主",
    "国公",
)


def _generic_character_conflict(alias: str, canonical: str) -> bool:
    """Avoid collapsing a role-specific NPC into a visibly different person."""
    if not alias or not canonical or alias == canonical:
        return False
    alias_households = {
        token for token in _CHARACTER_HOUSEHOLD_TOKENS if token in alias
    }
    canonical_households = {
        token for token in _CHARACTER_HOUSEHOLD_TOKENS if token in canonical
    }
    if (
        alias_households
        and canonical_households
        and alias_households.isdisjoint(canonical_households)
    ):
        return True
    alias_roles = {token for token in _CHARACTER_ROLE_TOKENS if token in alias}
    canonical_roles = {
        token for token in _CHARACTER_ROLE_TOKENS if token in canonical
    }
    if alias_roles and canonical_roles and alias_roles.isdisjoint(canonical_roles):
        return True
    return False


def _resolve_missing_character(
    run_id: str,
    item: dict,
    manifest: dict,
) -> dict:
    name = str(item.get("name") or "").strip()
    fallback = str(item.get("fallback") or "").strip()
    index = _manifest_character_index(manifest)
    review = _load_identity_review(run_id).get(name) or {}
    if not review:
        review = _manifest_character_alias_index(manifest).get(name) or {}
    decision = str(review.get("decision") or "").strip().lower()
    canonical = str(review.get("canonical") or fallback).strip()
    if name in index["by_name"]:
        return {"action": "covered", "canonical": name, "reason": "资产已存在"}
    if decision == "alias" and canonical in index["by_name"]:
        row = index["by_name"][canonical]
        return {
            "action": "map",
            "canonical": canonical,
            "identity_id": _character_identity_key(row),
            "reason": review.get("reason") or "剧本身份归一",
            "confidence": review.get("confidence"),
        }
    if decision == "generic" and canonical in index["by_name"]:
        canonical_row = index["by_name"][canonical]
        alias_context = f"{name} {review.get('identity') or ''}"
        canonical_context = (
            f"{canonical} {canonical_row.get('身份') or ''}"
        )
        if (
            _generic_character_conflict(alias_context, canonical_context)
            and not bool(review.get("allow_reuse"))
        ):
            return {
                "action": "review",
                "canonical": name,
                "reason": (
                    "与目标人物职能或门第冲突，且未授权通用复用"
                ),
                "confidence": review.get("confidence"),
            }
        row = index["by_name"][canonical]
        return {
            "action": "map",
            "canonical": canonical,
            "identity_id": _character_identity_key(row),
            "reason": review.get("reason") or "剧本身份归一",
            "confidence": review.get("confidence"),
        }
    if decision == "generic" and not canonical:
        return {
            "action": "ignore",
            "canonical": "",
            "reason": review.get("reason") or "通用画面元素不建立人物资产",
            "confidence": review.get("confidence"),
        }
    if decision == "new":
        return {
            "action": "add",
            "canonical": canonical or name,
            "identity_id": f"character:{canonical or name}",
            "reason": review.get("reason") or "剧本确认独立人物",
            "confidence": review.get("confidence"),
        }
    if decision == "review":
        return {
            "action": "review",
            "canonical": canonical,
            "reason": review.get("reason") or "身份仍需人工确认",
            "confidence": review.get("confidence"),
        }
    if fallback and fallback in index["by_name"]:
        return {
            "action": "review",
            "canonical": fallback,
            "reason": "分镜提供了替代资产，但尚无故事身份裁决",
        }
    return {
        "action": "review",
        "canonical": "",
    }


def _missing_asset_row(
    state: dict,
    item: dict,
    fallback_row: dict | None,
    entity_type: str,
) -> dict:
    _, name_field, desc_field = _manifest_section(entity_type)
    name = str(item.get("name") or "").strip()
    fallback = str(item.get("fallback") or "").strip()
    episodes = "、".join(str(ep) for ep in item.get("episodes") or [])
    row = copy.deepcopy(fallback_row) if fallback_row else {}
    row[name_field] = name
    profile = state.get("world_profile") or _ensure_world_profile(state)
    char_style = str(
        profile.get("char_style")
        or "真实服饰与年代材质，按剧本时代补全"
    )
    scene_style = str(
        profile.get("scene_style")
        or "真实建筑与年代材质，按剧本时代补全"
    )
    item_style = str(
        profile.get("item_style")
        or "真实物理材质与年代工艺，按剧本时代补全"
    )
    palette = str(profile.get("palette") or "")
    banned = "、".join(profile.get("banned") or [])
    era = str(profile.get("era") or "按剧本标注执行")
    row["负向约束"] = world_style.negative_block(profile)
    if entity_type == "character":
        row["角色映射"] = f"@{name}"
        row["身份"] = row.get("身份") or "分镜补录角色"
        row["人物身份ID"] = str(
            item.get("identity_id") or f"character:{row.get('标准人物') or name}"
        ).strip()
        row["同一人物"] = True
        if not row.get(desc_field):
            style = "3D漫剧" if state.get("style") == "3d" else "真人写实短剧"
            row[desc_field] = (
                f"生成人物角色卡，{style}，超高清8K分辨率，电影级摄影质感，"
                "自然光效，真实肤质与毛孔细节，色彩还原真实，人物神态自然；"
                "白色背景，手里无道具，自然站姿，生成全身图以及一张正面肩膀以上"
                "面部特写（最左边占满三分之一的位置是超大的面部特写，右边三分之二"
                "放正视图、侧视图、后视图，纯白背景）。比例16:9；"
                f"{name}，性别、年龄、容貌、发型、服饰、体态与身份特征按分镜剧情补全；"
                f"年代锁定：{era}；人物画风：{char_style}；"
                + (f"色调：{palette}；" if palette else "")
                + (f"严禁出现：{banned}；" if banned else "")
                + "面容平静、神态自然、目光平视、五官舒展，电影级质感。"
            )
    elif entity_type == "location":
        row["场景映射"] = f"@{name}"
        if not row.get(desc_field):
            row[desc_field] = (
                "比例16:9，生成一张3x3九宫格单张图片，9个格子展示同一个"
                f"{name}的不同视角，真实短剧实拍写实风格，电影级摄影质感，"
                "真实材质与光影，自然光效，色彩还原真实，画面通透，"
                f"年代锁定：{era}；场景画风：{scene_style}；"
                + (f"色调：{palette}；" if palette else "")
                + (f"严禁出现：{banned}；" if banned else "")
                + "9个格子之间用细白线均匀分隔，画面中绝对不要出现任何人物"
                "(Empty scene, no humans, no silhouettes)，8K超清，无水印。"
            )
    elif entity_type == "item":
        row["剧情功能"] = row.get("剧情功能") or "分镜补录道具"
        if not row.get(desc_field):
            row[desc_field] = (
                f"{name}，实物摄影级写实质感，真实物理材质，微距摄影级细节，"
                f"年代锁定：{era}；道具画风：{item_style}；"
                + (f"严禁出现：{banned}；" if banned else "")
                + "柔和自然光，4K超清，纯白色背景，背景无任何文字介绍解释。"
                + "比例1:1"
            )
    if fallback and fallback_row and desc_field in row:
        row[desc_field] = str(row[desc_field]).replace(fallback, name)
    row["分镜补录"] = True
    row["补录来源"] = f"分镜第 {episodes} 集" if episodes else "分镜补录"
    row["补录参考"] = fallback
    row["补录提示"] = (item.get("hints") or [""])[0][:500]
    return row


def asset_gen_add_missing(
    run_id: str,
    items: list[dict] | None = None,
    auto_generate: bool = False,
) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    report = scan_storyboard_missing_assets(run_id, notify=False)
    state = _load(run_id) or state
    report_items = {item["name"]: item for item in report.get("items") or []}
    explicit_items = items is not None
    selected = []
    for item in items or []:
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        entity_type = str(item.get("entity_type") or "").strip()
        report_item = report_items.get(name)
        if report_item:
            if entity_type not in ASSET_GROUP_LABELS:
                entity_type = report_item["entity_type"]
            selected.append({**report_item, "entity_type": entity_type})
        elif explicit_items and entity_type in ASSET_GROUP_LABELS:
            selected.append(
                {
                    "name": name,
                    "entity_type": entity_type,
                    "fallback": str(item.get("fallback") or "").strip(),
                    "fallbacks": list(item.get("fallbacks") or []),
                    "episodes": sorted(
                        {
                            int(episode)
                            for episode in (item.get("episodes") or [])
                            if str(episode).strip().lstrip("-").isdigit()
                        }
                    ),
                    "hints": list(item.get("hints") or []),
                }
            )
    if not selected and not explicit_items:
        selected = [
            item
            for item in report.get("items") or []
            if item.get("status") == "pending"
        ]
    if not selected:
        return {
            "ok": False,
            "error": "没有匹配到可补录的缺资产",
            "report": report,
        }
    asset_json = Path(state.get("paths", {}).get("asset_json") or "")
    if not asset_json.is_file():
        return {"ok": False, "error": "资产清单不存在"}
    try:
        manifest = json.loads(asset_json.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        return {"ok": False, "error": f"资产清单读取失败：{exc}"}
    existing_rows: dict[str, tuple[str, dict]] = {}
    for key, entity_type, field in (
        ("人物设定", "character", "角色名称"),
        ("场景设定", "location", "场景名称"),
        ("道具设定", "item", "道具名称"),
    ):
        for row in manifest.get(key) or []:
            name = str((row or {}).get(field) or "").strip()
            if name:
                existing_rows[name] = (entity_type, row)
    added = []
    mapped = []
    reviews = []
    for item in selected:
        name = str(item.get("name") or "").strip()
        entity_type = item.get("entity_type")
        if not name or name in existing_rows or entity_type not in ASSET_GROUP_LABELS:
            continue
        if entity_type == "character":
            resolution = _resolve_missing_character(run_id, item, manifest)
            if resolution["action"] in {"covered", "map", "ignore"}:
                mapped.append({"name": name, **resolution})
                continue
            if resolution["action"] == "review":
                reviews.append({"name": name, **resolution})
                continue
            item = {**item, **resolution}
            name = str(resolution.get("canonical") or name).strip()
            if name in existing_rows:
                mapped.append({"name": item.get("name"), **resolution})
                continue
        fallback = str(item.get("fallback") or "").strip()
        fallback_hit = existing_rows.get(fallback)
        fallback_row = (
            fallback_hit[1]
            if fallback_hit and fallback_hit[0] == entity_type
            else None
        )
        section, _, _ = _manifest_section(entity_type)
        manifest.setdefault(section, []).append(
            _missing_asset_row(state, item, fallback_row, entity_type)
        )
        added.append({"name": name, "entity_type": entity_type})
    if not added:
        return {
            "ok": bool(mapped),
            "error": None if mapped else "没有通过故事身份裁决的可新增资产",
            "report": report,
            "mapped": mapped,
            "reviews": reviews,
        }
    written = _safe_write(
        str(asset_json),
        json.dumps(manifest, ensure_ascii=False, indent=2),
        run_id,
    )
    if not written.get("ok"):
        return {
            "ok": False,
            "error": written.get("stdout")
            or written.get("stderr")
            or "资产清单写入失败",
        }
    _add_event(
        state,
        "assistant",
        f"已从分镜缺资产回补 {len(added)} 项到资产清单；正在同步字字动画。",
        stage="asset_gen",
        kind="stage",
        data={"status": "missing_assets_added", "added": added[:30]},
    )
    _save(state)
    synced = asset_gen_sync(run_id)
    refreshed = scan_storyboard_missing_assets(run_id, notify=False)
    if not synced.get("ok"):
        return {
            "ok": False,
            "error": f"资产已补入清单，但同步字字失败：{synced.get('error')}",
            "added": added,
            "report": refreshed,
            "state": _load(run_id),
        }
    _add_event(
        state if not synced.get("state") else synced["state"],
        "assistant",
        f"缺资产回补完成：{len(added)} 项已加入资产清单并同步；"
        "请生图后挑选终稿，再重跑受影响分镜。",
        stage="asset_gen",
        kind="stage",
        data={"status": "missing_assets_synced", "added": added[:30]},
    )
    final_state = synced.get("state") or _load(run_id)
    if final_state:
        final_state["storyboard_missing"] = refreshed
        _save(final_state)
    generation = {}
    if auto_generate:
        added_keys = {
            (str(item.get("entity_type")), str(item.get("name")))
            for item in added
        }
        try:
            entity_data = asset_gen_entities(run_id)
            generate_items = [
                row
                for row in entity_data.get("items") or []
                if (str(row.get("entity_type")), str(row.get("name")))
                in added_keys
                and row.get("entity_id")
            ]
            if generate_items:
                generation = asset_gen_generate(
                    run_id,
                    items=generate_items,
                    batch_num=1,
                )
                final_state = generation.get("state") or _load(run_id) or final_state
                _add_event(
                    final_state,
                    "assistant",
                    f"新人物资产已自动提交字字动画：{len(generate_items)} 个。",
                    stage="asset_gen",
                    kind="stage",
                    data={
                        "status": "auto_generate",
                        "count": len(generate_items),
                    },
                )
                _save(final_state)
        except Exception as exc:
            generation = {"ok": False, "error": str(exc)}
    return {
        "ok": True,
        "added": added,
        "report": refreshed,
        "state": final_state,
        "generation": generation,
        "mapped": mapped,
        "reviews": reviews,
    }


def auto_replenish_storyboard_characters(
    run_id: str,
    episodes: list[int] | None = None,
    apply: bool = True,
) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    asset_json = Path(state.get("paths", {}).get("asset_json") or "")
    if not asset_json.is_file():
        return {"ok": False, "error": "资产清单不存在"}
    try:
        manifest = json.loads(asset_json.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        return {"ok": False, "error": f"资产清单读取失败：{exc}"}
    existing = set()
    for key, field in (
        ("人物设定", "角色名称"),
        ("场景设定", "场景名称"),
        ("道具设定", "道具名称"),
    ):
        for row in manifest.get(key) or []:
            name = str((row or {}).get(field) or "").strip()
            if name:
                existing.add(name)
    batch_path = _storyboard_batch_file(run_id)
    try:
        batch = json.loads(batch_path.read_text(encoding="utf-8"))
    except Exception:
        batch = state.get("storyboard_batch") or {}
    state["storyboard_batch"] = batch
    wanted = {int(episode) for episode in episodes} if episodes else None
    detected: dict[str, dict] = {}
    for item in (batch.get("results") or {}).values():
        if not item.get("ok"):
            continue
        try:
            episode = int(item.get("episode"))
        except (TypeError, ValueError):
            continue
        if wanted is not None and episode not in wanted:
            continue
        path = Path(str(item.get("staging_path") or ""))
        if not path.is_file():
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for line in content.splitlines():
            stripped = line.strip()
            if not stripped.startswith("@") or " 是 " not in stripped:
                continue
            for raw in re.findall(r"@([^\s、，,。；;|｜]+)", stripped):
                name = raw.strip()
                if (
                    not name
                    or name in existing
                    or name.startswith("预演E")
                    or "参考音色" in name
                    or name.endswith("音色")
                ):
                    continue
                entity_type = _infer_missing_asset_type(name, stripped)
                if (
                    entity_type != "character"
                    and re.search(r"(装|服|衣|袍|甲|裙|靴|冠|态|造型)$", name)
                ):
                    entity_type = "character"
                if entity_type != "character":
                    continue
                resolution = _resolve_missing_character(
                    run_id,
                    {"name": name, "fallback": ""},
                    manifest,
                )
                if resolution.get("action") != "add":
                    continue
                entry = detected.setdefault(
                    str(resolution.get("canonical") or name),
                    {
                        "name": str(resolution.get("canonical") or name),
                        "entity_type": "character",
                        "fallback": "",
                        "fallbacks": [],
                        "episodes": set(),
                        "hints": [f"分镜段首定义新增人物：{name}"],
                        "identity_id": resolution.get("identity_id"),
                        "canonical": resolution.get("canonical") or name,
                    },
                )
                entry["episodes"].add(episode)
    if not detected:
        return {"ok": True, "added": [], "skipped": True}
    detected_items = []
    episode_set = set()
    for item in detected.values():
        item["episodes"] = sorted(item["episodes"])
        episode_set.update(item["episodes"])
        detected_items.append(item)
    if not apply:
        return {
            "ok": True,
            "detected": [
                {"name": item["name"], "episodes": item["episodes"]}
                for item in detected_items
            ],
            "added": [],
            "dry_run": True,
        }
    _mark_storyboard_assets_dirty(
        state,
        f"重抽发现新人物 {len(detected_items)} 个",
        sorted(episode_set),
    )
    state["auto_new_characters"] = {
        "detected_at": _now(),
        "items": [
            {"name": item["name"], "episodes": item["episodes"]}
            for item in detected_items
        ],
        "episodes": sorted(episode_set),
    }
    _add_event(
        state,
        "assistant",
        f"重抽发现 {len(detected_items)} 个新人物，已标记 {len(episode_set)} 集分镜待回归；"
        "正在自动补资产并提交字字生图。",
        stage="asset_gen",
        kind="stage",
        data={
            "status": "auto_new_characters",
            "count": len(detected_items),
            "episodes": sorted(episode_set),
        },
    )
    _save(state)
    result = asset_gen_add_missing(
        run_id,
        items=detected_items,
        auto_generate=True,
    )
    result["detected"] = [
        {"name": item["name"], "episodes": item["episodes"]}
        for item in detected_items
    ]
    return result


def rerun_missing_asset_storyboards(
    run_id: str,
    episodes: list[int] | None = None,
    model: str | None = None,
    concurrency: int | None = None,
) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    report = scan_storyboard_missing_assets(run_id, notify=False)
    state = _load(run_id) or state
    unresolved = [
        item
        for item in report.get("items") or []
        if item.get("status") in {"pending", "waiting_final"}
    ]
    if unresolved:
        return {
            "ok": False,
            "error": (
                f"还有 {len(unresolved)} 项缺资产未补录或未出终稿；"
                "先完成回补资产生图并选终稿"
            ),
            "report": report,
        }
    selected = [
        int(episode)
        for episode in (episodes or report.get("ready_episodes") or [])
    ]
    if not selected:
        return {
            "ok": False,
            "error": "没有可重跑的分镜集",
            "report": report,
        }
    batch = state.get("storyboard_batch") or {}
    result = start_storyboard_batch(
        run_id,
        episodes=selected,
        model=model or batch.get("model"),
        concurrency=concurrency or batch.get("concurrency"),
    )
    if result.get("ok"):
        state = _load(run_id) or state
        current_report = state.get("storyboard_missing") or report
        current_report["last_rerun_at"] = _now()
        current_report["last_rerun_episodes"] = selected
        state["storyboard_missing"] = current_report
        _add_event(
            state,
            "assistant",
            f"缺资产已回补，开始重跑受影响分镜：{len(selected)} 集。",
            stage="storyboard",
            kind="stage",
            data={"status": "running", "episodes": selected},
        )
        _save(state)
    return result


def _find_entity(entity_type: str, name: str) -> dict | None:
    for item in zizi.list_entities(entity_type):
        if item.get("name") == name:
            return item
    return None


def _candidate_source(candidate: dict) -> Path | None:
    raw_source = str(candidate.get("source_path") or "").strip()
    if raw_source:
        source = Path(raw_source)
        if source.is_file():
            return source
    entity_type = candidate.get("entity_type")
    entity_id = candidate.get("entity_id")
    if not entity_type or not entity_id:
        entity = _find_entity(entity_type or "", candidate.get("name") or "")
        if entity:
            entity_id = entity.get(id_key := {
                "character": "character_id",
                "location": "location_id",
                "item": "item_id",
            }.get(entity_type, "entity_id"))
    if entity_type and entity_id:
        try:
            response = zizi.call(
                "zzdh_list_entity_assets",
                {"entity_type": entity_type, "entity_id": str(entity_id)},
                timeout=60,
            )
            images = (response.get("assets") or {}).get("images") or []
            candidate_id = candidate.get("candidate_id") or ""
            for image in images:
                path = Path(image.get("path") or "")
                if path.is_file() and (not candidate_id or candidate_id in path.name):
                    return path
        except Exception:
            pass
    raw_fallback = str(candidate.get("path") or "").strip()
    if raw_fallback:
        fallback = Path(raw_fallback)
        if fallback.is_file():
            return fallback
    return None


def _asset_image_candidate(result: dict, relative: str) -> dict | None:
    for key in ("candidates", "user_final"):
        for item in result.get(key) or []:
            if item.get("rel") == relative:
                return item
    return None


def _append_edited_asset_candidate(
    run_id: str,
    state: dict,
    result: dict,
    base: dict,
    source: Path,
    candidate_id: str,
    source_kind: str,
    **extra,
) -> dict:
    entity_type = str(base.get("entity_type") or "")
    name = str(base.get("name") or "")
    if entity_type not in ASSET_GROUP_LABELS or not name:
        raise RuntimeError("图片没有匹配到资产实体")
    folder = (
        _asset_gen_dir(run_id)
        / "zizi"
        / _safe_asset_part(entity_type)
        / _safe_asset_part(name)
    )
    folder.mkdir(parents=True, exist_ok=True)
    suffix = source.suffix.lower() if source.suffix.lower() in IMAGE_SUFFIXES else ".png"
    target = folder / f"{_safe_asset_part(candidate_id)}{suffix}"
    if source.resolve() != target.resolve():
        shutil.copy2(source, target)
    candidate = {
        "candidate_id": candidate_id,
        "entity_type": entity_type,
        "entity_id": base.get("entity_id"),
        "name": name,
        "path": str(target),
        "source_path": str(source),
        "rel": str(target.relative_to(_asset_gen_dir(run_id))).replace("\\", "/"),
        "source": source_kind,
        **extra,
    }
    candidates = result.setdefault("candidates", [])
    candidates[:] = [
        item for item in candidates if item.get("candidate_id") != candidate_id
    ]
    candidates.append(candidate)
    _publish_flat_candidate(run_id, candidate)
    _asset_group_status(result)
    _set_stage(state, "asset_gen", "needs_confirmation", result)
    return candidate


def _realesrgan_executable() -> Path | None:
    candidates = [
        config.BASE / "tools" / "realesrgan" / "realesrgan-ncnn-vulkan.exe",
        config.BASE / "tools" / "realesrgan-ncnn-vulkan.exe",
    ]
    configured = str(os.environ.get("WORKFLOW_REALESRGAN") or "").strip()
    if configured:
        candidates.insert(0, Path(configured))
    located = shutil.which("realesrgan-ncnn-vulkan.exe")
    if located:
        candidates.append(Path(located))
    return next((path for path in candidates if path.is_file()), None)


def _gpu_upscale_available() -> tuple[bool, str]:
    executable = _realesrgan_executable()
    if not executable:
        return False, "Real-ESRGAN 引擎未安装"
    try:
        probe = subprocess.run(
            [str(executable), "-h"],
            cwd=str(executable.parent),
            capture_output=True,
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception as exc:
        return False, f"Real-ESRGAN 不可用：{exc}"
    detail = (probe.stdout or probe.stderr or b"").decode("utf-8", errors="replace")
    if probe.returncode not in {0, 1, -1, 255} and "Usage:" not in detail:
        return False, detail.strip()[:180] or "Real-ESRGAN 初始化失败"
    return True, str(executable)


def _contain_4k_size(width: int, height: int) -> tuple[int, int]:
    if width <= 0 or height <= 0:
        return 3840, 2160
    landscape = width >= height
    long_edge = 3840 if landscape else 3840
    scale = long_edge / max(width, height)
    target = (max(1, round(width * scale)), max(1, round(height * scale)))
    return tuple(value + (value % 2) for value in target)


def _cpu_upscale_4k(source: Path, output_path: Path) -> tuple[int, int]:
    from PIL import Image, ImageEnhance, ImageFilter

    with Image.open(source) as opened:
        image = opened.convert("RGBA")
        alpha = image.getchannel("A")
        rgb = image.convert("RGB")
        width, height = rgb.size
        target_size = _contain_4k_size(width, height)
        rgb = rgb.filter(ImageFilter.MedianFilter(size=3))
        intermediate = (
            max(width, min(target_size[0], width * 2)),
            max(height, min(target_size[1], height * 2)),
        )
        if rgb.size != intermediate:
            rgb = rgb.resize(intermediate, Image.Resampling.LANCZOS)
            alpha = alpha.resize(intermediate, Image.Resampling.LANCZOS)
        rgb = rgb.filter(ImageFilter.UnsharpMask(radius=1.0, percent=80, threshold=4))
        if rgb.size != target_size:
            rgb = rgb.resize(target_size, Image.Resampling.LANCZOS)
            alpha = alpha.resize(target_size, Image.Resampling.LANCZOS)
        detail = rgb.filter(ImageFilter.DETAIL)
        rgb = Image.blend(rgb, detail, 0.26)
        rgb = rgb.filter(ImageFilter.UnsharpMask(radius=1.35, percent=135, threshold=3))
        rgb = ImageEnhance.Contrast(rgb).enhance(1.025)
        output = Image.merge("RGBA", (*rgb.split(), alpha))
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output.save(output_path, "PNG", optimize=True)
        return output.size


def _gpu_upscale_4k(source: Path, output_path: Path) -> tuple[int, int]:
    from PIL import Image, ImageFilter

    executable = _realesrgan_executable()
    if not executable:
        raise RuntimeError("Real-ESRGAN 引擎未安装")
    with Image.open(source) as probe:
        probe_w, probe_h = probe.size
        long_edge = max(probe_w, probe_h)
    desired = 3840 / max(1, long_edge)
    # 关键修复：本机 realesrgan-ncnn-vulkan 的 -s 2 / -s 3 输出有缺陷（白底多视图
    # 设定图会出现整块像素错位、网格状碎裂），而 -s 4 输出正常。因此始终用 -s 4，
    # 多出来的分辨率随后由 _contain_4k_size + LANCZOS 缩小到标准 4K（超采样反而更清晰）。
    scale = 4
    if desired <= 1.0:
        # 源图已达/超过 4K 长边时无需放大，交回调用方走 CPU 细节增强更省时
        raise RuntimeError("源图长边已达 4K，无需 AI 超分")
    temp_dir = output_path.parent / f"_ai_{uuid.uuid4().hex[:8]}"
    temp_dir.mkdir(parents=True, exist_ok=True)
    input_path = temp_dir / f"input{source.suffix.lower() or '.png'}"
    ai_path = temp_dir / "ai4x.png"
    shutil.copy2(source, input_path)
    # 注意：-t 必须是 0（不切块）。切块模式下同样会在 tile 接缝处出现像素错位、网格碎裂。
    # -s 4 + -t 0 为本机实测稳定出图的组合；大图若显存不足会走下面的尺寸校验并回退 CPU。
    cmd = [
        str(executable),
        "-i",
        str(input_path),
        "-o",
        str(ai_path),
        "-n",
        "realesrgan-x4plus",
        "-s",
        str(scale),
        "-t",
        "0",
        "-f",
        "png",
    ]
    process = subprocess.run(
        cmd,
        cwd=str(executable.parent),
        capture_output=True,
        timeout=600,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if process.returncode != 0 or not ai_path.is_file():
        detail = (process.stderr or process.stdout or b"").decode("utf-8", errors="replace")
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise RuntimeError(detail.strip()[:500] or "Real-ESRGAN 处理失败")
    try:
        with Image.open(ai_path) as opened:
            image = opened.convert("RGBA")
            # 输出完整性校验：-t 0 整图处理不会产生切块错位，但仍需确认输出尺寸符合
            # 预期的 源图×scale（防止显存不足导致输出被截断/尺寸异常），不符合则回退 CPU。
            expect_w = probe_w * scale
            expect_h = probe_h * scale
            if image.width < expect_w * 0.9 or image.height < expect_h * 0.9:
                raise RuntimeError(
                    f"AI 超分输出尺寸异常（{image.width}×{image.height}，"
                    f"期望约 {expect_w}×{expect_h}），已回退 CPU 4K"
                )
            target_size = _contain_4k_size(*image.size)
            needs_detail = target_size[0] > image.width or target_size[1] > image.height
            if image.size != target_size:
                image = image.resize(target_size, Image.Resampling.LANCZOS)
            if needs_detail:
                rgb = image.convert("RGB").filter(
                    ImageFilter.UnsharpMask(radius=1.2, percent=110, threshold=3)
                )
                image = Image.merge("RGBA", (*rgb.split(), image.getchannel("A")))
            output_path.parent.mkdir(parents=True, exist_ok=True)
            image.save(output_path, "PNG", optimize=True)
            return image.size
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def asset_gen_enhance(run_id: str, relative: str) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    result = _asset_gen_result(state)
    base = _asset_image_candidate(result, relative)
    if not base:
        return {"ok": False, "error": "先选择一张资产图片"}
    source = _candidate_source(base)
    if not source:
        return {"ok": False, "error": "找不到要处理的原图"}
    try:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        candidate_id = f"enhance4k_{stamp}_{uuid.uuid4().hex[:6]}"
        work = (
            _asset_gen_dir(run_id)
            / "enhance"
            / _safe_asset_part(str(base.get("entity_type") or "asset"))
            / f"{_safe_asset_part(str(base.get('name') or 'asset'))}_{candidate_id}.png"
        )
        gpu_available, gpu_detail = _gpu_upscale_available()
        try:
            from PIL import Image as _ProbeImage

            with _ProbeImage.open(source) as _probe:
                source_long_edge = max(_probe.size)
        except Exception:
            source_long_edge = 0
        mode = "cpu_4k"
        fallback_reason = ""
        if gpu_available and 0 < source_long_edge < 3840:
            try:
                output_size = _gpu_upscale_4k(source, work)
                mode = "ai_gpu_4k"
            except Exception as exc:
                fallback_reason = str(exc)
                output_size = _cpu_upscale_4k(source, work)
        else:
            fallback_reason = (
                f"源图长边 {source_long_edge}px 已达 4K，使用 CPU 4K 细节增强"
                if gpu_available
                else gpu_detail
            )
            output_size = _cpu_upscale_4k(source, work)
        candidate = _append_edited_asset_candidate(
            run_id,
            state,
            result,
            base,
            work,
            candidate_id,
            "enhance",
            instruction=(
                "AI GPU 4K 超分辨率（保留构图）"
                if mode == "ai_gpu_4k"
                else "CPU 4K 高清增强（保留构图）"
            ),
            original_rel=relative,
            enhance_mode=mode,
            output_width=output_size[0],
            output_height=output_size[1],
            fallback_reason=fallback_reason[:500],
        )
    except Exception as exc:
        return {"ok": False, "error": f"高清降噪失败：{exc}"}
    _add_event(
        state,
        "assistant",
        (
            f"「{base.get('name')}」已完成 AI GPU 4K 超分，新图已回到候选区。"
            if mode == "ai_gpu_4k"
            else f"「{base.get('name')}」已完成 CPU 4K 高清增强，新图已回到候选区。"
        ),
        stage="asset_gen",
        kind="stage",
        data={"status": "needs_confirmation", "images": [candidate]},
    )
    _save(state)
    return {
        "ok": True,
        "state": state,
        "candidate": candidate,
        "mode": mode,
        "size": {"width": output_size[0], "height": output_size[1]},
        "fallback_reason": fallback_reason,
    }


def _photoshop_executable() -> Path | None:
    # 1) 显式配置优先：设置 WORKFLOW_PHOTOSHOP 即直接采用（不再执行下面的防盗版拦截，
    #    便于用户把 Photoshop 装在非标准盘符/目录时手动指定）。
    configured = str(os.environ.get("WORKFLOW_PHOTOSHOP") or "").strip()
    if configured:
        cfg = Path(configured)
        if not cfg.is_file() and cfg.is_dir():
            cfg = cfg / "Photoshop.exe"
        if cfg.is_file():
            return cfg
    candidates: list[Path] = []
    for root in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
        if not root:
            continue
        candidates.extend(
            sorted(
                Path(root).glob("Adobe/Adobe Photoshop */Photoshop.exe"),
                reverse=True,
            )
        )
    # 2) 扫描常见安装盘符下的 Adobe 目录（Photoshop 可能安装在 D:/E: 等非系统盘，
    #    例如 D:\Adobe\Adobe Photoshop 2025）。
    for drive in ("C:", "D:", "E:", "F:"):
        adobe = Path(f"{drive}/Adobe")
        if not adobe.is_dir():
            continue
        candidates.extend(
            sorted(adobe.glob("Adobe Photoshop */Photoshop.exe"), reverse=True)
        )
    located = shutil.which("Photoshop.exe")
    if located:
        candidates.append(Path(located))
    blocked_markers = ("易和谐", "一键安装激活", "破解", "crack", "patch")
    for path in candidates:
        if not path.is_file():
            continue
        lower = str(path).lower()
        if any(marker.lower() in lower for marker in blocked_markers):
            continue
        return path
    return None


def _photoshop_token_prefix(session: dict) -> str:
    return f"PS_{session.get('token') or ''}_"


def _photoshop_session_key(session: dict) -> str:
    return f"{session.get('entity_type') or ''}:{session.get('name') or ''}"


def _photoshop_saved_artifact(session: dict) -> tuple[Path, int] | None:
    """返回本次 PS 会话中最新保存的文件（PSD/PNG/JPG 等），没有则返回 None。"""
    work = Path(str(session.get("work_path") or ""))
    folder = work.parent
    if not folder.is_dir():
        return None
    prefix = _photoshop_token_prefix(session)
    baseline = int(session.get("original_mtime_ns") or 0)
    newest: tuple[Path, int] | None = None
    for entry in folder.glob(prefix + "*"):
        try:
            if not entry.is_file():
                continue
            mtime = entry.stat().st_mtime_ns
        except OSError:
            continue
        if mtime <= baseline:
            continue
        if newest is None or mtime > newest[1]:
            newest = (entry, mtime)
    return newest


def _photoshop_artifact_to_image(source: Path) -> Path:
    """把 PS 保存的结果转成候选区可用的图片；PSD/TIF 等用 Pillow 导出 PNG。"""
    suffix = source.suffix.lower()
    if suffix in IMAGE_SUFFIXES:
        return source
    try:
        from PIL import Image  # type: ignore
    except Exception as exc:  # pragma: no cover - Pillow 随服务一起安装
        raise RuntimeError("缺少 Pillow，无法读取 PS 保存的 PSD") from exc
    target = source.with_name(f"{source.stem}__ps.png")
    with Image.open(source) as image:
        image.convert("RGB").save(target, format="PNG")
    return target


def _photoshop_artifact_differs(session: dict, artifact: Path) -> bool:
    """判断 PS 保存的结果是否真的改了画面；只是另存一份原图时返回 False。"""
    work = Path(str(session.get("work_path") or ""))
    if not work.is_file():
        return True
    try:
        if artifact.resolve() == work.resolve():
            # 直接覆盖工作副本时无法再拿到原图，按已修改处理。
            return True
    except OSError:
        return True
    try:
        image = _photoshop_artifact_to_image(artifact)
        from PIL import Image, ImageChops  # type: ignore

        with Image.open(image) as edited, Image.open(work) as original:
            first = edited.convert("RGB")
            second = original.convert("RGB")
            if first.size != second.size:
                return True
            return ImageChops.difference(first, second).getbbox() is not None
    except Exception:
        return True


def _photoshop_remove_session_files(session: dict) -> None:
    try:
        work = Path(str(session.get("work_path") or ""))
        folder = work.parent
        prefix = _photoshop_token_prefix(session)
        if not folder.is_dir():
            return
        for entry in folder.glob(prefix + "*"):
            try:
                if entry.is_file():
                    entry.unlink()
            except OSError:
                continue
    except Exception:
        return


def _photoshop_session_rank(session: dict) -> tuple[int, str]:
    return (
        1 if _photoshop_saved_artifact(session) else 0,
        str(session.get("opened_at") or ""),
    )


def _photoshop_active_sessions(result: dict) -> list[dict]:
    """返回每个资产当前有效的 PS 会话，并清掉同一资产的重复僵尸会话。"""
    sessions = result.get("photoshop_sessions") or []
    best: dict[str, dict] = {}
    for item in sessions:
        if item.get("status") != "open":
            continue
        key = _photoshop_session_key(item)
        current = best.get(key)
        if current is None or _photoshop_session_rank(item) > _photoshop_session_rank(current):
            best[key] = item
    keep = {str(item.get("token") or "") for item in best.values()}
    kept: list[dict] = []
    removed: list[dict] = []
    for item in sessions:
        if item.get("status") == "open" and str(item.get("token") or "") not in keep:
            removed.append(item)
            continue
        kept.append(item)
    if removed:
        result["photoshop_sessions"] = kept
        for item in removed:
            if _photoshop_saved_artifact(item) is None:
                _photoshop_remove_session_files(item)
    return list(best.values())


def _photoshop_process_state() -> tuple[bool, bool]:
    """返回 (检测是否成功, Photoshop 是否在运行)。"""
    try:
        completed = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq Photoshop.exe", "/NH"],
            capture_output=True,
            timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        return False, False
    if completed.returncode != 0:
        return False, False
    text = (completed.stdout or b"").decode("utf-8", errors="replace").lower()
    return True, "photoshop.exe" in text


def asset_gen_photoshop_open(run_id: str, relative: str) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    photoshop = _photoshop_executable()
    if not photoshop:
        return {
            "ok": False,
            "error": "没有检测到已安装的正版 Photoshop；通过 Adobe Creative Cloud 安装后可直接使用",
        }
    result = _asset_gen_result(state)
    base = _asset_image_candidate(result, relative)
    if not base:
        return {"ok": False, "error": "先选择一张资产图片"}
    source = _candidate_source(base)
    if not source:
        return {"ok": False, "error": "找不到要编辑的原图"}

    # 这张图已有未完成的 PS 会话时直接复用，避免反复点“PS 编辑”产生僵尸会话。
    existing = next(
        (
            item
            for item in _photoshop_active_sessions(result)
            if item.get("relative") == relative
            and Path(str(item.get("work_path") or "")).is_file()
        ),
        None,
    )
    if existing:
        _save(state)
        if _photoshop_saved_artifact(existing) is not None:
            return {
                "ok": True,
                "token": existing.get("token"),
                "name": existing.get("name") or base.get("name"),
                "reused": True,
                "saved": True,
            }
        try:
            subprocess.Popen(
                [str(photoshop), str(existing.get("work_path"))], close_fds=True
            )
        except Exception as exc:
            return {"ok": False, "error": f"启动 Photoshop 失败：{exc}"}
        return {
            "ok": True,
            "token": existing.get("token"),
            "name": existing.get("name") or base.get("name"),
            "reused": True,
            "saved": False,
        }

    token = uuid.uuid4().hex[:12]
    folder = (
        _asset_gen_dir(run_id)
        / "photoshop"
        / _safe_asset_part(str(base.get("entity_type") or "asset"))
        / _safe_asset_part(str(base.get("name") or "asset"))
    )
    folder.mkdir(parents=True, exist_ok=True)
    work = folder / f"PS_{token}_{_safe_asset_part(source.stem)}{source.suffix or '.png'}"
    shutil.copy2(source, work)
    session = {
        "token": token,
        "relative": relative,
        "work_path": str(work),
        "entity_type": base.get("entity_type"),
        "entity_id": base.get("entity_id"),
        "name": base.get("name"),
        "opened_at": _now(),
        "original_mtime_ns": work.stat().st_mtime_ns,
        "status": "open",
    }
    sessions = result.setdefault("photoshop_sessions", [])
    sessions.append(session)
    _save(state)
    try:
        subprocess.Popen([str(photoshop), str(work)], close_fds=True)
    except Exception as exc:
        sessions.remove(session)
        _save(state)
        return {"ok": False, "error": f"启动 Photoshop 失败：{exc}"}
    return {"ok": True, "token": token, "name": base.get("name"), "saved": False}


def asset_gen_photoshop_sessions(run_id: str) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    result = _asset_gen_result(state)
    before = len(result.get("photoshop_sessions") or [])
    active = _photoshop_active_sessions(result)
    if len(result.get("photoshop_sessions") or []) != before:
        _save(state)
    running_known, running = _photoshop_process_state()
    items = []
    for session in active:
        artifact = _photoshop_saved_artifact(session)
        changed = None
        if artifact and running_known and not running:
            changed = _photoshop_artifact_differs(session, artifact[0])
        items.append(
            {
                "token": session.get("token"),
                "relative": session.get("relative"),
                "entity_type": session.get("entity_type"),
                "entity_id": session.get("entity_id"),
                "name": session.get("name"),
                "opened_at": session.get("opened_at"),
                "saved": bool(artifact),
                "changed": changed,
            }
        )
    return {
        "ok": True,
        "photoshop_running": running,
        "running_known": running_known,
        "sessions": items,
    }


def asset_gen_photoshop_cancel(run_id: str, token: str) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    result = _asset_gen_result(state)
    sessions = result.get("photoshop_sessions") or []
    session = next((item for item in sessions if item.get("token") == token), None)
    if session:
        result["photoshop_sessions"] = [
            item for item in sessions if item.get("token") != token
        ]
        _photoshop_remove_session_files(session)
        _save(state)
    return {"ok": True, "state": state, "cancelled": bool(session)}


def asset_gen_photoshop_collect(run_id: str, token: str) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    result = _asset_gen_result(state)
    sessions = result.get("photoshop_sessions") or []
    session = next(
        (item for item in sessions if item.get("token") == token),
        None,
    )
    if not session or session.get("status") != "open":
        return {
            "ok": False,
            "error": "PS 编辑会话已失效，请重新打开",
            "code": "session_missing",
        }
    artifact = _photoshop_saved_artifact(session)
    if not artifact:
        return {
            "ok": False,
            "error": "还没有检测到保存结果。请在 Photoshop 中按 Ctrl+S，或“另存为”PSD/PNG 后再收回",
            "code": "no_save",
        }
    if not _photoshop_artifact_differs(session, artifact[0]):
        result["photoshop_sessions"] = [
            item for item in sessions if item.get("token") != token
        ]
        _photoshop_remove_session_files(session)
        _save(state)
        return {"ok": True, "state": state, "skipped": "no_change"}
    source, _mtime = artifact
    try:
        image_source = _photoshop_artifact_to_image(source)
    except Exception as exc:
        return {
            "ok": False,
            "error": f"读取 PS 保存结果失败：{exc}",
            "code": "convert_failed",
        }
    candidate_id = f"photoshop_{token}"
    candidate = _append_edited_asset_candidate(
        run_id,
        state,
        result,
        session,
        image_source,
        candidate_id,
        "photoshop",
        original_rel=session.get("relative"),
    )
    result["photoshop_sessions"] = [
        item for item in sessions if item.get("token") != token
    ]
    _add_event(
        state,
        "assistant",
        f"「{session.get('name')}」的 PS 修改已收回候选区。",
        stage="asset_gen",
        kind="stage",
        data={"status": "needs_confirmation", "images": [candidate]},
    )
    _save(state)
    return {"ok": True, "state": state, "candidate": candidate}


def asset_gen_quick_modify(run_id: str, relative: str, instruction: str) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    text = (instruction or "").strip()
    if not text:
        return {"ok": False, "error": "返修要求为空"}
    result = _asset_gen_result(state)
    candidate = next(
        (item for item in (result.get("candidates") or []) if item.get("rel") == relative),
        None,
    )
    if not candidate:
        candidate = next(
            (item for item in (result.get("user_final") or []) if item.get("rel") == relative),
            None,
        )
    if not candidate:
        return {"ok": False, "error": "先选择一张生资产图片"}
    entity_type = candidate.get("entity_type")
    name = candidate.get("name")
    entity = _find_entity(entity_type or "", name or "")
    entity_id = (
        candidate.get("entity_id")
        or (entity or {}).get({
            "character": "character_id",
            "location": "location_id",
            "item": "item_id",
        }.get(entity_type, "entity_id"))
    )
    if not entity_id:
        return {"ok": False, "error": "找不到图片对应的字字动画实体"}
    source = _candidate_source(candidate)
    if not source:
        return {"ok": False, "error": "找不到返修底图"}
    try:
        project = zizi.project_path(state.get("drama") or "")
        usable = source
        if project:
            try:
                in_candidates = source.resolve().is_relative_to(
                    (project / "pipeline_entity_candidates").resolve()
                )
            except OSError:
                in_candidates = False
            if not in_candidates:
                usable = Path(
                    zizi.import_candidate_image(
                        state.get("drama") or "",
                        entity_type,
                        str(entity_id),
                        str(source),
                    )
                )
        update = zizi.set_entity_image(entity_type, str(entity_id), str(usable))
        if not update.get("success"):
            return {
                "ok": False,
                "error": "设置返修底图失败",
                "detail": update.get("error") or update,
            }
        submitted = zizi.submit_entity_quick_modify(entity_type, str(entity_id), text)
    except Exception as exc:
        return {"ok": False, "error": f"提交字字动画返修失败：{exc}"}
    job_id = submitted.get("job_id")
    if not job_id:
        return {"ok": False, "error": "字字动画没有返回返修任务", "detail": submitted}
    repair_jobs = result.get("repair_jobs") or []
    repair_jobs.append(
        {
            "job_id": job_id,
            "entity_type": entity_type,
            "entity_id": str(entity_id),
            "name": name,
            "instruction": text,
            "source_rel": relative,
            "source_path": str(source),
            "submitted_at": _now(),
        }
    )
    result["repair_jobs"] = repair_jobs
    result["last_repair"] = {"instruction": text, "name": name, "job_id": job_id}
    _set_stage(state, "asset_gen", "running", result)
    _add_event(state, "user", f"返修「{name}」：{text}", stage="asset_gen", kind="chat")
    _add_event(
        state,
        "assistant",
        f"已把「{name}」提交给字字动画返修，出图后会自动显示。",
        stage="asset_gen",
        kind="stage",
        data={"status": "running"},
    )
    _save(state)
    return {"ok": True, "state": state, "result": result, "job_id": job_id}


def blueprint() -> dict:
    try:
        data = json.loads(BLUEPRINT_FILE.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"ok": False, "error": f"工作流蓝图读取失败：{exc}"}
    return {"ok": True, **data}


def _run_tool(cmd: list[str], timeout: int = 300, cwd: Path | None = None) -> dict:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    result = subprocess.run(
        cmd,
        cwd=str(cwd or TOOLS),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=timeout,
    )
    return {
        "returncode": result.returncode,
        "stdout": result.stdout,
        "stderr": result.stderr,
    }


def _list_txt(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [
        {"name": item.name, "bytes": item.stat().st_size}
        for item in sorted(path.glob("*.txt"))
    ]


def _sync_episode(state: dict, files: list[dict]) -> None:
    numbers = []
    for item in files:
        match = re.search(r"-(\d{2,3})\.txt$", str(item.get("name") or ""))
        if match and match.group(1) != "00":
            numbers.append(match.group(1))
    if numbers and state.get("selected_episode") not in numbers:
        state["selected_episode"] = numbers[0]


def _storyboard_file(state: dict, ep_num: int) -> Path:
    base = Path(state["paths"]["storyboard_dir"])
    plain = base / f"{state['drama']}-{ep_num}-分镜.txt"
    padded = base / f"{state['drama']}-{ep_num:02d}-分镜.txt"
    if plain.exists():
        return plain
    if padded.exists():
        return padded
    return plain


def _copy_to_project(state: dict) -> list[str]:
    created = []
    for key in ("script_dir", "raw_dir", "asset_manifest_dir", "storyboard_dir"):
        path = Path(state["paths"][key])
        if not path.exists():
            path.mkdir(parents=True, exist_ok=True)
            created.append(str(path))
    return created


def _safe_write(target: str, content: str, run_id: str) -> dict:
    run_dir = _run_dir(run_id)
    staging = run_dir / "staging"
    staging.mkdir(parents=True, exist_ok=True)
    temp = staging / (
        f"write_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}.txt"
    )
    temp.write_text(content, encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            str(config.SAFE_WRITE),
            "--target",
            target,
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
        "stdout": result.stdout,
        "stderr": result.stderr,
    }


def _json_object_text(text: str) -> str:
    start = text.find("{")
    if start < 0:
        raise ValueError("没有找到 JSON 对象")
    body = text[start:]
    try:
        _, end = json.JSONDecoder().raw_decode(body)
        return body[:end]
    except Exception:
        return body.split("```", 1)[0].rstrip()


def _repair_json_text(raw: str) -> str:
    text = raw.strip()
    stack: list[str] = []
    in_string = False
    escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        else:
            if char == '"':
                in_string = True
            elif char in "{[":
                stack.append(char)
            elif char in "}]":
                if not stack:
                    raise ValueError("JSON 括号不匹配")
                stack.pop()
    if in_string:
        text += '"'
    text = text.rstrip()
    while text.endswith(",") or text.endswith(":"):
        text = text[:-1].rstrip()
    for opener in reversed(stack):
        text += "}" if opener == "{" else "]"
    return text


def _parse_asset_json(text: str) -> tuple[dict, bool]:
    raw = _json_object_text(text)
    try:
        return json.loads(raw), False
    except json.JSONDecodeError:
        return json.loads(_repair_json_text(raw)), True


def _asset_counts_from_text(text: str) -> dict:
    try:
        data, repaired = _parse_asset_json(text)
        counts = {
            "人物": len(data.get("人物设定") or []),
            "场景": len(data.get("场景设定") or []),
            "道具": len(data.get("道具设定") or []),
            "repaired": repaired,
        }
        counts["total"] = counts["人物"] + counts["场景"] + counts["道具"]
        return counts
    except Exception:
        counts = {
            "人物": len(re.findall(r'"角色名称"\s*:', text)),
            "场景": len(re.findall(r'"场景名称"\s*:', text)),
            "道具": len(re.findall(r'"道具名称"\s*:', text)),
            "repaired": True,
            "parse_error": True,
        }
        counts["total"] = counts["人物"] + counts["场景"] + counts["道具"]
        return counts


def _asset_counts_from_file(path: Path) -> dict:
    try:
        return _asset_counts_from_text(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _normalize_json(text: str) -> str:
    data, _ = _parse_asset_json(text)
    return json.dumps(data, ensure_ascii=False, indent=2)


def _previz_counts(previz_dir: Path, ep: int, data_path: Path) -> dict:
    data = json.loads(data_path.read_text(encoding="utf-8"))
    seg_images = sorted(previz_dir.glob(f"E{ep:02d}_[0-9][0-9].png"))
    scene_images = sorted(previz_dir.glob(f"E{ep:02d}-S*.png"))
    index_image = previz_dir / f"E{ep:02d}_索引.png"
    images = scene_images + seg_images + ([index_image] if index_image.exists() else [])
    ratios = []
    try:
        from PIL import Image

        for image in images:
            width, height = Image.open(image).size
            ratios.append(width / height if height else 0)
    except Exception:
        ratios = []
    all_169 = bool(ratios) and all(abs(ratio - 16 / 9) < 0.002 for ratio in ratios)
    preview_files = []
    for candidate in (index_image, seg_images[0] if seg_images else None, scene_images[0] if scene_images else None):
        if candidate and candidate.exists():
            preview_files.append(candidate.name)
    return {
        "scenes": len(data.get("scenes") or {}),
        "segs": len(data.get("segs") or []),
        "shots": len(data.get("shots") or []),
        "images": len(images),
        "scene_images": len(scene_images),
        "segment_images": len(seg_images),
        "index_image": index_image.exists(),
        "all_16_9": all_169,
        "preview_files": preview_files[:4],
    }


def _previz_prereq_error(state: dict) -> str | None:
    if _stage(state, "assets").get("status") != "done":
        return "先确认资产清单入库，再做白膜预演"
    result = _asset_gen_result(state)
    _asset_group_status(result)
    _auto_approve_passthrough_groups(result)
    groups = result.get("groups") or {}
    if (groups.get("location") or {}).get("status") != "approved":
        return "场景组还没有通过；场景候选图回齐后点「场景先通过」，即可开始白膜预演"
    return None


def _generate_previz(
    run_id: str,
    state: dict,
    ep_num: int,
    progress_stage: str | None = None,
    force: bool = False,
) -> dict:
    error = _previz_prereq_error(state)
    if error:
        return {"ok": False, "error": error}
    episode_file = Path(state["paths"]["script_dir"]) / f"{state['drama']}-{ep_num:02d}.txt"
    if not episode_file.exists():
        return {"ok": False, "error": f"找不到分集剧本：{episode_file.name}"}
    asset_json = Path(state["paths"]["asset_json"])
    if not asset_json.exists():
        return {"ok": False, "error": "找不到已确认的资产清单"}
    for required in (PREVIZ_GEN, PREVIZ_BUILD, CHECK_PREVIZ, PREVIZ_ENGINES[state["style"]]):
        if not required.exists():
            return {"ok": False, "error": f"白膜预演工具缺失：{required.name}"}

    previz_dir = _run_dir(run_id) / "staging" / f"previz_ep{ep_num:02d}"
    data_path = previz_dir / "data" / f"E{ep_num:02d}.json"
    if not force and data_path.exists():
        counts = _previz_counts(previz_dir, ep_num, data_path)
        if counts.get("images") and counts.get("all_16_9"):
            return {
                "ok": True,
                "output_path": str(previz_dir),
                "data_path": str(data_path),
                "episode": ep_num,
                **counts,
                "cached": True,
            }

    if previz_dir.exists():
        shutil.rmtree(previz_dir)
    (previz_dir / "data").mkdir(parents=True, exist_ok=True)
    shutil.copy2(PREVIZ_BUILD, previz_dir / "build_previs_all.py")
    shutil.copy2(PREVIZ_ENGINES[state["style"]], previz_dir / "previs_engine.py")

    def progress(step: str, percent: int, message: str) -> None:
        if progress_stage:
            _set_progress(run_id, progress_stage, step, percent, message)

    progress("script", 8, f"读取第 {ep_num:02d} 集剧本与资产清单")
    gen = _run_tool(
        [
            sys.executable,
            str(PREVIZ_GEN),
            "--script",
            str(episode_file),
            "--assets",
            str(asset_json),
            "--out",
            str(data_path),
            "--ep",
            str(ep_num),
            "--style",
            state["style"],
        ],
        cwd=PREVIZ_TOOLS,
    )
    if gen["returncode"] != 0:
        return {
            "ok": False,
            "error": "预演数据生成失败",
            "stdout": gen["stdout"],
            "stderr": gen["stderr"],
        }

    progress("check", 42, "校验场景 / 段 / 镜 / 时长")
    check = _run_tool([sys.executable, str(CHECK_PREVIZ), str(data_path)], cwd=TOOLS)
    if check["returncode"] != 0:
        return {
            "ok": False,
            "error": "预演数据校验未通过",
            "stdout": check["stdout"],
            "stderr": check["stderr"],
        }

    progress("render", 62, "渲染场景图 / 段图 / 索引")
    build = _run_tool(
        [sys.executable, str(previz_dir / "build_previs_all.py"), str(ep_num)],
        cwd=previz_dir,
        timeout=900,
    )
    if build["returncode"] != 0:
        return {
            "ok": False,
            "error": "白膜图片渲染失败",
            "stdout": build["stdout"],
            "stderr": build["stderr"],
        }

    progress("verify", 94, "校验 16:9 与输出数量")
    counts = _previz_counts(previz_dir, ep_num, data_path)
    if not counts.get("all_16_9"):
        return {
            "ok": False,
            "error": "有输出图片不是严格 16:9",
            "stdout": build["stdout"],
            "stderr": build["stderr"],
            **counts,
        }
    return {
        "ok": True,
        "output_path": str(previz_dir),
        "data_path": str(data_path),
        "episode": ep_num,
        "stdout": build["stdout"],
        "stderr": build["stderr"],
        **counts,
    }


def _episode_numbers(state: dict) -> list[int]:
    script_dir = Path(state["paths"]["script_dir"])
    numbers = []
    if script_dir.exists():
        for path in script_dir.glob(f"{state['drama']}-*.txt"):
            match = re.search(r"-(\d{2,3})\.txt$", path.name)
            if match and match.group(1) != "00":
                numbers.append(int(match.group(1)))
    return sorted(set(numbers))


def _storyboard_batch_dir(run_id: str) -> Path:
    return _run_dir(run_id) / "staging" / "storyboard_batch"


def _storyboard_batch_file(run_id: str) -> Path:
    return _run_dir(run_id) / "storyboard_batch.json"


def _write_storyboard_batch(run_id: str, batch: dict) -> None:
    path = _storyboard_batch_file(run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(batch, ensure_ascii=False, indent=2)
    last_error = None
    for attempt in range(8):
        temp = path.with_name(
            f".{path.name}.{os.getpid()}.{threading.get_ident()}."
            f"{uuid.uuid4().hex[:8]}.tmp"
        )
        try:
            temp.write_text(payload, encoding="utf-8")
            os.replace(temp, path)
            return
        except OSError as exc:
            last_error = exc
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
            time.sleep(0.05 * (attempt + 1))
    if last_error:
        raise last_error


def _storyboard_result_ok(item: dict) -> bool:
    if not item.get("ok"):
        return False
    staging_path = str(item.get("staging_path") or "").strip()
    return bool(staging_path and Path(staging_path).is_file())


def _storyboard_batch_counts(batch: dict) -> dict:
    results = batch.get("results") or {}
    total = max(int(batch.get("total") or 0), len(results))
    success = sum(1 for item in results.values() if _storyboard_result_ok(item))
    failed = sum(1 for item in results.values() if not _storyboard_result_ok(item))
    completed = len(results)
    return {
        "total": total,
        "completed": completed,
        "success": success,
        "failed": failed,
        "remaining": max(total - success, 0),
    }


def _normalize_storyboard_batch(batch: dict) -> bool:
    if not batch or batch.get("status") == "running":
        return False
    before = json.dumps(batch, ensure_ascii=False, sort_keys=True)
    counts = _storyboard_batch_counts(batch)
    batch.update(counts)
    if (
        batch.get("status") == "needs_confirmation"
        and counts["completed"] < counts["total"]
    ):
        batch["status"] = "error"
        batch["interrupted"] = True
        batch["error"] = (
            "批量出分镜未全部完成；"
            f"已保留 {counts['success']}/{counts['total']} 集，"
            f"可继续剩余 {counts['remaining']} 集。"
        )
    interrupted = bool(
        batch.get("status") == "error"
        and counts["completed"] < counts["total"]
        and (batch.get("error") or batch.get("interrupted"))
    )
    batch["interrupted"] = interrupted
    if interrupted and "控制台重启" in str(batch.get("error") or ""):
        batch["interrupt_reason"] = "控制台重启"
        batch["error"] = (
            "控制台重启，批量出分镜已中断；"
            f"已保留 {counts['success']}/{counts['total']} 集，"
            f"可继续剩余 {counts['remaining']} 集。"
        )
    elif not interrupted:
        batch.pop("interrupt_reason", None)
    return json.dumps(batch, ensure_ascii=False, sort_keys=True) != before


def _storyboard_batch_age(batch: dict) -> float:
    try:
        updated = datetime.fromisoformat(str(batch.get("updated_at") or ""))
        return max(0.0, (datetime.now().astimezone() - updated).total_seconds())
    except Exception:
        return float("inf")


def _reconcile_storyboard_batch_files(
    run_id: str,
    batch: dict,
    state: dict | None = None,
) -> bool:
    if not batch or batch.get("status") not in {
        "running",
        "error",
        "needs_confirmation",
    }:
        return False
    if (
        batch.get("status") == "needs_confirmation"
        and int(batch.get("completed") or 0) >= int(batch.get("total") or 0)
    ):
        return False
    state = state or _load(run_id)
    if not state:
        return False
    results = batch.setdefault("results", {})
    changed = False
    added = 0
    last_added = None
    allowed_episodes = {
        int(episode)
        for episode in (batch.get("episodes") or [])
        if str(episode).strip().lstrip("-").isdigit()
    }
    try:
        started_ts = datetime.fromisoformat(
            str(batch.get("started_at") or "")
        ).timestamp()
    except Exception:
        started_ts = 0
    root = _storyboard_batch_dir(run_id)
    for path in sorted(root.glob("*.txt")):
        match = re.search(r"-(\d{2,3})-分镜\.txt$", path.name)
        if not match:
            continue
        try:
            stat = path.stat()
            if time.time() - stat.st_mtime < 2:
                continue
            if started_ts and stat.st_mtime + 2 < started_ts:
                continue
            content = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if len(content) < 200:
            continue
        episode = int(match.group(1))
        if allowed_episodes and episode not in allowed_episodes:
            continue
        key = str(episode)
        item = results.get(key)
        if item and item.get("ok"):
            if int(item.get("chars") or 0) != len(content):
                item["chars"] = len(content)
                changed = True
            continue
        results[key] = {
            "ok": True,
            "episode": episode,
            "chars": len(content),
            "model": batch.get("model") or "",
            "staging_path": str(path),
            "generated_at": datetime.fromtimestamp(stat.st_mtime)
            .astimezone()
            .isoformat(timespec="seconds"),
            "recovered": True,
        }
        changed = True
        added += 1
        last_added = episode
    if not changed:
        return False
    counts = _storyboard_batch_counts(batch)
    batch.update(counts)
    if last_added is not None and batch.get("status") == "running":
        batch["current"] = last_added
    if (
        batch.get("status") in {"running", "error"}
        and counts["completed"] >= counts["total"]
    ):
        batch["status"] = "needs_confirmation" if counts["success"] else "error"
        batch["current"] = None
        batch["finished_at"] = _now()
    batch["updated_at"] = _now()
    _normalize_storyboard_batch(batch)
    _write_storyboard_batch(run_id, batch)
    state["storyboard_batch"] = batch
    stage = _stage(state, "storyboard")
    stage_error = batch.get("error") if batch.get("status") == "error" else None
    if stage.get("status") != batch.get("status") or stage.get("error") != stage_error:
        _set_stage(
            state,
            "storyboard",
            batch.get("status"),
            _storyboard_batch_summary(batch),
            stage_error,
        )
    if added:
        _add_event(
            state,
            "assistant",
            f"已从 staging 补录 {added} 集分镜；当前成功 {counts['success']}，"
            f"剩余 {counts['remaining']}。",
            stage="storyboard",
            kind="stage",
            data={
                "batch": True,
                "status": batch.get("status"),
                "recovered": True,
            },
        )
    _save(state)
    return True


def read_storyboard_batch(run_id: str) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    path = _storyboard_batch_file(run_id)
    if path.exists():
        try:
            batch = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            batch = state.get("storyboard_batch") or {}
    else:
        batch = state.get("storyboard_batch") or {}
    if (
        batch.get("status") in {"running", "error"}
        or (
            batch.get("status") == "needs_confirmation"
            and int(batch.get("completed") or 0) < int(batch.get("total") or 0)
        )
    ) and _storyboard_batch_age(batch) >= 6:
        _reconcile_storyboard_batch_files(run_id, batch, state)
    if _normalize_storyboard_batch(batch):
        try:
            _write_storyboard_batch(run_id, batch)
        except Exception:
            pass
    return {"ok": True, "batch": batch}


def _storyboard_batch_summary(batch: dict) -> dict:
    results = batch.get("results") or {}
    successful = [
        item
        for item in results.values()
        if item.get("ok") and item.get("staging_path") and Path(item["staging_path"]).is_file()
    ]
    failed = [item for item in results.values() if not item.get("ok")]
    return {
        "batch": True,
        "total": int(batch.get("total") or 0),
        "completed": int(batch.get("completed") or 0),
        "count": len(successful),
        "success": len(successful),
        "failed": len(failed),
        "chars": sum(int(item.get("chars") or 0) for item in successful),
        "episodes": sorted(int(item["episode"]) for item in successful if item.get("episode")),
        "status": batch.get("status"),
        "remaining": int(batch.get("remaining") or max(int(batch.get("total") or 0) - len(successful), 0)),
        "interrupted": bool(batch.get("interrupted")),
    }


def start_previz_batch(run_id: str, episodes: list[int] | None = None) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    reservation = _FLOW.reserve(run_id, "previz_batch", label="批量白膜预演")
    if not reservation.get("ok"):
        return reservation
    error = _previz_prereq_error(state)
    if error:
        _FLOW.release(run_id, "previz_batch")
        return {"ok": False, "error": error}
    batch = state.get("previz_batch") or {}
    if batch.get("status") == "running":
        _FLOW.release(run_id, "previz_batch")
        return {"ok": False, "error": "批量白膜预演已经在运行"}
    available = _episode_numbers(state)
    if episodes:
        selected = [int(ep) for ep in episodes if int(ep) in available]
    else:
        selected = available
    if not selected:
        _FLOW.release(run_id, "previz_batch")
        return {"ok": False, "error": "没有可生成的分集"}
    previous = state.get("previz_batch") or {}
    state["previz_batch"] = {
        "status": "running",
        "total": len(selected),
        "completed": 0,
        "current": selected[0],
        "success": 0,
        "failed": 0,
        "results": {},
        "confirmed": False,
        "started_at": _now(),
        "updated_at": _now(),
        "missing_asset_rerun_done": previous.get("missing_asset_rerun_done") or [],
        "asset_dirty_episodes": previous.get("asset_dirty_episodes") or [],
    }
    _add_event(
        state,
        "assistant",
        f"开始批量白膜预演：共 {len(selected)} 集。",
        kind="system",
        data={"batch": True},
    )
    _save(state)
    submitted = _FLOW.start_reserved(
        reservation["job"],
        _previz_batch_worker,
        args=(run_id, selected),
    )
    if not submitted.get("ok"):
        state["previz_batch"]["status"] = "error"
        state["previz_batch"]["error"] = submitted.get("error")
        state["previz_batch"]["updated_at"] = _now()
        _save(state)
        return submitted
    return {"ok": True, "batch": state["previz_batch"]}


def rerun_missing_asset_previz(run_id: str, episodes: list[int] | None = None) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    reservation = _FLOW.reserve(run_id, "previz_batch", label="批量白膜预演")
    if not reservation.get("ok"):
        return reservation
    report = scan_storyboard_missing_assets(run_id, notify=False)
    state = _load(run_id) or state
    unresolved = [
        item
        for item in report.get("items") or []
        if item.get("status") in {"pending", "waiting_final"}
    ]
    if unresolved:
        _FLOW.release(run_id, "previz_batch")
        return {
            "ok": False,
            "error": (
                f"还有 {len(unresolved)} 项缺资产未补录或未出终稿；"
                "先完成回补资产生图并选终稿"
            ),
            "report": report,
        }
    selected = [
        int(episode)
        for episode in (episodes or report.get("affected_episodes") or [])
    ]
    selected = sorted(set(selected))
    if not selected:
        _FLOW.release(run_id, "previz_batch")
        return {
            "ok": False,
            "error": "没有受缺资产影响的预演集",
            "report": report,
        }
    available = set(_episode_numbers(state))
    selected = [episode for episode in selected if episode in available]
    if not selected:
        _FLOW.release(run_id, "previz_batch")
        return {
            "ok": False,
            "error": "受影响的分集不存在",
            "report": report,
        }
    batch = state.get("previz_batch") or {}
    if batch.get("status") == "running":
        _FLOW.release(run_id, "previz_batch")
        return {"ok": False, "error": "批量白膜预演已经在运行"}
    old_results = {
        key: item
        for key, item in (batch.get("results") or {}).items()
        if item.get("ok")
        and int(item.get("episode") or 0) not in selected
    }
    selected_results = {
        str(episode): {
            "ok": False,
            "episode": episode,
            "error": "正在重跑受缺资产影响的预演",
        }
        for episode in selected
    }
    total = len(old_results) + len(selected_results)
    selected_set = {int(episode) for episode in selected}
    done_before = {
        int(episode)
        for episode in (batch.get("missing_asset_rerun_done") or [])
    }
    dirty_before = {
        int(episode)
        for episode in (batch.get("asset_dirty_episodes") or [])
    }
    rerunning_dirty = sorted(dirty_before & selected_set)
    dirty_remaining = sorted(dirty_before - selected_set)
    state["previz_batch"] = {
        "status": "running",
        "total": total,
        "completed": len(old_results),
        "current": selected[0],
        "success": len(old_results),
        "failed": 0,
        "results": {**old_results, **selected_results},
        "confirmed": False,
        "started_at": _now(),
        "updated_at": _now(),
        "resumed": True,
        "missing_asset_rerun": selected,
        "missing_asset_rerun_done": sorted(done_before - selected_set),
        "asset_dirty_episodes": dirty_remaining,
        "asset_rerun_episodes": rerunning_dirty,
    }
    _add_event(
        state,
        "assistant",
        f"缺资产终稿已齐，开始重跑受影响白膜预演：{len(selected)} 集。"
        "其他已完成预演保留。",
        stage="previz",
        kind="stage",
        data={"status": "running", "episodes": selected},
    )
    _save(state)
    submitted = _FLOW.start_reserved(
        reservation["job"],
        _previz_batch_worker,
        args=(run_id, selected),
    )
    if not submitted.get("ok"):
        state["previz_batch"]["status"] = "error"
        state["previz_batch"]["error"] = submitted.get("error")
        state["previz_batch"]["updated_at"] = _now()
        _save(state)
        return submitted
    return {"ok": True, "batch": state["previz_batch"], "episodes": selected}


def _previz_batch_worker(run_id: str, episodes: list[int]) -> None:
    for ep in episodes:
        try:
            state = _load(run_id)
            if not state:
                return
            batch = state.setdefault("previz_batch", {})
            batch["current"] = ep
            batch["updated_at"] = _now()
            _save(state)
            _FLOW.heartbeat(
                run_id,
                "previz_batch",
                {
                    "current": ep,
                    "completed": batch.get("completed", 0),
                    "total": batch.get("total", 0),
                    "success": batch.get("success", 0),
                    "failed": batch.get("failed", 0),
                },
            )
            result = _generate_previz(run_id, state, ep, progress_stage=None, force=False)
            state = _load(run_id) or state
            batch = state.setdefault("previz_batch", {})
            batch["results"][str(ep)] = {
                "ok": bool(result.get("ok")),
                "error": result.get("error"),
                "episode": ep,
                "scenes": result.get("scenes", 0),
                "segs": result.get("segs", 0),
                "shots": result.get("shots", 0),
                "images": result.get("images", 0),
                "all_16_9": result.get("all_16_9", False),
                "output_path": result.get("output_path"),
                "data_path": result.get("data_path"),
                "preview_files": result.get("preview_files", []),
                "cached": result.get("cached", False),
            }
            if result.get("ok"):
                report = state.get("storyboard_missing") or {}
                affected = {
                    int(episode)
                    for episode in (report.get("affected_episodes") or [])
                    if str(episode).strip().lstrip("-").isdigit()
                }
                rerun = {
                    int(episode)
                    for episode in (batch.get("missing_asset_rerun") or [])
                }
                if ep in affected or ep in rerun:
                    done = {
                        int(episode)
                        for episode in (
                            batch.get("missing_asset_rerun_done") or []
                        )
                    }
                    done.add(ep)
                    batch["missing_asset_rerun_done"] = sorted(done)
                dirty = {
                    int(episode)
                    for episode in (batch.get("asset_dirty_episodes") or [])
                }
                if ep in dirty:
                    batch["asset_dirty_episodes"] = sorted(dirty - {ep})
            batch["completed"] = int(batch.get("completed") or 0) + 1
            if result.get("ok"):
                batch["success"] = int(batch.get("success") or 0) + 1
            else:
                batch["failed"] = int(batch.get("failed") or 0) + 1
            batch["updated_at"] = _now()
            _save(state)
        except Exception as exc:
            state = _load(run_id)
            if not state:
                return
            batch = state.setdefault("previz_batch", {})
            batch["results"][str(ep)] = {"ok": False, "error": str(exc), "episode": ep}
            batch["completed"] = int(batch.get("completed") or 0) + 1
            batch["failed"] = int(batch.get("failed") or 0) + 1
            batch["updated_at"] = _now()
            _save(state)
            _FLOW.heartbeat(
                run_id,
                "previz_batch",
                {
                    "current": ep,
                    "completed": batch.get("completed", 0),
                    "total": batch.get("total", 0),
                    "success": batch.get("success", 0),
                    "failed": batch.get("failed", 0),
                },
            )

    state = _load(run_id)
    if not state:
        return
    batch = state.setdefault("previz_batch", {})
    if batch.get("missing_asset_rerun"):
        rerun_episodes = {
            int(episode) for episode in batch["missing_asset_rerun"]
        }
        successful = {
            int(item.get("episode"))
            for item in (batch.get("results") or {}).values()
            if item.get("ok") and item.get("episode")
        }
        failed_reruns = rerun_episodes - successful
        done_before = {
            int(episode)
            for episode in (batch.get("missing_asset_rerun_done") or [])
        }
        batch["asset_dirty_episodes"] = sorted(
            {
                int(episode)
                for episode in (batch.get("asset_dirty_episodes") or [])
            }
            | failed_reruns
        )
        batch["missing_asset_rerun_done"] = sorted(
            (done_before - rerun_episodes) | (rerun_episodes & successful)
        )
        batch["missing_asset_rerun_done_at"] = _now()
    batch["status"] = "needs_confirmation" if batch.get("success") else "error"
    batch["current"] = None
    batch["finished_at"] = _now()
    batch["updated_at"] = _now()
    _add_event(
        state,
        "assistant",
        f"批量白膜预演完成：成功 {batch.get('success', 0)} 集，失败 {batch.get('failed', 0)} 集。",
        kind="system",
        data={"batch": True},
    )
    _save(state)


def read_previz_batch(run_id: str) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    if _repair_previz_batch_results(state):
        _save(state)
    return {"ok": True, "batch": state.get("previz_batch") or {}}


def _repair_previz_batch_results(state: dict) -> bool:
    batch = state.get("previz_batch") or {}
    if batch.get("status") == "running" or not batch:
        return False
    results = batch.setdefault("results", {})
    staging = _run_dir(state["id"]) / "staging"
    changed = False
    added = 0
    for folder in sorted(staging.glob("previz_ep*")):
        match = re.search(r"_ep(\d+)$", folder.name)
        if not match:
            continue
        ep = int(match.group(1))
        key = str(ep)
        if key in results:
            continue
        data_path = folder / "data" / f"E{ep:02d}.json"
        if not data_path.is_file():
            continue
        counts = _previz_counts(folder, ep, data_path)
        results[key] = {
            "ok": bool(counts.get("images")),
            "episode": ep,
            "scenes": counts.get("scenes", 0),
            "segs": counts.get("segs", 0),
            "shots": counts.get("shots", 0),
            "images": counts.get("images", 0),
            "all_16_9": counts.get("all_16_9", False),
            "output_path": str(folder),
            "data_path": str(data_path),
            "preview_files": counts.get("preview_files", []),
            "cached": True,
            "recovered": True,
        }
        changed = True
        added += 1
    if not changed:
        return False
    successful = [item for item in results.values() if item.get("ok")]
    failed = [item for item in results.values() if not item.get("ok")]
    batch["completed"] = len(results)
    batch["success"] = len(successful)
    batch["failed"] = len(failed)
    batch["total"] = max(int(batch.get("total") or 0), len(results))
    batch["updated_at"] = _now()
    _add_event(
        state,
        "assistant",
        f"已从预演 staging 补齐 {added} 集记录；"
        f"当前成功 {len(successful)}/{batch['total']} 集。",
        stage="previz",
        kind="system",
        data={"batch": True, "repaired": True},
    )
    return True


def confirm_previz_batch(run_id: str) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    error = _previz_prereq_error(state)
    if error:
        return {"ok": False, "error": error}
    batch = state.get("previz_batch") or {}
    if batch.get("status") == "running":
        return {"ok": False, "error": "批量预演还在运行"}
    dirty_episodes = sorted(
        {
            int(episode)
            for episode in (batch.get("asset_dirty_episodes") or [])
        }
    )
    if dirty_episodes:
        return {
            "ok": False,
            "error": (
                f"资产终稿已更新，还有 {len(dirty_episodes)} 集预演需要重跑；"
                "重跑完成后再确认写入"
            ),
            "episodes": dirty_episodes,
        }
    results = batch.get("results") or {}
    successful = [
        item for item in results.values()
        if item.get("ok") and item.get("output_path") and Path(item["output_path"]).exists()
    ]
    if not successful:
        return {"ok": False, "error": "没有可确认的预演结果"}
    target = Path(state["paths"]["storyboard_dir"]) / "_预演"
    backup_root = config.WORKSPACE / "_备份" / "previz" / run_id
    copied = 0
    for item in successful:
        _copy_previz_outputs(Path(item["output_path"]), target, backup_root)
        copied += 1
    batch["status"] = "done"
    batch["confirmed"] = True
    batch["confirmed_at"] = _now()
    batch["updated_at"] = _now()
    state["previz_batch"] = batch
    total_images = sum(int(item.get("images") or 0) for item in successful)
    first = successful[0]
    _set_stage(
        state,
        "previz",
        "done",
        {
            "output_path": str(target),
            "data_path": str(target / "data" / f"E{int(first['episode']):02d}.json"),
            "episode": int(first["episode"]),
            "episodes": [int(item["episode"]) for item in successful],
            "scenes": sum(int(item.get("scenes") or 0) for item in successful),
            "segs": sum(int(item.get("segs") or 0) for item in successful),
            "shots": sum(int(item.get("shots") or 0) for item in successful),
            "images": total_images,
            "all_16_9": all(item.get("all_16_9") for item in successful),
            "preview_files": first.get("preview_files", []),
        },
    )
    _add_event(
        state,
        "assistant",
        f"批量白膜预演已确认写入：{copied} 集 / {total_images} 张 16:9 图。",
        kind="system",
        data={"batch": True},
    )
    _save(state)
    return {"ok": True, "state": state}


def _normalize_storyboard_refs(content: str) -> str:
    direct_pipe = re.compile(r"(@[^\s｜|]+)[｜|][ \t]*")
    reference_pipe = re.compile(r"(@[^\s｜|]+)[ \t]*[｜|][ \t]*")
    field_pipe = re.compile(r"[ \t]*[｜|][ \t]*")
    previz_line = re.compile(r"(?m)^[ \t]*预演[:：].*$")

    def clean_line(match: re.Match) -> str:
        line = reference_pipe.sub(r"\1 ", match.group(0))
        return field_pipe.sub(" ", line)

    content = direct_pipe.sub(r"\1 ", content)
    return previz_line.sub(clean_line, content)


def _normalize_storyboard_character_identities(
    state: dict,
    content: str,
    episode: int | None = None,
) -> str:
    asset_json = Path(str((state.get("paths") or {}).get("asset_json") or ""))
    if not asset_json.is_file():
        return content
    try:
        manifest = json.loads(asset_json.read_text(encoding="utf-8-sig"))
    except Exception:
        return content
    aliases = _manifest_character_alias_index(manifest)
    for alias in sorted(aliases, key=len, reverse=True):
        canonical = str((aliases.get(alias) or {}).get("canonical") or "").strip()
        if canonical and canonical != alias:
            content = re.sub(
                rf"@{re.escape(alias)}(?=\s|[、，,。；;｜|]|$)",
                f"@{canonical}",
                content,
            )
            content = content.replace(f"@{alias}参考音色", f"@{canonical}参考音色")
    heroine_form = ""
    if episode == 1:
        heroine_form = "陆攸宁_前世病弱单衣"
    elif episode and 2 <= episode <= 5:
        heroine_form = "陆攸宁_十三岁素服"
    elif episode in {6, 7}:
        heroine_form = "陆攸宁_北上月白披风"
    elif episode == 15:
        heroine_form = "陆攸宁_浅碧兰草襦裙"
    elif episode and episode >= 29:
        heroine_form = "陆攸宁_伤后藕荷立领襦裙"
    elif episode and episode >= 8:
        heroine_form = "陆攸宁_回京襦裙"
    if heroine_form:
        content = re.sub(
            r"@陆攸宁_(?:十三岁素服|江南常服|回京襦裙|前世病弱单衣|北上月白披风|浅碧兰草襦裙|伤后藕荷立领襦裙)(?=\s|[、，,。；;｜|]|$)",
            f"@{heroine_form}",
            content,
        )
    return content


def _normalize_storyboard_content(
    state: dict,
    content: str,
    episode: int | None = None,
) -> str:
    return _normalize_storyboard_character_identities(
        state,
        _normalize_storyboard_refs(content),
        episode,
    )


def _generate_storyboard_episode(run_id: str, episode: int, model: str | None) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "episode": episode, "error": "流水线不存在"}
    episode_file = (
        Path(state["paths"]["script_dir"]) / f"{state['drama']}-{episode:02d}.txt"
    )
    if not episode_file.is_file():
        return {
            "ok": False,
            "episode": episode,
            "error": f"找不到分集剧本：{episode_file.name}",
            "generated_at": _now(),
        }
    world_profile = _ensure_world_profile(
        state,
        Path(str(state.get("script_path") or "")),
    )
    capability_id = "storyboard_3d" if state["style"] == "3d" else "storyboard_real"
    result = capabilities.run(
        capability_id,
        {
            "source_path": str(episode_file),
            "asset_path": state["paths"]["asset_json"],
            "output_name": f"{state['drama']}-{episode:02d}-分镜.txt",
            "max_tokens": 60000,
            "model": model or None,
            "previz_context": _storyboard_previz_context(state, episode),
            "storyboard_reference": _storyboard_learning_context(state),
            "world_profile": _world_profile_block(state),
        },
        apply=False,
    )
    if not result.get("ok"):
        return {
            "ok": False,
            "episode": episode,
            "error": result.get("error") or "分镜生成失败",
            "stdout": result.get("stdout"),
            "generated_at": _now(),
        }
    source = Path(result.get("output_path") or "")
    if not source.is_file():
        return {
            "ok": False,
            "episode": episode,
            "error": "模型输出文件已不存在",
            "generated_at": _now(),
        }
    target_dir = _storyboard_batch_dir(run_id)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{state['drama']}-{episode:02d}-分镜.txt"
    shutil.copy2(source, target)
    raw_content = target.read_text(encoding="utf-8")
    content = _normalize_storyboard_content(state, raw_content, episode)
    content = re.sub(r'(?m)^[ \t]*【提示[：:].*?】[ \t]*\r?\n?', '', content)
    # 与单集出分镜保持一致：仿真人必须过后处理（补时序标记 / 逐字还原台词 / 段尾三行）
    if state.get("style") == "real" or state.get("style_dir") == "仿真人":
        content = _postprocess_real_storyboard(
            content, episode_file.read_text(encoding="utf-8")
        )
    if content != raw_content:
        target.write_text(content, encoding="utf-8")
    return {
        "ok": True,
        "episode": episode,
        "chars": len(content),
        "model": result.get("model") or model or "",
        "staging_path": str(target),
        "source_path": str(source),
        "generated_at": _now(),
    }


def start_storyboard_batch(
    run_id: str,
    episodes: list[int] | None = None,
    model: str | None = None,
    concurrency: int | None = None,
) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    reservation = _FLOW.reserve(run_id, "storyboard_batch", label="批量出分镜")
    if not reservation.get("ok"):
        return reservation
    for stage_name, label in (
        ("split", "拆集"),
        ("assets", "资产入库"),
        ("previz", "白膜预演"),
    ):
        if _stage(state, stage_name).get("status") != "done":
            _FLOW.release(run_id, "storyboard_batch")
            return {"ok": False, "error": f"先完成并确认{label}"}
    asset_json = Path(state["paths"].get("asset_json") or "")
    if not asset_json.is_file():
        _FLOW.release(run_id, "storyboard_batch")
        return {"ok": False, "error": "资产清单文件不存在，请先确认资产入库"}
    current = read_storyboard_batch(run_id).get("batch") or {}
    if current.get("status") == "running":
        _FLOW.release(run_id, "storyboard_batch")
        return {"ok": False, "error": "批量出分镜已经在运行"}
    if _stage(state, "storyboard").get("status") == "running":
        _FLOW.release(run_id, "storyboard_batch")
        return {"ok": False, "error": "单集出分镜正在运行"}
    for name, stage in (state.get("stages") or {}).items():
        if name in {"storyboard", "asset_gen"}:
            continue
        if (stage or {}).get("status") == "running":
            _FLOW.release(run_id, "storyboard_batch")
            return {
                "ok": False,
                "error": f"{STAGE_LABELS.get(name, name)}正在运行，请先等待完成",
            }
    available = _episode_numbers(state)
    if not available:
        _FLOW.release(run_id, "storyboard_batch")
        return {"ok": False, "error": "没有可生成的分集"}
    if episodes:
        wanted = {
            int(re.sub(r"\D", "", str(ep)) or "0")
            for ep in episodes
        }
        selected = [ep for ep in available if ep in wanted]
    else:
        selected = available
    if not selected:
        _FLOW.release(run_id, "storyboard_batch")
        return {"ok": False, "error": "没有匹配的分集"}

    old_results = {}
    if current.get("status") != "running":
        for item in (current.get("results") or {}).values():
            try:
                ep = int(item.get("episode"))
            except (TypeError, ValueError):
                continue
            if ep in available and ep not in selected:
                old_results[str(ep)] = item
    total = len(old_results) + len(selected)
    batch_episode_set = {int(episode) for episode in selected}
    for item in old_results.values():
        try:
            batch_episode_set.add(int(item.get("episode")))
        except (TypeError, ValueError):
            continue
    batch_episodes = sorted(batch_episode_set)
    selected_set = {int(episode) for episode in selected}
    dirty_before = {
        int(episode)
        for episode in (current.get("asset_dirty_episodes") or [])
    }
    rerunning_dirty = sorted(dirty_before & selected_set)
    dirty_remaining = sorted(dirty_before - selected_set)
    model_id = model or config.MODEL_TASK_DEFAULT_MODEL
    try:
        parallel = int(concurrency or STORYBOARD_BATCH_CONCURRENCY)
    except (TypeError, ValueError):
        parallel = STORYBOARD_BATCH_CONCURRENCY
    parallel = max(1, min(8, parallel))
    batch = {
        "status": "running",
        "total": total,
        "completed": len(old_results),
        "current": selected[0],
        "success": sum(1 for item in old_results.values() if item.get("ok")),
        "failed": sum(1 for item in old_results.values() if not item.get("ok")),
        "results": old_results,
        "model": model_id,
        "concurrency": parallel,
        "episodes": batch_episodes,
        "asset_dirty_episodes": dirty_remaining,
        "asset_rerun_episodes": rerunning_dirty,
        "started_at": _now(),
        "updated_at": _now(),
        "finished_at": None,
        "confirmed": False,
    }
    _write_storyboard_batch(run_id, batch)
    state["storyboard_batch"] = batch
    _set_stage(
        state,
        "storyboard",
        "running",
        {
            "batch": True,
            "total": total,
            "completed": len(old_results),
            "success": batch["success"],
            "failed": batch["failed"],
        },
    )
    _add_event(
        state,
        "assistant",
        f"开始批量出分镜：本次 {len(selected)} 集，共 {total} 集；"
        f"最多 {parallel} 集并行。",
        stage="storyboard",
        kind="stage",
        data={"batch": True, "status": "running", "total": total},
    )
    _save(state)
    submitted = _FLOW.start_reserved(
        reservation["job"],
        _storyboard_batch_worker,
        args=(run_id, selected, model_id, parallel),
    )
    if not submitted.get("ok"):
        batch["status"] = "error"
        batch["error"] = submitted.get("error")
        batch["updated_at"] = _now()
        _write_storyboard_batch(run_id, batch)
        state["storyboard_batch"] = batch
        _set_stage(state, "storyboard", "error", _storyboard_batch_summary(batch), batch["error"])
        _save(state)
        return submitted
    return {"ok": True, "batch": batch}


def resume_storyboard_batch(
    run_id: str,
    model: str | None = None,
    concurrency: int | None = None,
) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    batch = read_storyboard_batch(run_id).get("batch") or {}
    if batch.get("status") == "running":
        return {"ok": False, "error": "批量出分镜已经在运行"}
    available = _episode_numbers(state)
    if not available:
        return {"ok": False, "error": "没有可继续生成的分集"}
    successful_episodes = set()
    for item in (batch.get("results") or {}).values():
        if not _storyboard_result_ok(item):
            continue
        try:
            successful_episodes.add(int(item.get("episode")))
        except (TypeError, ValueError):
            continue
    pending = [episode for episode in available if episode not in successful_episodes]
    if not pending:
        return {
            "ok": False,
            "error": "批量分镜已全部生成，没有需要续跑的分集；请直接确认入库",
        }
    result = start_storyboard_batch(
        run_id,
        episodes=pending,
        model=model,
        concurrency=concurrency,
    )
    if result.get("ok"):
        result["resumed"] = True
        result["preserved"] = len(successful_episodes)
        result["pending"] = len(pending)
    return result


def _storyboard_batch_worker(
    run_id: str, episodes: list[int], model: str | None, concurrency: int
) -> None:
    batch = read_storyboard_batch(run_id).get("batch") or {}
    results = batch.setdefault("results", {})
    write_error = None
    try:
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            futures = {
                pool.submit(_generate_storyboard_episode, run_id, ep, model): ep
                for ep in episodes
            }
            for future in as_completed(futures):
                ep = futures[future]
                try:
                    item = future.result()
                except Exception as exc:
                    item = {
                        "ok": False,
                        "episode": ep,
                        "error": str(exc),
                        "generated_at": _now(),
                    }
                results[str(ep)] = item
                counts = _storyboard_batch_counts(batch)
                batch.update(counts)
                batch["current"] = ep
                batch["updated_at"] = _now()
                try:
                    _write_storyboard_batch(run_id, batch)
                except OSError as exc:
                    write_error = str(exc)
                _FLOW.heartbeat(
                    run_id,
                    "storyboard_batch",
                    {
                        "current": ep,
                        "completed": batch.get("completed", 0),
                        "total": batch.get("total", 0),
                        "success": batch.get("success", 0),
                        "failed": batch.get("failed", 0),
                    },
                )
                if item.get("ok"):
                    try:
                        auto_replenish_storyboard_characters(run_id, [ep])
                        disk_batch = json.loads(
                            _storyboard_batch_file(run_id).read_text(
                                encoding="utf-8"
                            )
                        )
                        batch["asset_dirty_episodes"] = disk_batch.get(
                            "asset_dirty_episodes",
                            batch.get("asset_dirty_episodes") or [],
                        )
                    except Exception:
                        pass
    finally:
        try:
            _reconcile_storyboard_batch_files(run_id, batch)
        except Exception as exc:
            write_error = write_error or str(exc)
        results = batch.setdefault("results", {})
        for episode in episodes:
            results.setdefault(
                str(episode),
                {
                    "ok": False,
                    "episode": episode,
                    "error": "任务结束但没有返回分镜结果",
                    "generated_at": _now(),
                },
            )
        batch.update(_storyboard_batch_counts(batch))
        rerun_dirty = {
            int(episode)
            for episode in (batch.get("asset_rerun_episodes") or [])
        }
        failed_episodes = {
            int(item.get("episode"))
            for item in results.values()
            if not item.get("ok") and item.get("episode")
        }
        batch["asset_dirty_episodes"] = sorted(
            {
                int(episode)
                for episode in (batch.get("asset_dirty_episodes") or [])
            }
            | (rerun_dirty & failed_episodes)
        )
        batch["status"] = (
            "needs_confirmation" if batch.get("success") else "error"
        )
        batch["current"] = None
        batch["finished_at"] = _now()
        batch["updated_at"] = _now()
        batch["interrupted"] = False
        batch.pop("interrupt_reason", None)
        if write_error:
            batch["last_write_error"] = write_error
        try:
            _write_storyboard_batch(run_id, batch)
        except OSError as exc:
            write_error = str(exc)
        state = _load(run_id)
        if not state:
            return
        summary = _storyboard_batch_summary(batch)
        state["storyboard_batch"] = batch
        _set_stage(
            state,
            "storyboard",
            batch["status"],
            summary,
            None if batch["status"] == "needs_confirmation" else "批量出分镜全部失败",
        )
        _add_event(
            state,
            "assistant",
            f"批量出分镜完成：成功 {summary['success']} 集，失败 {summary['failed']} 集。"
            "可先查看或编辑，再确认入库。",
            stage="storyboard",
            kind="stage",
            data={"batch": True, "status": batch["status"], **summary},
        )
        _save(state)
        try:
            scan_storyboard_missing_assets(run_id)
        except Exception:
            pass
        try:
            auto_replenish_storyboard_characters(run_id, episodes)
        except Exception:
            pass


def confirm_storyboard_batch(
    run_id: str, episodes: list[int] | None = None
) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    batch = read_storyboard_batch(run_id).get("batch") or {}
    if batch.get("status") == "running":
        return {"ok": False, "error": "批量出分镜还在运行"}
    if batch.get("interrupted") or (
        int(batch.get("completed") or 0) < int(batch.get("total") or 0)
        and batch.get("status") == "error"
    ):
        return {
            "ok": False,
            "error": (
                "批量分镜已中断，还没有生成完整；"
                f"请先继续剩余 {int(batch.get('remaining') or 0)} 集"
            ),
        }
    dirty_episodes = sorted(
        {
            int(episode)
            for episode in (batch.get("asset_dirty_episodes") or [])
        }
    )
    if dirty_episodes:
        return {
            "ok": False,
            "error": (
                f"资产终稿已更新，还有 {len(dirty_episodes)} 集分镜需要重跑；"
                "重跑完成后再确认入库"
            ),
            "episodes": dirty_episodes,
        }
    results = batch.get("results") or {}
    if not results:
        return {"ok": False, "error": "没有可确认的批量分镜"}
    wanted = None
    if episodes:
        wanted = {
            int(re.sub(r"\D", "", str(ep)) or "0")
            for ep in episodes
        }
    copied = 0
    copied_episodes = []
    total_chars = 0
    errors = []
    jobs = []
    for item in sorted(
        results.values(), key=lambda row: int(row.get("episode") or 0)
    ):
        if not item.get("ok"):
            continue
        try:
            ep = int(item.get("episode"))
        except (TypeError, ValueError):
            continue
        if wanted is not None and ep not in wanted:
            continue
        staging = Path(item.get("staging_path") or "")
        if not staging.is_file():
            errors.append(f"第 {ep:02d} 集：staging 文件已不存在")
            continue
        jobs.append((ep, staging))

    def _write_one(ep: int, staging: Path):
        content = _normalize_storyboard_content(
            state,
            staging.read_text(encoding="utf-8"),
            ep,
        )
        target = _storyboard_file(state, ep)
        written = _safe_write(str(target), content, run_id)
        return ep, content, target, written

    if jobs:
        with ThreadPoolExecutor(max_workers=min(8, len(jobs))) as pool:
            futures = [
                pool.submit(_write_one, ep, staging) for ep, staging in jobs
            ]
            for future in as_completed(futures):
                try:
                    ep, content, target, written = future.result()
                except Exception as exc:
                    errors.append(str(exc))
                    continue
                if not written.get("ok"):
                    detail = (
                        written.get("stdout")
                        or written.get("stderr")
                        or "写入失败"
                    )
                    errors.append(f"第 {ep:02d} 集：{detail}")
                    continue
                copied += 1
                copied_episodes.append(ep)
                total_chars += len(content)
                item = results.get(str(ep))
                if item:
                    item["chars"] = len(content)
                    item["confirmed_path"] = str(target)
    copied_episodes.sort()
    if not copied:
        return {
            "ok": False,
            "error": errors[0] if errors else "没有可确认的分镜",
        }
    batch["status"] = "done"
    batch["confirmed"] = True
    batch["confirmed_at"] = _now()
    batch["confirmed_episodes"] = copied_episodes
    batch["interrupted"] = False
    batch.pop("interrupt_reason", None)
    batch["remaining"] = _storyboard_batch_counts(batch)["remaining"]
    batch["updated_at"] = _now()
    _write_storyboard_batch(run_id, batch)
    state = _load(run_id) or state
    state["storyboard_batch"] = batch
    summary = _storyboard_batch_summary(batch)
    summary.update(
        {
            "count": copied,
            "episodes": copied_episodes,
            "chars": total_chars,
            "output_path": state["paths"]["storyboard_dir"],
        }
    )
    _set_stage(state, "storyboard", "done", summary)
    _set_stage(state, "storyboard_check", "pending")
    _add_event(
        state,
        "assistant",
        f"批量分镜已确认写入：{copied} 集，共 {total_chars} 字。"
        + (f" {len(errors)} 集写入失败。" if errors else ""),
        stage="storyboard",
        kind="stage",
        data={"batch": True, "status": "done", "count": copied, "errors": errors[:10]},
    )
    _save(state)
    return {
        "ok": True,
        "state": state,
        "batch": batch,
        "copied": copied,
        "errors": errors,
    }


def _run_storyboard_checker(
    state: dict, storyboard_path: Path, episode: int
) -> dict:
    episode_file = (
        Path(state["paths"]["script_dir"]) / f"{state['drama']}-{episode:02d}.txt"
    )
    if state["style"] == "3d":
        cmd = [
            sys.executable,
            str(CHECK_STORYBOARD_3D),
            str(storyboard_path),
            str(episode_file),
        ]
        asset_json = Path(state["paths"]["asset_json"])
        if asset_json.exists():
            cmd.extend(["--assets", str(asset_json)])
    else:
        cmd = [
            sys.executable,
            str(CHECK_STORYBOARD_REAL),
            str(storyboard_path),
            str(episode_file),
        ]
    return _run_tool(cmd)


def _parse_storyboard_issues(stdout: str) -> tuple[dict[int, list[str]], list[str]]:
    segment_issues: dict[int, list[str]] = {}
    global_issues = []
    missing_lines = []
    for raw in stdout.splitlines():
        line = raw.strip()
        if line.startswith("- "):
            missing_lines.append(line[2:].strip())
            continue
        if not line.startswith("✗"):
            continue
        body = line[1:].strip()
        match = re.match(r"(?:分镜|段)\s*(\d+)\s*[:：]\s*(.*)", body)
        if match:
            segment_issues[int(match.group(1))] = [
                part.strip()
                for part in match.group(2).split("、")
                if part.strip()
            ]
        else:
            global_issues.append(body)
    if missing_lines:
        global_issues.append(
            "漏台词原文：" + " / ".join(missing_lines[:8])
        )
    return segment_issues, global_issues


def _split_storyboard_segments(text: str):
    matches = list(re.finditer(r"(?m)^分镜(\d+)\s*$", text))
    if not matches:
        return "", []
    prefix = text[: matches[0].start()].rstrip()
    segments = []
    for index, match in enumerate(matches):
        end = (
            matches[index + 1].start()
            if index + 1 < len(matches)
            else len(text)
        )
        segments.append(
            (int(match.group(1)), text[match.start():end].strip() + "\n")
        )
    return prefix, segments


def _join_storyboard_segments(prefix: str, segments) -> str:
    body = "\n\n".join(segment.strip() for _, segment in segments)
    return ((prefix + "\n\n") if prefix else "") + body + "\n"


def _storyboard_asset_names(state: dict) -> list[str]:
    path = Path(state["paths"].get("asset_json") or "")
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    names = []
    for key, field in (
        ("人物设定", "角色名称"),
        ("场景设定", "场景名称"),
        ("道具设定", "道具名称"),
    ):
        for item in data.get(key) or []:
            name = str(item.get(field) or "").strip()
            if name and name not in names:
                names.append(name)
    return names


def _repair_input_text(
    state: dict,
    episode: int,
    segment_number: int,
    segment_text: str,
    issues: list[str],
) -> str:
    script_path = (
        Path(state["paths"]["script_dir"]) / f"{state['drama']}-{episode:02d}.txt"
    )
    script = script_path.read_text(encoding="utf-8") if script_path.is_file() else ""
    names = _storyboard_asset_names(state)
    issue_text = "\n".join(f"- {issue}" for issue in issues) or "- 补完整本段并确保通过质检"
    return (
        f"【目标分镜】第{episode:02d}集 · 分镜{segment_number}\n"
        f"{segment_text.strip()}\n\n"
        f"【质检问题】\n{issue_text}\n\n"
        f"【本集剧本】\n{script}\n\n"
        f"【可用资产名】\n" + "\n".join(names) + "\n\n"
        f"【修复要求】\n"
        f"只输出修正后的“分镜{segment_number}”完整一段；保留段号；"
        f"逐字使用剧本台词；资产名只用上面的名称；补全缺失字段、镜头和末行；"
        f"不要输出解释。\n"
        f"【修复硬规则】\n"
        f"- 每个出现“说道”或“心想”的镜头行，必须在情绪括号内加入一个时序型标记 ①/②/③/④。\n"
        f"- 正确格式示例：角色说道（焦急·①边说边做）{{台词}}。\n"
        f"- 同一镜头不得同时出现“说道”和“心想”。\n"
        f"- OS 镜头必须写“嘴唇自然闭合放松、不做说话口型、无唇形变化、无下颌开合”。"
    )


def _ensure_timing_marks(text: str) -> str:
    lines = []
    for line in text.splitlines():
        if (
            line.startswith("镜头")
            and not line.startswith("镜头内容")
            and ("说道" in line or "心想" in line)
            and not re.search(r"[①②③④⑤]", line)
        ):
            # 现场说话 → ①-④（默认①边说边做）；内心 OS → ⑤内心独白。
            # 两者语义不同，不能混标（提示词 §5-A）。
            default_mark = "⑤" if ("心想" in line and "说道" not in line) else "①"
            match = re.search(r"(说道|心想)\s*（([^）]*)）", line)
            if match:
                emotion = match.group(2).strip()
                mark = f"{emotion}·{default_mark}" if emotion else default_mark
                line = (
                    line[: match.start()]
                    + f"{match.group(1)}（{mark}）"
                    + line[match.end() :]
                )
            else:
                match = re.search(r"(说道|心想)", line)
                if match:
                    line = (
                        line[: match.end()]
                        + f"（{default_mark}）"
                        + line[match.end() :]
                    )
        lines.append(line)
    return "\n".join(lines) + ("\n" if text.endswith("\n") else "")


def _script_dialogue_lines(script_text: str) -> list[str]:
    lines = []
    for raw in script_text.splitlines():
        line = raw.strip()
        if not line or line.startswith("△") or line.startswith("出场人物"):
            continue
        if re.match(r"^\d+-\d+[：:]", line):
            continue
        match = re.match(r"^([^：:]{1,12})(（[^）]*）)?[：:](.+)$", line)
        if match:
            lines.append(match.group(3).strip())
    return lines


def _restore_script_dialogues(text: str, script_text: str) -> str:
    script_lines = _script_dialogue_lines(script_text)
    if not script_lines:
        return text
    known = set(script_lines)

    def replace(match):
        value = match.group(1).strip()
        if value in known:
            return match.group(0)
        candidates = [
            line
            for line in script_lines
            if line.endswith(value) or value in line
        ]
        if not candidates:
            return match.group(0)
        candidates.sort(key=len)
        return "{" + candidates[0] + "}"

    return re.sub(r"\{([^{}]+)\}", replace, text)


def _sanitize_real_body(text: str) -> str:
    if "\n" not in text:
        return text
    header, body = text.split("\n", 1)
    if re.match(r"^\s*分镜\d+\s*$", header):
        body = body.replace("分镜", "镜组")
        return header + "\n" + body
    return text.replace("分镜", "镜组")


def _ensure_real_tail(text: str) -> str:
    tail = (
        "人物形象无变形、无面部崩坏，视频全程不要在同一画面中复制相同人物，"
        "不要多人同脸。"
    )
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if "人物形象无变形" in line:
            lines[index] = tail
            return "\n".join(lines) + ("\n" if text.endswith("\n") else "")
    lines.append(tail)
    return "\n".join(lines) + "\n"


def _fix_at_spacing(text: str) -> str:
    return text.replace("｜@", "｜ @").replace("·@", "· @")


def _normalize_os_shots(text: str) -> str:
    """内心 OS 镜的两处口径统一。

    1. 嘴唇闭合写法：模型常写「唇部自然闭合」「唇部闭合」「唇部闭合放松」，
       质检器只认「嘴唇自然闭合」这一个词，写法一变就判成缺约束。
       这里统一成标准写法，不改变语义。
    2. 时序标记混标：模型会把 ⑤ 和 ① 一起写（⑤内心独白·①），
       但 ① 以现场发声为前提，OS 没有口型，两类不得混标（提示词 §5-A）。
       统一收敛成只留 ⑤。
    """
    lines = []
    for line in text.splitlines():
        if line.startswith("镜头") and not line.startswith("镜头内容") and "心想" in line:
            # 唇部闭合写法统一
            line = re.sub(
                r"唇部\s*自然闭合[^，,、；;]*",
                "嘴唇自然闭合",
                line,
            )
            line = re.sub(
                r"唇部\s*闭合(?!\s*放松)",
                "嘴唇自然闭合",
                line,
            )
            line = re.sub(
                r"嘴唇\s*闭合(?!\s*自然)",
                "嘴唇自然闭合",
                line,
            )
            # 混标收敛：把 ⑤ 后面多余的 ①-④ 去掉
            def _dedupe(match):
                inner = match.group(1)
                if "⑤" not in inner:
                    return match.group(0)
                inner = re.sub(r"[①②③④]", "", inner)
                inner = re.sub(r"·{2,}", "·", inner).strip("·")
                return f"心想（{inner}）"

            line = re.sub(r"心想（([^）]*)）", _dedupe, line)
        lines.append(line)
    return "\n".join(lines) + ("\n" if text.endswith("\n") else "")


def _postprocess_real_storyboard(text: str, script_text: str) -> str:
    prefix, segments = _split_storyboard_segments(text)
    processed = []
    for number, segment in segments:
        segment = _ensure_timing_marks(segment)
        segment = _normalize_os_shots(segment)
        segment = _sanitize_real_body(segment)
        segment = _restore_script_dialogues(segment, script_text)
        segment = _ensure_real_tail(segment)
        processed.append((number, _fix_at_spacing(segment)))
    return _join_storyboard_segments(prefix, processed)


def _repair_segment_with_model(
    run_id: str,
    state: dict,
    episode: int,
    segment_number: int,
    segment_text: str,
    issues: list[str],
    model: str | None,
) -> tuple[str | None, str | None]:
    input_dir = _run_dir(run_id) / "staging" / "repair_inputs"
    input_dir.mkdir(parents=True, exist_ok=True)
    input_path = input_dir / f"ep{episode:02d}_seg{segment_number:02d}.txt"
    input_path.write_text(
        _repair_input_text(state, episode, segment_number, segment_text, issues),
        encoding="utf-8",
    )
    is_real = state.get("style") == "real" or state.get("style_dir") == "仿真人"
    result = capabilities.run(
        "repair_storyboard_real" if is_real else "repair_storyboard_3d",
        {
            "source_path": str(input_path),
            "model": model or None,
            "output_name": (
                f"修复_{state['drama']}_E{episode:02d}_S{segment_number:02d}.txt"
            ),
            "max_tokens": 16000,
        },
        apply=False,
    )
    if not result.get("ok"):
        return None, result.get("error") or "修复模型调用失败"
    output_path = Path(result.get("output_path") or "")
    if not output_path.is_file():
        return None, "修复模型输出文件不存在"
    content = output_path.read_text(encoding="utf-8").strip()
    content = re.sub(r"^```(?:text|txt)?\s*", "", content)
    content = re.sub(r"\s*```$", "", content).strip()
    match = re.search(r"(?m)^分镜(\d+)\s*$", content)
    if match:
        content = content[match.start():].strip()
    else:
        content = f"分镜{segment_number}\n" + content
    if is_real:
        script_path = (
            Path(state["paths"]["script_dir"]) / f"{state['drama']}-{episode:02d}.txt"
        )
        script_text = (
            script_path.read_text(encoding="utf-8")
            if script_path.is_file()
            else ""
        )
        content = _ensure_timing_marks(content)
        content = _sanitize_real_body(content)
        content = _restore_script_dialogues(content, script_text)
        content = _ensure_real_tail(content)
        content = _fix_at_spacing(content)
    if "画面质感与风格：" not in content:
        return None, "修复输出缺少必要字段"
    if is_real:
        if "画面为纯画面，不含任何文字图层。" not in content:
            return None, "修复输出缺少画面零文字约束"
        if (
            "【画面零文字】" not in content
            or "【文字无落脚】" not in content
            or "【台词只走音轨】" not in content
        ):
            return None, "修复输出缺少段尾三行负向"
        if (
            "人物形象无变形、无面部崩坏，视频全程不要在同一画面中复制相同人物，"
            "不要多人同脸。" not in content
        ):
            return None, "修复输出缺少防畸变行"
        header, body = content.split("\n", 1) if "\n" in content else (content, "")
        if "分镜" in body:
            return None, "修复输出正文仍出现分镜字样"
        for line in content.splitlines():
            if (
                line.startswith("镜头")
                and not line.startswith("镜头内容")
                and ("说道" in line or "心想" in line)
                and not re.search(r"[①②③④]", line)
            ):
                return None, "修复输出仍有台词镜缺时序型标记"
    elif "保持无字幕" not in content:
        return None, "修复输出缺少必要字段"
    return content.strip() + "\n", None


def repair_storyboard(
    run_id: str,
    episode: str | int | None = None,
    model: str | None = None,
) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    raw_episode = episode or state.get("selected_episode") or "01"
    ep = int(re.sub(r"\D", "", str(raw_episode)) or "1")
    repair_state = state.get("storyboard_repair") or {}
    source = None
    if (
        repair_state.get("episode") == ep
        and repair_state.get("status") == "needs_confirmation"
    ):
        candidate = Path(repair_state.get("staging_path") or "")
        if candidate.is_file():
            source = candidate
    if source is None:
        source = _storyboard_file(state, ep)
    if not source.is_file():
        return {"ok": False, "error": f"找不到第 {ep:02d} 集分镜"}
    original_text = source.read_text(encoding="utf-8")
    prefix, segments = _split_storyboard_segments(original_text)
    if not segments:
        return {"ok": False, "error": "没有识别到分镜段"}
    before = _run_storyboard_checker(state, source, ep)
    if before["returncode"] == 0:
        return {
            "ok": True,
            "already": True,
            "state": state,
            "repair": repair_state,
        }
    before_issues, before_global = _parse_storyboard_issues(before["stdout"])
    before_count = sum(len(value) for value in before_issues.values()) + len(
        before_global
    )
    failing = sorted(before_issues)
    if not failing:
        failing = [segments[-1][0]]
    segment_map = dict(segments)
    tasks = []
    for segment_number in failing:
        segment_text = segment_map.get(segment_number)
        if not segment_text:
            continue
        issues = list(before_issues.get(segment_number, []))
        if segment_number == max(failing):
            issues.extend(before_global)
        tasks.append((segment_number, segment_text, issues))
    if not tasks:
        return {"ok": False, "error": "没有可定位的失败分镜段"}

    repaired_segments = dict(segment_map)
    fixed = []
    errors = []
    with ThreadPoolExecutor(max_workers=min(3, len(tasks))) as pool:
        futures = {
            pool.submit(
                _repair_segment_with_model,
                run_id,
                state,
                ep,
                segment_number,
                segment_text,
                issues,
                model,
            ): segment_number
            for segment_number, segment_text, issues in tasks
        }
        for future in as_completed(futures):
            segment_number = futures[future]
            try:
                repaired, error = future.result()
            except Exception as exc:
                repaired, error = None, str(exc)
            if error:
                errors.append(f"分镜{segment_number}: {error}")
                continue
            repaired_segments[segment_number] = repaired
            fixed.append(segment_number)
    fixed.sort()
    if not fixed:
        state["storyboard_repair"] = {
            "status": "error",
            "episode": ep,
            "errors": errors,
            "before_count": before_count,
            "created_at": _now(),
        }
        _add_event(
            state,
            "assistant",
            f"针对性修复失败：{errors[0] if errors else '没有可修复的分段'}",
            stage="storyboard_check",
            kind="error",
            data={"repair": True, "status": "error"},
        )
        _save(state)
        return {
            "ok": False,
            "error": errors[0] if errors else "没有可修复的分段",
            "state": state,
        }

    repaired_text = _join_storyboard_segments(
        prefix, sorted(repaired_segments.items())
    )
    if state.get("style") == "real" or state.get("style_dir") == "仿真人":
        script_path = (
            Path(state["paths"]["script_dir"]) / f"{state['drama']}-{ep:02d}.txt"
        )
        script_text = (
            script_path.read_text(encoding="utf-8")
            if script_path.is_file()
            else ""
        )
        repaired_text = _postprocess_real_storyboard(repaired_text, script_text)
    staging_dir = _run_dir(run_id) / "staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    staging = staging_dir / f"storyboard_repair_ep{ep:02d}.txt"
    staging.write_text(repaired_text, encoding="utf-8")
    after = _run_storyboard_checker(state, staging, ep)
    after_issues, after_global = _parse_storyboard_issues(after["stdout"])
    after_count = sum(len(value) for value in after_issues.values()) + len(
        after_global
    )
    repair_state = {
        "status": "needs_confirmation",
        "episode": ep,
        "source_path": str(source),
        "staging_path": str(staging),
        "fixed_segments": fixed,
        "errors": errors,
        "before": {
            "ok": before["returncode"] == 0,
            "count": before_count,
            "stdout": before["stdout"],
            "stderr": before["stderr"],
        },
        "after": {
            "ok": after["returncode"] == 0,
            "count": after_count,
            "stdout": after["stdout"],
            "stderr": after["stderr"],
        },
        "remaining": sorted(after_issues),
        "model": model or config.MODEL_TASK_DEFAULT_MODEL,
        "created_at": _now(),
    }
    state["storyboard_repair"] = repair_state
    _add_event(
        state,
        "assistant",
        f"针对性修复完成：已修 {len(fixed)} 段，修复后剩余 {after_count} 项问题。"
        + (
            "质检已通过，可确认写入。"
            if after["returncode"] == 0
            else "可查看剩余问题后再次修复。"
        ),
        stage="storyboard_check",
        kind="stage",
        data={
            "repair": True,
            "status": "needs_confirmation",
            "fixed": fixed,
            "remaining": after_count,
        },
    )
    _save(state)
    return {"ok": True, "state": state, "repair": repair_state}


def recheck_storyboard_repair(run_id: str) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    repair = state.get("storyboard_repair") or {}
    staging = Path(repair.get("staging_path") or "")
    if repair.get("status") != "needs_confirmation" or not staging.is_file():
        return {"ok": False, "error": "没有待复检的修复结果"}
    ep = int(repair.get("episode") or state.get("selected_episode") or 1)
    after = _run_storyboard_checker(state, staging, ep)
    after_issues, after_global = _parse_storyboard_issues(after["stdout"])
    repair["after"] = {
        "ok": after["returncode"] == 0,
        "count": sum(len(value) for value in after_issues.values())
        + len(after_global),
        "stdout": after["stdout"],
        "stderr": after["stderr"],
    }
    repair["remaining"] = sorted(after_issues)
    repair["checked_at"] = _now()
    state["storyboard_repair"] = repair
    _save(state)
    return {"ok": True, "state": state, "repair": repair}


def confirm_storyboard_repair(run_id: str) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    repair = state.get("storyboard_repair") or {}
    staging = Path(repair.get("staging_path") or "")
    if repair.get("status") != "needs_confirmation" or not staging.is_file():
        return {"ok": False, "error": "没有可确认的修复结果"}
    ep = int(repair.get("episode") or state.get("selected_episode") or 1)
    content = staging.read_text(encoding="utf-8")
    target = _storyboard_file(state, ep)
    written = _safe_write(str(target), content, run_id)
    if not written.get("ok"):
        return {
            "ok": False,
            "error": written.get("stdout")
            or written.get("stderr")
            or "写入正式分镜失败",
        }
    after = _run_storyboard_checker(state, target, ep)
    qc_ok = after["returncode"] == 0
    repair["status"] = "done"
    repair["confirmed"] = True
    repair["confirmed_at"] = _now()
    repair["after"] = {
        "ok": qc_ok,
        "count": len(
            [
                line
                for line in after["stdout"].splitlines()
                if line.strip().startswith("✗")
            ]
        ),
        "stdout": after["stdout"],
        "stderr": after["stderr"],
    }
    state["storyboard_repair"] = repair
    _set_stage(
        state,
        "storyboard_check",
        "done" if qc_ok else "error",
        {
            "stdout": after["stdout"],
            "stderr": after["stderr"],
            "episode": ep,
            "repair": True,
        },
        None if qc_ok else "分镜质检未通过",
    )
    _add_event(
        state,
        "assistant",
        f"针对性修复已写入正式分镜：第 {ep:02d} 集。"
        + (
            "复检通过。"
            if qc_ok
            else "复检仍有问题，可继续针对性修复。"
        ),
        stage="storyboard_check",
        kind="stage" if qc_ok else "error",
        data={"repair": True, "status": "done", "qc_ok": qc_ok},
    )
    _save(state)
    return {
        "ok": True,
        "qc_ok": qc_ok,
        "state": state,
        "repair": repair,
    }


def discard_storyboard_repair(run_id: str) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    repair = state.get("storyboard_repair") or {}
    if repair.get("status") == "needs_confirmation":
        repair["status"] = "discarded"
        repair["discarded_at"] = _now()
        state["storyboard_repair"] = repair
        _save(state)
    return {"ok": True, "state": state}


def recover_interrupted_storyboard_batches() -> list[str]:
    """控制台启动时把已被重启打断的批量任务标记为失败，避免永久卡在运行中。"""
    recovered = []
    for item in list_runs(limit=500):
        run_id = item.get("id")
        if not run_id:
            continue
        state = _load(run_id)
        if not state:
            continue
        batch = read_storyboard_batch(run_id).get("batch") or {}
        if batch.get("status") != "running":
            continue
        counts = _storyboard_batch_counts(batch)
        completed_all = (
            counts["total"] > 0 and counts["completed"] >= counts["total"]
        )
        if completed_all and counts["success"]:
            batch["status"] = "needs_confirmation"
            batch["error"] = None
            batch["interrupted"] = False
            batch.pop("interrupt_reason", None)
            event_text = (
                f"控制台重启前批量出分镜已生成完：成功 {counts['success']} 集，"
                f"失败 {counts['failed']} 集。已保留结果，可继续查看或确认入库。"
            )
        else:
            batch["status"] = "error"
            batch["interrupted"] = not completed_all
            batch["interrupt_reason"] = (
                "控制台重启" if batch["interrupted"] else None
            )
            if batch["interrupted"]:
                batch["error"] = (
                    "控制台重启，批量出分镜已中断；"
                    f"已保留 {counts['success']}/{counts['total']} 集，"
                    f"可继续剩余 {counts['remaining']} 集。"
                )
                event_text = (
                    "批量出分镜因控制台重启中断；"
                    f"已保留 {counts['success']} 集 staging，"
                    f"剩余 {counts['remaining']} 集可继续生成。"
                )
            else:
                batch["error"] = "控制台重启前批量出分镜全部失败。"
                event_text = "批量出分镜在控制台重启前全部失败，可重新开始。"
        batch.update(counts)
        batch["current"] = None
        batch["finished_at"] = _now()
        batch["updated_at"] = _now()
        _normalize_storyboard_batch(batch)
        _write_storyboard_batch(run_id, batch)
        state["storyboard_batch"] = batch
        _set_stage(
            state,
            "storyboard",
            batch["status"],
            _storyboard_batch_summary(batch),
            batch["error"],
        )
        _add_event(
            state,
            "assistant",
            event_text,
            stage="storyboard",
            kind="stage" if batch["status"] == "needs_confirmation" else "error",
            data={
                "batch": True,
                "status": batch["status"],
                "interrupted": batch["interrupted"],
            },
        )
        _save(state)
        recovered.append(run_id)
    return recovered


def recover_interrupted_runs() -> list[str]:
    recovered = recover_interrupted_storyboard_batches()
    backup_root = (
        config.WORKSPACE
        / "_备份"
        / "重启恢复"
        / time.strftime("%Y%m%d_%H%M%S")
    )
    for item in list_runs(limit=500):
        run_id = item.get("id")
        if not run_id:
            continue
        state = _load(run_id)
        if not state:
            continue
        changed = False
        batch = state.get("previz_batch") or {}
        if batch.get("status") == "running":
            batch["status"] = "error"
            batch["error"] = "控制台重启，批量白膜预演被中断；请重新开始。"
            batch["current"] = None
            batch["finished_at"] = _now()
            batch["updated_at"] = _now()
            state["previz_batch"] = batch
            _set_stage(
                state,
                "previz",
                "error",
                batch.get("results") or {},
                batch["error"],
            )
            _add_event(
                state,
                "assistant",
                "批量白膜预演因控制台重启中断；已生成的 staging 文件仍保留，可重新开始。",
                stage="previz",
                kind="error",
                data={"batch": True, "status": "error", "interrupted": True},
            )
            recovered.append(run_id)
            changed = True
        for stage_name in STAGE_LABELS:
            stage = _stage(state, stage_name)
            if stage.get("status") != "running":
                continue
            if stage_name == "asset_gen":
                continue
            stage["status"] = "error"
            stage["error"] = "控制台重启，工序被中断；请重试。"
            stage["updated_at"] = _now()
            _add_event(
                state,
                "assistant",
                f"{STAGE_LABELS[stage_name]}因控制台重启中断；staging 已保留，可重试。",
                stage=stage_name,
                kind="error",
                data={"status": "error", "interrupted": True},
            )
            recovered.append(f"{run_id}:{stage_name}")
            changed = True
        if not changed:
            continue
        backup_root.mkdir(parents=True, exist_ok=True)
        shutil.copy2(
            _state_path(run_id),
            backup_root / f"{run_id}_run.json",
        )
        _save(state)
    return recovered


def _copy_previz_outputs(src_dir: Path, target_dir: Path, backup_root: Path) -> list[str]:
    allowed_root = (MANJU / "03_分镜脚本").resolve()
    target = target_dir.resolve()
    if not target.is_relative_to(allowed_root):
        raise ValueError("预演目标目录越界")
    copied = []
    for source in sorted(src_dir.rglob("*")):
        if not source.is_file():
            continue
        if source.suffix.lower() in {".py", ".pyc"} or "__pycache__" in source.parts:
            continue
        relative = source.relative_to(src_dir)
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            backup = backup_root / relative
            backup.parent.mkdir(parents=True, exist_ok=True)
            if not backup.exists():
                shutil.copy2(destination, backup)
        shutil.copy2(source, destination)
        copied.append(str(relative))
    return copied


def learn_storyboard_sample(path: Path | str, style: str | None = None) -> dict:
    source = Path(path)
    if not source.is_file():
        return {"ok": False, "error": "学习样本文件不存在"}
    text = source.read_text(encoding="utf-8-sig", errors="replace")
    if not text.strip():
        return {"ok": False, "error": "学习样本为空"}
    if style not in STYLE_DIRS:
        style = "real" if "仿真人" in str(source) else "3d" if "3D漫" in str(source) else "real"
    matches = list(re.finditer(r"(?m)^分镜\s*(\d+)\s*$", text))
    segments = []
    field_order = []
    previz_refs = set()
    shot_counts = []
    tail_rules = []
    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        block = text[start:end].strip()
        if not block:
            continue
        lines = block.splitlines()
        fields = []
        shot_count = 0
        for line in lines:
            value = line.strip()
            field_match = re.match(
                r"^(画面质感与风格|光影设定|场景|角色站位及装备态|画面风格|场景设定|场景描述|角色站位与表演姿态|预演|镜头内容)[：:]",
                value,
            )
            if field_match and field_match.group(1) not in fields:
                fields.append(field_match.group(1))
            if re.match(r"^镜头\d+[，,：:]", value):
                shot_count += 1
            if value.startswith("@"):
                previz_refs.update(re.findall(r"@[^\s，。；、]+", value))
            if any(word in value for word in ("禁止", "不得", "不要")) and len(value) <= 240:
                if value not in tail_rules:
                    tail_rules.append(value)
        for field in fields:
            if field not in field_order:
                field_order.append(field)
        shot_counts.append(shot_count)
        segments.append(
            {
                "number": int(match.group(1)),
                "field_order": fields,
                "shots": shot_count,
                "header": lines[0][:500] if lines else "",
            }
        )
    if not segments:
        return {"ok": False, "error": "没有识别到“分镜N”格式"}
    first_match = matches[0]
    first_end = matches[1].start() if len(matches) > 1 else len(text)
    exemplar = text[first_match.start():first_end].strip()[:7000]
    sample = {
        "style": style,
        "source": str(source),
        "filename": source.name,
        "learned_at": _now(),
        "segment_count": len(segments),
        "field_order": field_order,
        "shot_range": [min(shot_counts or [0]), max(shot_counts or [0])],
        "previz_ref_examples": sorted(previz_refs)[:20],
        "tail_rules": tail_rules[-8:],
        "segments": segments[:20],
        "exemplar": exemplar,
    }
    STORYBOARD_LEARNING_FILE.parent.mkdir(parents=True, exist_ok=True)
    if STORYBOARD_LEARNING_FILE.exists():
        backup = STORYBOARD_LEARNING_FILE.with_name(
            f"storyboard_learning_{time.strftime('%Y%m%d_%H%M%S')}.json"
        )
        shutil.copy2(STORYBOARD_LEARNING_FILE, backup)
    try:
        data = json.loads(STORYBOARD_LEARNING_FILE.read_text(encoding="utf-8"))
    except Exception:
        data = {"version": 1, "samples": []}
    samples = [
        item
        for item in data.get("samples") or []
        if not (
            item.get("source") == str(source)
            or (item.get("style") == style and item.get("filename") == source.name)
        )
    ]
    samples.append(sample)
    data = {"version": 1, "samples": samples[-12:]}
    temp = STORYBOARD_LEARNING_FILE.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, STORYBOARD_LEARNING_FILE)
    return {"ok": True, "sample": sample}


def _storyboard_learning_context(state: dict) -> str:
    try:
        data = json.loads(STORYBOARD_LEARNING_FILE.read_text(encoding="utf-8"))
    except Exception:
        return ""
    samples = [
        item
        for item in data.get("samples") or []
        if item.get("style") == state.get("style")
    ]
    if not samples:
        return ""
    sample = samples[-1]
    order = " → ".join(sample.get("field_order") or [])
    shot_range = sample.get("shot_range") or [0, 0]
    lines = [
        f"已学习样本：{sample.get('filename')}（{STYLE_DIRS.get(sample.get('style'), sample.get('style'))}）",
        f"标准段结构：分镜N，随后按字段顺序 {order}。",
        f"每段镜头数参考：{shot_range[0]}–{shot_range[1]} 个。",
        "只学习格式、字段、镜头写法、预演绑定和尾部禁则；"
        "绝对不要复用样本中的剧名、人物名、场景名、台词、剧情、编号或预演资产名。",
    ]
    if sample.get("tail_rules"):
        lines.append("尾部固定禁则：" + "；".join(sample["tail_rules"]))
    exemplar = str(sample.get("exemplar") or "").strip()
    if exemplar:
        lines.extend(
            [
                "",
                "【格式样例，仅学结构，不得复刻内容】",
                exemplar,
            ]
        )
    return "\n".join(lines)


def _storyboard_previz_context(state: dict, ep_num: int) -> str:
    """把本集预演 JSON 与真实可绑定的预演资产名喂给分镜模型。"""
    storyboard_dir = Path(state.get("paths", {}).get("storyboard_dir") or "")
    previz_root = storyboard_dir / "_预演"
    if not previz_root.is_dir():
        return ""
    ep = f"E{ep_num:02d}"
    data_candidates = [
        previz_root / "data" / f"{ep}.json",
        previz_root / f"{ep}.json",
    ]
    data_path = next((path for path in data_candidates if path.is_file()), None)
    upload_dir = previz_root / "_寒霜上传_分镜图"
    if upload_dir.is_dir():
        image_paths = sorted(
            path
            for path in upload_dir.iterdir()
            if path.is_file()
            and path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
            and path.stem.startswith(f"{ep}_")
        )
    else:
        image_paths = sorted(
            path
            for path in previz_root.iterdir()
            if path.is_file()
            and path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
            and re.fullmatch(rf"{re.escape(ep)}_\d{{2}}", path.stem)
        )
    scene_paths = sorted(
        path
        for path in previz_root.glob(f"{ep}-S*.png")
        if path.is_file()
    )
    segment_json = sorted(
        previz_root.glob(f"{ep}_[0-9][0-9].json")
    )
    if not data_path and not image_paths and not segment_json:
        return ""
    image_by_seg = {}
    for path in image_paths:
        match = re.search(rf"{re.escape(ep)}_(\d{{2}})$", path.stem)
        if match:
            image_by_seg[int(match.group(1))] = hanshuang_import.preview_asset_name(path)
    segment_rows = []
    if data_path:
        try:
            data_obj = json.loads(data_path.read_text(encoding="utf-8", errors="replace"))
            for index, segment in enumerate(data_obj.get("segs") or [], 1):
                seg_no = int(segment.get("seg") or index)
                asset_name = image_by_seg.get(seg_no)
                segment_rows.append(
                    "- 分镜{seg}: {asset} | 场景 {scene} | 入画 {onstage} | 在场 {present} | {note}".format(
                        seg=seg_no,
                        asset=f"@{asset_name}" if asset_name else "（缺少段图资产名）",
                        scene=segment.get("scene") or "-",
                        onstage=segment.get("onstage") or "-",
                        present=segment.get("present") or "-",
                        note=segment.get("note") or "",
                    )
                )
        except Exception:
            data_obj = None
    lines = [
        f"本集预演目录：{previz_root}",
        "以下预演资产名是寒霜中已经实际可用的名字，分镜里的 @ 必须逐字使用，"
        "不得把示例里的 `预演E…_分镜…` 当成真实名字，也不得自造预演名：",
        "预演字段固定写成 `预演：@预演资产名 机位序 …`；"
        "@资产名后只能跟一个半角空格，禁止使用 `|` 或 `｜`，"
        "其余字段之间也用空格分隔。",
    ]
    for path in image_paths:
        lines.append(f"- {hanshuang_import.preview_asset_name(path)}")
    if segment_rows:
        lines.extend(
            [
                "",
                "本集预演段序必须逐段一一对应；不得合并、拆分、遗漏或新增段：",
                *segment_rows,
                "每个“分镜N”必须跟随同号预演段，并逐字写出上表对应的 @预演资产名。",
            ]
        )
    if scene_paths:
        lines.append("本集场景预演图（仅作上下文，不作为段图 @）：")
        lines.extend(f"- {path.stem}" for path in scene_paths)
    if data_path:
        try:
            raw = data_path.read_text(encoding="utf-8", errors="replace")
            lines.extend(["", f"本集预演数据（{data_path.name}）：", raw[:140000]])
        except Exception:
            pass
    if segment_json:
        lines.append("本集段级预演 JSON：" + "、".join(path.name for path in segment_json))
    return "\n".join(lines)


def _run_stage_impl(
    run_id: str,
    stage: str,
    apply: bool = False,
    episode: str | None = None,
    model: str | None = None,
    preserve_assets: str = "none",
) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    if episode:
        state["selected_episode"] = episode

    try:
        if stage == "split":
            if apply:
                preview_files = (_stage(state, "split").get("result") or {}).get("files") or []
                if not preview_files:
                    return {
                        "ok": False,
                        "error": "先做拆集试运行并检查预览，再确认写入",
                    }
                existing_dir = Path(state["paths"]["script_dir"])
                if existing_dir.exists() and any(existing_dir.glob("*.txt")):
                    return {
                        "ok": False,
                        "error": "正式分集目录已有 TXT；为避免覆盖，请先手动备份或清空后再确认写入",
                    }
                raw_target = Path(state["paths"]["raw_dir"]) / state["filename"]
                if raw_target.exists():
                    if raw_target.read_bytes() != Path(state["script_path"]).read_bytes():
                        return {
                            "ok": False,
                            "error": "同名原始剧本已存在且内容不同；为避免覆盖，请更换剧名或先手动核对",
                        }
                else:
                    _copy_to_project(state)
                    shutil.copy2(state["script_path"], raw_target)
                result = _run_tool(
                    [
                        sys.executable,
                        str(SPLIT_SCRIPT),
                        str(raw_target),
                        state["drama"],
                        state["paths"]["script_dir"],
                    ]
                )
                files = _list_txt(Path(state["paths"]["script_dir"]))
                _sync_episode(state, files)
                ok = result["returncode"] == 0
                _set_stage(
                    state,
                    "split",
                    "done" if ok else "error",
                    {"stdout": result["stdout"], "stderr": result["stderr"], "files": files},
                    None if ok else "拆集失败",
                )
                _set_stage(state, "split_check", "pending")
                _save(state)
                return {"ok": ok, "state": state}

            preview_dir = _run_dir(run_id) / "staging" / "split_preview"
            preview_dir.mkdir(parents=True, exist_ok=True)
            result = _run_tool(
                [
                    sys.executable,
                    str(SPLIT_SCRIPT),
                    state["script_path"],
                    state["drama"],
                    str(preview_dir),
                ]
            )
            files = _list_txt(preview_dir)
            _sync_episode(state, files)
            ok = result["returncode"] == 0
            _set_stage(
                state,
                "split",
                "needs_confirmation" if ok else "error",
                {"stdout": result["stdout"], "stderr": result["stderr"], "files": files},
                None if ok else "拆集试运行失败",
            )
            _save(state)
            return {"ok": ok, "state": state}

        if stage == "split_check":
            script_path = Path(state["script_path"])
            if Path(state["paths"]["raw_dir"]).exists():
                candidate = Path(state["paths"]["raw_dir"]) / state["filename"]
                if candidate.exists():
                    script_path = candidate
            result = _run_tool(
                [
                    sys.executable,
                    str(CHECK_SPLIT),
                    str(script_path),
                    state["paths"]["script_dir"],
                    state["drama"],
                ]
            )
            ok = result["returncode"] == 0
            _set_stage(
                state,
                "split_check",
                "done" if ok else "error",
                {"stdout": result["stdout"], "stderr": result["stderr"]},
                None if ok else "拆集质检未通过",
            )
            _save(state)
            return {"ok": ok, "state": state}

        if stage == "assets":
            if _stage(state, "split")["status"] != "done":
                return {"ok": False, "error": "先完成并确认拆集"}
            raw_target = Path(state["paths"]["raw_dir"]) / state["filename"]
            world_profile = _ensure_world_profile(state, raw_target)
            _save(state)
            capability_id = "asset_extract_3d" if state["style"] == "3d" else "asset_extract_real"
            result = capabilities.run(
                capability_id,
                {
                    "source_path": str(raw_target),
                    "output_name": f"{state['drama']}_资产清单.json",
                    "max_tokens": 64000,
                    "model": model or None,
                    "progress_path": str(_progress_path(run_id)),
                    "progress_stage": "assets",
                    "world_profile": _world_profile_block(state),
                },
                apply=False,
            )
            if not result.get("ok"):
                _set_stage(state, "assets", "error", result, result.get("error"))
                _save(state)
                return {"ok": False, "error": result.get("error") or "资产生成失败", "state": state}
            staging_asset = _run_dir(run_id) / "staging" / "assets.json"
            shutil.copy2(result["output_path"], staging_asset)
            try:
                generated_manifest = json.loads(
                    staging_asset.read_text(encoding="utf-8-sig")
                )
                world_audit = world_style.audit_manifest(
                    generated_manifest,
                    world_profile,
                )
                generated_manifest["项目设定"] = world_style.manifest_profile(
                    world_profile
                )
                staging_asset.write_text(
                    json.dumps(generated_manifest, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except Exception:
                world_audit = []
            preserve_summary = {
                "mode": "none",
                "kept": 0,
                "replaced": 0,
                "names": [],
            }
            existing_asset = Path(state["paths"]["asset_json"])
            if preserve_assets != "none" and existing_asset.is_file():
                try:
                    generated_manifest = json.loads(
                        staging_asset.read_text(encoding="utf-8-sig")
                    )
                    existing_manifest = json.loads(
                        existing_asset.read_text(encoding="utf-8-sig")
                    )
                    generated_manifest, preserve_summary = _merge_preserved_asset_rows(
                        generated_manifest,
                        existing_manifest,
                        preserve_assets,
                    )
                    staging_asset.write_text(
                        json.dumps(generated_manifest, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                except Exception as exc:
                    return {
                        "ok": False,
                        "error": f"资产已重新抽取，但合并保留资产失败：{exc}",
                        "state": state,
                    }
            _set_stage(
                state,
                "assets",
                "needs_confirmation",
                {
                    "output_path": str(staging_asset),
                    "chars": result.get("chars"),
                    "preview": result.get("preview"),
                    "model": result.get("model"),
                    "counts": _asset_counts_from_file(staging_asset),
                    "preserve": preserve_summary,
                    "world_profile": world_style.profile_summary(world_profile),
                    "world_audit": world_audit[:80],
                    "world_audit_count": len(world_audit),
                },
            )
            if preserve_summary.get("kept"):
                _add_event(
                    state,
                    "assistant",
                    f"重新提资产已保留 {preserve_summary['kept']} 项旧资产"
                    + (
                        "（主角及其全部形态）。"
                        if preserve_assets == "protagonists"
                        else "。"
                    ),
                    stage="assets",
                    kind="stage",
                    data={"status": "needs_confirmation", "preserve": preserve_summary},
                )
            if world_audit:
                _add_event(
                    state,
                    "assistant",
                    f"年代题材校验发现 {len(world_audit)} 处可能错位："
                    f"已按「{world_profile.get('era')}」标记，请先修正再做终稿。",
                    stage="assets",
                    kind="stage",
                    data={
                        "status": "world_audit",
                        "count": len(world_audit),
                        "items": world_audit[:20],
                    },
                )
            _save(state)
            return {"ok": True, "state": state}

        if stage == "previz":
            ep = str(state.get("selected_episode") or "01")
            ep_num = int(re.sub(r"\D", "", ep) or "1")
            result = _generate_previz(
                run_id,
                state,
                ep_num,
                progress_stage="previz",
                force=True,
            )
            if not result.get("ok"):
                _set_stage(
                    state,
                    "previz",
                    "error",
                    {
                        "stdout": result.get("stdout"),
                        "stderr": result.get("stderr"),
                        "scenes": result.get("scenes"),
                        "segs": result.get("segs"),
                        "shots": result.get("shots"),
                        "images": result.get("images"),
                    },
                    result.get("error") or "白膜预演失败",
                )
                _save(state)
                return {"ok": False, "error": result.get("error") or "白膜预演失败", "state": state}
            payload = {
                key: result.get(key)
                for key in (
                    "output_path",
                    "data_path",
                    "episode",
                    "stdout",
                    "stderr",
                    "scenes",
                    "segs",
                    "shots",
                    "images",
                    "scene_images",
                    "segment_images",
                    "index_image",
                    "all_16_9",
                    "preview_files",
                )
            }
            _set_stage(state, "previz", "needs_confirmation", payload)
            _save(state)
            return {"ok": True, "state": state}

        if stage == "storyboard":
            if _stage(state, "split")["status"] != "done":
                return {"ok": False, "error": "先完成拆集"}
            if _stage(state, "assets")["status"] != "done":
                return {"ok": False, "error": "先确认资产入库"}
            if _stage(state, "previz")["status"] != "done":
                return {"ok": False, "error": "先完成并确认白膜预演"}
            ep = str(state.get("selected_episode") or "01")
            ep_num = int(re.sub(r"\D", "", ep) or "1")
            episode_file = Path(state["paths"]["script_dir"]) / f"{state['drama']}-{ep_num:02d}.txt"
            if not episode_file.exists():
                return {"ok": False, "error": f"找不到分集剧本：{episode_file.name}"}
            _ensure_world_profile(
                state,
                Path(str(state.get("script_path") or "")),
            )
            capability_id = "storyboard_3d" if state["style"] == "3d" else "storyboard_real"
            previz_context = _storyboard_previz_context(state, ep_num)
            result = capabilities.run(
                capability_id,
                {
                    "source_path": str(episode_file),
                    "asset_path": state["paths"]["asset_json"],
                    "output_name": f"{state['drama']}-{ep_num}-分镜.txt",
                    "max_tokens": 60000,
                    "model": model or None,
                    "progress_path": str(_progress_path(run_id)),
                    "progress_stage": "storyboard",
                    "previz_context": previz_context,
                    "storyboard_reference": _storyboard_learning_context(state),
                    "world_profile": _world_profile_block(state),
                },
                apply=False,
            )
            if not result.get("ok"):
                fresh = _load(run_id) or state
                _set_stage(fresh, "storyboard", "error", result, result.get("error"))
                _save(fresh)
                return {"ok": False, "error": result.get("error") or "分镜生成失败", "state": fresh}
            staging_storyboard = _run_dir(run_id) / "staging" / "storyboard.txt"
            staging_storyboard.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(result["output_path"], staging_storyboard)
            raw_content = staging_storyboard.read_text(encoding="utf-8")
            # fresh 必须在成功路径上也先赋值：只有失败分支赋过值，
            # 走成功路径时这里是 UnboundLocalError（出分镜必崩）。
            fresh = _load(run_id) or state
            content = _normalize_storyboard_content(fresh, raw_content, ep_num)
            # 仿真人分镜必须过一遍后处理：补时序标记 ①/②/③/④、按剧本逐字还原台词、
            # 补齐段尾三行。这些函数原来只在「针对性修复」里调用，正常出分镜没接，
            # 导致 14 条说道镜缺时序标记 + 台词括号情绪被吞，质检必挂。
            if fresh.get("style") == "real" or fresh.get("style_dir") == "仿真人":
                content = _postprocess_real_storyboard(
                    content, episode_file.read_text(encoding="utf-8")
                )
            if content != raw_content:
                staging_storyboard.write_text(content, encoding="utf-8")
            _set_stage(
                fresh,
                "storyboard",
                "needs_confirmation",
                {
                    "output_path": str(staging_storyboard),
                    "chars": len(content),
                    "preview": content[:4000],
                    "episode": ep_num,
                    "model": result.get("model"),
                },
            )
            _save(fresh)
            return {"ok": True, "state": fresh}

        if stage == "storyboard_check":
            ep = str(state.get("selected_episode") or "01")
            ep_num = int(re.sub(r"\D", "", ep) or "1")
            storyboard_path = _storyboard_file(state, ep_num)
            staging = _run_dir(run_id) / "staging" / "storyboard.txt"
            if not storyboard_path.exists() and staging.exists():
                storyboard_path = staging
            episode_file = Path(state["paths"]["script_dir"]) / f"{state['drama']}-{ep_num:02d}.txt"
            if not storyboard_path.exists() or not episode_file.exists():
                return {"ok": False, "error": "缺少分镜或分集剧本"}
            if state["style"] == "3d":
                cmd = [
                    sys.executable,
                    str(CHECK_STORYBOARD_3D),
                    str(storyboard_path),
                    str(episode_file),
                ]
                asset_json = Path(state["paths"]["asset_json"])
                if asset_json.exists():
                    cmd.extend(["--assets", str(asset_json)])
            else:
                cmd = [
                    sys.executable,
                    str(CHECK_STORYBOARD_REAL),
                    str(storyboard_path),
                    str(episode_file),
                ]
            result = _run_tool(cmd)
            ok = result["returncode"] == 0
            _set_stage(
                state,
                "storyboard_check",
                "done" if ok else "error",
                {"stdout": result["stdout"], "stderr": result["stderr"]},
                None if ok else "分镜质检未通过",
            )
            _save(state)
            return {"ok": ok, "state": state}

        return {"ok": False, "error": "未知阶段"}
    except Exception as exc:
        _set_stage(state, stage, "error", None, str(exc))
        _save(state)
        return {"ok": False, "error": str(exc), "state": state}


def _run_stage_coordinated(
    run_id: str,
    stage: str,
    apply: bool = False,
    episode: str | None = None,
    model: str | None = None,
    preserve_assets: str = "none",
) -> dict:
    before = _load(run_id)
    if not before:
        return {"ok": False, "error": "流水线不存在"}
    if stage not in STAGE_LABELS:
        return {"ok": False, "error": "未知阶段"}
    previous = _stage(before, stage).get("status") or "pending"
    _set_progress(run_id, stage, "start", 3, f"准备{STAGE_LABELS[stage]}")
    _set_stage(before, stage, "running")
    _save(before)

    result = _run_stage_impl(
        run_id,
        stage,
        apply=apply,
        episode=episode,
        model=model,
        preserve_assets=preserve_assets,
    )
    state = result.get("state") or _load(run_id) or before
    stage_state = _stage(state, stage)
    if stage_state.get("status") == "running":
        if result.get("state") is None:
            stage_state["status"] = previous
            stage_state["error"] = result.get("error")
            stage_state["updated_at"] = _now()
        else:
            _set_stage(
                state,
                stage,
                "error" if not result.get("ok") else "done",
                error=result.get("error") if not result.get("ok") else None,
            )
    if result.get("ok") is False and result.get("state") is None:
        _add_event(
            state,
            "assistant",
            f"没有执行：{result.get('error') or '条件未满足'}",
            stage=stage,
            kind="error",
            data={"status": "blocked"},
        )
    else:
        _record_stage_event(state, stage)
    _save(state)
    _clear_progress(run_id)
    if result.get("state") is None:
        result["state"] = state
    return result


def run_stage(
    run_id: str,
    stage: str,
    apply: bool = False,
    episode: str | None = None,
    model: str | None = None,
    preserve_assets: str = "none",
) -> dict:
    if stage not in STAGE_LABELS:
        return {"ok": False, "error": "未知阶段"}
    return _FLOW.execute(
        run_id,
        f"stage:{stage}",
        _run_stage_coordinated,
        args=(run_id, stage),
        kwargs={
            "apply": apply,
            "episode": episode,
            "model": model,
            "preserve_assets": preserve_assets,
        },
        label=STAGE_LABELS[stage],
    )


def _confirm_stage_impl(run_id: str, stage: str) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    try:
        if stage == "previz":
            error = _previz_prereq_error(state)
            if error:
                return {"ok": False, "error": error}
            previz_stage = _stage(state, "previz")
            result = previz_stage.get("result") or {}
            if previz_stage.get("status") != "needs_confirmation":
                return {"ok": False, "error": "没有待确认的白膜预演"}
            dirty_episodes = (
                state.get("previz_batch") or {}
            ).get("asset_dirty_episodes") or []
            if dirty_episodes:
                return {
                    "ok": False,
                    "error": (
                        f"资产终稿已更新，还有 {len(dirty_episodes)} 集预演需要重跑；"
                        "重跑完成后再确认写入"
                    ),
                }
            staging = Path(result.get("output_path") or "")
            if not staging.exists():
                return {"ok": False, "error": "预演 staging 已不存在"}
            ep = int(result.get("episode") or state.get("selected_episode") or 1)
            target = Path(state["paths"]["storyboard_dir"]) / "_预演"
            backup_root = config.WORKSPACE / "_备份" / "previz" / run_id
            copied = _copy_previz_outputs(staging, target, backup_root)
            _set_stage(
                state,
                "previz",
                "done",
                {
                    "output_path": str(target),
                    "data_path": str(target / "data" / f"E{ep:02d}.json"),
                    "episode": ep,
                    "scenes": result.get("scenes", 0),
                    "segs": result.get("segs", 0),
                    "shots": result.get("shots", 0),
                    "images": result.get("images", 0),
                    "all_16_9": result.get("all_16_9", False),
                    "preview_files": result.get("preview_files", []),
                    "files": copied,
                },
            )
            _save(state)
            return {"ok": True, "state": state}

        if stage == "assets":
            staging = _run_dir(run_id) / "staging" / "assets.json"
            if not staging.exists():
                return {"ok": False, "error": "没有待确认的资产文件"}
            content = _normalize_json(staging.read_text(encoding="utf-8"))
            profile = _ensure_world_profile(
                state,
                Path(str(state.get("script_path") or "")),
            )
            try:
                manifest_data = json.loads(content)
                audit = world_style.audit_manifest(
                    manifest_data,
                    profile,
                )
            except Exception:
                manifest_data = None
                audit = []
            if audit:
                return {
                    "ok": False,
                    "requires_world_fix": True,
                    "world_audit": audit[:80],
                    "error": (
                        f"资产中有 {len(audit)} 处与「{profile.get('era')}」"
                        "不匹配的年代词；请先修正 staging 资产或重新提资产，"
                        "再确认入库。"
                    ),
                }
            if manifest_data is not None:
                manifest_data["项目设定"] = world_style.manifest_profile(profile)
                content = json.dumps(
                    manifest_data,
                    ensure_ascii=False,
                    indent=2,
                )
            staging.write_text(content, encoding="utf-8")
            result = _safe_write(state["paths"]["asset_json"], content, run_id)
            if not result["ok"]:
                return {"ok": False, "error": result["stdout"] or result["stderr"]}
            _set_stage(
                state,
                "assets",
                "done",
                {
                    "output_path": state["paths"]["asset_json"],
                    "counts": _asset_counts_from_text(content),
                    "world_profile": world_style.profile_summary(profile),
                },
            )
            _set_stage(state, "storyboard", "pending")
            _save(state)
            return {"ok": True, "state": state}

        if stage == "storyboard":
            staging = _run_dir(run_id) / "staging" / "storyboard.txt"
            if not staging.exists():
                return {"ok": False, "error": "没有待确认的分镜文件"}
            ep = str(state.get("selected_episode") or "01")
            ep_num = int(re.sub(r"\D", "", ep) or "1")
            target = _storyboard_file(state, ep_num)
            content = _normalize_storyboard_content(
                state,
                staging.read_text(encoding="utf-8"),
                ep_num,
            )
            result = _safe_write(str(target), content, run_id)
            if not result["ok"]:
                return {"ok": False, "error": result["stdout"] or result["stderr"]}
            _set_stage(
                state,
                "storyboard",
                "done",
                {
                    "output_path": str(target),
                    "episode": ep_num,
                    "chars": len(content),
                },
            )
            _set_stage(state, "storyboard_check", "pending")
            _save(state)
            return {"ok": True, "state": state}

        return {"ok": False, "error": "该阶段不支持确认"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def confirm_stage(run_id: str, stage: str) -> dict:
    result = _confirm_stage_impl(run_id, stage)
    state = result.get("state") or _load(run_id)
    if state:
        if result.get("ok"):
            _record_stage_event(state, stage)
        else:
            _add_event(
                state,
                "assistant",
                f"确认未完成：{result.get('error') or '未知错误'}",
                stage=stage,
                kind="error",
                data={"status": "error"},
            )
        _save(state)
        result["state"] = state
    return result


def read_stage_content(run_id: str, stage: str, episode=None) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    if stage == "assets":
        path = _run_dir(run_id) / "staging" / "assets.json"
    elif stage == "storyboard":
        if episode:
            ep_num = int(re.sub(r"\D", "", str(episode)) or "1")
            path = (
                _storyboard_batch_dir(run_id)
                / f"{state['drama']}-{ep_num:02d}-分镜.txt"
            )
        else:
            path = _run_dir(run_id) / "staging" / "storyboard.txt"
    elif stage == "storyboard_repair":
        repair = state.get("storyboard_repair") or {}
        path = Path(repair.get("staging_path") or "")
    else:
        return {"ok": False, "error": "该阶段不可编辑"}
    if not path.exists():
        return {"ok": False, "error": "暂无可编辑内容"}
    return {"ok": True, "content": path.read_text(encoding="utf-8"), "path": str(path)}


def save_stage_content(
    run_id: str, stage: str, content: str, episode=None
) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    if stage == "assets":
        path = _run_dir(run_id) / "staging" / "assets.json"
        path.write_text(content, encoding="utf-8")
        _set_stage(
            state,
            stage,
            "needs_confirmation",
            {
                "output_path": str(path),
                "chars": len(content),
                "preview": content[:4000],
                "counts": _asset_counts_from_text(content),
            },
        )
        _save(state)
        return {"ok": True, "state": state}
    if stage == "storyboard_repair":
        repair = state.get("storyboard_repair") or {}
        path = Path(repair.get("staging_path") or "")
        if not path.is_file():
            return {"ok": False, "error": "没有可编辑的修复预览"}
        path.write_text(content, encoding="utf-8")
        ep_num = int(
            re.sub(
                r"\D",
                "",
                str(repair.get("episode") or state.get("selected_episode") or "1"),
            )
            or "1"
        )
        after = _run_storyboard_checker(state, path, ep_num)
        after_issues, after_global = _parse_storyboard_issues(after["stdout"])
        repair["after"] = {
            "ok": after["returncode"] == 0,
            "count": sum(len(value) for value in after_issues.values())
            + len(after_global),
            "stdout": after["stdout"],
            "stderr": after["stderr"],
        }
        repair["remaining"] = sorted(after_issues)
        repair["edited_at"] = _now()
        repair["status"] = "needs_confirmation"
        state["storyboard_repair"] = repair
        _save(state)
        return {"ok": True, "state": state}
    if stage != "storyboard":
        return {"ok": False, "error": "该阶段不可编辑"}
    normalize_episode = int(
        re.sub(
            r"\D",
            "",
            str(episode or state.get("selected_episode") or "1"),
        )
        or "1"
    )
    content = _normalize_storyboard_content(
        state,
        content,
        normalize_episode,
    )
    if episode:
        ep_num = int(re.sub(r"\D", "", str(episode)) or "1")
        batch = read_storyboard_batch(run_id).get("batch") or {}
        if batch.get("status") == "running":
            return {"ok": False, "error": "批量出分镜还在运行，完成后再编辑"}
        path = (
            _storyboard_batch_dir(run_id)
            / f"{state['drama']}-{ep_num:02d}-分镜.txt"
        )
        if not path.exists():
            return {"ok": False, "error": "该集暂无可编辑的分镜"}
        path.write_text(content, encoding="utf-8")
        results = batch.setdefault("results", {})
        item = results.get(str(ep_num))
        if item:
            item["chars"] = len(content)
            item["edited_at"] = _now()
        batch["updated_at"] = _now()
        _write_storyboard_batch(run_id, batch)
        state["storyboard_batch"] = batch
        _set_stage(
            state,
            "storyboard",
            "needs_confirmation",
            _storyboard_batch_summary(batch),
        )
        _add_event(
            state,
            "assistant",
            f"已编辑第 {ep_num:02d} 集分镜（staging），仍需确认入库。",
            stage="storyboard",
            kind="stage",
            data={"batch": True, "episode": ep_num, "status": "needs_confirmation"},
        )
        _save(state)
        return {"ok": True, "state": state}
    path = _run_dir(run_id) / "staging" / "storyboard.txt"
    path.write_text(content, encoding="utf-8")
    ep_num = int(re.sub(r"\D", "", str(state.get("selected_episode") or "1")) or "1")
    _set_stage(
        state,
        stage,
        "needs_confirmation",
        {
            "output_path": str(path),
            "chars": len(content),
            "preview": content[:4000],
            "episode": ep_num,
        },
    )
    _save(state)
    return {"ok": True, "state": state}


def _episode_label(value) -> str | None:
    """质检记录里的集号统一成两位字符串（1 → "01"），跟分镜文件名口径一致。"""
    if value is None or value == "":
        return None
    text = str(value).strip()
    return text.zfill(2) if text.isdigit() else text


def _dashboard_activity(events: list, limit: int = 8) -> list[dict]:
    """首页「最近动态」只留展示用得上的字段。

    原始 event 里带 stdout、嵌套的用户对象（含账号名）等，首页一行字用不到，
    一次 8 条会把响应撑大，也把别处的数据顺手送到前端。

    **过滤顺序很重要**：先剔掉聊天记录，再取最后 N 条。
    2026-12-01 回归发现：原来是「先取最后 8 条、再由前端滤 chat」，
    某部剧最近一直在聊天（最后 8 条全是 chat），前端滤完一条不剩，
    界面显示「本轮还没有新的工序动态」——而状态里其实有 219 条工序动态。
    先切后滤 = 真实动态永远看不到，这是 bug 不是设计。
    """
    rows = []
    for event in events:
        if not isinstance(event, dict):
            continue
        kind = str(event.get("kind") or "").strip()
        if kind in {"chat", ""}:
            # 聊天（以及没有 kind 的旧记录）不上首页；跟前端过滤口径保持一致
            continue
        rows.append(
            {
                "at": event.get("at") or "",
                "text": event.get("text") or "",
                "stage": event.get("stage"),
                "kind": kind,
            }
        )
    return rows[-limit:]


def dashboard(run_id: str) -> dict:
    """仪表盘首页要的全部数字，一次请求给全。

    每个字段都来自 state 里已经存在的记录，**算不出来就是 None，不用 0 冒充**：
    0 会被前端渲染成「零」，而「没做过」和「结果是零」在界面上是两回事。

    资产数取 `stages.assets.result.counts`（流水线自己统计的口径），
    不是 `资产清单.json` 里的条目数 —— 两者不一样（清单里同一角色可能有多个
    服装版本，文件数是 142、统计口径是 80），界面上必须跟工序结果一致。
    """
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    stages = state.get("stages") or {}
    manual = state.get("manual_stages") or {}
    episodes = _episode_numbers(state)

    def result_of(stage_key: str) -> dict:
        return (stages.get(stage_key) or {}).get("result") or {}

    asset_counts = result_of("assets").get("counts") or {}
    sb = result_of("storyboard")
    check = result_of("storyboard_check")
    check_stdout = str(check.get("stdout") or "")

    def number(pattern: str, text: str) -> int | None:
        match = re.search(pattern, text)
        return int(match.group(1)) if match else None

    # 工序行：只列这一部剧真实存在的工序（stages ∪ manual_stages），
    # 同一个 key 两边都有时以 manual 为准 —— 生资产就是这种：stages 里还是
    # needs_confirmation，手工阶段里已经 done，界面上要看人工确认后的状态。
    order = list(ROLLBACK_STAGE_ORDER)
    for source in (stages, manual):
        for key in source:
            if key not in order:
                order.append(key)
    stage_rows = []
    for key in order:
        in_stages = key in stages
        in_manual = key in manual
        if not (in_stages or in_manual):
            continue
        item = (manual.get(key) or {}) if in_manual else (stages.get(key) or {})
        label = (
            STAGE_LABELS.get(key)
            or MANUAL_STAGE_LABELS.get(key)
            or ROLLBACK_STAGE_LABELS.get(key)
            or key
        )
        stage_rows.append(
            {"key": key, "label": label, "status": item.get("status") or "pending"}
        )

    done = sum(1 for row in stage_rows if row["status"] == "done")
    return {
        "ok": True,
        "run_id": run_id,
        "drama": state.get("drama") or "",
        "project_id": state.get("project_id") or "",
        "style": state.get("style_dir") or "",
        "selected_episode": state.get("selected_episode") or "",
        "updated_at": state.get("updated_at") or "",
        "kpis": {
            "episodes": len(episodes) or None,
            "stages_done": done,
            "stages_total": len(stage_rows),
        },
        "assets": {
            "characters": asset_counts.get("人物"),
            "locations": asset_counts.get("场景"),
            "items": asset_counts.get("道具"),
            "total": asset_counts.get("total"),
        }
        if asset_counts
        else None,
        "storyboard": {
            "total": sb.get("total"),
            "completed": sb.get("completed"),
            "failed": sb.get("failed"),
            "chars": sb.get("chars"),
        }
        if sb
        else None,
        "storyboard_check": {
            "episode": _episode_label(check.get("episode")),
            "segments": number(r"段数\s*(\d+)", check_stdout),
            "shots": number(r"镜头\s*(\d+)", check_stdout),
            "lines": number(r"台词\s*(\d+)", check_stdout),
            # 质检脚本干净时打「问题: 无」，有问题时打「问题 12 条：」。
            # 后者以前被当成「解析不出来」返回 None，界面会显示「—」——
            # 有 12 处问题却像是没数据，比显示 0 更糟。
            "issues": (
                0
                if "问题: 无" in check_stdout
                else number(r"问题\s*[:：]?\s*(\d+)\s*条", check_stdout)
            ),
        }
        if check
        else None,
        "stages": stage_rows,
        "activity": _dashboard_activity(state.get("events") or []),
    }


def state(run_id: str) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    changed = False
    batch = read_storyboard_batch(run_id).get("batch") or {}
    if batch and batch != (state.get("storyboard_batch") or {}):
        state["storyboard_batch"] = batch
        changed = True
    batch_status = batch.get("status")
    if batch_status in {"running", "needs_confirmation", "error"}:
        stage = _stage(state, "storyboard")
        stage_error = batch.get("error") if batch_status == "error" else None
        if stage.get("status") != batch_status or stage.get("error") != stage_error:
            _set_stage(
                state,
                "storyboard",
                batch_status,
                _storyboard_batch_summary(batch),
                stage_error,
            )
            changed = True
    if batch and batch_status in {"needs_confirmation", "error", "done"}:
        existing_missing = state.get("storyboard_missing") or {}
        if (
            not existing_missing
            or existing_missing.get("source_updated_at")
            != batch.get("updated_at")
        ):
            report = _build_storyboard_missing_report(run_id, state)
            report["notified"] = bool(
                existing_missing.get("notified") or report.get("notified")
            )
            state["storyboard_missing"] = report
            changed = True
            counts = report.get("counts") or {}
            if (
                int(counts.get("total") or 0)
                != int((existing_missing.get("counts") or {}).get("total") or 0)
                or not existing_missing.get("notified")
            ):
                report["notified"] = True
                _add_event(
                    state,
                    "assistant",
                    f"分镜缺资产：{counts.get('total', 0)} 项，"
                    f"影响 {len(report.get('affected_episodes') or [])} 集。"
                    "已汇总到生资产工序。",
                    stage="asset_gen",
                    kind="stage",
                    data={"status": "missing_assets", **counts},
                )
    before = len(state.get("events") or [])
    _ensure_events(state)
    if len(state.get("events") or []) != before:
        changed = True

    assets_stage = (state.get("stages") or {}).get("assets")
    if assets_stage and assets_stage.get("status") in {"needs_confirmation", "done"}:
        result = assets_stage.get("result") or {}
        if not result.get("counts"):
            candidates = []
            output_path = result.get("output_path")
            if output_path:
                candidates.append(Path(output_path))
            candidates.append(_run_dir(run_id) / "staging" / "assets.json")
            counts = {}
            for candidate in candidates:
                if candidate and candidate.exists():
                    counts = _asset_counts_from_file(candidate)
                    if counts:
                        break
            if counts:
                result["counts"] = counts
                assets_stage["result"] = result
                for event in reversed(state.get("events") or []):
                    if event.get("stage") == "assets" and event.get("kind") == "stage":
                        event["text"] = _stage_event_text(state, "assets", assets_stage)
                        break
                changed = True

    asset_gen_stage = (state.get("stages") or {}).get("asset_gen")
    if asset_gen_stage:
        result = asset_gen_stage.get("result") or {}
        before_groups = json.dumps(
            result.get("asset_groups") or {},
            ensure_ascii=False,
            sort_keys=True,
        )
        _asset_group_status(result)
        _auto_approve_passthrough_groups(result)
        after_groups = json.dumps(
            result.get("asset_groups") or {},
            ensure_ascii=False,
            sort_keys=True,
        )
        if before_groups != after_groups:
            asset_gen_stage["result"] = result
            changed = True

    if _repair_previz_batch_results(state):
        changed = True

    if changed:
        _save(state)
    state["internal_flow"] = _FLOW.snapshot(run_id)
    return {"ok": True, "state": state}


def open_stage(run_id: str, stage: str) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    if stage == "split":
        target = Path(state["paths"]["script_dir"])
        preview = _run_dir(run_id) / "staging" / "split_preview"
        if not target.exists() and preview.exists():
            target = preview
    elif stage == "raw":
        target = Path(state["paths"]["raw_dir"])
    elif stage == "assets":
        target = Path(state["paths"]["asset_manifest_dir"])
    elif stage == "asset_gen":
        target = _asset_gen_dir(run_id)
    elif stage == "previz":
        result = (_stage(state, "previz").get("result") or {})
        target = Path(result.get("output_path") or "")
        if not target.exists():
            ep = int(re.sub(r"\D", "", str(state.get("selected_episode") or "1")) or "1")
            target = _run_dir(run_id) / "staging" / f"previz_ep{ep:02d}"
    elif stage == "previz_all":
        target = _run_dir(run_id) / "staging"
    elif stage == "storyboard":
        target = Path(state["paths"]["storyboard_dir"])
    elif stage == "storyboard_batch":
        target = _storyboard_batch_dir(run_id)
    else:
        return {"ok": False, "error": "未知阶段"}
    return actions.open_path(target)


def previz_preview_path(run_id: str, filename: str) -> Path | None:
    state = _load(run_id)
    if not state:
        return None
    result = _stage(state, "previz").get("result") or {}
    base = Path(result.get("output_path") or "")
    name = Path(filename).name
    if not base.exists() or not name.lower().endswith(".png"):
        return None
    target = (base / name).resolve()
    allowed = [
        (_run_dir(run_id)).resolve(),
        (MANJU / "03_分镜脚本").resolve(),
    ]
    if not any(target.is_relative_to(root) for root in allowed):
        return None
    return target if target.exists() else None


def _viewer_root(state: dict, scope: str) -> Path:
    if scope == "split":
        root = Path(state["paths"]["script_dir"])
    elif scope == "assets":
        root = Path(state["paths"]["asset_manifest_dir"])
    elif scope == "asset_gen":
        root = _asset_gen_dir(state["id"])
    elif scope == "asset_gen_flat":
        root = _asset_flat_dir(state["id"])
    elif scope == "storyboard":
        root = Path(state["paths"]["storyboard_dir"])
    elif scope == "storyboard_batch":
        root = _storyboard_batch_dir(state["id"])
    elif scope in {"prompts_current", "prompts_archive"}:
        root = MANJU / "00_流程文档" / "01_提示词"
    elif scope == "raw":
        root = Path(state["paths"]["raw_dir"])
    elif scope == "previz":
        result = (_stage(state, "previz").get("result") or {})
        root = Path(result.get("output_path") or "")
        if not root.exists():
            production = Path(state["paths"]["storyboard_dir"]) / "_预演"
            ep = int(re.sub(r"\D", "", str(state.get("selected_episode") or "1")) or "1")
            staging = _run_dir(state["id"]) / "staging" / f"previz_ep{ep:02d}"
            root = production if production.exists() else staging
    elif scope == "previz_all":
        root = _run_dir(state["id"]) / "staging"
    else:
        raise ValueError("未知文件范围")

    allowed = [MANJU.resolve(), RUNS_ROOT.resolve()]
    resolved = root.resolve()
    if not any(resolved.is_relative_to(item) for item in allowed):
        raise ValueError("文件范围越界")
    return resolved


def _read_text_file(path: Path, limit: int = 500_000) -> tuple[str, bool]:
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "utf-8", "gbk"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", errors="replace")
    if len(text) > limit:
        return text[:limit], True
    return text, False


def _docx_text(path: Path) -> str:
    namespace = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    with zipfile.ZipFile(path) as archive:
        root = ET.fromstring(archive.read("word/document.xml"))
    paragraphs = []
    for paragraph in root.find("{%s}body" % namespace).iter("{%s}p" % namespace):
        paragraphs.append(
            "".join(
                node.text or ""
                for node in paragraph.iter("{%s}t" % namespace)
            )
        )
    return "\n".join(paragraphs)


def list_viewer_files(run_id: str, scope: str) -> dict:
    state = _load(run_id)
    if not state:
        return {"ok": False, "error": "流水线不存在"}
    try:
        root = _viewer_root(state, scope)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    items = []
    if root.exists():
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            relative = path.relative_to(root)
            if any(part.startswith(".") or part == "__pycache__" for part in relative.parts):
                continue
            if any(part == "_寒霜上传_分镜图" for part in relative.parts):
                continue
            if scope == "previz_all" and (
                not relative.parts or not relative.parts[0].startswith("previz_ep")
            ):
                continue
            suffix = path.suffix.lower()
            if scope in {"prompts_current", "prompts_archive"}:
                if suffix not in {".md", ".txt"}:
                    continue
                archive_parts = {
                    "_历史版本",
                    "_原02_提示词与智能体（待去重）",
                    "_草稿",
                    "_归档_外部归集",
                }
                lower_name = path.name.lower()
                legacy_main = any(
                    marker in lower_name
                    for marker in (
                        "wan3_v1.2",
                        "wan3_v1.3",
                        "wan3-v1.2",
                        "wan3-v1.3",
                    )
                )
                is_archive = (
                    any(part in archive_parts for part in relative.parts)
                    or legacy_main
                )
                if scope == "prompts_current" and is_archive:
                    continue
                if scope == "prompts_archive" and not is_archive:
                    continue
            if scope == "previz_all" and suffix not in IMAGE_SUFFIXES:
                continue
            if scope == "previz_all" and not (
                path.name.endswith("_索引.png")
                or re.search(r"_01\.png$", path.name)
                or re.search(r"-S1\.png$", path.name)
            ):
                continue
            if suffix in {".py", ".pyc"}:
                continue
            kind = "image" if suffix in IMAGE_SUFFIXES else "text" if suffix in TEXT_SUFFIXES or suffix == ".docx" else "other"
            try:
                stat = path.stat()
            except OSError:
                continue
            items.append(
                {
                    "path": str(relative).replace("\\", "/"),
                    "name": path.name,
                    "suffix": suffix,
                    "size": stat.st_size,
                    "mtime": datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(timespec="seconds"),
                    "kind": kind,
                    "is_image": kind == "image",
                }
            )
            if len(items) >= 3000:
                break
    if scope in {"prompts_current", "prompts_archive"}:
        for item in items:
            item["label"] = item["path"]
    if scope in {"asset_gen", "asset_gen_flat"}:
        result = _asset_gen_result(state)
        labels = {}
        for item in result.get("candidates") or []:
            rel = item.get("flat_rel") if scope == "asset_gen_flat" else item.get("rel")
            if rel:
                labels[rel] = {
                    "label": (
                        f"{STYLE_TYPE_LABELS.get(item.get('entity_type'), '资产')} · "
                        f"{item.get('name')}"
                        f"{' · 返修' if item.get('source') == 'repair' else ''}"
                    ),
                    "asset_name": item.get("name"),
                    "asset_type": item.get("entity_type"),
                    "candidate": True,
                }
        for item in result.get("user_final") or []:
            rel = item.get("rel")
            if rel:
                labels[rel] = {
                    "label": f"{STYLE_TYPE_LABELS.get(item.get('entity_type'), '资产')} · {item.get('name')} · 终稿",
                    "asset_name": item.get("name"),
                    "asset_type": item.get("entity_type"),
                    "candidate": False,
                }
        for item in items:
            meta = labels.get(item["path"])
            if not meta:
                parts = item["path"].split("/")
                if len(parts) >= 4 and parts[0] == "zizi":
                    meta = {
                        "label": f"{STYLE_TYPE_LABELS.get(parts[1], '资产')} · {parts[2]}",
                        "asset_name": parts[2],
                        "asset_type": parts[1],
                    }
            if meta:
                item.update(meta)
    if scope == "asset_gen":
        type_order = {"character": 0, "location": 1, "item": 2}
        items.sort(
            key=lambda item: (
                0 if item["is_image"] else 1,
                type_order.get(str(item.get("asset_type") or ""), 9),
                str(item.get("asset_name") or item["path"]).lower(),
                item["path"].lower(),
            )
        )
    else:
        items.sort(key=lambda item: (0 if item["is_image"] else 1, item["path"].lower()))
    return {"ok": True, "scope": scope, "root": str(root), "items": items}


def viewer_file_path(run_id: str, scope: str, relative: str) -> Path | None:
    state = _load(run_id)
    if not state:
        return None
    try:
        root = _viewer_root(state, scope)
    except Exception:
        return None
    target = (root / relative).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        return None
    return target


def read_viewer_file(run_id: str, scope: str, relative: str) -> dict:
    target = viewer_file_path(run_id, scope, relative)
    if not target:
        return {"ok": False, "error": "文件不存在"}
    suffix = target.suffix.lower()
    base = {
        "ok": True,
        "name": target.name,
        "path": relative,
        "size": target.stat().st_size,
        "suffix": suffix,
    }
    if suffix in IMAGE_SUFFIXES:
        return {**base, "kind": "image"}
    if suffix == ".docx":
        try:
            return {**base, "kind": "text", "content": _docx_text(target), "truncated": False}
        except Exception as exc:
            return {**base, "kind": "other", "error": f"docx 读取失败：{exc}"}
    if suffix in TEXT_SUFFIXES:
        content, truncated = _read_text_file(target)
        return {**base, "kind": "text", "content": content, "truncated": truncated}
    return {**base, "kind": "other"}


def open_viewer_file(run_id: str, scope: str, relative: str) -> dict:
    target = viewer_file_path(run_id, scope, relative)
    if not target:
        return {"ok": False, "error": "文件不存在"}
    return actions.open_path(target)


def knowledge_stats() -> dict:
    root = MANJU
    counts = {"md": 0, "txt": 0, "json": 0, "py": 0, "csv": 0, "docx": 0, "xlsx": 0}
    total = 0
    size = 0
    for base, _dirs, files in os.walk(root):
        for name in files:
            total += 1
            try:
                size += (Path(base) / name).stat().st_size
            except OSError:
                pass
            suffix = Path(name).suffix.lower().lstrip(".")
            if suffix in counts:
                counts[suffix] += 1
    rules_root = root / "00_流程文档"
    rule_docs = 0
    if rules_root.exists():
        rule_docs = sum(1 for item in rules_root.rglob("*.md") if item.is_file())
    return {
        "ok": True,
        "root": str(root),
        "total_files": total,
        "bytes": size,
        "counts": counts,
        "rule_docs": rule_docs,
    }


