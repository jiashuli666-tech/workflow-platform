#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""字字动画「在线」判定：端口通不算数。

2026-12-01 回归 G3 FAIL 的根因：8766 被剪映插件的 gateway 占着。
旧实现只做 `socket.create_connection`，端口一通就报在线，于是：
  界面显示「字字已连接」→ 点生图 → 真调 /v1/tools/call → 404。

这个用例锁住三种状态，任何一种判错都会让用户看到假在线：
1. 端口不通          → 不在线，理由写明「没启动」
2. 端口通但接口 404  → 不在线，理由写明「被别的程序占用」（不能再说成没启动）
3. 接口真的回 JSON   → 在线

变异验证：把 probe 改回只做 create_connection，第 2 条会红。
"""
from __future__ import annotations

import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = REPO_ROOT / "workflow_console"
if str(CONSOLE) not in sys.path:
    sys.path.insert(0, str(CONSOLE))

import zizi  # noqa: E402


class _OpenSocket:
    """create_connection 的替身：端口是通的。"""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class ZiziProbeTest(unittest.TestCase):
    def test_port_closed_means_offline(self) -> None:
        with mock.patch.object(zizi.socket, "create_connection", side_effect=OSError("refused")):
            result = zizi.probe()
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "down")
        self.assertIn("没启动", result["error"])

    def test_port_taken_by_other_service_means_offline(self) -> None:
        """这条就是 8766 被剪映 gateway 占住时的真实形状。"""
        error = urllib.error.HTTPError(zizi.BASE, 404, "Not Found", None, None)
        with mock.patch.object(zizi.socket, "create_connection", return_value=_OpenSocket()):
            with mock.patch.object(zizi, "call", side_effect=error):
                result = zizi.probe()
        self.assertFalse(result["ok"], "端口通但接口 404 时必须判为不在线")
        self.assertEqual(result["reason"], "occupied")
        self.assertIn("占用", result["error"])
        self.assertNotIn("没启动", result["error"], "端口被占时别说成没启动，用户会白开一次软件")

    def test_real_json_response_means_online(self) -> None:
        with mock.patch.object(zizi.socket, "create_connection", return_value=_OpenSocket()):
            with mock.patch.object(zizi, "call", return_value={"connected": True}):
                result = zizi.probe()
        self.assertTrue(result["ok"])
        self.assertEqual(result["reason"], "ok")

    def test_service_online_follows_probe(self) -> None:
        error = urllib.error.HTTPError(zizi.BASE, 404, "Not Found", None, None)
        with mock.patch.object(zizi.socket, "create_connection", return_value=_OpenSocket()):
            with mock.patch.object(zizi, "call", side_effect=error):
                self.assertFalse(zizi.service_online())
            with mock.patch.object(zizi, "call", return_value={"connected": True}):
                self.assertTrue(zizi.service_online())


if __name__ == "__main__":
    unittest.main()
