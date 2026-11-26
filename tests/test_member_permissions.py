#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""成员管理权限矩阵：管理员之间必须平级，互不可管。

背景
----
accounts.py 里四个成员管理函数，其中三个已经禁止「管理员操作管理员」：

    remove_member           -> 管理员不能移除其他管理员
    reset_member_password   -> 管理员不能重置其他管理员密码
    reveal_member_password  -> 管理员不能查看其他管理员密码

只有 update_member_role 漏了这条。于是存在一条清场路径：

    管理员A --update_member_role(B, "viewer")--> B 被降为只读
    管理员A --remove_member(B)--> 此时 B 已不是 admin，那道
                                  admin-vs-admin 检查拦不住了

也就是说，只要拿到管理员身份，就能逐个踢掉同级管理员。
另外三个函数的存在证明设计意图是管理员平级，这里是漏网而不是设计。

每个场景用独立的临时数据目录，避免前一个用例改坏的数据影响后一个。

运行：

    py -3.12 -m unittest tests.test_member_permissions -v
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

# 参数化探针：通过 SCENARIO 环境变量选择跑哪个场景，每个场景一个全新 store。
PROBE = r"""
import json, os, pathlib
import config, accounts

tmp = pathlib.Path(os.environ["WB_TEST_DATA_DIR"])
tmp.mkdir(parents=True, exist_ok=True)
accounts.ACCOUNTS_FILE = tmp / "accounts.json"
accounts.SESSIONS_FILE = tmp / "sessions.json"
scenario = os.environ["WB_SCENARIO"]


def user(uid, name, display, role, label, color):
    return {
        "id": uid, "username": name, "display_name": display,
        "executor_name": display, "role": role, "role_label": label,
        "team_name": "T", "avatar_color": color,
        "password_hash": "x", "password_salt": "00", "password_iterations": 1,
        "title": "", "email": "", "phone": "",
        "created_at": "", "updated_at": "", "last_login_at": "",
    }


store = {
    "version": 1,
    "users": [
        user("u_own", "owner", "所有者", "owner", "所有者", "#111"),
        user("u_a1", "admin1", "管理员A", "admin", "管理员", "#222"),
        user("u_a2", "admin2", "管理员B", "admin", "管理员", "#333"),
        user("u_e1", "editor1", "编辑甲", "editor", "编辑", "#444"),
        user("u_v1", "viewer1", "只读乙", "viewer", "只读", "#555"),
    ],
    "invites": [],
}
accounts._save_store(store)

tokens = {}
for u in store["users"]:
    tokens[u["id"]] = accounts._new_session(u, store, None)["token"]

out = {}

if scenario == "admin_demotes_admin":
    r = accounts.update_member_role(tokens["u_a1"], "u_a2", "viewer")
    out = {"ok": r.get("ok"), "error": r.get("error"),
           "role_after": (r.get("user") or {}).get("role")}

elif scenario == "admin_removes_admin":
    r = accounts.remove_member(tokens["u_a1"], "u_a2")
    out = {"ok": r.get("ok"), "error": r.get("error")}

elif scenario == "owner_demotes_admin":
    r = accounts.update_member_role(tokens["u_own"], "u_a2", "editor")
    out = {"ok": r.get("ok"), "error": r.get("error"),
           "role_after": (r.get("user") or {}).get("role")}

elif scenario == "admin_demotes_editor":
    r = accounts.update_member_role(tokens["u_a1"], "u_e1", "viewer")
    out = {"ok": r.get("ok"), "error": r.get("error"),
           "role_after": (r.get("user") or {}).get("role")}

elif scenario == "admin_removes_viewer":
    r = accounts.remove_member(tokens["u_a1"], "u_v1")
    out = {"ok": r.get("ok"), "error": r.get("error")}

elif scenario == "admin_self_demote":
    r = accounts.update_member_role(tokens["u_a1"], "u_a1", "editor")
    out = {"ok": r.get("ok"), "error": r.get("error")}

elif scenario == "admin_resets_admin_password":
    r = accounts.reset_member_password(tokens["u_a1"], "u_a2", "newpassword123")
    out = {"ok": r.get("ok"), "error": r.get("error")}

else:
    raise SystemExit("unknown scenario: " + scenario)

print("RESULT " + json.dumps(out, ensure_ascii=False))
"""


def run_scenario(name: str) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ)
        env["WB_TEST_DATA_DIR"] = tmp
        env["WB_SCENARIO"] = name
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
            "场景 %s 没有拿到输出\nSTDOUT:\n%s\nSTDERR:\n%s"
            % (name, proc.stdout[-3000:], proc.stderr[-3000:])
        )
    return json.loads(lines[-1][len("RESULT "):])


class MemberPermissionTest(unittest.TestCase):
    """管理员之间平级；所有者高于管理员；管理员管辖编辑与只读。"""

    def test_admin_cannot_demote_other_admin(self) -> None:
        """管理员 A 把管理员 B 降级必须被拒绝——这是清场路径的入口。"""
        item = run_scenario("admin_demotes_admin")
        self.assertFalse(
            item["ok"],
            "管理员成功把另一个管理员降成了 %r，提权链成立"
            % (item["role_after"],),
        )
        self.assertIn(
            "管理员", item["error"] or "",
            "拒绝理由没说清是管理员之间的限制，实际：%r" % (item["error"],),
        )

    def test_admin_cannot_remove_other_admin(self) -> None:
        item = run_scenario("admin_removes_admin")
        self.assertFalse(item["ok"], "管理员成功移除了另一个管理员")

    def test_admin_cannot_reset_other_admin_password(self) -> None:
        item = run_scenario("admin_resets_admin_password")
        self.assertFalse(item["ok"], "管理员成功重置了另一个管理员的密码")

    def test_owner_can_demote_admin(self) -> None:
        """别修过头：所有者高一级，必须能管理管理员。"""
        item = run_scenario("owner_demotes_admin")
        self.assertTrue(
            item["ok"], "所有者反而管不了管理员：%r" % (item["error"],)
        )
        self.assertEqual(item["role_after"], "editor")

    def test_admin_can_demote_editor(self) -> None:
        """别修过头：管理员照常管辖编辑。"""
        item = run_scenario("admin_demotes_editor")
        self.assertTrue(
            item["ok"], "管理员连编辑都管不了：%r" % (item["error"],)
        )
        self.assertEqual(item["role_after"], "viewer")

    def test_admin_can_remove_viewer(self) -> None:
        item = run_scenario("admin_removes_viewer")
        self.assertTrue(
            item["ok"], "管理员连只读都移除不了：%r" % (item["error"],)
        )

    def test_admin_can_self_demote(self) -> None:
        """管理员降自己不算越权，不该额外拦。"""
        item = run_scenario("admin_self_demote")
        self.assertTrue(item["ok"], "管理员自降被拦了：%r" % (item["error"],))


if __name__ == "__main__":
    unittest.main(verbosity=2)
