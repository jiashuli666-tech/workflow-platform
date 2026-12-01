#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""字字动画本地工具桥。

只调用官方 HTTP 工具接口 http://127.0.0.1:8766/v1/tools/call。
不读取/修改登录、激活、设备指纹。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import urllib.error
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse


BASE = (os.environ.get("WORKFLOW_ZIZI_URL") or "http://127.0.0.1:8766").rstrip("/")


def _host_port() -> tuple[str, int]:
    """从 BASE 里取主机和端口，默认 127.0.0.1:8766。

    端口被别的程序占住时，用 WORKFLOW_ZIZI_URL 指到别的端口就不用改代码
    （2026-12-01 剪映 gateway 占 8766 那次，改端口是唯一的解）。
    """
    parsed = urlparse(BASE)
    return (parsed.hostname or "127.0.0.1"), int(parsed.port or 8766)


def probe(timeout: float = 5.0) -> dict:
    """字字动画到底在不在线——端口通不算数。

    2026-12-01 回归查出：8766 被剪映插件的 gateway 占着，旧实现只做
    `socket.create_connection`，端口一通就报「在线」，界面提示「字字已连接」，
    真调 `/v1/tools/call` 全部 404。生图、白膜预演、同步资产都走这条路，
    表现成「点了没反应 / 404」，而错误信息还怪在字字没启动上。

    现在真发一次 `zzdh_connection_status`，只有拿到 JSON 才算在线；
    端口通但接口不对，明确告诉用户「被别的程序占了」。
    """
    host, port = _host_port()
    try:
        with socket.create_connection((host, port), timeout=1.0):
            pass
    except OSError:
        return {
            "ok": False,
            "reason": "down",
            "error": f"字字动画没启动（{host}:{port} 连不上）。请先打开字字动画并登录。",
        }
    try:
        data = call("zzdh_connection_status", {}, timeout=timeout)
    except urllib.error.HTTPError as exc:
        return {
            "ok": False,
            "reason": "occupied",
            "error": (
                f"{host}:{port} 被别的程序占用了（字字接口返回 HTTP {exc.code}）。"
                "常见原因是剪映插件的 gateway 也用了这个端口，"
                "把其中一个换掉端口后，或用 WORKFLOW_ZIZI_URL 指到字字的端口再试。"
            ),
        }
    except Exception as exc:
        return {
            "ok": False,
            "reason": "bad-response",
            "error": f"字字接口没有正常返回：{exc}",
        }
    if not isinstance(data, dict):
        return {
            "ok": False,
            "reason": "bad-response",
            "error": "字字接口返回的不是 JSON 对象",
        }
    return {"ok": True, "reason": "ok", "status": data}


def service_online(timeout: float = 0.8) -> bool:
    return bool(probe(timeout=max(timeout, 5.0)).get("ok"))


