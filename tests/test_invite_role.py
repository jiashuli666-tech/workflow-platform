#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""邀请码角色测试：邀请码必须按创建时指定的角色生效。

背景
----
所有者建邀请码时可以选「编辑」或「只读」，但实际测出来：

    create_invite(token, role="editor")
      -> invite.role == "viewer"      （邀请函上写的是只读）
    join_with_invite(code, ...)
      -> user.role  == "viewer"       （进来的人也确实是只读）

原因是 accounts.create_invite() 里 `normalized_role = "viewer"` 写死，
join_with_invite() 创建成员时又传死 "viewer"，两处都忽略了入参。

这不是显示问题，是权限错配：老板以为发的是「编辑」邀请，
进来的人却只能看不能改，操作失败时还找不到原因。

运行：

    py -3.12 -m unittest tests.test_invite_role -v
    # 或在仓库根目录
    py -3.12 -m unittest discover -s tests -v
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
import json, os, pathlib
import config, accounts

tmp = pathlib.Path(os.environ["WB_TEST_DATA_DIR"])
tmp.mkdir(parents=True, exist_ok=True)
accounts.ACCOUNTS_FILE = tmp / "accounts.json"
accounts.SESSIONS_FILE = tmp / "sessions.json"

store = {
    "version": 1,
    "users": [{
        "id": "usr_owner", "username": "owner", "display_name": "所有者",
        "executor_name": "所有者", "role": "owner", "role_label": "所有者",
        "team_name": "测试小组", "avatar_color": "#5fb983",
        "password_hash": "x", "password_salt": "00", "password_iterations": 1,
        "title": "", "email": "", "phone": "",
        "created_at": "", "updated_at": "", "last_login_at": "",
    }],
    "invites": [],
}
accounts._save_store(store)
session = accounts._new_session(store["users"][0], store, None)
token = session["token"]

out = {}

invite = accounts.create_invite(token, role="editor", expires_hours=72, max_uses=1)
payload = invite.get("invite") or {}
out["invite_ok"] = invite.get("ok")
out["invite_role"] = payload.get("role")
out["invite_error"] = invite.get("error")

joined = accounts.join_with_invite(
    payload.get("code", ""), "tester", "测试员", "Passw0rd!"
)
out["join_ok"] = joined.get("ok")
out["join_error"] = joined.get("error")
out["member_role"] = (joined.get("user") or {}).get("role")

print("RESULT " + json.dumps(out, ensure_ascii=False))
"""


class InviteRoleTest(unittest.TestCase):
    """邀请码角色必须按创建时指定的角色生效。"""

    def _run_probe(self) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ)
            env["WB_TEST_DATA_DIR"] = tmp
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
        self.assertEqual(
            proc.returncode,
            0,
            "子进程失败\nSTDOUT:\n%s\nSTDERR:\n%s"
            % (proc.stdout[-4000:], proc.stderr[-4000:]),
        )
        lines = [line for line in proc.stdout.splitlines() if line.startswith("RESULT ")]
        self.assertTrue(lines, "没有拿到探测输出：\n" + proc.stdout[-2000:])
        return json.loads(lines[-1][len("RESULT ") :])

    def test_invite_role_should_be_editor(self) -> None:
        data = self._run_probe()
        self.assertTrue(data["invite_ok"], data)
        self.assertEqual(
            data["invite_role"],
            "editor",
            "创建时指定 editor，邀请码实际角色却是 %r" % (data["invite_role"],),
        )

    def test_joined_member_role_should_be_editor(self) -> None:
        data = self._run_probe()
        self.assertTrue(data["join_ok"], data)
        self.assertEqual(
            data["member_role"],
            "editor",
            "用 editor 邀请码加入的成员，实际角色却是 %r" % (data["member_role"],),
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
