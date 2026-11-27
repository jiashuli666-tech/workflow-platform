#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""手机号隐私测试：盘上不落明文，只有本人看得到完整号码。

背景
----
`data/accounts.json`（不入库）里的手机号原来是明文，`_public_user()` 也
无差别返回完整号码。这份文件虽然被 .gitignore 挡在仓库外，但它会随
安装包/备份/远程访问到处流动，明文本身就是个隐患。

改动
----
1. 写入手机号时，盘上只落「打码值 phone + DPAPI 密文 phone_sealed」。
2. 读取历史明文数据时自动迁移一次，迁移后盘上不再有明文。
3. `_public_user()` 默认返回打码值，只有「看自己」的路径显式传
   `phone_full=True` 才拿完整号码。

第 4 条最容易回归：前端把打码值原样提交回来时，`_apply_phone()`
必须忽略，否则用户保存一次资料，真实号码就被自己的打码值覆盖掉。

运行：

    py -3.12 -m unittest tests.test_phone_privacy -v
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

PHONE = "13800138000"

PROBE = r"""
import json, os, pathlib
import config, accounts

tmp = pathlib.Path(os.environ["WB_TEST_DATA_DIR"])
tmp.mkdir(parents=True, exist_ok=True)
accounts.ACCOUNTS_FILE = tmp / "accounts.json"
accounts.SESSIONS_FILE = tmp / "sessions.json"
scenario = os.environ["WB_SCENARIO"]
phone = os.environ["WB_PHONE"]

out = {}


def user(uid, name, role="editor", phone_value=""):
    return {
        "id": uid, "username": name, "display_name": name,
        "executor_name": name, "role": role, "role_label": "编辑",
        "team_name": "T", "avatar_color": "#111",
        "password_hash": "x", "password_salt": "00", "password_iterations": 1,
        "title": "", "email": "", "phone": phone_value,
        "created_at": "", "updated_at": "", "last_login_at": "",
    }


def disk_text():
    return accounts.ACCOUNTS_FILE.read_text(encoding="utf-8")


if scenario == "mask":
    out["masked"] = accounts._mask_phone(phone)
    out["empty"] = accounts._mask_phone("")
    out["short"] = accounts._mask_phone("1234")

elif scenario == "apply":
    u = user("u1", "甲")
    accounts._apply_phone(u, phone)
    out["stored"] = u.get("phone")
    out["sealed"] = bool(u.get("phone_sealed"))
    out["leaks_plaintext"] = phone in json.dumps(u, ensure_ascii=False)

elif scenario == "apply_masked_roundtrip":
    store = {"version": 1, "owner_id": "u1", "users": [user("u1", "甲")], "invites": []}
    accounts._save_store(store)
    token = accounts._new_session(store["users"][0], store, None)["token"]
    accounts.update_profile(token, {
        "display_name": "甲", "username": "jia", "phone": phone,
    })
    # 本人视角拿到的是完整号码；别人视角拿到的是打码值。
    # 模拟「前端把别人列表里的打码值回传」这种情形。
    masked = accounts._public_user(accounts._load_store()["users"][0])["phone"]
    accounts.update_profile(token, {
        "display_name": "甲", "username": "jia", "phone": masked,
    })
    after = accounts.me(token)["user"]["phone"]
    out["masked_before"] = masked
    out["after_roundtrip"] = after
    out["still_complete"] = after == phone

elif scenario == "migrate":
    store = {"version": 1, "owner_id": "u1", "users": [user("u1", "甲", phone_value=phone)], "invites": []}
    accounts.ACCOUNTS_FILE.write_text(json.dumps(store, ensure_ascii=False), encoding="utf-8")
    out["disk_before_has_plaintext"] = phone in disk_text()
    loaded = accounts._load_store()
    text = disk_text()
    out["disk_after_has_plaintext"] = phone in text
    out["disk_after_phone"] = loaded["users"][0].get("phone")
    out["disk_after_sealed"] = bool(loaded["users"][0].get("phone_sealed"))
    out["recovered"] = accounts._phone_full(loaded["users"][0])

elif scenario == "public_view":
    store = {"version": 1, "owner_id": "u1", "users": [user("u1", "甲")], "invites": []}
    accounts._save_store(store)
    accounts._apply_phone(store["users"][0], phone)
    accounts._save_store(store)
    u = accounts._load_store()["users"][0]
    out["other_view"] = accounts._public_user(u)["phone"]
    out["self_view"] = accounts._public_user(u, phone_full=True)["phone"]
    out["other_has_star"] = "*" in accounts._public_user(u)["phone"]

else:
    raise SystemExit("unknown scenario: " + scenario)

print("RESULT " + json.dumps(out, ensure_ascii=False))
"""


def run_probe(scenario: str) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ)
        env["WB_TEST_DATA_DIR"] = tmp
        env["WB_SCENARIO"] = scenario
        env["WB_PHONE"] = PHONE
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
            "场景 %s 没有输出\nSTDOUT:\n%s\nSTDERR:\n%s"
            % (scenario, proc.stdout[-3000:], proc.stderr[-3000:])
        )
    return json.loads(lines[-1][len("RESULT "):])


class PhoneMaskTest(unittest.TestCase):
    def test_mask_keeps_head_and_tail(self) -> None:
        data = run_probe("mask")
        # 13800138000 -> 头 3 位 + 4 个星 + 尾 4 位
        self.assertEqual(data["masked"], "138****8000", data)
        self.assertEqual(data["empty"], "")

    def test_mask_tolerates_short_values(self) -> None:
        data = run_probe("mask")
        self.assertNotIn(PHONE, data["short"])


class PhoneStorageTest(unittest.TestCase):
    def test_apply_never_writes_plaintext(self) -> None:
        data = run_probe("apply")
        self.assertFalse(data["leaks_plaintext"], "明文手机号仍在用户记录里: %s" % data)
        self.assertIn("*", data["stored"] or "")
        self.assertTrue(data["sealed"], "没有生成 DPAPI 密文")

    def test_existing_plaintext_is_migrated_on_read(self) -> None:
        data = run_probe("migrate")
        self.assertTrue(data["disk_before_has_plaintext"], "测试数据没有造出明文，用例失效")
        self.assertFalse(
            data["disk_after_has_plaintext"],
            "读取后盘上仍是明文手机号",
        )
        self.assertIn("*", data["disk_after_phone"] or "")
        self.assertTrue(data["disk_after_sealed"])
        self.assertEqual(data["recovered"], PHONE, "迁移后号码解不回来了")


class PhoneVisibilityTest(unittest.TestCase):
    def test_only_self_sees_full_number(self) -> None:
        data = run_probe("public_view")
        self.assertEqual(data["self_view"], PHONE)
        self.assertNotEqual(data["other_view"], PHONE, "别人也看到了完整手机号")
        self.assertTrue(data["other_has_star"])


class PhoneRoundTripTest(unittest.TestCase):
    def test_resubmitting_masked_value_keeps_number(self) -> None:
        data = run_probe("apply_masked_roundtrip")
        self.assertIn("*", data["masked_before"] or "")
        self.assertTrue(
            data["still_complete"],
            "前端回传打码值后真实号码被覆盖成 %r" % (data["after_roundtrip"],),
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
