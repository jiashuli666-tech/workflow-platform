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
import project_org  # noqa: E402
import projects  # noqa: E402

# 数据隔离：必须重定向使用方模块自己的变量（模块导入时已绑定）。
# 只改 config.* 无效 —— 那正是本文件第一版踩过的坑：
# 测试全绿，生产 projects.json 被追加了两个测试项目。
# 两个文件都要重定向：projects.PROJECTS_FILE 和 project_org.PROJECT_MEMBERS_FILE。
_SANDBOX = Path(tempfile.mkdtemp(prefix="proj_test_"))
_SANDBOX_FILE = _SANDBOX / "projects.json"
shutil.copy(REPO_ROOT / "workflow_console" / "projects.json", _SANDBOX_FILE)
config.PROJECTS_FILE = _SANDBOX_FILE
projects.PROJECTS_FILE = _SANDBOX_FILE
project_org.PROJECT_MEMBERS_FILE = _SANDBOX / "project_members.json"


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


class AccessBridgeTest(unittest.TestCase):
    """load_projects_for / get_project_for / summary_for（M1 桥接）。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.r_team = projects.create_project(
            "桥接剧T", "x", owner_id="u_boss", visibility="team"
        )
        cls.r_priv = projects.create_project(
            "桥接剧P", "x", owner_id="u_boss", visibility="private"
        )
        cls.pid_priv = cls.r_priv["project"]["id"]
        project_org.add_member(
            cls.pid_priv, "u_view", "viewer", actor_id="u_boss", actor_role="owner"
        )
        project_org.add_member(
            cls.pid_priv, "u_edit", "editor", actor_id="u_boss", actor_role="owner"
        )

    def test_create_registers_access(self) -> None:
        self.assertTrue(self.r_team.get("access_registered"))
        self.assertTrue(self.r_priv.get("access_registered"))

    def test_visibility_filtering(self) -> None:
        ids = {p["id"] for p in projects.load_projects_for("u_outsider", "editor")}
        self.assertIn(self.r_team["project"]["id"], ids)  # team 谁都能看
        self.assertNotIn(self.pid_priv, ids)              # private 非成员看不见

    def test_owner_sees_own_private(self) -> None:
        ids = {p["id"] for p in projects.load_projects_for("u_boss", "editor")}
        self.assertIn(self.pid_priv, ids)

    def test_global_owner_ceiling(self) -> None:
        ids = {p["id"] for p in projects.load_projects_for("u_anyone", "owner")}
        self.assertTrue(ids >= {self.r_team["project"]["id"], self.pid_priv})

    def test_get_project_for_semantics(self) -> None:
        # 非成员 → ProjectAccessError 404（项目不存在）
        with self.assertRaises(project_org.ProjectAccessError) as ctx:
            projects.get_project_for("u_outsider", "editor", self.pid_priv)
        self.assertEqual(ctx.exception.status, 404)
        # viewer 要写 → 403
        with self.assertRaises(project_org.ProjectAccessError) as ctx:
            projects.get_project_for("u_view", "viewer", self.pid_priv, write=True)
        self.assertEqual(ctx.exception.status, 403)
        # editor 读 → 通过且带角色
        got = projects.get_project_for("u_edit", "editor", self.pid_priv)
        self.assertIsNotNone(got)
        self.assertEqual(got["_my_role"], "editor")

    def test_summary_for_fields(self) -> None:
        project = projects.get_project(self.pid_priv)
        s = projects.summary_for(project, "u_edit", "editor")
        self.assertEqual(s["my_role"], "editor")
        self.assertEqual(s["visibility"], "private")
        self.assertEqual(s["owner"], "u_boss")
        self.assertEqual({m["user_id"] for m in s["members"]}, {"u_view", "u_edit"})

    def test_write_shrink_guard(self) -> None:
        """save_projects 必须接塌方熔断：项目数骤减拒绝落盘。"""
        current = projects.load_projects()
        self.assertGreaterEqual(len(current), 3)
        original = list(current)
        # 清空 → 拦截
        with self.assertRaises(RuntimeError):
            projects.save_projects([])
        # 从多个塌到 1 个 → 拦截
        with self.assertRaises(RuntimeError):
            projects.save_projects(original[:1])
        # 正常删一个 → 放行
        projects.save_projects(original[:-1])
        self.assertEqual(len(projects.load_projects()), len(original) - 1)
        # 还原，别影响后面的用例
        projects.save_projects(original)


if __name__ == "__main__":
    unittest.main(verbosity=2)
