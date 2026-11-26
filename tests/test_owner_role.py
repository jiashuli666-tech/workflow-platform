#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""所有者身份不可通过角色接口改变。

背景
----
`_normalize_role()` 有一句 `value if value in ROLE_LABELS and value != "owner"`。
本意是防止别人把角色设成 owner，但实现是「落到 default 分支」，于是变成了
静默改写。实测结果：

    update_member_role(admin_token, 自己的 id, "owner")
      -> {"ok": True}      接口报成功
      -> role == "editor"  实际被降级

管理员本想提权，结果把自己降成了编辑，而且返回码还是成功。同类静默改写
在 create_member / create_invite 上也存在（传 "owner" 会静默建出编辑）。

修复方式：在三个入口显式拒收 owner，给出能看懂的错。所有者唯一性靠
store["owner_id"] 维护，当前版本不提供「转移所有者」。

这类 bug 的坏处不在越权，在于**无声**：接口说成功了，人以为生效了，
直到某天发现权限不对才回头查。

运行：

    py -3.12 -m unittest tests.test_owner_role -v
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = REPO_ROOT / "workflow_console"

PROBE = r"""
import json, os, pathlib, sys
import config, accounts

tmp = pathlib.Path(os.environ["WB_TEST_DATA_DIR"])
tmp.mkdir(parents=True, exist_ok=True)
accounts.ACCOUNTS_FILE = tmp / "accounts.json"
accounts.SESSIONS_FILE = tmp / "sessions.json"
scenario = os.environ["WB_SCENARIO"]

out = {}


def u(uid, name, role, label):
    return {
        "id": uid, "username": name, "display_name": name,
        "executor_name": name, "role": role, "role_label": label,
        "team_name": "T", "avatar_color": "#111",
        "password_hash": "x", "password_salt": "00", "password_iterations": 1,
        "title": "", "email": "", "phone": "",
        "created_at": "", "updated_at": "", "last_login_at": "",
    }


def fresh():
    store = {"version": 1, "owner_id": "u_own", "users": [
        u("u_own", "owner", "owner", "所有者"),
        u("u_adm", "admin", "admin", "管理员"),
        u("u_adm2", "admin2", "admin", "管理员"),
        u("u_edt", "editor", "editor", "编辑"),
        u("u_edt2", "editor2", "editor", "编辑"),
    ], "invites": []}
    accounts._save_store(store)
    tokens = {}
    for user in store["users"]:
        tokens[user["username"]] = accounts._new_session(user, store, None)["token"]
    return tokens


def role_of(uid):
    for user in accounts._load_store()["users"]:
        if user["id"] == uid:
            return user.get("role")
    return None


if scenario == "admin_self_promote":
    tokens = fresh()
    r = accounts.update_member_role(tokens["admin"], "u_adm", "owner")
    out["ok"] = r.get("ok")
    out["error"] = r.get("error", "")
    out["role_after"] = role_of("u_adm")

elif scenario == "owner_promote_other":
    tokens = fresh()
    r = accounts.update_member_role(tokens["owner"], "u_edt", "owner")
    out["ok"] = r.get("ok")
    out["error"] = r.get("error", "")
    out["role_after"] = role_of("u_edt")

elif scenario == "create_member_owner":
    tokens = fresh()
    r = accounts.create_member(
        tokens["owner"], "newguy", "新人", "pass12345", "owner",
    )
    out["ok"] = r.get("ok")
    out["error"] = r.get("error", "")

elif scenario == "create_invite_owner":
    tokens = fresh()
    r = accounts.create_invite(tokens["owner"], "owner")
    out["ok"] = r.get("ok")
    out["error"] = r.get("error", "")

elif scenario == "normal_roles_still_work":
    tokens = fresh()
    ok_admin = accounts.update_member_role(tokens["owner"], "u_edt", "admin")
    # 换成 u_edt2：u_edt 刚被提成管理员，再降它会撞上「同级互不可管」那条
    # 正当拦截，那不是这个用例要验的事。
    ok_down = accounts.update_member_role(tokens["admin"], "u_edt2", "viewer")
    up_invite = accounts.create_invite(tokens["owner"], "editor")
    out["owner_sets_admin_ok"] = ok_admin.get("ok")
    out["admin_sets_viewer_ok"] = ok_down.get("ok")
    out["owner_makes_editor_invite_ok"] = up_invite.get("ok")
    out["editor_role"] = role_of("u_edt")
    out["demoted_role"] = role_of("u_edt2")

else:
    raise SystemExit("unknown scenario " + scenario)

print("RESULT " + json.dumps(out, ensure_ascii=False))
"""


def run_probe(scenario: str) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ)
        env["WB_TEST_DATA_DIR"] = tmp
        env["WB_SCENARIO"] = scenario
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONPATH"] = str(CONSOLE)
        proc = subprocess.run(
            [sys.executable, "-c", PROBE],
            cwd=str(CONSOLE),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=180,
        )
    lines = [l for l in proc.stdout.splitlines() if l.startswith("RESULT ")]
    if not lines:
        raise AssertionError(
            "场景 %s 无输出\nSTDOUT:\n%s\nSTDERR:\n%s"
            % (scenario, proc.stdout[-3000:], proc.stderr[-3000:])
        )
    return json.loads(lines[-1][len("RESULT "):])


class OwnerRoleTest(unittest.TestCase):
    def test_admin_cannot_promote_self_to_owner(self) -> None:
        data = run_probe("admin_self_promote")
        self.assertFalse(data["ok"], "接口居然允许提成所有者: %s" % data)
        self.assertEqual(
            data["role_after"],
            "admin",
            "被静默改成 %r —— 这正是要守的回归" % (data["role_after"],),
        )

    def test_owner_cannot_promote_someone_else(self) -> None:
        data = run_probe("owner_promote_other")
        self.assertFalse(data["ok"], "所有者也不该能设第二个所有者: %s" % data)
        self.assertEqual(data["role_after"], "editor", data)

    def test_create_member_refuses_owner(self) -> None:
        data = run_probe("create_member_owner")
        self.assertFalse(data["ok"], data)

    def test_create_invite_refuses_owner(self) -> None:
        data = run_probe("create_invite_owner")
        self.assertFalse(data["ok"], data)

    def test_normal_role_changes_still_work(self) -> None:
        data = run_probe("normal_roles_still_work")
        self.assertTrue(data["owner_sets_admin_ok"], data)
        self.assertTrue(data["admin_sets_viewer_ok"], data)
        self.assertTrue(data["owner_makes_editor_invite_ok"], data)
        self.assertEqual(data["editor_role"], "admin", data)
        self.assertEqual(data["demoted_role"], "viewer", data)


if __name__ == "__main__":
    unittest.main(verbosity=2)
