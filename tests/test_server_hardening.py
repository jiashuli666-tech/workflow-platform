#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""服务端健壮性测试：日志轮转 + 客户端断连不记错误。

背景
----
1. 日志原来用无上限的 FileHandler，跑了 5 天就到 12.7MB / 7.2 万行，
   排查问题时翻不动，也没法按时间段回看。
2. 浏览器刷新 / 关页面 / 切网络时，send_json 写回包会抛 WinError 10053，
   被当成服务端故障记整段 traceback，把真错误淹掉。

这里守两件事：
  1. 日志 handler 必须按大小轮转，且有保留上限；
  2. 客户端中途断开时，send_json 不能把异常抛出去。

运行：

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

MAX_LOG_BYTES = 8 * 1024 * 1024
BACKUP_COUNT = 5


def run_in_console(code: str, log_file: Path) -> subprocess.CompletedProcess:
    """在 workflow_console 里跑一段代码。

    所有测试都走子进程：server 是模块级单例，导入时就把日志 handler 建好了，
    同进程里改环境变量测不出真实行为，也会污染本机真实日志。
    """
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env["WORKFLOW_LOG_FILE"] = str(log_file)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(CONSOLE),
        env=env,
        capture_output=True,
        timeout=120,
    )


class LogRotationTest(unittest.TestCase):
    def test_log_handler_rotates(self) -> None:
        """handler 必须是 RotatingFileHandler，并且配了字节上限和保留份数。"""
        code = (
            "import json, logging, server\n"
            "hs = logging.getLogger('workflow_console').handlers\n"
            "print(json.dumps({\n"
            "  'types': [type(h).__name__ for h in hs],\n"
            "  'maxBytes': [getattr(h, 'maxBytes', 0) for h in hs],\n"
            "  'backupCount': [getattr(h, 'backupCount', 0) for h in hs],\n"
            "}))\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            out = run_in_console(code, Path(tmp) / "probe.log")
            self.assertEqual(
                out.returncode,
                0,
                "导入 server 失败:\n" + out.stderr.decode("utf-8", "replace"),
            )
            info = json.loads(out.stdout.decode("utf-8"))

        self.assertIn(
            "RotatingFileHandler",
            info["types"],
            f"日志 handler 没有轮转，长时间运行会无限增长: {info['types']}",
        )
        idx = info["types"].index("RotatingFileHandler")
        self.assertEqual(info["maxBytes"][idx], MAX_LOG_BYTES)
        self.assertEqual(info["backupCount"][idx], BACKUP_COUNT)


class DisconnectNoiseTest(unittest.TestCase):
    def test_send_json_swallows_connection_abort(self) -> None:
        """客户端断开（WinError 10053）时 send_json 必须安静返回。"""
        code = r'''
import server

class _DeadSocket:
    def write(self, _body):
        raise ConnectionAbortedError(10053, "An established connection was aborted")

h = object.__new__(server.Handler)
h.wfile = _DeadSocket()
h.send_response = lambda *a, **k: None
h.send_header = lambda *a, **k: None
h.end_headers = lambda: None
server.Handler.send_json(h, {"ok": True})
print("survived")
'''
        with tempfile.TemporaryDirectory() as tmp:
            out = run_in_console(code, Path(tmp) / "probe.log")
        self.assertEqual(
            out.returncode,
            0,
            "send_json 把客户端断连当异常抛了出去:\n"
            + out.stderr.decode("utf-8", "replace"),
        )
        self.assertIn("survived", out.stdout.decode("utf-8", "replace"))


class BoolFlagTest(unittest.TestCase):
    def test_as_bool_normalizes_strings(self) -> None:
        """apply / in_place 这类不可逆开关，字符串 "false" 必须当 False。

        Python 里 "false" 是真值。如果接口直接把它传给执行器，
        界面上明明关掉的开关也会触发"复制草稿并写盘"。
        """
        code = (
            "import json, server\n"
            "cases = [True, False, 'true', 'false', '1', '0', '', None, 'yes', 'TRUE']\n"
            "print(json.dumps([[str(c), server.as_bool(c)] for c in cases], ensure_ascii=False))\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            out = run_in_console(code, Path(tmp) / "probe.log")
        self.assertEqual(
            out.returncode,
            0,
            "导入 server 失败:\n" + out.stderr.decode("utf-8", "replace"),
        )
        got = dict(json.loads(out.stdout.decode("utf-8")))
        self.assertTrue(got["True"])
        self.assertFalse(got["False"])
        self.assertTrue(got["true"])
        self.assertFalse(got["false"], "字符串 false 被当成了真值")
        self.assertTrue(got["1"])
        self.assertFalse(got["0"])
        self.assertFalse(got[""])
        self.assertFalse(got["None"])
        self.assertTrue(got["yes"])
        self.assertTrue(got["TRUE"])


class PortProbeTest(unittest.TestCase):
    def test_wildcard_host_probes_loopback(self) -> None:
        """config.HOST 是 0.0.0.0 时，探测本机端口必须走回环。

        0.0.0.0 是监听用的通配地址，不是可连接的目的地址。直接连它会报
        WinError 10049，导致本机正在跑的 magpie / zen-relay 被自检判成异常。
        """
        code = r'''
import json, socket, server

srv = socket.socket()
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("127.0.0.1", 0))
srv.listen(8)  # 队列要够深：连测三次、中间不 accept，backlog=1 会把后两次挤掉
port = srv.getsockname()[1]

result = {
    "wildcard": server.port_open(port, "0.0.0.0"),
    "default": server.port_open(port),
    "loopback": server.port_open(port, "127.0.0.1"),
}
srv.close()
result["closed"] = server.port_open(port, "0.0.0.0")
print(json.dumps(result))
'''
        with tempfile.TemporaryDirectory() as tmp:
            out = run_in_console(code, Path(tmp) / "probe.log")
        self.assertEqual(
            out.returncode, 0, "导入 server 失败:\n" + out.stderr.decode("utf-8", "replace")
        )
        got = json.loads(out.stdout.decode("utf-8"))
        self.assertTrue(got["wildcard"], "传 0.0.0.0 时没能探到本机监听端口")
        self.assertTrue(got["default"], "默认参数（config.HOST）时没能探到本机监听端口")
        self.assertTrue(got["loopback"])
        self.assertFalse(got["closed"], "端口关掉后仍报可连接")


if __name__ == "__main__":
    unittest.main(verbosity=2)
