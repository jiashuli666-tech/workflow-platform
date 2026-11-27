#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""静态守卫：任何碰账号存储的测试，必须先把路径指到临时目录。

为什么需要这条
--------------
2026-11-27 上午的事故不是「谁写错了」，而是「新写测试时忘了一行」：
测试在 sandbox 里造数据，却调了全局 `accounts._save_store()`，写的是生产
路径。结果是每跑一次测试就把真实账号覆盖一次，而且测试全绿——断言读的是
sandbox 副本，被改的是生产文件。

运行时兜底已经有 `tools/check_test_isolation.py`（跑完对比指纹 + 还原）。
但那只在有人主动跑它的时候生效。这条是**事前**防线：新测试如果不写
`accounts.ACCOUNTS_FILE = ...` 这一行，`unittest discover` 当场失败，
根本跑不到写盘那一步。

运行：

    py -3.12 -m unittest discover -s tests -v
"""
from __future__ import annotations

import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
SELF = Path(__file__).name

# 只要出现这些，就说明这个测试在读写账号存储
TOUCHES_STORE = ("_save_store(", "accounts.ACCOUNTS_FILE")
# 必须同时出现这一行（赋到临时目录），否则视为危险
REDIRECT_MARK = "accounts.ACCOUNTS_FILE = "


class DataIsolationGuardTest(unittest.TestCase):
    def test_every_store_user_redirects_first(self) -> None:
        """用了账号存储的测试文件，必须把 ACCOUNTS_FILE 指向临时目录。"""
        offenders: list[str] = []
        checked = 0
        for path in sorted(TESTS_DIR.glob("test_*.py")):
            if path.name == SELF:
                continue
            source = path.read_text(encoding="utf-8")
            if not any(mark in source for mark in TOUCHES_STORE):
                continue
            checked += 1
            if REDIRECT_MARK not in source:
                offenders.append(path.name)

        self.assertGreater(checked, 0, "没扫到任何用到账号存储的测试，规则可能失效了")
        self.assertEqual(
            offenders,
            [],
            "这些测试用了账号存储却没重定向 ACCOUNTS_FILE，"
            "直接跑会写坏生产账号: " + ", ".join(offenders),
        )

    def test_guard_can_see_current_layout(self) -> None:
        """确认扫描路径是对的——目录挪了这条测试要立刻报出来，而不是静默跳过。"""
        files = list(TESTS_DIR.glob("test_*.py"))
        self.assertGreaterEqual(len(files), 5, f"在 {TESTS_DIR} 只扫到 {len(files)} 个测试文件")


if __name__ == "__main__":
    unittest.main(verbosity=2)
