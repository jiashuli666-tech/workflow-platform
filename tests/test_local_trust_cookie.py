#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""本机信任 cookie（免密登录）的回归测试。

背景
----
老板多次被登录框打断。本机免密**不能按 IP 判断**：nginx 会把 Host 改写成
127.0.0.1，外网请求从 client_address 看就是回环（AGENTS.md 里记着这条）。

方案是服务端签名的长期 cookie：密钥只在 data/local_trust.key，外网伪造不出
签名；调用方还必须先确认来源是纯回环（local_trust_allowed）。

这里锁三层：
  1. 合法 cookie 能验过
  2. 篡改签名 / 篡改 user_id / 过期 / 用户不存在 —— 全部拒绝且不抛异常
  3. proxy:* 来源不能用（模拟 nginx 转发）

运行：
    py -3.12 -m unittest tests.test_local_trust_cookie -v
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = Path(
    os.environ.get("WF_CONSOLE_DIR") or (REPO_ROOT / "workflow_console")
).resolve()
sys.path.insert(0, str(CONSOLE))

import accounts  # noqa: E402


_TMP: Path | None = None


def _write_store(user_ids: list[str]) -> None:
    store = {
        "version": 1,
        "owner_id": user_ids[0] if user_ids else "",
        "users": [
            {
                "id": uid,
                "username": uid,
                "display_name": uid,
                "role": "owner" if index == 0 else "editor",
                "role_label": "所有者" if index == 0 else "编辑",
                "team_name": "沙盒",
                "avatar_color": "#111",
                "password_hash": "x",
                "password_salt": "00",
                "password_iterations": 1,
            }
            for index, uid in enumerate(user_ids)
        ],
        "invites": [],
    }
    accounts.ACCOUNTS_FILE.write_text(
        json.dumps(store, ensure_ascii=False), encoding="utf-8"
    )


def setUpModule() -> None:
    global _TMP
    _TMP = Path(tempfile.mkdtemp(prefix="wf_local_trust_"))
    accounts.ACCOUNTS_FILE = _TMP / "accounts.json"
    accounts.SESSIONS_FILE = _TMP / "sessions.json"
    accounts.LOCAL_TRUST_KEY_FILE = _TMP / "local_trust.key"
    # 当场断言：即使单跑这个文件、不经过静态守卫，也写不到生产。
    for path in (
        accounts.ACCOUNTS_FILE,
        accounts.SESSIONS_FILE,
        accounts.LOCAL_TRUST_KEY_FILE,
    ):
        assert _TMP.resolve() in path.resolve().parents, f"沙盒路径越界：{path}"
    accounts._SESSIONS.clear()
    _write_store(["usr_owner_sandbox", "usr_editor_sandbox"])


class LocalTrustCookieTest(unittest.TestCase):
    def setUp(self) -> None:
        _write_store(["usr_owner_sandbox", "usr_editor_sandbox"])

    def test_issue_and_verify_roundtrip(self) -> None:
        header = accounts.issue_local_trust_cookie()
        self.assertTrue(header.startswith(f"{accounts.LOCAL_TRUST_COOKIE}=v1."))
        value = header.split(";", 1)[0].split("=", 1)[1]
        result = accounts.verify_local_trust_cookie(value)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["user_id"], "usr_owner_sandbox")

    def test_cookie_attributes(self) -> None:
        header = accounts.issue_local_trust_cookie()
        self.assertIn(f"Max-Age={accounts.LOCAL_TRUST_TTL_SECONDS}", header)
        self.assertIn("HttpOnly", header)
        self.assertIn("SameSite=Strict", header)
        self.assertIn("Path=/", header)

    def test_tampered_signature_rejected(self) -> None:
        header = accounts.issue_local_trust_cookie()
        value = header.split(";", 1)[0].split("=", 1)[1]
        head, signature = value.rsplit(".", 1)
        flipped = ("0" if signature[0] != "0" else "1") + signature[1:]
        result = accounts.verify_local_trust_cookie(f"{head}.{flipped}")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "bad-signature")

    def test_tampered_user_id_rejected(self) -> None:
        header = accounts.issue_local_trust_cookie()
        value = header.split(";", 1)[0].split("=", 1)[1]
        parts = value.split(".", 3)
        parts[1] = "usr_editor_sandbox"
        result = accounts.verify_local_trust_cookie(".".join(parts))
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "bad-signature")

    def test_expired_rejected(self) -> None:
        user_id = "usr_owner_sandbox"
        expires_ts = int(time.time()) - 10
        signature = accounts._local_trust_signature(
            user_id, expires_ts, accounts._local_trust_key()
        )
        result = accounts.verify_local_trust_cookie(
            f"v1.{user_id}.{expires_ts}.{signature}"
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "expired")

    def test_malformed_never_raises(self) -> None:
        for value in (
            "",
            "not-a-cookie",
            "v2.usr_owner_sandbox.9999999999.deadbeef",
            "v1.usr_owner_sandbox.not-a-number.deadbeef",
            "v1.usr_owner_sandbox.9999999999",
        ):
            result = accounts.verify_local_trust_cookie(value)
            self.assertFalse(result["ok"], value)
            self.assertTrue(result["error"], value)

    def test_unknown_user_rejected(self) -> None:
        _write_store(["usr_owner_sandbox"])
        user_id = "usr_deleted_sandbox"
        expires_ts = int(time.time()) + 3600
        signature = accounts._local_trust_signature(
            user_id, expires_ts, accounts._local_trust_key()
        )
        result = accounts.verify_local_trust_cookie(
            f"v1.{user_id}.{expires_ts}.{signature}"
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "unknown-user")

    def test_clear_cookie(self) -> None:
        header = accounts.clear_local_trust_cookie()
        self.assertTrue(header.startswith(f"{accounts.LOCAL_TRUST_COOKIE}=;"))
        self.assertIn("Max-Age=0", header)

    def test_proxy_source_cannot_use_local_trust(self) -> None:
        self.assertTrue(accounts.local_trust_allowed("127.0.0.1"))
        self.assertTrue(accounts.local_trust_allowed("::1"))
        self.assertFalse(accounts.local_trust_allowed("proxy:1.2.3.4"))
        self.assertFalse(accounts.local_trust_allowed("proxy:example.com"))
        self.assertFalse(accounts.local_trust_allowed("192.168.1.20"))
        self.assertFalse(accounts.local_trust_allowed("loopback-untrusted:127.0.0.1"))

    def test_bootstrap_with_trusted_user_creates_session(self) -> None:
        """已设密码的 owner，靠验证过的本机 cookie 也能免密建会话。"""
        _write_store(["usr_owner_sandbox"])
        result = accounts.bootstrap(trusted_user_id="usr_owner_sandbox")
        self.assertTrue(result["ok"])
        self.assertFalse(result["requires_login"])
        self.assertTrue(result.get("local_trust"))
        self.assertTrue((result.get("session") or {}).get("token"))
        self.assertEqual(result["user"]["id"], "usr_owner_sandbox")

    def test_bootstrap_without_trust_still_requires_login(self) -> None:
        _write_store(["usr_owner_sandbox"])
        result = accounts.bootstrap()
        self.assertTrue(result["ok"])
        self.assertTrue(result["requires_login"])

    def test_bootstrap_with_unknown_trusted_user_requires_login(self) -> None:
        _write_store(["usr_owner_sandbox"])
        result = accounts.bootstrap(trusted_user_id="usr_deleted_sandbox")
        self.assertTrue(result["ok"])
        self.assertTrue(result["requires_login"])


if __name__ == "__main__":
    unittest.main()