def call(name: str, arguments: dict | None = None, timeout: int = 120) -> dict:
    body = json.dumps(
        {"name": name, "arguments": arguments or {}},
        ensure_ascii=False,
    ).encode("utf-8")
    request = urllib.request.Request(
        f"{BASE}/v1/tools/call",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def status() -> dict:
    return call("zzdh_connection_status", {}, timeout=20)


def project_list() -> dict:
    return call("zzdh_get_project_list", {}, timeout=30)


def ensure_project(name: str) -> dict:
    state = status()
    for project in state.get("loaded_projects") or []:
        if project.get("project_name") == name:
            return {"ok": True, "created": False, "project": project}
    existing = None
    for project in project_list().get("projects") or []:
        if project.get("name") == name:
            existing = project
            break
    if existing:
        result = call(
            "zzdh_open_project",
            {"project_path": existing.get("full_path") or existing.get("dir_name")},
            timeout=120,
        )
        return {"ok": bool(result.get("success")), "created": False, "result": result}
    result = call(
        "zzdh_create_and_open_project",
        {"name": name, "type": "paperwork"},
        timeout=120,
    )
    return {"ok": bool(result.get("success")), "created": True, "result": result}


def project_path(name: str) -> Path | None:
    for project in project_list().get("projects") or []:
        if project.get("name") != name:
            continue
        raw = project.get("full_path") or project.get("dir_name")
        if raw:
            path = Path(raw)
            if path.exists():
                return path
    return None


def _safe_part(value: str, fallback: str = "asset") -> str:
    text = re.sub(r'[<>:"/\\|?*]', "_", str(value or "")).strip()
    return text[:100] or fallback


def ensure_style_images(project_name: str, paths: list[str]) -> list[str]:
    """把风格垫图复制进字字项目目录，返回项目内绝对路径。"""
    if not paths:
        return []
    project = project_path(project_name)
    if not project:
        raise RuntimeError("字字项目目录不存在")
    target_dir = project / "参考图" / "风格锚点"
    target_dir.mkdir(parents=True, exist_ok=True)
    out = []
    for raw in paths[:4]:
        source = Path(raw)
        if not source.is_file():
            continue
        try:
            if source.resolve().is_relative_to(project.resolve()):
                out.append(str(source.resolve()))
                continue
        except OSError:
            pass
        digest = hashlib.sha1(source.read_bytes()).hexdigest()[:10]
        base_name = re.sub(r"^[0-9a-f]{10}_", "", source.name)
        target = target_dir / f"{digest}_{_safe_part(base_name)}"
        if not target.exists():
            shutil.copy2(source, target)
        out.append(str(target))
    return out


def import_candidate_image(
    project_name: str,
    entity_type: str,
    entity_id: str,
    source_path: str,
) -> str:
    """把外部图片放进字字候选目录，供 update_entity / 返修使用。"""
    project = project_path(project_name)
    if not project:
        raise RuntimeError("字字项目目录不存在")
    source = Path(source_path)
    if not source.is_file():
        raise RuntimeError("返修底图不存在")
    target_dir = project / "pipeline_entity_candidates" / (
        f"{_safe_part(entity_type)}_{_safe_part(entity_id)}"
    )
    target_dir.mkdir(parents=True, exist_ok=True)
    try:
        if source.resolve().is_relative_to(target_dir.resolve()):
            return str(source.resolve())
    except OSError:
        pass
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = target_dir / f"candidate_{stamp}_{uuid.uuid4().hex[:6]}{source.suffix or '.png'}"
    shutil.copy2(source, target)
    return str(target)


def get_entity_style(entity_type: str) -> dict:
    return call("zzdh_get_entity_style", {"entity_type": entity_type}, timeout=30)


def save_entity_style(
    entity_type: str,
    start_prompt: str | None = None,
    end_prompt: str | None = None,
    image_paths: list[str] | None = None,
) -> dict:
    args: dict = {"entity_type": entity_type}
    if start_prompt is not None:
        args["start_prompt"] = start_prompt
    if end_prompt is not None:
        args["end_prompt"] = end_prompt
    if image_paths is not None:
        args["image_paths"] = (image_paths + ["", "", "", ""])[:4]
    return call("zzdh_save_entity_style", args, timeout=60)


def load_asset_entities(asset_json: Path | str) -> list[dict]:
    data = json.loads(Path(asset_json).read_text(encoding="utf-8"))
    out = []
    project_settings = data.get("项目设定") or {}
    project_negative = str(project_settings.get("统一负向约束") or "").strip()
    character_style = str(project_settings.get("人物画风") or "").strip()
    scene_style = str(project_settings.get("场景画风") or "").strip()
    item_style = str(project_settings.get("道具画风") or "").strip()
    for item in data.get("人物设定") or []:
        name = (item.get("角色名称") or "").strip()
        if not name:
            continue
        desc = "\n".join(
            part for part in ((item.get("身份") or "").strip(), (item.get("外观描述") or "").strip()) if part
        )
        if character_style:
            desc = f"【统一人物画风】{character_style}\n{desc}"
        negative = str(item.get("负向约束") or "").strip() or project_negative
        if negative:
            desc += "\n【必须避免】" + negative
        alias = (item.get("角色映射") or "").lstrip("@").strip()
        out.append(
            {
                "entity_type": "character",
                "name": name,
                "description": desc,
                **({"alias": alias} if alias and alias != name else {}),
            }
        )
    for item in data.get("场景设定") or []:
        name = (item.get("场景名称") or "").strip()
        if name:
            desc = (item.get("场景描述") or "").strip()
            if scene_style:
                desc = f"【统一场景画风】{scene_style}\n{desc}"
            if project_negative:
                desc += "\n【必须避免】" + project_negative
            out.append(
                {
                    "entity_type": "location",
                    "name": name,
                    "description": desc,
                }
            )
    for item in data.get("道具设定") or []:
        name = (item.get("道具名称") or "").strip()
        if name:
            desc = "\n".join(
                part for part in ((item.get("剧情功能") or "").strip(), (item.get("道具描述") or "").strip()) if part
            )
            if item_style:
                desc = f"【统一道具画风】{item_style}\n{desc}"
            item_negative = str(item.get("负向约束") or "").strip() or project_negative
            if item_negative:
                desc += "\n【必须避免】" + item_negative
            out.append(
                {
                    "entity_type": "item",
                    "name": name,
                    "description": desc,
                }
            )
    return out


def list_entities(entity_type: str) -> list[dict]:
    result = call("zzdh_get_entity_list", {"entity_type": entity_type}, timeout=30)
    items = result.get("entities") or []
    for item in items:
        item["entity_type"] = entity_type
    return items


def sync_entities(asset_json: Path | str, limit: int | None = None) -> dict:
    desired = load_asset_entities(asset_json)
    if limit:
        desired = desired[: max(0, int(limit))]
    existing = {
        "character": {item.get("name") for item in list_entities("character")},
        "location": {item.get("name") for item in list_entities("location")},
        "item": {item.get("name") for item in list_entities("item")},
    }
    missing = [
        item for item in desired if item["name"] not in existing.get(item["entity_type"], set())
    ]
    created = []
    errors = []
    for start in range(0, len(missing), 30):
        chunk = missing[start : start + 30]
        if not chunk:
            continue
        result = call(
            "zzdh_batch_create_entity",
            {"entities": chunk},
            timeout=300,
        )
        if result.get("success"):
            created.extend(result.get("results") or [])
        else:
            errors.append(result.get("error") or "创建实体失败")
    refreshed = {
        kind: list_entities(kind)
        for kind in ("character", "location", "item")
    }
    return {
        "ok": not errors,
        "desired": len(desired),
        "created": len(created),
        "errors": errors,
        "entities": refreshed,
    }


def submit_images(
    entities: list[dict],
    model_id: str | None = None,
    batch_num: int = 1,
    candidate_mode: bool = True,
    limit: int | None = None,
) -> dict:
    id_keys = {
        "character": "character_id",
        "location": "location_id",
        "item": "item_id",
    }
    if limit:
        entities = entities[: max(0, int(limit))]
    jobs = []
    errors = []
    for entity in entities:
        entity_type = entity.get("entity_type") or entity.get("type")
        entity_id = (
            entity.get("id")
            or entity.get("entity_id")
            or entity.get(id_keys.get(entity_type, ""))
        )
        if not entity_id:
            errors.append(f"{entity.get('name')}: 缺 entity_id")
            continue
        args = {
            "entity_type": entity_type,
            "entity_id": entity_id,
            "batch_num": max(1, int(batch_num)),
            "candidate_mode": bool(candidate_mode),
        }
        if model_id:
            args["model_id"] = model_id
        try:
            result = call("zzdh_submit_entity_image", args, timeout=60)
            if result.get("job_id"):
                jobs.append(
                    {
                        "job_id": result["job_id"],
                        "entity_type": args["entity_type"],
                        "entity_id": entity_id,
                        "name": entity.get("name"),
                        "batch_num": args["batch_num"],
                    }
                )
            else:
                errors.append(f"{entity.get('name')}: {result.get('error') or result}")
        except Exception as exc:
            errors.append(f"{entity.get('name')}: {exc}")
    return {"ok": not errors, "jobs": jobs, "errors": errors}


def image_jobs(job_ids: list[str]) -> dict:
    return call("zzdh_get_entity_image_jobs", {"job_ids": job_ids}, timeout=60)


def set_entity_image(entity_type: str, entity_id: str, image_path: str) -> dict:
    return call(
        "zzdh_update_entity",
        {
            "entity_type": entity_type,
            "entity_id": str(entity_id),
            "image_path": image_path,
        },
        timeout=60,
    )


def submit_entity_quick_modify(
    entity_type: str,
    entity_id: str,
    modification_text: str,
) -> dict:
    return call(
        "zzdh_submit_entity_quick_modify",
        {
            "entity_type": entity_type,
            "entity_id": str(entity_id),
            "modification_text": modification_text,
        },
        timeout=60,
    )


def background_jobs(job_ids: list[str]) -> dict:
    return call("zzdh_get_background_jobs", {"job_ids": job_ids}, timeout=60)


def image_task_groups() -> list[dict]:
    result = call("zzdh_get_task_status", {}, timeout=30)
    groups = []
    for group in result.get("groups") or []:
        category = group.get("category") or ""
        if "image" not in category:
            continue
        for task in group.get("tasks") or []:
            groups.append(
                {
                    "task_group_id": task.get("task_group_id"),
                    "category": category,
                    "show_name": task.get("show_name") or "",
                    "completed": bool(task.get("completed")),
                    "success": bool(task.get("success")),
                    "progress": task.get("progress"),
                    "total": task.get("total"),
                    "unique_name": task.get("unique_name") or "",
                }
            )
    return groups


def map_job_task_groups(
    jobs: list[dict],
    exclude_group_ids: set[int | str] | None = None,
) -> list[dict]:
    """把生图 job 对应到字字任务组，供 5 分钟超时取消使用。"""
    if not jobs:
        return jobs
    groups = image_task_groups()
    excluded = exclude_group_ids or set()
    used = {
        job.get("task_group_id")
        for job in jobs
        if job.get("task_group_id") is not None
    } | set(excluded)
    for job in jobs:
        if job.get("task_group_id") is not None:
            continue
        name = str(job.get("name") or "")
        if not name:
            continue
        candidates = [
            group
            for group in groups
            if not group.get("completed")
            and group.get("task_group_id") not in used
            and name in group.get("show_name", "")
        ]
        if len(candidates) == 1:
            group = candidates[0]
            job["task_group_id"] = group["task_group_id"]
            job["task_category"] = group.get("category") or "image_plugin"
            used.add(group["task_group_id"])
    return jobs


def find_job_task_group(job: dict) -> dict | None:
    name = str(job.get("name") or "")
    if not name:
        return None
    candidates = [
        group
        for group in image_task_groups()
        if not group.get("completed") and name in group.get("show_name", "")
    ]
    return candidates[0] if len(candidates) == 1 else None


def cancel_generate(task_group_id: int | str, category: str = "image_plugin") -> dict:
    return call(
        "zzdh_cancel_generate",
        {"task_group_id": int(task_group_id), "category": category},
        timeout=60,
    )
