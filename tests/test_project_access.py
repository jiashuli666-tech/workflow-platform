#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""项目级权限测试。

老板 2026-11-27 提的需求：「我自己单独建项目，然后邀请团队成员进来，
还要能看到谁在项目里做了什么、在不在线。」

这条测试锁住三件最容易做坏的事：
  1. **老项目不能因为升级突然消失**——没有 owner_id 的 5 部老剧必须仍然全员可见
  2. **新建项目默认只有自己看得到**——不能一建就是全员可见
  3. **权限按项目算，不按账号算**——同一个人在这部剧是编辑、在那部剧没权限

所有测试都写到临时目录，绝不碰生产 projects.json。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = REPO_ROOT / "workflow_console"
sys.path.insert(0, str(CONSOLE))

import project_access as PA  # noqa: E402

OWNER = {"id": "usr_owner", "role": "owner", "display_name": "老板"}
EDITOR = {"id": "usr_ed", "role": "editor", "display_name": "剪辑师"}
VIEWER = {"id": "usr_vw", "role": "viewer", "display_name": "实习生"}
OUTSIDER = {"id": "usr_out", "role": "editor", "display_name": "外人"}
TEAM_ADMIN = {"id": "usr_adm", "role": "admin", "display_name": "总管"}


class ProjectAccessTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "projects.json"
        # 老数据：没有 owner_id / members / visibility
        legacy = [
            {
                "id": "beibi",
                "name": "被逼下乡",
                "style": "3D漫",
                "episodes": 58,
                "paths": {"script_dir": "x"},
            },
            {
                "id": "tuihun",
                "name": "退婚",
                "style": "仿真人",
                "episodes": 60,
            },
        ]
        self.path.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
        self._orig = PA.PROJECTS_FILE
        PA.PROJECTS_FILE = self.path
        self.addCleanup(self._restore)

    def _restore(self) -> None:
        PA.PROJECTS_FILE = self._orig

    # ------------------------------------------------------------ 老数据兼容

    def test_legacy_projects_stay_visible_to_everyone(self) -> None:
        """升级当天，老板原来那 5 部剧不能因为没 owner_id 就打不开。"""
        projects = PA.load_projects()
        self.assertEqual(len(projects), 2)
        for user in (OWNER, EDITOR, VIEWER, OUTSIDER):
            with self.subTest(user=user["display_name"]):
                visible = {p["id"] for p in PA.visible_projects(user)}
                self.assertEqual(visible, {"beibi", "tuihun"})

    def test_legacy_project_is_writable_by_team(self) -> None:
        """老项目等于「全团队可编辑」，否则同事今天就没法干活了。"""
        beibi = PA.get_project("beibi")
        self.assertTrue(PA.can_write(beibi, EDITOR))
        self.assertTrue(PA.can_write(beibi, OWNER))

    def test_legacy_project_only_viewer_cannot_write(self) -> None:
        """只读角色对老项目也只能看。"""
        beibi = PA.get_project("beibi")
        self.assertFalse(PA.can_write(beibi, VIEWER))
        self.assertTrue(PA.can_read(beibi, VIEWER))

    def test_team_admin_manages_legacy_project(self) -> None:
        beibi = PA.get_project("beibi")
        self.assertTrue(PA.can_manage(beibi, TEAM_ADMIN))

    # ------------------------------------------------------------ 新建项目

    def test_new_project_is_private_by_default(self) -> None:
        """新建项目默认只有自己看得到——这是老板要的语义。"""
        project = PA.create_project("我的新剧", owner_id=OWNER["id"])
        self.assertEqual(project["visibility"], PA.VISIBILITY_PRIVATE)
        self.assertTrue(PA.can_read(project, OWNER))
        self.assertFalse(PA.can_read(project, EDITOR))
        self.assertFalse(PA.can_read(project, OUTSIDER))

    def test_new_project_owner_can_do_everything(self) -> None:
        project = PA.create_project("我的新剧", owner_id=OWNER["id"])
        self.assertEqual(PA.role_for(project, OWNER), "owner")
        self.assertTrue(PA.can_write(project, OWNER))
        self.assertTrue(PA.can_manage(project, OWNER))
        self.assertTrue(PA.can_delete(project, OWNER))

    def test_duplicate_name_rejected(self) -> None:
        PA.create_project("我的新剧", owner_id=OWNER["id"])
        with self.assertRaises(ValueError):
            PA.create_project("我的新剧", owner_id=OWNER["id"])

    def test_empty_name_rejected(self) -> None:
        with self.assertRaises(ValueError):
            PA.create_project("   ", owner_id=OWNER["id"])

    # ------------------------------------------------------------ 邀请成员

    def test_invited_member_gets_access_with_role(self) -> None:
        project = PA.create_project("我的新剧", owner_id=OWNER["id"])
        PA.add_member(project, EDITOR["id"], role="editor", by=OWNER["id"])
        PA.save_project(project)

        reloaded = PA.get_project(project["id"])
        self.assertTrue(PA.can_read(reloaded, EDITOR))
        self.assertTrue(PA.can_write(reloaded, EDITOR))
        self.assertFalse(PA.can_manage(reloaded, EDITOR), "编辑不能管成员")

    def test_viewer_member_is_read_only(self) -> None:
        project = PA.create_project("我的新剧", owner_id=OWNER["id"])
        PA.add_member(project, VIEWER["id"], role="viewer", by=OWNER["id"])
        PA.save_project(project)
        reloaded = PA.get_project(project["id"])
        self.assertTrue(PA.can_read(reloaded, VIEWER))
        self.assertFalse(PA.can_write(reloaded, VIEWER))

    def test_admin_member_can_manage_not_delete(self) -> None:
        project = PA.create_project("我的新剧", owner_id=OWNER["id"])
        PA.add_member(project, TEAM_ADMIN["id"], role="admin", by=OWNER["id"])
        PA.save_project(project)
        reloaded = PA.get_project(project["id"])
        self.assertTrue(PA.can_manage(reloaded, TEAM_ADMIN))
        self.assertFalse(PA.can_delete(reloaded, TEAM_ADMIN), "管理员不能删项目")

    def test_outsider_still_blocked_after_invite(self) -> None:
        """邀请是点名制的，不能顺带把全团队放进来。"""
        project = PA.create_project("我的新剧", owner_id=OWNER["id"])
        PA.add_member(project, EDITOR["id"], role="editor", by=OWNER["id"])
        PA.save_project(project)
        reloaded = PA.get_project(project["id"])
        self.assertFalse(PA.can_read(reloaded, OUTSIDER))
        self.assertNotIn(project["id"], {p["id"] for p in PA.visible_projects(OUTSIDER)})

    def test_remove_member_revokes_access(self) -> None:
        project = PA.create_project("我的新剧", owner_id=OWNER["id"])
        PA.add_member(project, EDITOR["id"], role="editor", by=OWNER["id"])
        PA.save_project(project)
        project = PA.remove_member(PA.get_project(project["id"]), EDITOR["id"])
        PA.save_project(project)
        self.assertFalse(PA.can_read(PA.get_project(project["id"]), EDITOR))

    def test_cannot_add_owner_as_member(self) -> None:
        project = PA.create_project("我的新剧", owner_id=OWNER["id"])
        with self.assertRaises(ValueError):
            PA.add_member(project, OWNER["id"], role="editor")

    def test_invalid_role_falls_back_to_editor(self) -> None:
        """手改 json 或前端传错角色，不能变成 owner。"""
        project = PA.create_project("我的新剧", owner_id=OWNER["id"])
        PA.add_member(project, EDITOR["id"], role="owner", by=OWNER["id"])
        role = project["members"][0]["role"]
        self.assertEqual(role, "editor")
        self.assertNotEqual(PA.role_for(project, EDITOR), "owner")

    # ------------------------------------------------------------ 删除

    def test_only_owner_deletes(self) -> None:
        project = PA.create_project("我的新剧", owner_id=OWNER["id"])
        PA.add_member(project, TEAM_ADMIN["id"], role="admin", by=OWNER["id"])
        PA.save_project(project)
        with self.assertRaises(PermissionError):
            PA.delete_project(project["id"], TEAM_ADMIN)
        self.assertTrue(PA.delete_project(project["id"], OWNER))
        self.assertIsNone(PA.get_project(project["id"]))

    # ------------------------------------------------------------ 成员视图

    def test_member_view_shows_online_and_activity(self) -> None:
        project = PA.create_project("我的新剧", owner_id=OWNER["id"])
        PA.add_member(project, EDITOR["id"], role="editor", by=OWNER["id"])
        users = [OWNER, EDITOR]
        presence = {
            EDITOR["id"]: {
                "online": True,
                "project_id": project["id"],
                "activity": "正在跑分镜",
                "last_seen_at": "2026-11-27T15:20:00+08:00",
            },
            OWNER["id"]: {"online": True, "project_id": "other", "activity": "看别的剧"},
        }
        view = PA.member_view(project, users, presence)
        rows = {row["user_id"]: row for row in view["members"]}
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[EDITOR["id"]]["online"])
        self.assertEqual(rows[EDITOR["id"]]["activity"], "正在跑分镜")
        self.assertTrue(rows[EDITOR["id"]]["in_this_project"])
        # 老板在线，但在看别的项目——这里不该显示成在这个项目里活动
        self.assertTrue(rows[OWNER["id"]]["online"])
        self.assertFalse(rows[OWNER["id"]]["in_this_project"])
        self.assertEqual(view["online_count"], 2)

    def test_member_view_marks_deleted_account(self) -> None:
        """账号被删了，成员记录不能静默消失，要标出来。"""
        project = PA.create_project("我的新剧", owner_id=OWNER["id"])
        PA.add_member(project, "usr_gone", role="editor", by=OWNER["id"])
        view = PA.member_view(project, [OWNER], {})
        gone = [row for row in view["members"] if row["user_id"] == "usr_gone"]
        self.assertEqual(len(gone), 1)
        self.assertTrue(gone[0]["missing"])


