#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""拖入剧本时自动建项目卡（回归 C1）。

背景
----
2026-12-01 全功能回归 C1 FAIL：`/api/pipeline/upload` 只建流水线、不建项目卡，
`projects.create_project()` 全仓库只有迁移脚本在调。于是新同事装完空工作台、
拖进一部剧之后，项目列表和仪表盘仍然是空的——「装完能不能直接用」的第一步就断。

这里锁三条语义：
1. 首次拖入 → 建卡，owner / visibility / paths 都落到卡上
2. 同一部剧再拖一次 → 复用原卡，不产生第二张（否则列表里会出两张同名剧）
3. 空名直接拒绝，一个字节不写

沙盒
----
projects.json 和 project_members.json 的路径都是模块导入时绑定的，
必须改模块自己的变量（只改 config 无效）。清理时恢复原值，
避免和 tests/ 下其它也用沙盒的文件互相污染。
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = REPO_ROOT / "workflow_console"
if str(CONSOLE) not in sys.path:
    sys.path.insert(0, str(CONSOLE))

import project_org  # noqa: E402
import projects  # noqa: E402

_BASE: Path | None = None
_ORIG: tuple | None = None

PATHS = {
    "script_dir": "D:/tmp/01_剧本库/测试剧/分集TXT",
    "asset_dir": "D:/tmp/02_资产库/仿真人/测试剧",
    "storyboard_dir": "D:/tmp/03_分镜脚本/仿真人/测试剧",
}


def setUpModule() -> None:
    global _BASE, _ORIG
    _BASE = Path(tempfile.mkdtemp(prefix="wb_upload_project_"))
    _ORIG = (projects.PROJECTS_FILE, project_org.PROJECT_MEMBERS_FILE)
    projects.PROJECTS_FILE = _BASE / "projects.json"
    project_org.PROJECT_MEMBERS_FILE = _BASE / "project_members.json"
    projects.save_projects([])
    # 重定向后当场断言：路径没落到临时目录就立刻炸，绝不写生产
    for path in (projects.PROJECTS_FILE, project_org.PROJECT_MEMBERS_FILE):
        assert str(path).startswith(str(_BASE)), f"沙盒路径不对：{path}"


def tearDownModule() -> None:
    if _ORIG is not None:
        projects.PROJECTS_FILE, project_org.PROJECT_MEMBERS_FILE = _ORIG


class EnsureProjectForRunTest(unittest.TestCase):
    def setUp(self) -> None:
        # 直接写空数组，不走 save_projects：那条路径有塌方熔断，
        # 把上一个用例留下的 1 张卡清成 0 张会被拦下（那是生产用的护栏，不该绕）。
        projects.PROJECTS_FILE.write_text("[]", encoding="utf-8")
        # project_org 的成员表也要清：项目 id 是「时间戳秒级」，同秒建的两张卡
        # 会撞同一个 id，上一轮留下的 visibility=private 记录会把这一轮的可见性判歪
        # （单独跑这条过、连着跑必红，就是这么来的）。
        project_org.PROJECT_MEMBERS_FILE.unlink(missing_ok=True)

    def test_creates_card_with_owner_and_paths(self) -> None:
        result = projects.ensure_for_run(
            "回归测试剧", "real", owner_id="u_owner", paths=PATHS
        )
        self.assertTrue(result.get("ok"), result)
        self.assertTrue(result.get("created"))
        card = result["project"]
        self.assertEqual(card["name"], "回归测试剧")
        self.assertEqual(card["owner_id"], "u_owner")
        self.assertEqual(card["visibility"], "private", "新建默认应私密，不能默认全团队可见")
        self.assertEqual(card["paths"]["script_dir"], PATHS["script_dir"])

        # 卡真的落盘了，并且出现在列表里
        names = [item["name"] for item in projects.load_projects()]
        self.assertEqual(names, ["回归测试剧"])
        # 权限登记也写进去了（否则新卡谁都访问不了）
        self.assertEqual(project_org.project_owner(card["id"]), "u_owner")

    def test_same_name_reuses_existing_card(self) -> None:
        first = projects.ensure_for_run("重复剧", "real", owner_id="u_owner", paths=PATHS)
        second = projects.ensure_for_run("重复剧", "real", owner_id="u_owner", paths=PATHS)
        self.assertTrue(first.get("ok"))
        self.assertTrue(second.get("ok"))
        self.assertFalse(second.get("created"), "同名剧应复用，不该再建一张")
        self.assertEqual(first["project"]["id"], second["project"]["id"])
        self.assertEqual(len(projects.load_projects()), 1)

    def test_blank_name_rejected(self) -> None:
        result = projects.ensure_for_run("   ", "real", owner_id="u_owner")
        self.assertFalse(result.get("ok"))
        self.assertEqual(projects.load_projects(), [])

    def test_card_is_readable_by_owner_only(self) -> None:
        """私密卡建出来后，非成员看不见——建卡不能顺手把可见性放开。"""
        result = projects.ensure_for_run("私密剧", "real", owner_id="u_owner", paths=PATHS)
        pid = result["project"]["id"]
        visible = project_org.visible_projects(
            user_id="u_stranger", global_role="editor", project_ids=[pid]
        )
        self.assertNotIn(pid, visible)

    def test_single_user_mode_card_is_visible(self) -> None:
        """单机模式（没有登录身份）建的卡，本机必须看得见。

        否则拖入剧本后项目列表还是空的——C1 等于没修。这条是实跑踩出来的：
        private + owner 为空 会被 visible_projects 判成谁都不可见。
        """
        result = projects.ensure_for_run("单机剧", "real", owner_id="", paths=PATHS)
        self.assertTrue(result.get("ok"))
        self.assertEqual(result["project"]["visibility"], "team")
        pid = result["project"]["id"]
        visible = project_org.visible_projects(
            user_id="", global_role="", project_ids=[pid]
        )
        self.assertIn(pid, visible, "单机模式下本机看不到自己刚拖进去的剧")


if __name__ == "__main__":
    unittest.main()
