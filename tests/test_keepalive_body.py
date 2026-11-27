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
见 server.discard_request_body；最终收敛为 send_json 里一处统一排空。

这个用例起的是真服务、走的是真 socket —— 只发失败请求和 /api/health，
不登录、不写任何数据。断言的是「同一个连接上第二个请求还能正常拿到 200」，
不是「代码里有没有那一行」。

两组用例，分别锁住两层保护
--------------------------
1. `KeepAliveAfterRejectTest`（开鉴权）：401 拦截分支的显式排空。
   把 do_POST 里 401 分支的 discard_request_body 去掉，这条会以 501 变红。

2. `KeepAliveAfterUnhandledPostTest`（关鉴权）：**只有 send_json 统一收口
   能救**的形状 —— 兜底 404 和上传失败分支，这两处都没有显式排空。
   注意不能带 application/json：开鉴权时 gate_run_by_body 为了取 id 会把
   body 预读一遍，删掉统一收口照样全绿（CodeBuddy 2026-11-27 变异实测），
   那就是一条假守卫。所以这里关鉴权 + octet-stream，闸完全不预读。
   把 server.py send_json 里那行 discard_request_body 注释掉，这一组必须变红。

   验证方式（不改工作区里的 server.py，防和同事互相覆盖）：
     copy workflow_console 到临时目录 → 注释掉副本里的统一排空
     → WF_CONSOLE_DIR=副本 py -3.12 -m unittest tests.test_keepalive_body
   本文件支持 WF_CONSOLE_DIR 覆盖被测服务目录，默认仍是仓库里的 workflow_console。
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = Path(
    os.environ.get("WF_CONSOLE_DIR") or (REPO_ROOT / "workflow_console")
).resolve()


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


