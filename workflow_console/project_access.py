#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""项目级权限：每个项目有自己的所有者和成员名单。

为什么要有这个文件
------------------
2026-11-27 老板提的：现在的协同是「全团队共享同一批项目」——谁都能看到全部 5 部剧，
没法「我自己建一部剧，只邀请两个人进来」。要做成那样，权限必须挂在**项目**上，
不能只挂在账号上。

原来 `projects.json` 是一份静态清单（5 部剧，硬编码的路径），没有 owner、没有成员、
没有新建接口。这个模块补的就是这一层，且**不改动 projects.py**（避免和别人撞车）：

  - 每个项目多三个字段：`owner_id` / `members` / `visibility`
  - 老项目没有这些字段 → 视为「团队可见」（legacy），不会因为升级突然消失
  - 新建项目时自动把创建者写成 owner

角色沿用 accounts.py 的四档，但含义是「在这个项目里」：
    owner  建这个项目的人，能删项目、能踢任何人
    admin  能加/踢成员，能改别人角色
    editor 能跑工序、改内容
    viewer 只能看

权限判定是纯函数，不碰 IO，方便单测；IO 只在 load/save 里。

用法：

    import project_access as PA
    projects = PA.load_projects()
    project = PA.create_project("我的新剧", owner_id=user["id"], style="仿真人")
    PA.add_member(project, user_id="usr_xxx", role="editor", by=user["id"])
    if PA.can_write(project, user):
        ...