class FileSafetyTest(unittest.TestCase):
    """写盘行为：不能留半截文件、不能吃掉别的项目。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "projects.json"
        self.path.write_text(
            json.dumps([{"id": "a", "name": "A"}, {"id": "b", "name": "B"}], ensure_ascii=False),
            encoding="utf-8",
        )
        self._orig = PA.PROJECTS_FILE
        PA.PROJECTS_FILE = self.path
        self.addCleanup(self._restore)

    def _restore(self) -> None:
        PA.PROJECTS_FILE = self._orig

    def test_save_project_keeps_other_projects(self) -> None:
        project = PA.get_project("a")
        PA.add_member(project, "usr_x", role="editor", by="usr_owner")
        PA.save_project(project)
        ids = {p["id"] for p in PA.load_projects()}
        self.assertEqual(ids, {"a", "b"})
        self.assertEqual(len(PA.get_project("a")["members"]), 1)
        self.assertEqual(len(PA.get_project("b")["members"]), 0)

    def test_no_temp_files_left_behind(self) -> None:
        PA.create_project("新剧", owner_id="usr_owner")
        leftovers = [p.name for p in Path(self.tmp.name).iterdir() if p.name.startswith(".projects-")]
        self.assertEqual(leftovers, [], f"留下了临时文件: {leftovers}")

    def test_broken_json_does_not_crash(self) -> None:
        self.path.write_text("{ 这不是 json", encoding="utf-8")
        self.assertEqual(PA.load_projects(), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
