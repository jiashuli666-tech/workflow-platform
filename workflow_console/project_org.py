#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""项目级成员协同的数据层（纯函数库，不 import server / pipeline）。

设计口径见 docs/项目协同架构_20261127.md：

1. 存储独立于账号：data/project_members.json。
   账号是「你是谁」，项目授权是「你在这个项目里能干什么」，两者混在一起以后
   按项目导出、迁移、回滚都会痛；accounts.json 本身也是事故高发区。
2. 角色三级：owner / editor / viewer。项目内不设 admin——避免重演
   「管理员提权管理员」那类越权问题，admin 是全局概念。
3. 全局角色是天花板：全局 viewer 进了项目也只能只读；全局 owner/admin
   隐式拥有全部项目（判定时短路，不写进 members），否则老板会被自己的权限卡住。
4. 未授权 = 看不见：判定返回 "none"，调用方一律按 404 处理，不暴露项目存在。
   只有「有权限但角色不够」（比如只读要写）才返回 403——此时对方本来就知道
   这个项目存在，用 404 反而变成难查的假象。
5. 老项目平滑：迁移前没有记录的项目按「团队可见」处理（按全局角色兜底），
   不会让同事今天突然打不开；新建项目一律私密。

调用方约定：
- server.py 在分发前统一调用 require()，异常转成 JSON 响应；
- projects.py 调 visible_projects() 过滤列表；
- pipeline.py 负责用 run 的 project_id 解析出项目，再调 require()。
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import threading
import time
import uuid
from pathlib import Path

import config

try:
    from guard import guard_shrink  # 落盘前的塌方熔断（CodeBuddy 的独立模块）
except Exception:  # 精简打包环境没有 guard.py 时降级，但不能让权限模块 import 失败
    guard_shrink = None


log = logging.getLogger("project_org")


PROJECT_MEMBERS_FILE = config.BASE / "data" / "project_members.json"

VERSION = 1

# 项目内允许的角色（不设 admin）与存储取值
PROJECT_ROLES = ("owner", "editor", "viewer")
MEMBER_ROLES = ("editor", "viewer")
# 全局角色里隐式拥有所有项目的两种
GLOBAL_PRIVILEGED_ROLES = frozenset({"owner", "admin"})
# 认得的全局角色全集。传进来不在这四个里的（错位传参、拼错、上游没解析出角色）
# 一律按失败关闭处理，不能靠「未知当 viewer」兜底——viewer 是能读的。
KNOWN_GLOBAL_ROLES = frozenset({"owner", "admin", "editor", "viewer"})
VISIBILITIES = ("private", "team")

_RANK = {"none": 0, "viewer": 1, "editor": 2, "owner": 3}
_RANK_TO_ROLE = {0: "none", 1: "viewer", 2: "editor", 3: "owner"}

STATUS_NOT_FOUND = 404
STATUS_FORBIDDEN = 403


class ProjectAccessError(Exception):
    """项目级判定失败。status 供 server 直接用作 HTTP 状态码。"""

    def __init__(self, message: str = "项目不存在", status: int = STATUS_NOT_FOUND):
        super().__init__(message)
        self.message = message
        self.status = status


_WRITE_LOCK = threading.Lock()

# 跨进程写锁。进程内的 threading.Lock 挡不住「服务在处理请求的同时，有人在
# 命令行跑脚本改权限」——两边各自 read-modify-write，后写的把前写的整份覆盖，
# 成员名单会丢人（今天三次「数据被覆盖」都是同一类并发写）。filelock 是本机
# 已装的成熟库，锁文件跟着 PROJECT_MEMBERS_FILE 走，测试重定向后自动隔离。
FILE_LOCK_TIMEOUT = 8.0


def _file_lock():
    """返回跨进程锁；filelock 不可用（精简打包环境）时返回 None 降级。"""
    try:
        from filelock import FileLock  # 延迟导入：缺库不能让整个权限模块 import 失败
    except Exception:
        return None
    try:
        return FileLock(str(str(PROJECT_MEMBERS_FILE) + ".lock"), timeout=FILE_LOCK_TIMEOUT)
    except Exception:
        return None


