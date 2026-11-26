#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""「对外监听 + 未设密码」这个初始化窗口的语义测试。

为什么这条要单独钉住
--------------------
全新机器必须能在没密码时从本机设密码（设密码需要登录态，登录态只能从
bootstrap 拿），所以这个窗口不能关。但它同时也是唯一一个「外部可能进来」
的状态，一旦有人重构掉 `setup_window_is_risky()` 的判断，告警就会静默消失，
而系统不会报任何错。

这里锁死四种组合的期望值，只有「绑对外 + 没密码」才算危险。

运行：

    py -3.12 -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = REPO_ROOT / "workflow_console"

PROBE = r'''
import json
from unittest import mock
import accounts

out = {}
for bind_loop in (True, False):
    for has_password in (True, False):
        with mock.patch.object(accounts, "BIND_IS_LOOPBACK", bind_loop), \
             mock.patch.object(accounts, "owner_has_password", return_value=has_password):
            out["bind_loop=%s,has_password=%s" % (bind_loop, has_password)] = (
                accounts.setup_window_is_risky()
            )
print(json.dumps(out))
'''


class SetupWindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run(
            [sys.executable, "-c", PROBE],
            cwd=str(CONSOLE),
            env=env,
            capture_output=True,
            timeout=120,
        )
        if proc.returncode != 0:
            raise AssertionError(
                "导入 accounts 失败:\n" + proc.stderr.decode("utf-8", "replace")
            )
        cls.data = json.loads(proc.stdout.decode("utf-8"))

    def test_only_exposed_without_password_is_risky(self) -> None:
        """只有「绑对外地址 + 还没设密码」才算危险窗口。"""
        self.assertTrue(
            self.data["bind_loop=False,has_password=False"],
            "对外监听且无密码时没有报出风险，告警会静默消失",
        )

    def test_loopback_bind_is_never_risky(self) -> None:
        """只绑回环时，外部根本连不上，无论有没有密码都不危险。"""
        self.assertFalse(self.data["bind_loop=True,has_password=True"])
        self.assertFalse(self.data["bind_loop=True,has_password=False"])

    def test_password_settled_is_not_risky(self) -> None:
        """设了密码之后窗口关闭，本机也要正常登录。"""
        self.assertFalse(self.data["bind_loop=False,has_password=True"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
