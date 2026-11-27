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

import re
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
SELF = Path(__file__).name

# 只要出现这些，就说明这个测试会**写**账号/会话/项目存储。
# 用不受括号约束的子串：`saver = accounts._save_store` 这种先取函数再调用的写法
# 也必须扫到，带上括号反而会漏。
# 注意别把常量名（PROJECTS_FILE）直接放进来：test_config_paths.py 会**只读地
# 检查**这些路径解析对不对，那不是写存储，不该要求它重定向。
TOUCHES_STORE = ("_save_store", "_save_sessions", "create_project", "save_projects")
# 必须至少出现其中一个（把路径指向临时目录），否则视为危险。
# 每加一份新的存储文件，这里和 TOUCHES_STORE 都要跟着加，否则新测试
# 会在"没被检查"的状态下跑——test_project_org.py 就是这么漏进来的。
REDIRECT_MARKS = (
    "accounts.ACCOUNTS_FILE = ",
    "accounts.SESSIONS_FILE = ",
    "projects.PROJECTS_FILE = ",
    "project_org.PROJECT_MEMBERS_FILE = ",
)

# 「改了 config 却没改使用方」= 无效重定向。
# config 的常量在模块导入时就绑到了使用方模块（accounts/projects/...），
# 之后再给 config.X 赋值对它毫无影响。2026-11-27 API 的第一版测试就这么写了：
# 守卫看到"有重定向标记"就放行，实际生产 projects.json 被追加了两个测试项目。
_STORAGE_CONSTS = ("PROJECTS_FILE", "ACCOUNTS_FILE", "SESSIONS_FILE")

# 每个 store：写它的调用 → 必须出现的重定向。一对一，不是「有任意一个就算」。
#
# 2026-11-27 17:00 的第三次事故就是这么漏的：test_project_invite.py 当时只
# 重定向了 projects / project_members，accounts 那份还没写全就被人单独跑了，
# 夹具直接落到生产 accounts.json。旧规则看到"文件里有重定向标记"就放行。
#
# touches 要带别名（projects_module 之类）：测试里 import as 很常见，
# 写死 "projects.create_project" 会把 test_project_invite.py 误判成没隔离。
STORE_RULES = (
    (("_save_store",), "ACCOUNTS_FILE", "账号"),
    (("_save_sessions",), "SESSIONS_FILE", "会话"),
    (
        (
            "projects.create_project",
            "projects.save_projects",
            "projects_module.create_project",
            "projects_module.save_projects",
        ),
        "PROJECTS_FILE",
        "项目卡",
    ),
    (
        (
            "project_org.create_project",
            "project_org.add_member",
            "project_org.set_member_role",
            "project_org.remove_member",
            "project_org.set_visibility",
            "project_org.sync_from_project",
            "project_org.ensure_projects",
        ),
        "PROJECT_MEMBERS_FILE",
        "项目权限",
    ),
)


def missing_per_store_redirects(source: str) -> list[str]:
    """哪个 store 被写了、却没有对应的重定向。返回中文名列表。

    重定向认「任意非 config 的模块变量赋值」，所以 projects_module.PROJECTS_FILE = ...
    也算；config.PROJECTS_FILE = ... 不算（它不生效，见 ineffective_redirects）。
    """
    missing: list[str] = []
    for touches, const, label in STORE_RULES:
        if not any(mark in source for mark in touches):
            continue
        pattern = rf"^\s*(?!config\.)[A-Za-z_]\w*\.{const}\s*="
        if not re.search(pattern, source, re.M):
            missing.append(label)
    return missing


