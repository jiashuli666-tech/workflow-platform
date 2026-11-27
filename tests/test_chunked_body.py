#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""分块传输（chunked）POST 之后，连接不能被残留 body 污染。

为什么单开一个文件：`tests/test_keepalive_body.py` 锁的是「能读出长度、
但没读」的分支；这条锁的是**算不出长度**的分支——两者修法不同：
前者排空，后者必须断开（读不了就不能把 body 留在 socket 里）。

背景：线上日志里同一条畸形请求出现过 730 次
`Bad request syntax ('{"project_id":"","activity":"查看 拆集"}GET /api/agent/models')`
—— presence 心跳走 chunked 时带的是 keepalive fetch，body 没被读走，
粘到下一个请求前面，把模型列表接口打废。

用例真的发 chunked 请求，然后同一连接再发 GET，断言：
  - 连接被服务端关掉（读回空），或者
  - GET 拿到干净的 200
两者都可以；出现 400/501 就是被污染了。
"""
from __future__ import annotations

import socket
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.test_keepalive_body import _ServerFixture, read_response  # noqa: E402


class ChunkedPostTest(_ServerFixture):
    require_auth = "1"

    def test_chunked_post_does_not_poison_connection(self) -> None:
        payload = b'{"username":"probe","password":"x"}'
        chunked = b"%x\r\n%s\r\n0\r\n\r\n" % (len(payload), payload)
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(
                b"POST /api/account/login HTTP/1.1\r\n"
                b"Host: 127.0.0.1:%d\r\n"
                b"Content-Type: application/json\r\n"
                b"Transfer-Encoding: chunked\r\n\r\n" % self.port
                + chunked
            )
            first, _ = read_response(sock)
            self.assertIn("HTTP/1.1", first)

            second = ""
            try:
                sock.sendall(
                    b"GET /api/health HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n\r\n" % self.port
                )
                second, _ = read_response(sock)
            except (BrokenPipeError, ConnectionResetError, OSError):
                second = ""

        # 关掉连接是允许的（算不出长度时的正确做法）；被污染成 400/501 才是 bug。
        # 污染的实际形状：chunk 长度那行被当成请求行，回 400 Bad request syntax ('23')
        self.assertNotIn("Bad request syntax", second, f"chunked body 残留：{second[:200]}")
        self.assertNotIn("Error code: 400", second, f"chunked body 残留：{second[:200]}")
        self.assertFalse(second.startswith("HTTP/1.1 501"), f"被当成方法名：{second[:200]}")
        if second.startswith("HTTP/1.1"):
            self.assertIn("200", second)


if __name__ == "__main__":
    unittest.main()
