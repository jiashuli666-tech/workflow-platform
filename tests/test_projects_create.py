#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""projects.create_project / save_projects 的行为锁定。

背景：projects.json 此前是只读清单（5 个项目硬编码），协同改造后成为可写
数据（建项目、迁移反建真实剧的项目卡）。这里守三条：
  1. 同名项目拒绝 —— 迁移脚本重跑不得重复建卡
  2. 写入走原子写 + .bak —— 误写可回退（与 accounts 同一纪律）
  3. 现有只读函数（load_projects/get_project）行为不变

全部在临时目录沙盒里跑，绝不写真实 projects.json
（data isolation guard 会检查 PROJECTS_FILE 重定向）。
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "workflow_console"))

import config  # noqa: E402
import projects  # noqa: E402

# 数据隔离：必须重定向 projects 模块自己的 PROJECTS_FILE（模块导入时已绑定），
# 只改 config.PROJECTS_FILE 无效 —— 那正是本文件第一版踩过的坑：
# 测试全绿，生产 projects.json 被追加了两个测试项目。
_SANDBOX = Path(tempfile.mkdtemp(prefix="proj_test_"))
_SANDBOX_FILE = _SANDBOX / "projects.json"
shutil.copy(REPO_ROOT / "workflow_console" / "projects.json", _SANDBOX_FILE)
config.PROJECTS_FILE = _SANDBOX_FILE
projects.PROJECTS_FILE = _SANDBOX_FILE


class CreateProjectTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        # 先建一个，保证 backup/落盘断言不依赖 unittest 的字母序执行顺序
        projects.create_project("测试剧A", "仿真人 9:16", owner_id="u_test", visibility="team")

    def test_create_ok(self) -> None:
        r = projects.create_project(
            "测试剧C", "仿真人 9:16", owner_id="u_test", visibility="team"
        )
        self.assertTrue(r["ok"])
        self.assertTrue(r["project"]["id"])
        self.assertEqual(r["project"]["visibility"], "team")
        self.assertEqual(r["project"]["owner_id"], "u_test")

    def test_duplicate_name_rejected(self) -> None:
        r = projects.create_project("测试剧A", "x")
        self.assertFalse(r["ok"])
        self.assertIn("同名", r["error"])

    def test_blank_name_rejected(self) -> None:
        self.assertFalse(projects.create_project("", "x")["ok"])
        self.assertFalse(projects.create_project("   ", "x")["ok"])

    def test_bad_visibility_falls_back_to_private(self) -> None:
        r = projects.create_project("测试剧B", "x", visibility="public")
        self.assertTrue(r["ok"])
        self.assertEqual(r["project"]["visibility"], "private")

    def test_atomic_write_and_backup(self) -> None:
        target = config.PROJECTS_FILE
        self.assertTrue(target.with_suffix(".json.bak").exists())
        on_disk = json.loads(target.read_text(encoding="utf-8"))
        names = [item["name"] for item in on_disk]
        self.assertIn("测试剧A", names)
        # 没有原子写临时文件残留
        self.assertEqual(list(target.parent.glob(".projects_*")), [])

    def test_read_functions_unchanged(self) -> None:
        # 现有 5 个项目仍在，get_project 行为不变
        self.assertIsNotNone(projects.get_project("beibi"))
        self.assertIsNone(projects.get_project("不存在"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
