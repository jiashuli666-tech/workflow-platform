#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""project_org 落盘前的塌方熔断测试。

守住的语义（少一条就等于「权限表被整份覆盖」时没人拦）：

1. 记录数从多个塌到 1 个 → 拒绝落盘，盘上原样不动（夹具覆盖的典型形状）
2. 记录数被清空 → 拒绝
3. 正常减少（3 -> 2，比如以后删一个项目）→ 放行
4. 首次写（盘上还没有文件，0 -> N）→ 放行
5. 紧急放行环境变量 WORKFLOW_ALLOW_STORE_SHRINK=1 → 放行但仍记账

运行：py -3.12 -m unittest tests.test_project_org_guard -v
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = REPO_ROOT / "workflow_console"
if str(CONSOLE) not in sys.path:
    sys.path.insert(0, str(CONSOLE))

import project_org  # noqa: E402


def _store(*pids: str) -> dict:
    return {
        "version": project_org.VERSION,
        "projects": {
            pid: {"owner": "usr_owner", "visibility": "team", "members": [], "updated_at": ""}
            for pid in pids
        },
    }


class ProjectOrgShrinkGuardTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = Path(tempfile.mkdtemp(prefix="wf_project_org_guard_"))
        self._old_path = project_org.PROJECT_MEMBERS_FILE
        project_org.PROJECT_MEMBERS_FILE = self._tmp / "data" / "project_members.json"
        self._old_env = os.environ.pop("WORKFLOW_ALLOW_STORE_SHRINK", None)
        project_org._persist(_store("p1", "p2", "p3"))

    def tearDown(self) -> None:
        project_org.PROJECT_MEMBERS_FILE = self._old_path
        if self._old_env is not None:
            os.environ["WORKFLOW_ALLOW_STORE_SHRINK"] = self._old_env
        os.environ.pop("WORKFLOW_ALLOW_STORE_SHRINK", None)
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _disk(self) -> dict:
        return json.loads(Path(project_org.PROJECT_MEMBERS_FILE).read_text(encoding="utf-8"))

    def test_collapse_to_one_blocked(self) -> None:
        with self.assertRaises(RuntimeError):
            project_org._persist(_store("u_boss"))
        self.assertEqual(len(self._disk()["projects"]), 3, "被拦截的写不应该碰盘")

    def test_wipe_blocked(self) -> None:
        with self.assertRaises(RuntimeError):
            project_org._persist({"version": project_org.VERSION, "projects": {}})
        self.assertEqual(len(self._disk()["projects"]), 3)

    def test_normal_decrease_allowed(self) -> None:
        project_org._persist(_store("p1", "p2"))
        self.assertEqual(sorted(self._disk()["projects"]), ["p1", "p2"])

    def test_growth_allowed(self) -> None:
        project_org._persist(_store("p1", "p2", "p3", "p4"))
        self.assertEqual(len(self._disk()["projects"]), 4)

    def test_first_write_allowed(self) -> None:
        Path(project_org.PROJECT_MEMBERS_FILE).unlink()
        project_org._persist(_store("p1"))
        self.assertEqual(len(self._disk()["projects"]), 1)

    def test_env_escape_allowed(self) -> None:
        os.environ["WORKFLOW_ALLOW_STORE_SHRINK"] = "1"
        project_org._persist(_store("u_boss"))
        self.assertEqual(len(self._disk()["projects"]), 1)

    def test_normal_api_write_not_blocked(self) -> None:
        """正常接口写不该被误拦：熔断只认「塌方」，不认「有变化」。"""
        project_org.set_visibility("p1", "private", actor_id="usr_owner", actor_role="owner")
        self.assertEqual(project_org.visibility_of("p1"), "private")


if __name__ == "__main__":
    unittest.main()
