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

# 只要出现这些，就说明这个测试在读写账号/会话存储。
# 故意用不带括号的子串：`saver = accounts._save_store` 这种先取函数再调用的写法
# 也必须被扫到，带上括号反而会漏。
TOUCHES_STORE = ("_save_store", "_save_sessions", "ACCOUNTS_FILE", "SESSIONS_FILE")
# 必须至少出现其中一个（把路径指向临时目录），否则视为危险
REDIRECT_MARKS = ("accounts.ACCOUNTS_FILE = ", "accounts.SESSIONS_FILE = ")


def missing_redirect(source: str) -> bool:
    """这段源码用了账号/会话存储、却没有把路径指向临时目录。"""
    if not any(mark in source for mark in TOUCHES_STORE):
        return False
    return not any(mark in source for mark in REDIRECT_MARKS)


class DataIsolationGuardTest(unittest.TestCase):
    def test_rule_catches_indirect_and_session_calls(self) -> None:
        """规则本身要能抓到「先取函数再调用」和「只碰会话」这两种写法。

        OpenCode 用这两个例子证明过第一版规则会漏：
            saver = accounts._save_store; saver(...)
            accounts._save_sessions()
        去掉括号做子串匹配后都必须命中。
        """
        dangerous = [
            "saver = accounts._save_store\nsaver(store)",
            "accounts._save_sessions()",
            "accounts._save_store(store)",
        ]
        for sample in dangerous:
            with self.subTest(sample=sample.splitlines()[0]):
                self.assertTrue(missing_redirect(sample), f"漏掉了这种写法: {sample!r}")

    def test_rule_accepts_redirected_source(self) -> None:
        """已经重定向到临时目录的源码不能误报。"""
        safe = (
            'accounts.ACCOUNTS_FILE = tmp / "accounts.json"\n'
            "accounts._save_store(store)\n"
            "accounts._save_sessions()\n"
        )
        self.assertFalse(missing_redirect(safe))
        self.assertFalse(missing_redirect("print('无关代码')"))

    def test_every_store_user_redirects_first(self) -> None:
        """用了账号存储的测试文件，必须把路径指向临时目录。"""
        offenders: list[str] = []
        checked = 0
        for path in sorted(TESTS_DIR.glob("test_*.py")):
            if path.name == SELF:
                continue
            source = path.read_text(encoding="utf-8")
            if not any(mark in source for mark in TOUCHES_STORE):
                continue
            checked += 1
            if missing_redirect(source):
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
