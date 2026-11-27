#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""project_org（项目级成员协同数据层）的语义测试。

守住的不变量（任何一条被改回去都意味着越权或者同事被锁在门外）：

1. 新建项目默认私密，创建者自动 owner
2. 全局角色是天花板：全局 viewer 被拉进项目当编辑，实际仍然只读
3. 老项目迁移后保持团队可见（升级当天不能把同事锁出去），迁移幂等
4. 未授权 = 看不见（role=none → require 抛 404）
5. 有权限但角色不够 → 403，不能伪装成 404（否则排查时像项目丢了）
6. 成员角色只收 editor / viewer，投 admin/owner 一律拒，且不写盘
7. 项目 owner 之外的成员不能管理成员（editor 提权自己 → 拒）
8. 移除成员立即失效（每次判定都读盘，无内存缓存）
9. 每次写盘都先留 .bak，且盘上 JSON 可被重新读回（原子写没写坏格式）

运行：
    py -3.12 -m unittest tests.test_project_org -v
"""

from __future__ import annotations

import json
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

OWNER = "usr_owner"       # 全局 owner（老板）
ADMIN = "usr_admin"       # 全局 admin
EDITOR = "usr_editor"     # 全局 editor
VIEWER = "usr_viewer"     # 全局 viewer
STRANGER = "usr_stranger"  # 全局 editor，但没被邀请


class ProjectOrgTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = Path(tempfile.mkdtemp(prefix="wf_project_org_"))
        self._old_path = project_org.PROJECT_MEMBERS_FILE
        project_org.PROJECT_MEMBERS_FILE = self._tmp / "data" / "project_members.json"

    def tearDown(self) -> None:
        project_org.PROJECT_MEMBERS_FILE = self._old_path
        shutil.rmtree(self._tmp, ignore_errors=True)

    # ---- helpers ---------------------------------------------------------
    def seed_legacy(self, *pids: str) -> None:
        project_org.ensure_projects(pids, default_owner=OWNER, visibility="team")

    def new_private(self, pid: str = "p_new") -> None:
        project_org.create_project(pid, OWNER)

    def disk(self) -> dict:
        path = Path(project_org.PROJECT_MEMBERS_FILE)
        return json.loads(path.read_text(encoding="utf-8"))

    def role(self, uid: str, pid: str, global_role: str) -> str:
        return project_org.role_in_project(uid, pid, global_role)


class CreateProjectTest(ProjectOrgTestBase):
    def test_new_project_is_private_by_default(self) -> None:
        rec = project_org.create_project("p_new", OWNER)
        self.assertEqual(rec["visibility"], "private")
        self.assertEqual(rec["owner"], OWNER)
        self.assertEqual(rec["members"], [])

    def test_creator_is_owner_and_can_write(self) -> None:
        self.new_private()
        self.assertEqual(self.role(OWNER, "p_new", "owner"), "owner")
        project_org.require(OWNER, "p_new", "owner", write=True)

    def test_private_project_invisible_to_others(self) -> None:
        self.new_private()
        for uid, role in ((EDITOR, "editor"), (VIEWER, "viewer"), (STRANGER, "editor")):
            self.assertEqual(self.role(uid, "p_new", role), "none")
        self.assertEqual(project_org.visible_projects(EDITOR, "editor", ["p_new"]), [])

    def test_create_is_idempotent_and_keeps_members(self) -> None:
        self.new_private()
        project_org.add_member("p_new", EDITOR, "editor", actor_id=OWNER)
        rec = project_org.create_project("p_new", OWNER)
        self.assertEqual(len(rec["members"]), 1)


class LegacyMigrationTest(ProjectOrgTestBase):
    def test_legacy_projects_stay_team_visible(self) -> None:
        self.seed_legacy("p_a", "p_b")
        # 同事今天还在这些项目里干活，升级当天不能被锁出去
        self.assertEqual(self.role(EDITOR, "p_a", "editor"), "editor")
        self.assertEqual(self.role(VIEWER, "p_a", "viewer"), "viewer")
        self.assertEqual(project_org.visibility_of("p_a"), "team")
        self.assertEqual(project_org.visible_projects(EDITOR, "editor", ["p_a", "p_b"]), ["p_a", "p_b"])

    def test_legacy_migration_is_idempotent(self) -> None:
        self.seed_legacy("p_a")
        first = Path(project_org.PROJECT_MEMBERS_FILE).read_bytes()
        again = project_org.ensure_projects(["p_a"], default_owner=OWNER, visibility="team")
        self.assertEqual(again["created"], [])
        self.assertEqual(Path(project_org.PROJECT_MEMBERS_FILE).read_bytes(), first)

    def test_migration_does_not_overwrite_existing_records(self) -> None:
        self.new_private()
        project_org.set_visibility("p_new", "private", actor_id=OWNER)
        res = project_org.ensure_projects(["p_new"], default_owner=OWNER, visibility="team")
        self.assertEqual(res["existing"], ["p_new"])
        self.assertEqual(project_org.visibility_of("p_new"), "private")


class GlobalCeilingTest(ProjectOrgTestBase):
    def test_global_owner_sees_everything_even_unregistered(self) -> None:
        self.assertEqual(self.role(OWNER, "p_unregistered", "owner"), "owner")
        self.assertEqual(
            project_org.visible_projects(OWNER, "owner", ["p_unregistered", "p_x"]),
            ["p_unregistered", "p_x"],
        )

    def test_global_admin_sees_everything(self) -> None:
        self.new_private()
        self.assertEqual(self.role(ADMIN, "p_new", "admin"), "owner")
        self.assertEqual(project_org.visible_projects(ADMIN, "admin", ["p_new"]), ["p_new"])

    def test_global_viewer_is_ceiling_even_if_project_editor(self) -> None:
        self.seed_legacy("p_a")
        project_org.add_member("p_a", VIEWER, "editor", actor_id=OWNER)
        self.assertEqual(self.role(VIEWER, "p_a", "viewer"), "viewer")
        project_org.require(VIEWER, "p_a", "viewer", write=False)
        with self.assertRaises(project_org.ProjectAccessError) as ctx:
            project_org.require(VIEWER, "p_a", "viewer", write=True)
        self.assertEqual(ctx.exception.status, 403)

    def test_unknown_global_role_fails_closed(self) -> None:
        self.seed_legacy("p_a")
        self.assertEqual(self.role(STRANGER, "p_a", ""), "viewer")


class StatusCodeTest(ProjectOrgTestBase):
    def test_non_member_gets_404_for_read_and_write(self) -> None:
        self.new_private()
        for write in (False, True):
            with self.assertRaises(project_org.ProjectAccessError) as ctx:
                project_org.require(STRANGER, "p_new", "editor", write=write)
            self.assertEqual(ctx.exception.status, 404)
            self.assertEqual(str(ctx.exception), "项目不存在")

    def test_member_viewer_gets_403_on_write_not_404(self) -> None:
        self.seed_legacy("p_a")
        project_org.add_member("p_a", EDITOR, "viewer", actor_id=OWNER)
        with self.assertRaises(project_org.ProjectAccessError) as ctx:
            project_org.require(EDITOR, "p_a", "editor", write=True)
        self.assertEqual(ctx.exception.status, 403)

    def test_editor_member_can_write(self) -> None:
        self.seed_legacy("p_a")
        project_org.add_member("p_a", EDITOR, "editor", actor_id=OWNER)
        self.assertEqual(project_org.require(EDITOR, "p_a", "editor", write=True), "editor")


class MemberMutationTest(ProjectOrgTestBase):
    def test_role_whitelist_rejects_admin_and_owner(self) -> None:
        self.new_private()
        before = Path(project_org.PROJECT_MEMBERS_FILE).read_bytes()
        for bad in ("admin", "owner", "ADMIN", ""):
            with self.assertRaises(ValueError):
                project_org.add_member("p_new", EDITOR, bad, actor_id=OWNER)
        self.assertEqual(Path(project_org.PROJECT_MEMBERS_FILE).read_bytes(), before)

    def test_editor_member_cannot_manage_members(self) -> None:
        self.seed_legacy("p_a")
        project_org.add_member("p_a", EDITOR, "editor", actor_id=OWNER)
        with self.assertRaises(project_org.ProjectAccessError) as ctx:
            project_org.add_member("p_a", STRANGER, "editor", actor_id=EDITOR)
        self.assertEqual(ctx.exception.status, 403)

    def test_member_cannot_promote_self_to_owner(self) -> None:
        self.seed_legacy("p_a")
        project_org.add_member("p_a", EDITOR, "editor", actor_id=OWNER)
        for bad in ("owner", "admin"):
            with self.assertRaises(ValueError):
                project_org.set_member_role("p_a", EDITOR, bad, actor_id=OWNER)
        self.assertNotEqual(self.role(EDITOR, "p_a", "editor"), "owner")

    def test_owner_cannot_be_added_as_member(self) -> None:
        self.new_private()
        with self.assertRaises(ValueError):
            project_org.add_member("p_new", OWNER, "editor", actor_id=OWNER)

    def test_add_then_change_role(self) -> None:
        self.new_private()
        project_org.add_member("p_new", EDITOR, "editor", actor_id=OWNER)
        self.assertEqual(self.role(EDITOR, "p_new", "editor"), "editor")
        project_org.set_member_role("p_new", EDITOR, "viewer", actor_id=OWNER)
        self.assertEqual(self.role(EDITOR, "p_new", "editor"), "viewer")

    def test_duplicate_add_updates_instead_of_duplicating(self) -> None:
        self.new_private()
        project_org.add_member("p_new", EDITOR, "editor", actor_id=OWNER)
        project_org.add_member("p_new", EDITOR, "viewer", actor_id=OWNER)
        members = project_org.project_members("p_new")
        self.assertEqual(len(members), 1)
        self.assertEqual(members[0]["role"], "viewer")

    def test_remove_member_takes_effect_immediately(self) -> None:
        self.new_private()
        project_org.add_member("p_new", EDITOR, "editor", actor_id=OWNER)
        self.assertEqual(project_org.require(EDITOR, "p_new", "editor", write=True), "editor")
        project_org.remove_member("p_new", EDITOR, actor_id=OWNER)
        with self.assertRaises(project_org.ProjectAccessError) as ctx:
            project_org.require(EDITOR, "p_new", "editor", write=True)
        self.assertEqual(ctx.exception.status, 404)
        self.assertEqual(project_org.visible_projects(EDITOR, "editor", ["p_new"]), [])

    def test_owner_cannot_be_removed(self) -> None:
        self.new_private()
        with self.assertRaises(ValueError):
            project_org.remove_member("p_new", OWNER, actor_id=OWNER)


class SyncFromProjectTest(ProjectOrgTestBase):
    """projects.py 建卡后的登记入口：幂等、不覆盖老板已经调整过的可见性。"""

    def test_registers_new_card_as_private(self) -> None:
        rec = project_org.sync_from_project("proj_new", owner_id=OWNER, visibility="private")
        self.assertEqual(rec["owner"], OWNER)
        self.assertEqual(rec["visibility"], "private")
        self.assertEqual(project_org.visible_projects(EDITOR, "editor", ["proj_new"]), [])

    def test_registers_legacy_card_as_team(self) -> None:
        project_org.sync_from_project("proj_old", owner_id=OWNER, visibility="team")
        self.assertEqual(self.role(EDITOR, "proj_old", "editor"), "editor")

    def test_does_not_override_visibility_already_set_by_owner(self) -> None:
        project_org.sync_from_project("proj_old", owner_id=OWNER, visibility="team")
        project_org.set_visibility("proj_old", "private", actor_id=OWNER)
        project_org.sync_from_project("proj_old", owner_id=OWNER, visibility="team")
        self.assertEqual(project_org.visibility_of("proj_old"), "private")

    def test_sync_is_idempotent_and_keeps_members(self) -> None:
        project_org.sync_from_project("proj_a", owner_id=OWNER, visibility="team")
        project_org.add_member("proj_a", EDITOR, "editor", actor_id=OWNER)
        first = Path(project_org.PROJECT_MEMBERS_FILE).read_bytes()
        project_org.sync_from_project("proj_a", owner_id=OWNER, visibility="team")
        self.assertEqual(Path(project_org.PROJECT_MEMBERS_FILE).read_bytes(), first)
        self.assertEqual(project_org.project_members("proj_a")[0]["user_id"], EDITOR)


class VisibilityTest(ProjectOrgTestBase):
    def test_set_visibility_private_hides_from_team(self) -> None:
        self.seed_legacy("p_a")
        project_org.set_visibility("p_a", "private", actor_id=OWNER)
        self.assertEqual(self.role(EDITOR, "p_a", "editor"), "none")
        self.assertEqual(project_org.visible_projects(EDITOR, "editor", ["p_a"]), [])

    def test_only_owner_can_toggle_visibility(self) -> None:
        self.seed_legacy("p_a")
        with self.assertRaises(project_org.ProjectAccessError) as ctx:
            project_org.set_visibility("p_a", "private", actor_id=STRANGER, actor_role="editor")
        self.assertEqual(ctx.exception.status, 403)

    def test_global_admin_can_toggle_visibility(self) -> None:
        self.seed_legacy("p_a")
        project_org.set_visibility("p_a", "private", actor_id=ADMIN, actor_role="admin")
        self.assertEqual(project_org.visibility_of("p_a"), "private")


class StorageTest(ProjectOrgTestBase):
    def test_disk_file_is_valid_json_and_read_back(self) -> None:
        self.new_private()
        project_org.add_member("p_new", EDITOR, "editor", actor_id=OWNER)
        data = self.disk()
        self.assertEqual(data["version"], 1)
        self.assertEqual(data["projects"]["p_new"]["visibility"], "private")
        self.assertEqual(project_org.describe("p_new")["registered"], True)

    def test_second_write_leaves_bak(self) -> None:
        project_org.PROJECT_MEMBERS_FILE.parent.mkdir(parents=True, exist_ok=True)
        self.new_private()
        project_org.add_member("p_new", EDITOR, "editor", actor_id=OWNER)
        bak = Path(str(project_org.PROJECT_MEMBERS_FILE) + ".bak")
        self.assertTrue(bak.is_file())

    def test_corrupted_file_degrades_to_empty_store(self) -> None:
        project_org.PROJECT_MEMBERS_FILE.parent.mkdir(parents=True, exist_ok=True)
        Path(project_org.PROJECT_MEMBERS_FILE).write_text("{ not json", encoding="utf-8")
        self.assertEqual(project_org.role_in_project(EDITOR, "p_a", "editor"), "editor")
        self.assertEqual(project_org.project_members("p_a"), [])


class ActivityFilterTest(ProjectOrgTestBase):
    def test_filter_events_by_project_id_or_run_mapping(self) -> None:
        events = [
            {"run_id": "r1", "stage": "split"},
            {"run_id": "r2", "stage": "storyboard"},
            {"run_id": "r9", "project_id": "p_b", "stage": "assets"},
        ]
        mapping = {"r1": "p_a", "r2": "p_b"}
        self.assertEqual(project_org.filter_events_by_project(events, "p_a", mapping), [events[0]])
        self.assertEqual(
            project_org.filter_events_by_project(events, "p_b", mapping),
            [events[1], events[2]],
        )
        # 未关联 run 不进入任何项目视图
        self.assertEqual(project_org.filter_events_by_project(events, "", mapping), [])


class UnknownRoleFailClosedTest(ProjectOrgTestBase):
    """认不出的全局角色必须失败关闭。

    现实来源：2026-11-27 实测发现，调用方若把 role 传进 pid 槽
    （require(uid, "editor", project_id) 这种错位），模块会走到
    「pid 没有记录 → 按团队兜底」而给出 viewer —— 于是只读放行。
    角色认不出时必须判 none，而不是靠「未知当 viewer」兜底。
    """

    def test_misordered_arguments_cannot_read(self) -> None:
        self.assert_private("p_secret")
        # 正确调用：陌生人读私密项目 → none
        self.assertEqual(project_org.role_in_project(STRANGER, "p_secret", "editor"), "none")
        # 错位调用：role 塞进 pid 槽、pid 塞进 role 槽 → 仍然必须是 none
        self.assertEqual(project_org.role_in_project(STRANGER, "editor", "p_secret"), "none")

    def test_unknown_role_denied_on_legacy_team_project(self) -> None:
        self.seed_legacy("p_legacy")
        # 老项目本来就按团队兜底，但「角色认不出」这条要先拦下来
        self.assertEqual(project_org.role_in_project(EDITOR, "p_legacy", "editor"), "editor")
        self.assertEqual(project_org.role_in_project(EDITOR, "p_legacy", "superuser"), "none")
        self.assertEqual(project_org.role_in_project(EDITOR, "p_legacy", "p_legacy"), "none")

    def test_unknown_role_require_raises_404(self) -> None:
        self.seed_legacy("p_legacy")
        with self.assertRaises(project_org.ProjectAccessError) as ctx:
            project_org.require(EDITOR, "p_legacy", "editor_typo", write=True)
        self.assertEqual(ctx.exception.status, project_org.STATUS_NOT_FOUND)

    def test_unknown_role_sees_no_projects(self) -> None:
        self.seed_legacy("p_a", "p_b")
        self.assertEqual(project_org.visible_projects(EDITOR, "editor", ["p_a", "p_b"]), ["p_a", "p_b"])
        self.assertEqual(project_org.visible_projects(EDITOR, "editor_typo", ["p_a", "p_b"]), [])

    def test_empty_role_keeps_legacy_behaviour(self) -> None:
        # 空角色是「还没取到角色」的历史路径，保持原语义（团队兜底 + 按只读封顶），不能被这条守护误伤
        self.seed_legacy("p_legacy")
        self.assertEqual(project_org.role_in_project(EDITOR, "p_legacy", ""), "viewer")
        self.assert_private("p_secret")
        self.assertEqual(project_org.role_in_project(EDITOR, "p_secret", ""), "none")

    # ---- helpers ---------------------------------------------------------
    def assert_private(self, pid: str) -> None:
        project_org.create_project(pid, OWNER)


class AddMemberToProjectsTest(ProjectOrgTestBase):
    """一次邀请一个人进多部剧（老板的实际用法：一个人负责好几部戏）。"""

    def test_adds_to_several_projects_at_once(self) -> None:
        self.seed_legacy("p_a", "p_b", "p_c")
        res = project_org.add_member_to_projects(["p_a", "p_b", "p_c"], EDITOR, "editor", OWNER, "owner")
        self.assertEqual(res["added"], ["p_a", "p_b", "p_c"])
        self.assertEqual(res["failed"], [])
        for pid in ("p_a", "p_b", "p_c"):
            self.assertEqual(project_org.role_in_project(EDITOR, pid, "editor"), "editor")
            self.assertEqual(len(project_org.project_members(pid)), 1)

    def test_partial_success_when_one_project_not_manageable(self) -> None:
        # p_other 的 owner 不是老板，actor 又没有全局权限 → 只有那一部失败
        project_org.create_project("p_mine", OWNER)
        project_org.create_project("p_other", STRANGER)
        res = project_org.add_member_to_projects(
            ["p_mine", "p_other", "p_missing"], VIEWER, "viewer", OWNER, "editor"
        )
        self.assertEqual(res["added"], ["p_mine"])
        failed_ids = [f["project_id"] for f in res["failed"]]
        self.assertEqual(failed_ids, ["p_other", "p_missing"])
        self.assertEqual(res["failed"][0]["status"], project_org.STATUS_FORBIDDEN)
        self.assertEqual(res["failed"][1]["status"], project_org.STATUS_NOT_FOUND)
        members = project_org.project_members("p_mine")
        self.assertEqual([(m["user_id"], m["role"], m["added_by"]) for m in members], [(VIEWER, "viewer", OWNER)])

    def test_global_owner_can_batch_add_anywhere(self) -> None:
        project_org.create_project("p_mine", OWNER)
        project_org.create_project("p_other", STRANGER)
        res = project_org.add_member_to_projects(["p_mine", "p_other"], VIEWER, "viewer", OWNER, "owner")
        self.assertEqual(res["failed"], [])
        self.assertEqual(res["added"], ["p_mine", "p_other"])

    def test_whitelist_and_owner_guard_still_apply(self) -> None:
        self.seed_legacy("p_a")
        before = Path(project_org.PROJECT_MEMBERS_FILE).read_bytes()
        with self.assertRaises(ValueError):
            project_org.add_member_to_projects(["p_a"], EDITOR, "admin", OWNER, "owner")
        self.assertEqual(Path(project_org.PROJECT_MEMBERS_FILE).read_bytes(), before)
        # 目标是项目 owner 时那一部失败，不写成员
        res = project_org.add_member_to_projects(["p_a"], OWNER, "editor", OWNER, "owner")
        self.assertEqual(res["added"], [])
        self.assertEqual(res["failed"][0]["status"], 400)
        self.assertEqual(project_org.project_members("p_a"), [])

    def test_idempotent_rerun_keeps_single_member(self) -> None:
        self.seed_legacy("p_a", "p_b")
        project_org.add_member_to_projects(["p_a", "p_b"], EDITOR, "editor", OWNER, "owner")
        project_org.add_member_to_projects(["p_a", "p_b"], EDITOR, "editor", OWNER, "owner")
        self.assertEqual(len(project_org.project_members("p_a")), 1)
        self.assertEqual(len(project_org.project_members("p_b")), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
