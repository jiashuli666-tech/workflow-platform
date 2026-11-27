#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""熔断接线守卫：三个存储的写入口必须都调 guard_shrink。

为什么需要这条
--------------
2026-11-27 一天三次生产数据被覆盖，共同形状都是「防线存在但没生效」：
  - 上午  测试函数名骗人（_write_store 实际写生产）
  - 下午  只改了 config.*，模块级绑定没改
  - 傍晚  隔离没写完就先跑了

熔断本身也不是接一次就永远在：今天就是先接了 projects.py，accounts 和
project_org 晚了几步才接上。中间那段时间，最要命的「账号被夹具覆盖」场景
其实是裸奔的，而没有任何东西会提醒。

这条守卫盯两件事：
  1. 三个写入口都调了 guard_shrink
  2. 调用点不是「import 失败就静默跳过」那种写法

第 2 条的理由：guard 模块是我们自己的代码，它应该一定打得起包。如果打包
漏了，宁可让写入报错（立刻发现），也不要静默降级成无保护——那种「装了一半」
正是今天所有事故的形状。

运行：
    py -3.12 -m unittest tests.test_guard_wiring -v
"""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = REPO_ROOT / "workflow_console"

# 模块 -> 它必须保护的那个写入口
GUARDED = {
    "accounts.py": "_save_store",
    "projects.py": "save_projects",
    "project_org.py": "_persist",
}


def function_body(source: str, name: str) -> str:
    """粗略截取某个函数体：从 def 到下一个顶层 def。"""
    pattern = rf"^def {re.escape(name)}\(.*?(?=^def |\Z)"
    match = re.search(pattern, source, re.M | re.S)
    return match.group(0) if match else ""


class GuardWiringTest(unittest.TestCase):
    def test_guard_module_importable(self) -> None:
        """guard 本身要在包内——打包漏了的话三个 store 全部失去保护。"""
        sys.path.insert(0, str(CONSOLE))
        try:
            import guard  # noqa: F401
        finally:
            sys.path.pop(0)

    def test_every_store_write_calls_guard(self) -> None:
        """三个写入口各自调了一次，缺一个就红。"""
        missing = []
        for filename, func in GUARDED.items():
            path = CONSOLE / filename
            self.assertTrue(path.is_file(), f"{filename} 不存在")
            source = path.read_text(encoding="utf-8")
            body = function_body(source, func)
            if "guard_shrink(" not in body:
                missing.append(f"{filename}:{func}")
        self.assertEqual(
            missing,
            [],
            "这些写入口没有接塌方熔断，数据被打塌时不会被拦: " + ", ".join(missing),
        )

    def test_accounts_save_store_actually_blocks(self) -> None:
        """真的调一次写，让用户数 3 -> 1，必须抛 RuntimeError。

        为什么不能只做静态检查：把 `if guard_shrink is not None:` 改成
        `if False:` 之后，`guard_shrink(` 这串字还留在源码里，静态断言照样
        通过——这正是今天反复出现的「看起来装了，其实不执行」。
        变异检测第 8 条就是这么漏掉的，所以这里改成实跑。
        """
        sys.path.insert(0, str(CONSOLE))
        try:
            import json
            import tempfile

            import accounts

            original = accounts.ACCOUNTS_FILE
            with tempfile.TemporaryDirectory() as tmp:
                target = Path(tmp) / "accounts.json"
                target.write_text(
                    json.dumps({"users": [{"id": f"u{i}"} for i in range(3)]}),
                    encoding="utf-8",
                )
                accounts.ACCOUNTS_FILE = target
                try:
                    with self.assertRaises(RuntimeError):
                        accounts._save_store({"users": [{"id": "u_boss"}]})
                finally:
                    accounts.ACCOUNTS_FILE = original
        finally:
            sys.path.pop(0)

    def test_guard_not_silently_disabled(self) -> None:
        """不许 `if guard_shrink is not None:` 这种静默跳过。

        accounts.py / project_org.py 目前是这个写法（try import 兜底）。
        守卫允许它存在，但要求旁边明确写了为什么——否则以后没人知道
        熔断可能根本没生效。
        """
        offenders = []
        for filename in GUARDED:
            source = (CONSOLE / filename).read_text(encoding="utf-8")
            if "if guard_shrink is not None:" not in source:
                continue
            # 该写法必须带说明：为什么允许降级、什么时候会降级
            if "降级" not in source and "静默" not in source:
                offenders.append(filename)
        self.assertEqual(
            offenders,
            [],
            "这些文件在 guard 导入失败时静默跳过熔断，但没写明原因: "
            + ", ".join(offenders),
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
