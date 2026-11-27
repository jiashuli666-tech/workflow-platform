#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""写入熔断的语义测试。

为什么单独测这个
----------------
2026-11-27 生产数据被覆盖三次，前两次都是「测试全绿、生产被改」。
这道熔断是唯一能挡住「不经过测试、直接手写脚本调写函数」的防线，
所以它自己必须先被证明有效——红了才算数，绿了不代表它真的会拦。

运行：
    py -3.12 -m unittest tests.test_store_guard -v
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "workflow_console"))

import guard  # noqa: E402


class StoreGuardTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._saved_log = guard.LOG_PATH
        # 证据日志必须写到临时目录，否则测一次就污染生产 logs/
        guard.LOG_PATH = Path(self._tmp.name) / "store_guard.jsonl"
        os.environ.pop(guard._ENV_ALLOW, None)

    def tearDown(self) -> None:
        guard.LOG_PATH = self._saved_log
        os.environ.pop(guard._ENV_ALLOW, None)
        self._tmp.cleanup()

    def test_collapse_three_to_one_blocked(self) -> None:
        """今天上午那次事故的形状：3 个真实账号被写成 1 个测试用户。"""
        with self.assertRaises(RuntimeError):
            guard.guard_shrink("accounts.json", 3, 1)

    def test_collapse_two_to_one_blocked(self) -> None:
        """Claude 原来的阈值 old*0.5 在这条上会漏（1 < 1.0 不成立）。"""
        with self.assertRaises(RuntimeError):
            guard.guard_shrink("accounts.json", 2, 1)

    def test_wipe_to_zero_blocked(self) -> None:
        """把唯一的账号删掉比塌到 1 个更严重，不能跳过。"""
        with self.assertRaises(RuntimeError):
            guard.guard_shrink("accounts.json", 1, 0)

    def test_normal_shrink_allowed(self) -> None:
        """正常删成员、删项目不能被误拦。"""
        guard.guard_shrink("accounts.json", 5, 4)
        guard.guard_shrink("projects.json", 3, 2)

    def test_growth_allowed(self) -> None:
        """首次安装（0->1）和不变（3->3）放行。"""
        guard.guard_shrink("accounts.json", 0, 1)
        guard.guard_shrink("accounts.json", 3, 3)

    def test_env_bypass_still_logs(self) -> None:
        """紧急放行要能用，但必须留记录。"""
        os.environ[guard._ENV_ALLOW] = "1"
        guard.guard_shrink("accounts.json", 3, 1)
        self.assertIn("allowed-by-env", guard.LOG_PATH.read_text(encoding="utf-8"))

    def test_blocked_leaves_evidence(self) -> None:
        """拦截必须留下调用栈——今天三次事故都查不到「是谁写的」。"""
        with self.assertRaises(RuntimeError):
            guard.guard_shrink("accounts.json", 3, 1)
        lines = guard.LOG_PATH.read_text(encoding="utf-8").strip().splitlines()
        entry = json.loads(lines[-1])
        self.assertEqual(entry["store"], "accounts.json")
        self.assertEqual(entry["old"], 3)
        self.assertEqual(entry["new"], 1)
        self.assertEqual(entry["action"], "blocked-collapse")
        self.assertTrue(entry["stack"], "没有调用栈，事后查不到是谁写的")


if __name__ == "__main__":
    unittest.main(verbosity=2)
