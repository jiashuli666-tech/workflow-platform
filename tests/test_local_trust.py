#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""本机免密（本机信任 cookie）的端到端用例。

为什么要在**副本**里跑：签发合法 cookie 会建 `data/local_trust.key`，
自动登录还会写 `sessions.json`。这两样都不能落进生产目录，所以整套
在 console 的临时副本里进行（复制时跳过 tools/ 那 52MB 和 __pycache__）。

四条断言对应四种真实场景：
  1. 没有 cookie                  → 要登录（功能没开时行为不变）
  2. 本机 + 合法 cookie           → 直接建会话（这是点点要的效果）
  3. 外网来源 + 合法 cookie       → 仍要登录（nginx 转发/伪造 Host 这一关）
  4. 本机 + 伪造 cookie           → 仍要登录（签名验不过）

第 3 条是最关键的一条：今天上午刚堵过「把外网当本机」的洞，
这个功能不能再把它开回去。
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
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC = REPO_ROOT / "workflow_console"


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def read_response(sock: socket.socket):
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            return "", b""
        buf += chunk
    head, _, rest = buf.partition(b"\r\n\r\n")
    status = head.split(b"\r\n")[0].decode("latin-1")
    length = 0
    for line in head.split(b"\r\n")[1:]:
        if line.lower().startswith(b"content-length:"):
            length = int(line.split(b":", 1)[1].strip())
    while len(rest) < length:
        chunk = sock.recv(4096)
        if not chunk:
            break
        rest += chunk
    return status, rest


class LocalTrustTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.base = Path(tempfile.mkdtemp(prefix="wf_local_trust_"))
        cls.clone = cls.base / "workflow_console"
        shutil.copytree(
            SRC,
            cls.clone,
            ignore=shutil.ignore_patterns(
                "__pycache__", "tools", "logs", "workspace", "_ui_backup*"
            ),
        )
        # 在副本里签发一枚合法 cookie（key 文件也落在副本的 data/ 下）
        out = subprocess.run(
            [sys.executable, "-c", "import accounts; print(accounts.issue_local_trust_cookie())"],
            cwd=str(cls.clone),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        cls.cookie = ""
        for line in (out.stdout or "").splitlines():
            if line.startswith("wb_local_trust="):
                cls.cookie = line.split(";", 1)[0].split("=", 1)[1].strip()
        if not cls.cookie:
            cls.tearDownClass()
            raise unittest.SkipTest(f"签发 cookie 失败：{out.stdout} {out.stderr[-300:]}")

        cls.port = free_port()
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        env.update(
            {
                "WORKFLOW_PORT": str(cls.port),
                "WORKFLOW_HOST": "127.0.0.1",
                "WORKFLOW_REQUIRE_AUTH": "1",
                "WORKFLOW_LOG_FILE": str(cls.base / "server.log"),
                "PYTHONIOENCODING": "utf-8",
            }
        )
        cls.proc = subprocess.Popen(
            [sys.executable, "server.py"],
            cwd=str(cls.clone),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for _ in range(80):
            try:
                socket.create_connection(("127.0.0.1", cls.port), timeout=0.5).close()
                return
            except OSError:
                if cls.proc.poll() is not None:
                    break
                time.sleep(0.25)
        cls.tearDownClass()
        raise unittest.SkipTest("副本实例没起来（端口占用或缺依赖）")

    @classmethod
    def tearDownClass(cls) -> None:
        proc = getattr(cls, "proc", None)
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        base = getattr(cls, "base", None)
        if base:
            shutil.rmtree(base, ignore_errors=True)

    def bootstrap(self, cookie: str = "", forwarded_for: str = ""):
        body = b"{}"
        extra = b""
        if cookie:
            extra += b"Cookie: wb_local_trust=" + cookie.encode() + b"\r\n"
        if forwarded_for:
            extra += b"X-Forwarded-For: " + forwarded_for.encode() + b"\r\n"
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(
                b"POST /api/account/bootstrap HTTP/1.1\r\n"
                b"Host: 127.0.0.1:%d\r\n"
                b"Content-Type: application/json\r\n"
                b"Content-Length: %d\r\n" % (self.port, len(body))
                + extra
                + b"\r\n"
                + body
            )
            status, payload = read_response(sock)
        try:
            data = json.loads(payload.decode("utf-8", "replace") or "{}")
        except Exception:
            data = {}
        return status, data

    def test_without_cookie_still_requires_login(self) -> None:
        status, data = self.bootstrap()
        self.assertIn("200", status)
        self.assertTrue(data.get("requires_login"), data)
        self.assertFalse((data.get("session") or {}).get("token"))

    def test_loopback_with_valid_cookie_logs_in(self) -> None:
        status, data = self.bootstrap(cookie=self.cookie)
        self.assertTrue(data.get("ok"), data)
        self.assertTrue((data.get("session") or {}).get("token"), "本机免密没生效")

    def test_forwarded_request_with_valid_cookie_is_rejected(self) -> None:
        status, data = self.bootstrap(cookie=self.cookie, forwarded_for="8.8.8.8")
        self.assertTrue(data.get("requires_login"), f"外网被当成本机了：{data}")
        self.assertFalse((data.get("session") or {}).get("token"))

    def test_loopback_with_forged_cookie_is_rejected(self) -> None:
        status, data = self.bootstrap(cookie="bogus.signature.value")
        self.assertTrue(data.get("requires_login"), data)
        self.assertFalse((data.get("session") or {}).get("token"))


if __name__ == "__main__":
    unittest.main()
