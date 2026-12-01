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
import guard
import project_org


BASE = config.BASE
PROJECTS_FILE = config.PROJECTS_FILE
THREADS_DIR = config.THREADS_DIR


def load_projects() -> list[dict]:
    # 文件不存在按空库处理：全新安装、或者项目卡还没落过盘的时候，
    # 读项目列表不该抛 FileNotFoundError（上传剧本时的建卡就卡在这里）。
    # 文件存在但内容坏了仍然抛出来——那是真问题，不能当成空库糊过去。
    try:
        return json.loads(PROJECTS_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []


def get_project(project_id: str) -> dict | None:
    return next((item for item in load_projects() if item.get("id") == project_id), None)


def save_projects(items: list[dict]) -> None:
    """原子写项目清单，写前备份一份 .bak。

    projects.json 此前是只读清单（5 个项目硬编码），协同改造后成为可写数据：
    建项目、迁移反建项目都走这里。备份让误写可回退，和 accounts 同一套纪律。
    """
    PROJECTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    # 塌方熔断：项目数骤减时拒绝落盘（20261127 项目卡被测试追加/覆盖的教训）。
    # 旧数量读不到按 0 处理——文件本来就坏时，guard 的比较没有意义。
    old_count = 0
    if PROJECTS_FILE.exists():
        try:
            old_count = len(json.loads(PROJECTS_FILE.read_text(encoding="utf-8")))
        except Exception:
            old_count = 0
    guard.guard_shrink("projects.json", old_count, len(items))
    if PROJECTS_FILE.exists():
        backup = PROJECTS_FILE.with_suffix(".json.bak")
        backup.write_bytes(PROJECTS_FILE.read_bytes())
    payload = json.dumps(items, ensure_ascii=False, indent=2)
    descriptor, temp_name = tempfile.mkstemp(
        dir=str(PROJECTS_FILE.parent), prefix=".projects_", suffix=".tmp"
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, PROJECTS_FILE)
    finally:
        if os.path.exists(temp_name):
            os.remove(temp_name)


def _new_project_id(name: str) -> str:
    """自动生成项目 id。

    现有 5 个 id 是手工短名（beibi/qiling_s1…），自动创建起不出这种名字，
    统一用时间戳格式保证唯一；id 只是关联键，显示靠 name。
    """
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    candidate = f"proj_{stamp}"
    existing = {str(item.get("id") or "") for item in load_projects()}
    counter = 1
    while candidate in existing:
        counter += 1
        candidate = f"proj_{stamp}_{counter}"
    return candidate


def create_project(
    name: str,
    style: str,
    *,
    episodes: int = 0,
    summary: str = "",
    owner_id: str = "",
    visibility: str = "private",
    paths: dict | None = None,
    blockers: list | None = None,
    status: str = "进行中",
    stage: str = "",
) -> dict:
    """新建一个项目并写入清单。

    协同改造的底座函数：此前「添加项目」实际是 create_run（拖剧本建流水线），
    projects.json 里根本没有「创建」这件事。迁移脚本反建真实剧的项目卡、
    以及未来界面上的「新建项目」，都调这里。

    - 同名项目直接拒绝（返回 ok=False），防止迁移脚本重跑时重复建卡
    - owner_id 只作记录，权限判定归 project_org（由调用方注册）
    - visibility 语义见《项目协同架构》三/裁决节：新建默认 private，
      迁移反建的老项目传 "team" 保持同事可见
    """
    name = str(name or "").strip()
    if not name:
        return {"ok": False, "error": "项目名不能为空"}
    items = load_projects()
    if any(str(item.get("name") or "") == name for item in items):
        return {"ok": False, "error": f"同名项目已存在：{name}"}
    project = {
        "id": _new_project_id(name),
        "name": name,
        "short": name[:8],
        "style": style or "3D漫 16:9",
        "episodes": int(episodes or 0),
        "status": status,
        "stage": stage,
        "summary": summary,
        "blockers": list(blockers or []),
        "owner_id": str(owner_id or ""),
        "visibility": visibility if visibility in {"team", "private"} else "private",
        "paths": dict(paths or {}),
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "created_by": str(owner_id or ""),
    }
    items.append(project)
    save_projects(items)
    # 登记进权限体系（豆包指定的接入点）：运行时以 project_org 为准，
    # projects.json 里的 owner_id/visibility 只作显示。
    try:
        project_org.sync_from_project(project["id"], owner_id=owner_id, visibility=visibility)
    except Exception:
        # 权限登记失败不能让建卡半途而废（卡已落盘）；留痕让 server 层能报出来
        return {"ok": True, "project": project, "access_registered": False}
    return {"ok": True, "project": project, "access_registered": True}


def ensure_for_run(
    name: str,
    style: str,
    *,
    owner_id: str = "",
    paths: dict | None = None,
    visibility: str = "private",
) -> dict:
    """拖入剧本建流水线时，顺带把它对应的项目卡建上。

    2026-12-01 回归（C1）发现：`/api/pipeline/upload` 只建流水线、不建项目卡，
    于是新同事装完空工作台、拖进剧本后，项目列表和仪表盘仍然是空的——
    「装完能不能直接用」的第一步就断在这里。原来只有迁移脚本会调
    `create_project`（老剧的卡是反建出来的），界面上没有任何入口。

    同名卡已存在就复用（重复拖入同一部剧不该多出一张卡），
    返回里的 `created` 区分是新建还是复用。
    """
    wanted = str(name or "").strip()
    if not wanted:
        return {"ok": False, "error": "项目名不能为空"}
    # 单机模式（关鉴权、拿不到登录身份）没有 owner 可记。
    # 这时若建成 private，`project_org.visible_projects` 判下来谁都看不见——
    # 包括刚拖入剧本的这个人，项目列表还是空的，等于没修。
    # 单机机器上「团队可见」就是「这台机器上可见」，没有额外的泄露面。
    if not str(owner_id or "").strip():
        visibility = "team"
    for item in load_projects():
        if str(item.get("name") or "") == wanted:
            return {"ok": True, "project": item, "created": False}
    result = create_project(
        wanted,
        style,
        owner_id=owner_id,
        visibility=visibility,
        paths=paths,
    )
    if not result.get("ok"):
        return result
    return {**result, "created": True}


# --------------------------------------------------------------------------
# 按人可见（协同改造 M1 桥接）：权限判定全部走 project_org，本文件不做权限逻辑
# --------------------------------------------------------------------------

def load_projects_for(user_id: str, global_role: str = "") -> list[dict]:
    """只返回这个人可见的项目，顺序与清单一致。

    server 层给用户看项目列表时必须用这个，不能用 load_projects()
    （那是给 pipeline 内部全量读取用的）。
    """
    items = load_projects()
    visible = set(
        project_org.visible_projects(
            user_id, global_role, [str(item.get("id") or "") for item in items]
        )
    )
    return [item for item in items if str(item.get("id") or "") in visible]


def get_project_for(
    user_id: str,
    global_role: str,
    project_id: str,
    write: bool = False,
) -> dict | None:
    """带权限的项目读取。

    通过 → 返回项目 dict（附带 _my_role 供 summary/enrich 使用）
    没权限（404 语义）→ None，调用方按「项目不存在」响应
    是成员但角色不够（403 语义）→ 抛 ProjectAccessError，调用方原样转 JSON
    """
    role = project_org.require(user_id, project_id, global_role, write=write)
    project = get_project(project_id)
    if project is None:
        return None
    return {**project, "_my_role": role}


def summary_for(project: dict, user_id: str, global_role: str = "") -> dict:
    """project_summary + 协同字段（ChatGPT 前端契约：my_role/owner/members）。"""
    pid = str(project.get("id") or "")
    summary = project_summary(project)
    summary["visibility"] = project_org.visibility_of(pid)
    summary["my_role"] = project_org.role_in_project(user_id, pid, global_role)
    summary["owner"] = project_org.project_owner(pid) or str(project.get("owner_id") or "")
    # 成员名单给 id/role/added_at；在线状态由 server 层拿 presence 实时补
    summary["members"] = project_org.project_members(pid)
    return summary


def _count_files(path: Path) -> int:
    # Path("") 等于 Path(".")（当前目录）——Python 语言事实，不是常识。
    # 项目卡 paths 缺失时 paths.get(key,"") 会构造出它，必须当「没有数据」，
    # 否则会把当前工作目录的文件数当成项目数据（20261127 假计数事故）。
    if path == Path(".") or not str(path).strip():
        return 0
    if not path.exists():
        return 0
    return sum(1 for item in path.rglob("*") if item.is_file())


def _first_files(path: Path, limit: int = 8) -> list[str]:
    if path == Path(".") or not str(path).strip():
        return []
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