class _ServerFixture(unittest.TestCase):
    """真起一个 server.py 子进程；子类用 require_auth 决定开不开鉴权。"""

    require_auth = "1"

    @classmethod
    def setUpClass(cls) -> None:
        cls.port = free_port()
        cls.tmp = tempfile.mkdtemp(prefix="wf_keepalive_")
        cls.log_path = Path(cls.tmp) / "server.log"
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        env.update(
            {
                "WORKFLOW_PORT": str(cls.port),
                "WORKFLOW_HOST": "127.0.0.1",
                "WORKFLOW_REQUIRE_AUTH": cls.require_auth,
                "WORKFLOW_LOG_FILE": str(cls.log_path),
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
                time.sleep(0.25)
        tail = ""
        try:
            tail = cls.log_path.read_text(encoding="utf-8", errors="replace")[-800:]
        except OSError:
            pass
        cls.tearDownClass()
        raise unittest.SkipTest(
            f"隔离实例没起来，跳过（端口占用或解释器缺依赖）\n{CONSOLE}\n{tail}"
        )

    @classmethod
    def tearDownClass(cls) -> None:
        proc = getattr(cls, "proc", None)
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()

    def get_health(self, sock: socket.socket) -> tuple[str, bytes]:
        sock.sendall(
            b"GET /api/health HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n\r\n" % self.port
        )
        return read_response(sock)

    def assert_health_ok(self, status: str, payload: bytes) -> None:
        self.assertIn("200", status, f"同连接上的第二个请求被污染：{status}")
        self.assertIn(b'"ok":true', payload.replace(b" ", b""))


class KeepAliveAfterRejectTest(_ServerFixture):
    """开鉴权：拦截分支（401）必须排空 body。"""

    require_auth = "1"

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

            second, payload = self.get_health(sock)

        # 501 就是残留 body 被当成了方法名，正是这条用例要拦的失败
        self.assert_health_ok(second, payload)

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

            second, _ = self.get_health(sock)
        self.assertIn("200", second, f"同连接上的后续请求被吞：{second}")


class KeepAliveAfterUnhandledPostTest(_ServerFixture):
    """关鉴权：没有任何显式排空的分支，只能靠 send_json 的统一收口。

    关鉴权后 gate_run_by_body / gate_run_by_query 直接返回 True，不会预读 body，
    所以残留形状和线上真实撞到的一致。开鉴权跑的话闸会预读，删掉收口照样绿，
    那就证明不了任何事。
    """

    require_auth = "0"

    def test_next_request_survives_unknown_route_404(self) -> None:
        """do_POST 末尾的兜底 404：没读 body、也没有显式排空。

        这是 ChatGPT 2026-11-27 从线上 400 错误页定位到的形状：
        请求打到不存在的路由 → 回 404 → 残留体黏到下一个 GET 上。
        Content-Type 故意用 octet-stream：闸对二进制流不预读，
        保证 body 真的一字节没动。把 send_json 里的统一排空去掉，这条必红。
        """
        body = b'{"project_id":"probe","activity":"x"}'
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(
                b"POST /api/definitely-not-a-route HTTP/1.1\r\n"
                b"Host: 127.0.0.1:%d\r\n"
                b"Content-Type: application/octet-stream\r\n"
                b"Content-Length: %d\r\n\r\n" % (self.port, len(body))
                + body
            )
            first, _ = read_response(sock)
            self.assertIn("404", first, f"不存在的路由应当 404，实际 {first}")

            second, payload = self.get_health(sock)

        self.assert_health_ok(second, payload)

    def test_next_request_survives_style_upload_failure(self) -> None:
        """上传失败分支：缺 id 时 raise，body 一个字节没读、也没有显式排空。

        和 404 那条同属「只有统一收口能救」的形状，区别是它是一条真实路由，
        锁住的是二进制上传分支的异常路径（Gemini 07ea7ef 修的就是这里，
        CodeBuddy f98d1b2 把显式排空换成了幂等标记）。
        """
        body = b"\x89PNG\r\n\x1a\nprobe-binary-body"
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(
                b"POST /api/style/upload HTTP/1.1\r\n"
                b"Host: 127.0.0.1:%d\r\n"
                b"Content-Type: application/octet-stream\r\n"
                b"Content-Length: %d\r\n\r\n" % (self.port, len(body))
                + body
            )
            first, _ = read_response(sock)
            self.assertTrue(
                any(code in first for code in ("500", "400", "401", "403")),
                f"不带 id 的上传应当失败，实际 {first}",
            )

            second, payload = self.get_health(sock)

        self.assert_health_ok(second, payload)

    def test_second_post_reads_its_own_body(self) -> None:
        """同一连接上连发两个 POST，第二个必须读自己的 body，不能吃第一个的缓存。

        2026-11-28 线上事故的形状：presence 心跳先读走 body，第二个 POST
        （/api/agent/models/check）从 `self._payload` 拿到的是心跳的 payload，
        自己的 `{"id":...}` 一个字节没读，残留下来把下一个
        `GET /api/agent/models/manage` 变成 501——前端模型列表因此变空。

        根因是 BaseHTTPRequestHandler 在 keep-alive 连接上复用同一个 handler
        实例，而 `_payload` / `_body_drained` 挂在 self 上从不重置。
        修法见 server.Handler.handle_one_request。

        断言只看「第三个请求还能不能正常拿到 200」：把每个请求的清状态去掉，
        这条会以 501 `Unsupported method ('{"project_id":"B"...}GET')` 变红。
        """
        first_body = b'{"project_id":"A","activity":"first"}'
        second_body = b'{"project_id":"B","activity":"second"}'
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            for body in (first_body, second_body):
                sock.sendall(
                    b"POST /api/team/presence HTTP/1.1\r\n"
                    b"Host: 127.0.0.1:%d\r\n"
                    b"Content-Type: application/json\r\n"
                    b"Content-Length: %d\r\n\r\n" % (self.port, len(body))
                    + body
                )
                status, _ = read_response(sock)
                self.assertIn(
                    "200", status, f"presence 心跳应当 200，实际 {status}"
                )

            third, payload = self.get_health(sock)

        self.assert_health_ok(third, payload)


if __name__ == "__main__":
    unittest.main()