def ineffective_redirects(source: str) -> list[str]:
    """列出「只改了 config、没改使用方模块」的常量名。"""
    bad: list[str] = []
    for const in _STORAGE_CONSTS:
        if not re.search(rf"^\s*config\.{const}\s*=", source, re.M):
            continue
        # 必须有非 config 前缀的模块级赋值，才算真的重定向了
        if not re.search(rf"^\s*(?!config\.)[A-Za-z_]\w*\.{const}\s*=", source, re.M):
            bad.append(const)
    return bad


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

    def test_rule_catches_config_only_redirect(self) -> None:
        """只给 config 赋值、没改使用方模块的，属于无效重定向，必须报。

        API 第一版测试就是这么写的（`config.PROJECTS_FILE = 沙盒路径`），
        守卫看到"有重定向标记"直接放行，结果生产 projects.json 被追加了
        两个测试项目——测试全绿，谁也没发现。
        """
        bad = "import config\nconfig.PROJECTS_FILE = tmp\nprojects.create_project('x', 'y')\n"
        self.assertEqual(ineffective_redirects(bad), ["PROJECTS_FILE"])

    def test_rule_accepts_redirect_on_consumer_module(self) -> None:
        """同时改了使用方模块的，不算无效（config 那行多余但无害）。"""
        good = (
            "config.PROJECTS_FILE = tmp\n"
            "projects.PROJECTS_FILE = tmp\n"
            "projects.create_project('x', 'y')\n"
        )
        self.assertEqual(ineffective_redirects(good), [])

    def test_no_ineffective_redirect_in_tests(self) -> None:
        """全量扫一遍：现有测试里不许留无效重定向。"""
        offenders: list[str] = []
        for path in sorted(TESTS_DIR.glob("test_*.py")):
            if path.name == SELF:
                continue
            source = path.read_text(encoding="utf-8")
            for const in ineffective_redirects(source):
                offenders.append(f"{path.name}:{const}")
        self.assertEqual(
            offenders,
            [],
            "这些测试只改了 config 的常量、没改使用方模块，重定向不会生效: "
            + ", ".join(offenders),
        )

    def test_rule_catches_partial_redirect(self) -> None:
        """只重定向了一部分 store 的，必须报出来。

        17:00 第三次事故的形状：test_project_invite.py 重定向了项目相关，
        accounts 那份还没写全，被人单独跑了一次，夹具落到生产账号文件。
        """
        partial = (
            "projects.PROJECTS_FILE = tmp\n"
            "project_org.PROJECT_MEMBERS_FILE = tmp\n"
            "accounts._save_store(store)\n"
        )
        self.assertEqual(missing_per_store_redirects(partial), ["账号"])

    def test_rule_accepts_full_redirect(self) -> None:
        """四个 store 各自都重定向了的，不能误报。"""
        full = (
            "accounts.ACCOUNTS_FILE = tmp\n"
            "accounts.SESSIONS_FILE = tmp\n"
            "projects.PROJECTS_FILE = tmp\n"
            "project_org.PROJECT_MEMBERS_FILE = tmp\n"
            "accounts._save_store(s)\n"
            "accounts._save_sessions(s)\n"
            "projects.create_project('a', 'b')\n"
            "project_org.add_member('p', 'u')\n"
        )
        self.assertEqual(missing_per_store_redirects(full), [])

    def test_every_store_has_its_own_redirect(self) -> None:
        """全量扫：哪个测试写了某个 store 却没重定向它。"""
        offenders: list[str] = []
        for path in sorted(TESTS_DIR.glob("test_*.py")):
            if path.name == SELF:
                continue
            source = path.read_text(encoding="utf-8")
            for label in missing_per_store_redirects(source):
                offenders.append(f"{path.name}:{label}")
        self.assertEqual(
            offenders,
            [],
            "这些测试写了自己没重定向的 store，单独跑会写生产: " + ", ".join(offenders),
        )

    def test_guard_can_see_current_layout(self) -> None:
        """确认扫描路径是对的——目录挪了这条测试要立刻报出来，而不是静默跳过。"""
        files = list(TESTS_DIR.glob("test_*.py"))
        self.assertGreaterEqual(len(files), 5, f"在 {TESTS_DIR} 只扫到 {len(files)} 个测试文件")


if __name__ == "__main__":
    unittest.main(verbosity=2)
