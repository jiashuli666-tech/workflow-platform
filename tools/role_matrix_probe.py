# -*- coding: utf-8 -*-
"""四角色 × 关键接口的越权矩阵实测（隔离实例，每个操作独立靶子，不互相污染）。

判定：
  401              未登录
  403-闸门          server.py 的 require_cloud_auth 按角色拦下（根本没进业务）
  拒:<原因>         进了业务逻辑，被 accounts.py 的权限判断拒绝
  通过              真的做成了

输出一份 Markdown 到工作区，方便贴群里。
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CONSOLE = REPO / "workflow_console"
OUT = REPO / "docs" / "权限矩阵实测输出.md"
ROLES = ["owner", "admin", "editor", "viewer"]


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def build(root: Path) -> Path:
    platform = root / "workflow_platform"
    cons = platform / "workflow_console"
    cons.mkdir(parents=True, exist_ok=True)
    (platform / "shared").mkdir(parents=True, exist_ok=True)
    (cons / "data").mkdir(parents=True, exist_ok=True)
    for f in CONSOLE.glob("*.py"):
        shutil.copy2(f, cons / f.name)
    for name in ("config.json", "workflows.json", "projects.json"):
        src = CONSOLE / name
        if src.is_file():
            shutil.copy2(src, cons / name)
    for name in ("web", "executors"):
        shutil.copytree(CONSOLE / name, cons / name,
                        ignore=shutil.ignore_patterns("__pycache__"))
    sw = REPO / "shared" / "safe_write.py"
    if sw.is_file():
        shutil.copy2(sw, platform / "shared" / "safe_write.py")
    return cons


def user(uid, name, role):
    return {
        "id": uid, "username": name, "display_name": name,
        "executor_name": name, "role": role, "role_label": role,
        "title": "", "email": "", "phone": "", "team_name": "探针团队",
        "avatar_color": "#72867a", "password_hash": "x",
        "password_salt": "00", "password_iterations": 1,
        "created_at": "", "updated_at": "", "last_login_at": "",
    }


def seed(cons: Path):
    now = time.time()
    users = [user("u_owner", "owner", "owner"),
             user("u_admin", "admin", "admin"),
             user("u_editor", "editor", "editor"),
             user("u_viewer", "viewer", "viewer")]
    users[3]["phone"] = "13800138000"   # 模拟历史明文，验证读取时自动迁移
    # 独立靶子：每个操作打自己那个，互不影响
    targets = {}
    for i in range(1, 9):
        targets[f"t{i}"] = f"u_t{i}"
        users.append(user(f"u_t{i}", f"t{i}", "editor"))
    targets["admin_peer"] = "u_admin2"
    users.append(user("u_admin2", "admin2", "admin"))
    sessions, tokens = {}, {}
    for role in ROLES:
        tok = f"probe-{role}"
        tokens[role] = tok
        sessions[tok] = {
            "id": f"sess_{role}", "token": tok, "user_id": f"u_{role}",
            "created_at": "", "expires_at": "", "expires_ts": now + 86400,
            "last_seen_at": "", "last_seen_ts": now, "device_name": "探针",
            "client_type": "probe", "user_agent": "probe", "ip": "127.0.0.1",
        }
    store = {"version": 1, "owner_id": "u_owner", "users": users, "invites": []}
    text = json.dumps(store, ensure_ascii=False, indent=2)
    (cons / "data" / "accounts.json").write_text(text, encoding="utf-8")
    (cons / "data" / "sessions.json").write_text(
        json.dumps({"version": 1, "sessions": sessions}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    return tokens, StoreReset(cons / "data" / "accounts.json", text)


class StoreReset:
    """每条用例的每个角色开跑前，把账号库还原成初始状态。

    不这么做的话，owner 先跑时把靶子成员删掉/改了角色，后面 admin、
    editor 看到的「成员不存在」就是假结果，而不是权限判断。
    """

    def __init__(self, path: Path, text: str):
        self.path = path
        self.text = text

    def __call__(self) -> None:
        self.path.write_text(self.text, encoding="utf-8")


def call(base, method, path, payload, token):
    data = None
    headers = {"User-Agent": "role-probe"}
    if token:
        headers["X-Session-Token"] = token
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            raw, status = resp.read(), resp.status
    except urllib.error.HTTPError as exc:
        raw, status = exc.read(), exc.code
    except Exception as exc:
        return 0, {"_exc": str(exc)}
    try:
        body = json.loads(raw.decode("utf-8"))
    except Exception:
        body = {}
    return status, body


def verdict(status, body):
    if status == 0:
        return "连接失败"
    if status == 401:
        return "401 未登录"
    if status == 403:
        return "403 闸门拦"
    if body.get("ok") is False:
        err = str(body.get("error") or "失败")
        return "业务拒: " + err
    return "通过"


CASES = [
    # label, method, path, payload-fn(role)->payload, 说明
    ("读 项目清单", "GET", "/api/projects", lambda r: None),
    ("读 配置摘要", "GET", "/api/config", lambda r: None),
    ("读 模型清单", "GET", "/api/agent/models/manage", lambda r: None),
    ("读 团队总览", "GET", "/api/team/summary", lambda r: None),
    ("读 管线运行列表", "GET", "/api/pipeline/runs", lambda r: None),
    ("写 跑工序", "POST", "/api/pipeline/run",
     lambda r: {"id": "none", "stage": "split"}),
    ("写 手点工序", "POST", "/api/pipeline/manual",
     lambda r: {"id": "none", "stage": "subtitle"}),
    ("写 执行器", "POST", "/api/pipeline/manual/executor",
     lambda r: {"id": "none", "stage": "subtitle"}),
    ("写 资产生成", "POST", "/api/asset_gen/generate",
     lambda r: {"id": "none"}),
    ("写 保存文档", "POST", "/api/doc/save",
     lambda r: {"path": "", "content": ""}),
    ("写 保存项目", "POST", "/api/projects/save",
     lambda r: {"id": "none", "title": "x"}),
    ("改 自己资料", "POST", "/api/account/profile",
     lambda r: {"display_name": "探针", "username": "probe_" + r}),
    ("管 加普通成员", "POST", "/api/team/members",
     lambda r: {"username": "n_" + r, "display_name": "新人",
                "password": "Probe123456", "role": "editor"}),
    ("管 加管理员", "POST", "/api/team/members",
     lambda r: {"username": "nm_" + r, "display_name": "新人管理员",
                "password": "Probe123456", "role": "admin"}),
    ("管 加所有者", "POST", "/api/team/members",
     lambda r: {"username": "no_" + r, "display_name": "新人所有者",
                "password": "Probe123456", "role": "owner"}),
    ("管 发编辑邀请", "POST", "/api/team/invite", lambda r: {"role": "editor"}),
    ("管 发管理员邀请", "POST", "/api/team/invite", lambda r: {"role": "admin"}),
    ("管 发所有者邀请", "POST", "/api/team/invite", lambda r: {"role": "owner"}),
    ("管 改角色(降级)", "POST", "/api/team/members/role",
     lambda r: {"user_id": "u_t1", "role": "viewer"}),
    ("管 改角色(提管理员)", "POST", "/api/team/members/role",
     lambda r: {"user_id": "u_t2", "role": "admin"}),
    ("管 改角色(提所有者)", "POST", "/api/team/members/role",
     lambda r: {"user_id": "u_t3", "role": "owner"}),
    ("管 改所有者角色", "POST", "/api/team/members/role",
     lambda r: {"user_id": "u_owner", "role": "viewer"}),
    ("管 移除普通成员", "POST", "/api/team/members/remove",
     lambda r: {"user_id": "u_t4"}),
    ("管 移除同级管理员", "POST", "/api/team/members/remove",
     lambda r: {"user_id": "u_admin2"}),
    ("管 移除所有者", "POST", "/api/team/members/remove",
     lambda r: {"user_id": "u_owner"}),
    ("管 重置成员密码", "POST", "/api/team/members/password",
     lambda r: {"user_id": "u_t5", "new_password": "Probe123456"}),
    ("管 重置管理员密码", "POST", "/api/team/members/password",
     lambda r: {"user_id": "u_admin2", "new_password": "Probe123456"}),
    ("管 重置所有者密码", "POST", "/api/team/members/password",
     lambda r: {"user_id": "u_owner", "new_password": "Probe123456"}),
    ("管 查看成员密码", "POST", "/api/team/members/reveal-password",
     lambda r: {"user_id": "u_t6"}),
    ("管 查看同级管理员密码", "POST", "/api/team/members/reveal-password",
     lambda r: {"user_id": "u_admin2"}),
]


def main() -> int:
    root = Path(tempfile.mkdtemp(prefix="wb_rm_"))
    cons = build(root)
    tokens, reset = seed(cons)
    port = free_port()
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("WORKFLOW_REQUIRE_AUTH", None)
    proc = subprocess.Popen(
        [sys.executable, "server.py", "--host", "127.0.0.1",
         "--port", str(port), "--no-browser"],
        cwd=str(cons), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    up = False
    for _ in range(160):
        if proc.poll() is not None:
            break
        try:
            with urllib.request.urlopen(base + "/api/health", timeout=1) as r:
                if r.status == 200:
                    up = True
                    break
        except Exception:
            pass
        time.sleep(0.25)
    if not up:
        try:
            proc.terminate()
            out = proc.communicate(timeout=10)[0] or b""
        except Exception:
            out = b""
        print(out.decode("utf-8", "replace")[-3000:])
        return 1

    _, cloud = call(base, "GET", "/api/cloud/status", None, "")
    rows = []
    for label, method, path, mk in CASES:
        cells = {}
        for role in ROLES:
            reset()
            st, body = call(base, method, path, mk(role), tokens[role])
            cells[role] = verdict(st, body)
        reset()
        anon_st, anon_body = call(base, method, path, mk("anon"), "")
        rows.append({"case": label, "method": method, "path": path,
                     "cells": cells, "anon": verdict(anon_st, anon_body)})

    # 敏感字段
    reset()
    call(base, "GET", "/api/account/team", None, tokens["owner"])  # 触发一次读取
    disk_path = cons / "data" / "accounts.json"
    disk = json.loads(disk_path.read_text(encoding="utf-8")) if disk_path.is_file() else {}
    disk_users = disk.get("users") or []
    disk_viewer = next((u for u in disk_users if u.get("id") == "u_viewer"), {})
    _, me_viewer = call(base, "GET", "/api/account/me", None, tokens["viewer"])
    _, me_owner = call(base, "GET", "/api/account/me", None, tokens["owner"])
    _, team = call(base, "GET", "/api/team/summary", None, tokens["viewer"])
    members = team.get("members") or []
    _, acct = call(base, "GET", "/api/account/team", None, tokens["viewer"])
    privacy = {
        "落盘手机号": disk_viewer.get("phone") or "（空）",
        "落盘是否已打码": "*" in str(disk_viewer.get("phone") or ""),
        "落盘另有密文": bool(disk_viewer.get("phone_sealed")),
        "自己看自己（viewer的me）": (me_viewer.get("user") or {}).get("phone") or "（空）",
        "别人看成员列表里有没有phone字段": any("phone" in m for m in members),
        "成员列表里的手机号": [m.get("phone") for m in members if m.get("phone")][:3],
        "viewer能读邀请码": bool(acct.get("invites")),
        "owner自己的me手机号": (me_owner.get("user") or {}).get("phone") or "（空）",
    }

    lines = []
    lines.append("# 四角色 × 关键接口 越权实测")
    lines.append("")
    lines.append(f"隔离实例：`127.0.0.1:{port}`，强制登录 = "
                 f"{cloud.get('require_auth')}（模式 {cloud.get('mode')}）")
    lines.append("")
    lines.append("口径：`403 闸门拦` = server 在进业务前就拒；"
                 "`业务拒` = 进了 accounts.py 被权限判断拒；`通过` = 真的做成了。")
    lines.append("")
    lines.append("| 操作 | 接口 | owner | admin | editor | viewer | 未登录 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- |")
    for row in rows:
        c = row["cells"]
        lines.append(
            f"| {row['case']} | `{row['method']} {row['path']}` "
            f"| {c['owner']} | {c['admin']} | {c['editor']} | {c['viewer']} "
            f"| {row['anon']} |")
    lines.append("")
    lines.append("## 敏感字段")
    lines.append("")
    for k, v in privacy.items():
        lines.append(f"- {k}: {v}")

    text = "\n".join(lines) + "\n"
    OUT.write_text(text, encoding="utf-8")
    (root / "matrix.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    print(text)
    print(f"已写入 {OUT}")

    proc.terminate()
    try:
        proc.wait(timeout=10)
    except Exception:
        proc.kill()
    return 0


if __name__ == "__main__":
    sys.exit(main())