"""
from __future__ import annotations

import json
import os
import tempfile
import uuid
from datetime import datetime
from pathlib import Path

import config

PROJECTS_FILE = config.PROJECTS_FILE

# 项目内角色，从高到低
PROJECT_ROLES = ("owner", "admin", "editor", "viewer")
ROLE_LABELS = {
    "owner": "所有者",
    "admin": "管理员",
    "editor": "编辑",
    "viewer": "只读",
}

VISIBILITY_TEAM = "team"      # 全团队可见（老项目的默认值）
VISIBILITY_PRIVATE = "private"  # 只有 owner + members 可见


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _new_project_id() -> str:
    return "prj_" + uuid.uuid4().hex[:12]


# ---------------------------------------------------------------- 读写


def load_projects() -> list[dict]:
    """读项目清单。读失败返回空表，不抛——服务启动时不能因为一个坏文件起不来。"""
    if not PROJECTS_FILE.is_file():
        return []
    try:
        data = json.loads(PROJECTS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    return [ensure_shape(item) for item in data if isinstance(item, dict)]


def save_projects(items: list[dict]) -> None:
    """原子写：先写临时文件再 replace，中途断电不会留下半截 JSON。"""
    PROJECTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(items, ensure_ascii=False, indent=2)
    fd, tmp = tempfile.mkstemp(
        prefix=".projects-", suffix=".json", dir=str(PROJECTS_FILE.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
        os.replace(tmp, PROJECTS_FILE)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def ensure_shape(project: dict) -> dict:
    """补齐权限字段，返回同一个 dict（就地补，方便链式用）。

    老项目没有 owner_id：留空表示「团队可见、团队可编辑」，
    这样升级当天老板的 5 部剧不会突然打不开。
    """
    project.setdefault("owner_id", "")
    project.setdefault("visibility", VISIBILITY_TEAM)
    members = project.get("members")
    if not isinstance(members, list):
        members = []
    # 只保留合法条目，防止手改 json 改坏
    cleaned = []
    for item in members:
        if not isinstance(item, dict):
            continue
        user_id = str(item.get("user_id") or "").strip()
        if not user_id:
            continue
        role = str(item.get("role") or "editor").strip().lower()
        if role not in PROJECT_ROLES or role == "owner":
            role = "editor"
        cleaned.append(
            {
                "user_id": user_id,
                "role": role,
                "added_at": item.get("added_at") or "",
                "added_by": item.get("added_by") or "",
            }
        )
    project["members"] = cleaned
    return project


def get_project(project_id: str) -> dict | None:
    for item in load_projects():
        if item.get("id") == project_id:
            return item
    return None


# ---------------------------------------------------------------- 权限判定（纯函数）


def role_for(project: dict, user: dict | None) -> str | None:
    """这个用户在这个项目里是什么角色；无权访问返回 None。

    规则（按优先级）：
      1. 是项目 owner → owner
      2. 在成员名单里 → 名单里的角色
      3. 全局 owner/admin 且项目团队可见 → admin（团队管理员能管公共项目）
      4. 全局 editor 且项目团队可见 → editor
         （老项目就是「全团队可编辑」，不能因为升级让同事今天突然干不了活）
      5. 项目团队可见 → viewer（全团队能看）
      6. 其余 → None
    """
    project = ensure_shape(project)
    user = user or {}
    user_id = str(user.get("id") or "")
    global_role = str(user.get("role") or "")

    if user_id and user_id == str(project.get("owner_id") or ""):
        return "owner"

    members = {item["user_id"]: item["role"] for item in project.get("members") or []}
    if user_id and user_id in members:
        return members[user_id]

    team_visible = str(project.get("visibility") or VISIBILITY_TEAM) == VISIBILITY_TEAM
    if team_visible:
        if global_role in {"owner", "admin"}:
            return "admin"
        if global_role == "editor":
            return "editor"
        return "viewer"

    return None


def can_read(project: dict, user: dict | None) -> bool:
    return role_for(project, user) is not None


def can_write(project: dict, user: dict | None) -> bool:
    """能跑工序、改内容。"""
    return role_for(project, user) in {"owner", "admin", "editor"}


def can_manage(project: dict, user: dict | None) -> bool:
    """能加人、踢人、改角色。"""
    return role_for(project, user) in {"owner", "admin"}


def can_delete(project: dict, user: dict | None) -> bool:
    return role_for(project, user) == "owner"


def visible_projects(user: dict | None) -> list[dict]:
    """这个用户能看到哪些项目。"""
    return [item for item in load_projects() if can_read(item, user)]


# ---------------------------------------------------------------- 变更（读写文件）


def create_project(
    name: str,
    owner_id: str,
    *,
    style: str = "仿真人",
    episodes: int = 0,
    visibility: str = VISIBILITY_PRIVATE,
    summary: str = "",
    paths: dict | None = None,
) -> dict:
    """新建一个项目，创建者自动成为 owner。

    默认 private：老板要的是「自己单独建项目，再邀请人进来」，
    所以新项目一开始只有自己看得到。
    """
    clean = str(name or "").strip()
    if not clean:
        raise ValueError("项目名不能为空")
    if not str(owner_id or "").strip():
        raise ValueError("缺少创建者")

    items = load_projects()
    if any(str(item.get("name") or "").strip() == clean for item in items):
        raise ValueError(f"已经有一个叫「{clean}」的项目了")

    project = ensure_shape(
        {
            "id": _new_project_id(),
            "name": clean,
            "short": clean[:8],
            "style": style,
            "episodes": int(episodes or 0),
            "status": "进行中",
            "stage": "刚创建",
            "summary": summary,
            "blockers": [],
            "paths": paths or {},
            "owner_id": str(owner_id),
            "visibility": visibility
            if visibility in {VISIBILITY_TEAM, VISIBILITY_PRIVATE}
            else VISIBILITY_PRIVATE,
            "members": [],
            "created_at": _now(),
        }
    )
    items.append(project)
    save_projects(items)
    return project


def add_member(project: dict, user_id: str, role: str = "editor", by: str = "") -> dict:
    """把一个人加进项目。已在名单里就改角色。"""
    project = ensure_shape(project)
    user_id = str(user_id or "").strip()
    if not user_id:
        raise ValueError("缺少成员 id")
    if user_id == str(project.get("owner_id") or ""):
        raise ValueError("创建者已经是项目所有者，不用再加")
    role = str(role or "editor").strip().lower()
    if role not in PROJECT_ROLES or role == "owner":
        role = "editor"

    for item in project["members"]:
        if item["user_id"] == user_id:
            item["role"] = role
            item["added_by"] = by or item.get("added_by", "")
            return project

    project["members"].append(
        {"user_id": user_id, "role": role, "added_at": _now(), "added_by": by}
    )
    return project


def remove_member(project: dict, user_id: str) -> dict:
    project = ensure_shape(project)
    project["members"] = [
        item for item in project["members"] if item["user_id"] != str(user_id)
    ]
    return project


def set_member_role(project: dict, user_id: str, role: str) -> dict:
    return add_member(project, user_id, role=role)


def save_project(project: dict) -> dict:
    """把单个项目的改动写回清单。项目不存在就追加。"""
    project = ensure_shape(project)
    items = load_projects()
    for index, item in enumerate(items):
        if item.get("id") == project.get("id"):
            items[index] = project
            break
    else:
        items.append(project)
    save_projects(items)
    return project


def delete_project(project_id: str, user: dict | None) -> bool:
    """删项目：只有 owner 能删。磁盘上的剧本/资产目录一律不动。"""
    items = load_projects()
    for index, item in enumerate(items):
        if item.get("id") == project_id:
            if not can_delete(item, user):
                raise PermissionError("只有项目所有者可以删除项目")
            items.pop(index)
            save_projects(items)
            return True
    return False


# ---------------------------------------------------------------- 成员视图（给 UI 用）


def member_view(project: dict, users: list[dict], presence: dict | None = None) -> dict:
    """项目成员列表，带上在线状态和当前在做什么。

    users: accounts 里的用户列表（已脱敏的 public 记录即可）
    presence: {user_id: {"last_seen_at":..., "activity":..., "project_id":...}}
    """
    project = ensure_shape(project)
    presence = presence or {}
    by_id = {str(u.get("id") or ""): u for u in users or []}

    rows = []
    owner_id = str(project.get("owner_id") or "")
    if owner_id and owner_id in by_id:
        rows.append(_member_row(by_id[owner_id], "owner", presence, project.get("id")))
    for item in project.get("members") or []:
        user = by_id.get(item["user_id"])
        if not user:
            # 账号被删了，成员记录留着但标出来，别静默消失
            rows.append(
                {
                    "user_id": item["user_id"],
                    "display_name": "（已注销的账号）",
                    "role": item["role"],
                    "role_label": ROLE_LABELS.get(item["role"], item["role"]),
                    "online": False,
                    "activity": "",
                    "last_seen_at": "",
                    "missing": True,
                }
            )
            continue
        rows.append(_member_row(user, item["role"], presence, project.get("id")))
    return {
        "project_id": project.get("id", ""),
        "project_name": project.get("name", ""),
        "visibility": project.get("visibility", VISIBILITY_TEAM),
        "members": rows,
        "online_count": sum(1 for row in rows if row.get("online")),
    }


def _member_row(user: dict, role: str, presence: dict, project_id: str) -> dict:
    user_id = str(user.get("id") or "")
    seen = presence.get(user_id) or {}
    online = bool(seen.get("online"))
    # 只有「正在看这个项目」才算在这个项目里活动，否则只显示在线
    in_this = online and str(seen.get("project_id") or "") == str(project_id or "")
    return {
        "user_id": user_id,
        "display_name": user.get("display_name") or user.get("username") or "成员",
        "initials": user.get("initials") or "成",
        "avatar_color": user.get("avatar_color") or "#72867a",
        "role": role,
        "role_label": ROLE_LABELS.get(role, role),
        "online": online,
        "in_this_project": in_this,
        "activity": (seen.get("activity") or "") if in_this else "",
        "last_seen_at": seen.get("last_seen_at") or "",
        "missing": False,
    }
