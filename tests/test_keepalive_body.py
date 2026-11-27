#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""keep-alive 连接上「提前返回不读 body」的回归测试。

背景（Gemini 2026-11-27 用截图工具实测发现）
--------------------------------------------
未登录 POST 一个接口，服务端在 require_cloud_auth 里直接 401 返回，
**没有读请求体**。HTTP/1.1 默认 keep-alive，残留的 `{"id":"..."}` 还留在
连接里，下一个请求就会被拼成 `{"id":"..."}GET /api/health`：

    HTTP/1.1 501 Unsupported method ('{"id":"probe"}GET')

浏览器碰不到是因为它每档请求的连接复用规则恰好错开；同一连接连发的
脚本探针（截图工具、监控）必撞。修法是在这几处提前返回前排空 body，
见 server.discard_request_body。

这个用例起的是真服务、走的是真 socket —— 只发 401 和 /api/health，
不登录、不写任何数据。断言的是「同一个连接上第二个请求还能正常拿到 200」，
不是「代码里有没有那一行」：把排空跳过，这条会红（用 501 复现过）。
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = REPO_ROOT / "workflow_console"


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def read_response(sock: socket.socket) -> tuple[str, bytes]:
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            return buf.decode("latin-1", "replace"), b""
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


class KeepAliveAfterRejectTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.port = free_port()
        cls.tmp = tempfile.mkdtemp(prefix="wf_keepalive_")
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        env.update(
            {
                "WORKFLOW_PORT": str(cls.port),
                "WORKFLOW_HOST": "127.0.0.1",
                "WORKFLOW_REQUIRE_AUTH": "1",
                "WORKFLOW_LOG_FILE": str(Path(cls.tmp) / "server.log"),
                "PYTHONIOENCODING": "utf-8",
            }
        )
        cls.proc = subprocess.Popen(
            [sys.executable, "server.py"],
            cwd=str(CONSOLE),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for _ in range(120):
            try:
                socket.create_connection(("127.0.0.1", cls.port), timeout=0.5).close()
                return
            except OSError:
                if cls.proc.poll() is not None:
                    break
                import time

                time.sleep(0.25)
        cls.tearDownClass()
        raise unittest.SkipTest("隔离实例没起来，跳过（端口占用或解释器缺依赖）")

    @classmethod
    def tearDownClass(cls) -> None:
        proc = getattr(cls, "proc", None)
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()

    def test_next_request_survives_rejected_post(self) -> None:
        body = b'{"id":"probe-under-test"}'
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(
                b"POST /api/pipeline/run HTTP/1.1\r\n"
                b"Host: 127.0.0.1:%d\r\n"
                b"Content-Type: application/json\r\n"
                b"Content-Length: %d\r\n\r\n" % (self.port, len(body))
                + body
            )
            first, _ = read_response(sock)
            self.assertIn("401", first, f"未登录的 POST 应当 401，实际 {first}")

            sock.sendall(
                b"GET /api/health HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n\r\n" % self.port
            )
            second, payload = read_response(sock)

        # 501 就是残留 body 被当成了方法名，正是这条用例要拦的失败
        self.assertIn("200", second, f"同连接上的第二个请求被污染：{second}")
        self.assertIn(b'"ok":true', payload.replace(b" ", b""))

    def test_malformed_json_does_not_hang(self) -> None:
        """闸里试读 body 解析失败后，分支再读一次不能挂住线程。

        gate_run_by_body 会先读一遍 body 试探；JSON 非法时 json.loads 抛异常，
        但字节已经从 socket 读走了。如果这时不记「读过了」，分支里的
        read_json_body 会再 read(Content-Length) —— 没有数据可读，线程挂住，
        还会把下一个请求的字节当成 body 吃掉。
        socket 超时 5 秒，挂住这里就会以 socket.timeout 失败。
        """
        body = b'{"username": '
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(
                b"POST /api/account/login HTTP/1.1\r\n"
                b"Host: 127.0.0.1:%d\r\n"
                b"Content-Type: application/json\r\n"
                b"Content-Length: %d\r\n\r\n" % (self.port, len(body))
                + body
            )
            first, _ = read_response(sock)
            # 状态码不限定（登录接口对空凭据也回 200 + ok:false），
            # 这条用例要证的是「不挂住、不吞下一个请求」
            self.assertIn("HTTP/1.1", first)

            sock.sendall(
                b"GET /api/health HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n\r\n" % self.port
            )
            second, _ = read_response(sock)
        self.assertIn("200", second, f"同连接上的后续请求被吞：{second}")


if __name__ == "__main__":
    unittest.main()