@contextlib.contextmanager
def _write_guard():
    """所有写入的唯一入口：进程内串行 + 跨进程互斥，锁覆盖「读盘→改→写回」全程。"""
    _WRITE_LOCK.acquire()
    lock = _file_lock()
    acquired = False
    try:
        if lock is not None:
            try:
                lock.acquire()
                acquired = True
            except Exception:
                # 拿不到跨进程锁（超时/文件系统异常）时不阻断写：让「设为私密」
                # 「邀请」直接报错比偶发丢更新更糟。降级为进程内串行并记账。
                log.warning("权限跨进程锁未取得，降级为进程内串行：%s", PROJECT_MEMBERS_FILE)
        yield
    finally:
        if acquired:
            try:
                lock.release()
            except Exception:
                pass
        try:
            _WRITE_LOCK.release()
        except Exception:
            pass


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


# --------------------------------------------------------------------------
# 存储
# --------------------------------------------------------------------------


def _empty_store() -> dict:
    return {"version": VERSION, "projects": {}}


def _normalize(store: object) -> dict:
    """把盘上内容收敛成确定结构，坏数据一律当空处理，绝不抛给调用方。"""
    if not isinstance(store, dict):
        return _empty_store()
    projects = store.get("projects")
    if not isinstance(projects, dict):
        return _empty_store()
    normalized: dict[str, dict] = {}
    for project_id, record in projects.items():
        pid = str(project_id or "").strip()
        if not pid or not isinstance(record, dict):
            continue
        members = []
        for member in record.get("members") or []:
            if not isinstance(member, dict):
                continue
            user_id = str(member.get("user_id") or "").strip()
            role = str(member.get("role") or "").strip().lower()
            if not user_id or role not in MEMBER_ROLES:
                continue
            members.append(
                {
                    "user_id": user_id,
                    "role": role,
                    "added_at": str(member.get("added_at") or ""),
                    "added_by": str(member.get("added_by") or ""),
                }
            )
        visibility = str(record.get("visibility") or "private").strip().lower()
        if visibility not in VISIBILITIES:
            visibility = "private"
        normalized[pid] = {
            "owner": str(record.get("owner") or ""),
            "visibility": visibility,
            "members": members,
            "updated_at": str(record.get("updated_at") or ""),
        }
    return {"version": VERSION, "projects": normalized}


def load_store() -> dict:
    """读盘。文件不存在或损坏都返回空结构，由 ensure_projects 补记录。"""
    path = Path(PROJECT_MEMBERS_FILE)
    if not path.is_file():
        return _empty_store()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return _empty_store()
    return _normalize(payload)


def _records_on_disk() -> int:
    """盘上现有项目记录数。读不到（文件不存在）按 0——那说明是首次写，不算塌方。"""
    path = Path(PROJECT_MEMBERS_FILE)
    if not path.is_file():
        return 0
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return 0
    return len((payload.get("projects") or {}))


def _persist(store: dict) -> None:
    """原子写 + 自动 .bak，与 accounts 同风格：先备份再写临时文件再 rename。

    落盘前先过一道塌方熔断：项目记录数突然塌到 0 或从多个掉到 1，直接拒绝。
    今天三次丢数据的形状都是「整份被别的数据覆盖」，不是正常删减。
    """
    normalized = _normalize(store)
    if guard_shrink is not None:
        guard_shrink(
            "project_members.json",
            _records_on_disk(),
            len(normalized.get("projects") or {}),
        )
    path = Path(PROJECT_MEMBERS_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        try:
            path.with_suffix(".json.bak").write_bytes(path.read_bytes())
        except OSError:
            pass
    payload = json.dumps(_normalize(store), ensure_ascii=False, indent=2)
    last_error: OSError | None = None
    for attempt in range(6):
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


def _record(store: dict, project_id: str) -> dict | None:
    return (store.get("projects") or {}).get(str(project_id or "").strip())


# --------------------------------------------------------------------------
# 角色判定
# --------------------------------------------------------------------------


def _ceiling(global_role: str, target: str) -> str:
    """全局角色是天花板：取两者中更严的那个。未知全局角色按只读处理（失败关闭）。"""
    global_role = str(global_role or "").strip().lower()
    if global_role in GLOBAL_PRIVILEGED_ROLES:
        return target
    rank = min(_RANK.get(target, 0), _RANK.get(global_role, _RANK["viewer"]))
    return _RANK_TO_ROLE[rank]


def role_in_project(user_id: str, project_id: str, global_role: str = "") -> str:
    """返回 owner / editor / viewer / none。

    - 全局 owner / admin：隐式 owner（短路，不查成员表）
    - 项目 owner：owner，但仍受全局角色天花板约束
    - 成员：成员角色，同样受天花板约束
    - 记录里 visibility=team：按全局角色兜底（编辑能给编辑，只读只能只读）
    - 没有记录的老项目：按团队可见兜底，保证迁移当天不锁死现有使用
    - 其余：none（调用方按 404 处理）
    """
    uid = str(user_id or "").strip()
    pid = str(project_id or "").strip()
    if not pid:
        return "none"
    global_role = str(global_role or "").strip().lower()
    if global_role and global_role not in KNOWN_GLOBAL_ROLES:
        # 失败关闭：认不出的角色不放行。这里兜住的是「把 role 传进了 pid 槽」
        # 这类错位——否则会走进下面的「无记录按团队兜底」而变成放行。
        return "none"
    if global_role in GLOBAL_PRIVILEGED_ROLES:
        return "owner"
    record = _record(load_store(), pid)
    if record is None:
        return _ceiling(global_role, "editor")
    if not uid:
        return "none"
    if record.get("owner") and record.get("owner") == uid:
        return _ceiling(global_role, "owner")
    for member in record.get("members") or []:
        if member.get("user_id") == uid:
            return _ceiling(global_role, member.get("role") or "viewer")
    if record.get("visibility") == "team":
        return _ceiling(global_role, "editor")
    return "none"


def can_read(user_id: str, project_id: str, global_role: str = "") -> bool:
    return role_in_project(user_id, project_id, global_role) != "none"


def can_write(user_id: str, project_id: str, global_role: str = "") -> bool:
    return role_in_project(user_id, project_id, global_role) in {"owner", "editor"}


def require(
    user_id: str,
    project_id: str,
    global_role: str = "",
    write: bool = False,
) -> str:
    """权限闸。返回生效角色；失败抛 ProjectAccessError（调用方转 JSON）。

    404 = 这个人根本不该知道这个项目存在；
    403 = 他知道这个项目（是成员），但角色不够（只读要写）。
    """
    role = role_in_project(user_id, project_id, global_role)
    if role == "none":
        raise ProjectAccessError("项目不存在", STATUS_NOT_FOUND)
    if write and role == "viewer":
        raise ProjectAccessError("当前角色为只读，不能执行该操作", STATUS_FORBIDDEN)
    return role


def visible_projects(
    user_id: str,
    global_role: str = "",
    project_ids: object = (),
) -> list[str]:
    """过滤出这个人能看见的项目，顺序沿用传入顺序（前端排序不变）。"""
    if isinstance(project_ids, dict):
        candidates = list(project_ids.keys())
    else:
        candidates = list(project_ids or ())
    # 全局 owner/admin 不逐个判定，避免 O(n) 次读盘之外的语义偏差
    store = load_store()
    role_text = str(global_role or "").strip().lower()
    if role_text and role_text not in KNOWN_GLOBAL_ROLES:
        # 与 role_in_project 同口径失败关闭：认不出的角色一个项目也不给看
        return []
    privileged = role_text in GLOBAL_PRIVILEGED_ROLES
    result: list[str] = []
    for raw in candidates:
        pid = str(raw or "").strip()
        if not pid:
            continue
        if privileged:
            result.append(pid)
            continue
        record = store.get("projects", {}).get(pid)
        if record is None:
            result.append(pid)
            continue
        if record.get("visibility") == "team":
            result.append(pid)
            continue
        if record.get("owner") and record.get("owner") == str(user_id or "").strip():
            result.append(pid)
            continue
        if any(m.get("user_id") == str(user_id or "").strip() for m in record.get("members") or []):
            result.append(pid)
    return result


# --------------------------------------------------------------------------
# 项目记录维护（新建 / 迁移 / 可见性）
# --------------------------------------------------------------------------


def create_project(
    project_id: str,
    owner_id: str,
    visibility: str = "private",
    added_by: str = "",
) -> dict:
    """新建项目：默认私密，创建者自动成为该项目 owner。"""
    pid = str(project_id or "").strip()
    owner = str(owner_id or "").strip()
    if not pid:
        raise ValueError("项目 id 不能为空")
    visibility = str(visibility or "private").strip().lower()
    if visibility not in VISIBILITIES:
        raise ValueError(f"visibility 只能是 {VISIBILITIES}")
    with _write_guard():
        store = load_store()
        record = store["projects"].get(pid)
        if record is not None:
            return dict(record)
        store["projects"][pid] = {
            "owner": owner,
            "visibility": visibility,
            "members": [],
            "updated_at": _now(),
        }
        _persist(store)
        return dict(store["projects"][pid])


def ensure_projects(
    project_ids: object,
    default_owner: str = "",
    visibility: str = "team",
) -> dict:
    """迁移用：给还没有记录的老项目补一条，绝不覆盖已有记录。

    默认 visibility=team，保证升级当天现有成员的操作不中断；老板之后可以在
    界面上逐个改成私密（set_visibility）。幂等：跑多次盘上内容不变。
    """
    visibility = str(visibility or "team").strip().lower()
    if visibility not in VISIBILITIES:
        raise ValueError(f"visibility 只能是 {VISIBILITIES}")
    requested = [str(pid or "").strip() for pid in (project_ids or ())]
    requested = [pid for pid in requested if pid]
    with _write_guard():
        store = load_store()
        created = []
        for pid in requested:
            if pid in store["projects"]:
                continue
            store["projects"][pid] = {
                "owner": str(default_owner or ""),
                "visibility": visibility,
                "members": [],
                "updated_at": _now(),
            }
            created.append(pid)
        if created:
            _persist(store)
        return {
            "created": created,
            "existing": [pid for pid in requested if pid not in created],
            "total": len(store["projects"]),
        }


def sync_from_project(
    project_id: str,
    owner_id: str = "",
    visibility: str = "",
) -> dict:
    """projects.py 建卡之后的登记入口（幂等、非破坏）。

    projects.json 里的 owner_id / visibility 只是建卡时的记录，**运行时以本模块为准**：
    - 没有记录 → 按传入值建一条（新建项目传 private，迁移反建的老剧传 team）
    - 已有记录 → 只补空着的 owner，绝不覆盖已有的 visibility 和成员名单
      （老板在界面上把某部剧改成私密之后，重跑迁移不能把它又改回团队可见）

    调用点：projects.create_project() 成功后一行，以及迁移脚本对每张卡调一次。
    """
    pid = str(project_id or "").strip()
    owner = str(owner_id or "").strip()
    want = str(visibility or "").strip().lower()
    if not pid:
        raise ValueError("项目 id 不能为空")
    with _write_guard():
        store = load_store()
        record = store["projects"].get(pid)
        if record is None:
            if want not in VISIBILITIES:
                want = "private"
            store["projects"][pid] = {
                "owner": owner,
                "visibility": want,
                "members": [],
                "updated_at": _now(),
            }
            _persist(store)
            return dict(store["projects"][pid])
        changed = False
        if owner and not record.get("owner"):
            record["owner"] = owner
            changed = True
        if changed:
            record["updated_at"] = _now()
            _persist(store)
        return dict(record)


def visibility_of(project_id: str) -> str:
    record = _record(load_store(), project_id)
    if record is None:
        return "team"  # 与 role_in_project 的兜底口径一致
    return record.get("visibility") or "private"


def set_visibility(
    project_id: str,
    visibility: str,
    actor_id: str = "",
    actor_role: str = "",
) -> dict:
    """改可见性。仅项目 owner 或全局 owner/admin。"""
    pid = str(project_id or "").strip()
    visibility = str(visibility or "").strip().lower()
    if visibility not in VISIBILITIES:
        raise ValueError(f"visibility 只能是 {VISIBILITIES}")
    with _write_guard():
        store = load_store()
        record = store["projects"].get(pid)
        if record is None:
            raise ProjectAccessError("项目不存在", STATUS_NOT_FOUND)
        _require_manager(record, pid, actor_id, actor_role)
        if record.get("visibility") == visibility:
            return dict(record)
        record["visibility"] = visibility
        record["updated_at"] = _now()
        _persist(store)
        return dict(record)


# --------------------------------------------------------------------------
# 项目成员维护
# --------------------------------------------------------------------------


def _require_manager(record: dict, project_id: str, actor_id: str, actor_role: str) -> None:
    actor = str(actor_id or "").strip()
    global_role = str(actor_role or "").strip().lower()
    if global_role in GLOBAL_PRIVILEGED_ROLES:
        return
    if not actor or not record.get("owner"):
        raise ProjectAccessError("项目不存在", STATUS_NOT_FOUND)
    if record.get("owner") != actor:
        # 成员看得见项目，只是没有管理权 → 403 而不是 404
        raise ProjectAccessError("只有项目创建者可以管理成员", STATUS_FORBIDDEN)


def _project_for_mutation(project_id: str) -> tuple[dict, dict]:
    store = load_store()
    pid = str(project_id or "").strip()
    record = store["projects"].get(pid)
    if record is None:
        raise ProjectAccessError("项目不存在", STATUS_NOT_FOUND)
    return store, record


def add_member(
    project_id: str,
    user_id: str,
    role: str = "editor",
    actor_id: str = "",
    actor_role: str = "",
    added_by: str = "",
) -> dict:
    """把某个账号加进项目。role 只接受 editor / viewer（服务端白名单，不透传）。"""
    role_normalized = str(role or "").strip().lower()
    if role_normalized not in MEMBER_ROLES:
        raise ValueError("项目成员角色只能是 editor 或 viewer")
    uid = str(user_id or "").strip()
    if not uid:
        raise ValueError("user_id 不能为空")
    with _write_guard():
        store, record = _project_for_mutation(project_id)
        pid = str(project_id or "").strip()
        _require_manager(record, pid, actor_id, actor_role)
        if record.get("owner") and record.get("owner") == uid:
            raise ValueError("项目创建者本来就有 owner 权限，不需要加入成员")
        operator = str(added_by or actor_id or "").strip()
        for member in record["members"]:
            if member.get("user_id") == uid:
                if member.get("role") == role_normalized:
                    return dict(member)
                member["role"] = role_normalized
                member["added_at"] = _now()
                member["added_by"] = operator
                record["updated_at"] = _now()
                _persist(store)
                return dict(member)
        member = {"user_id": uid, "role": role_normalized, "added_at": _now(), "added_by": operator}
        record["members"].append(member)
        record["updated_at"] = _now()
        _persist(store)
        return dict(member)


def set_member_role(
    project_id: str,
    user_id: str,
    role: str,
    actor_id: str = "",
    actor_role: str = "",
) -> dict:
    role_normalized = str(role or "").strip().lower()
    if role_normalized not in MEMBER_ROLES:
        raise ValueError("项目成员角色只能是 editor 或 viewer")
    uid = str(user_id or "").strip()
    with _write_guard():
        store, record = _project_for_mutation(project_id)
        _require_manager(record, str(project_id or ""), actor_id, actor_role)
        if record.get("owner") == uid:
            raise ValueError("项目创建者的身份不能修改")
        for member in record["members"]:
            if member.get("user_id") == uid:
                if member.get("role") == role_normalized:
                    return dict(member)
                member["role"] = role_normalized
                record["updated_at"] = _now()
                _persist(store)
                return dict(member)
        raise ProjectAccessError("该成员不在此项目中", STATUS_NOT_FOUND)


def remove_member(
    project_id: str,
    user_id: str,
    actor_id: str = "",
    actor_role: str = "",
) -> dict:
    """移除成员：立刻失效（判定每次读盘，不做内存缓存）。"""
    uid = str(user_id or "").strip()
    with _write_guard():
        store, record = _project_for_mutation(project_id)
        _require_manager(record, str(project_id or ""), actor_id, actor_role)
        if record.get("owner") == uid:
            raise ValueError("项目创建者不能被移除")
        before = len(record["members"])
        record["members"] = [m for m in record["members"] if m.get("user_id") != uid]
        if len(record["members"]) == before:
            raise ProjectAccessError("该成员不在此项目中", STATUS_NOT_FOUND)
        record["updated_at"] = _now()
        _persist(store)
        return {"removed": uid, "remaining": len(record["members"])}


def add_member_to_projects(
    project_ids: object,
    user_id: str,
    role: str = "editor",
    actor_id: str = "",
    actor_role: str = "",
    added_by: str = "",
) -> dict:
    """一次把同一个人加进多部剧。

    老板的实际用法：一个人负责好几部戏，逐部点「邀请」太啰嗦。这里一次传
    多部剧，逐部落地。**部分成功是允许的**——某部剧 actor 没管理权只跳过
    那一部，不能因为一部没权限就把其余全部回滚。

    返回 {"added": [pid...], "failed": [{"project_id", "status", "message"}, ...]}
    其中 added 里也包含「本来就在、角色被更新」的项目（幂等语义与 add_member 一致）。
    """
    role_normalized = str(role or "").strip().lower()
    if role_normalized not in MEMBER_ROLES:
        raise ValueError("项目成员角色只能是 editor 或 viewer")
    uid = str(user_id or "").strip()
    if not uid:
        raise ValueError("user_id 不能为空")
    if isinstance(project_ids, str):
        pids: list[str] = [project_ids]
    elif isinstance(project_ids, dict):
        pids = list(project_ids.keys())
    else:
        pids = list(project_ids or ())

    added: list[str] = []
    failed: list[dict] = []
    seen: set[str] = set()
    for raw in pids:
        pid = str(raw or "").strip()
        if not pid or pid in seen:
            continue
        seen.add(pid)
        try:
            add_member(
                pid,
                uid,
                role_normalized,
                actor_id=actor_id,
                actor_role=actor_role,
                added_by=added_by,
            )
        except ProjectAccessError as exc:
            failed.append({"project_id": pid, "status": exc.status, "message": exc.message})
        except ValueError as exc:
            failed.append({"project_id": pid, "status": 400, "message": str(exc)})
        else:
            added.append(pid)
    return {"added": added, "failed": failed}


def project_members(project_id: str) -> list[dict]:
    """返回成员的浅拷贝；owner 不在 members 里，调用方按 owner 字段单独展示。"""
    record = _record(load_store(), project_id)
    if record is None:
        return []
    return [dict(member) for member in record.get("members") or []]


def project_owner(project_id: str) -> str:
    record = _record(load_store(), project_id)
    return str(record.get("owner") or "") if record else ""


def describe(project_id: str) -> dict:
    record = _record(load_store(), project_id)
    if record is None:
        return {"owner_id": "", "visibility": "team", "members": [], "registered": False}
    return {
        "owner_id": record.get("owner") or "",
        "visibility": record.get("visibility") or "private",
        "members": [dict(m) for m in record.get("members") or []],
        "registered": True,
    }


# --------------------------------------------------------------------------
# 活动流
# --------------------------------------------------------------------------


def filter_events_by_project(
    events: object,
    project_id: str,
    run_projects: dict | None = None,
) -> list[dict]:
    """从事件流里挑出属于某个项目的那些。

    events 里每条若自带 project_id / pid 就直接用；否则用 run_id 经
    run_projects（run_id → project_id）解析。都解析不出来的（未关联 run）
    不返回给项目视图——它们只属于全局 owner/admin 的「全部动态」。
    """
    pid = str(project_id or "").strip()
    mapping = {str(k): str(v or "").strip() for k, v in (run_projects or {}).items()}
    result: list[dict] = []
    for event in events or ():
        if not isinstance(event, dict):
            continue
        event_pid = str(event.get("project_id") or event.get("pid") or "").strip()
        if not event_pid:
            event_pid = mapping.get(str(event.get("run_id") or "").strip(), "")
        if event_pid and event_pid == pid:
            result.append(event)
    return result
