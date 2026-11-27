#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""项目邀请码：create_invite 带 project_ids、join 时自动加入对应项目。

背景
----
老板要的协同是「每部剧单独邀请」：在《退婚》卡片上生成的码，别人用了
只进《退婚》，看不到其它剧。实现为邀请码带 project_ids 字段：
create 时校验项目存在 + 角色白名单，join 成功后调
project_org.add_member_to_projects 落项目成员。

这里锁死六条语义，任何一条坏了都会变成安全事故或假成功：
1. 项目邀请码角色只能是 editor/viewer（admin/owner 拒绝）
2. project_ids 指向不存在的项目 → 拒绝，一个字节不写
3. join 成功后，新成员真的进了那些项目（且角色对得上）
4. join 时项目成员落地失败不阻断登录（返回体带 project_membership）
5. 全工作台邀请码（不带 project_ids）行为完全不变
6. _public_invite 带 project_ids / project_invite 字段

有效性：写完后做了变异检测——删掉 join 里的 add_member_to_projects
调用，test_join_adds_member_to_projects 必须红。

单跑说明
--------
本文件可以直接单跑（不需要外部设任何环境变量）：
`py -3.12 -m unittest tests.test_project_invite -v` → 7 条全过。

其中 test_join_failure_does_not_block_login 会故意把权限记录从 2 条删到 1 条，
项目记录的塌方熔断（guard_shrink）会按「多个塌到 1 个」拦下——这条用例自己在
try 里临时打开 WORKFLOW_ALLOW_STORE_SHRINK=1、finally 里还原，所以既不会撞熔断，
也不会把这个开关漏给其它用例。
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

if str(CONSOLE) not in sys.path:
    sys.path.insert(0, str(CONSOLE))

import accounts  # noqa: E402
import project_org  # noqa: E402
import projects as projects_module  # noqa: E402

OWNER_TOKEN = ""
_BASE = None
_ORIG = None


def setUpModule() -> None:
    """整份沙盒：accounts + projects + project_org 三个存储全部指到临时目录。

    注意：三个模块的存储路径都是模块导入时绑定的，必须改各模块自己的
    模块级变量——只改 config 对它们毫无影响（test_data_isolation_guard 的教训）。

    沙盒必须注册 cleanup 恢复原值：tests/ 下还有别的文件也重定向同一批
    变量（unittest 按字母序执行），不恢复会互相污染——
    第一版就是被 test_projects_create 的模块级沙盒覆盖了路径才红的。
    """
    global _BASE, OWNER_TOKEN, _ORIG
    _BASE = Path(tempfile.mkdtemp(prefix="wb_proj_invite_"))
    _ORIG = (
        accounts.ACCOUNTS_FILE, accounts.SESSIONS_FILE,
        projects_module.PROJECTS_FILE, project_org.PROJECT_MEMBERS_FILE,
    )
    accounts.ACCOUNTS_FILE = _BASE / "accounts.json"
    accounts.SESSIONS_FILE = _BASE / "sessions.json"
    projects_module.PROJECTS_FILE = _BASE / "projects.json"
    project_org.PROJECT_MEMBERS_FILE = _BASE / "project_members.json"
    _seed_sandbox()
    # 项目邀请码落成员走 project_org；沙盒里两张剧卡是 save_projects
    # 直接写的，没有走 projects.create_project 的登记入口，
    # 这里按真实建卡流程补登记（幂等）。
    project_org.sync_from_project("proj_tuihun", owner_id="u_boss", visibility="team")
    project_org.sync_from_project("proj_dongwu", owner_id="u_boss", visibility="team")


def tearDownModule() -> None:
    """恢复进入时的原值，保证字母序在后面的测试文件拿到的还是真实环境。"""
    accounts.ACCOUNTS_FILE, accounts.SESSIONS_FILE, projects_module.PROJECTS_FILE, \
        project_org.PROJECT_MEMBERS_FILE = _ORIG


def _seed_sandbox() -> None:
    """造沙盒数据：老板账号 + 两部剧，并登录拿 owner token。"""
    salt = "ab" * 16
    accounts._save_store({
        "version": 1,
        "owner_id": "u_boss",
        "users": [{
            "id": "u_boss", "username": "boss", "display_name": "老板",
            "executor_name": "老板", "role": "owner", "role_label": "所有者",
            "team_name": "T", "avatar_color": "#111",
            "password_hash": accounts._hash_password("boss-pass-123", salt, 1000),
            "password_salt": salt, "password_iterations": 1000,
            "title": "", "email": "", "phone": "",
            "created_at": "2026-01-01T00:00:00+08:00",
        }],
        "invites": [],
    })
    projects_module.save_projects([
        {"id": "proj_tuihun", "name": "退婚还想让本小姐当妾_第一季", "short": "退婚",
         "style": "仿真人 9:16", "episodes": 45, "status": "进行中", "stage": "",
         "summary": "", "blockers": [], "paths": {}, "owner_id": "u_boss",
         "visibility": "team"},
        {"id": "proj_dongwu", "name": "听懂动物语言", "short": "听懂",
         "style": "3D漫 9:16", "episodes": 30, "status": "进行中", "stage": "",
         "summary": "", "blockers": [], "paths": {}, "owner_id": "u_boss",
         "visibility": "team"},
    ])
    global OWNER_TOKEN
    OWNER_TOKEN = accounts.login(
        "boss", "boss-pass-123", None, "10.0.0.1"
    )["session"]["token"]


class ProjectInviteTest(unittest.TestCase):

    def test_project_invite_requires_editor_or_viewer_role(self) -> None:
        r = accounts.create_invite(OWNER_TOKEN, role="admin", project_ids="proj_tuihun")
        self.assertFalse(r["ok"], r)
        self.assertIn("编辑", r["error"])

    def test_project_invite_rejects_unknown_project(self) -> None:
        r = accounts.create_invite(OWNER_TOKEN, role="editor", project_ids="proj_nope")
        self.assertFalse(r["ok"], r)
        self.assertIn("项目不存在", r["error"])

    def test_non_owner_global_editor_cannot_invite_to_project(self) -> None:
        """项目 owner 之外的全局 editor 不能发剧码（按剧授权的边界）。

        lucky 全局 editor 是项目外的人 → 拒绝；
        全局 editor 同时是该剧 owner → 放行（他只能给自己名下的剧发码）。
        """
        lucky = accounts.create_member(
            OWNER_TOKEN, "lucky_e", "幸运E", "{{SECRET_lucky_pass}}", "editor"
        )
        self.assertTrue(lucky["ok"], lucky)
        lucky_token = accounts.login(
            "lucky_e", "{{SECRET_lucky_pass}}", None, "10.0.0.2"
        )["session"]["token"]
        denied = accounts.create_invite(
            lucky_token, role="viewer", project_ids="proj_tuihun"
        )
        self.assertFalse(denied["ok"], denied)
        self.assertIn("只有项目创建者", denied["error"])

        # 把 lucky 提成该剧的项目 owner（模拟老板把剧分给他），
        # 然后他应当能给自己这部剧发码，但仍然不能给别的剧发。
        promoted = project_org.add_member(
            "proj_tuihun", lucky["user"]["id"], "editor",
            actor_id="u_boss", actor_role="owner",
        )
        # 数据层没有「把成员升 owner」的口子（owner 由 owner_id 认定），
        # 这里直接改存储模拟老板转所有权，语义等价于定稿 9.3 的场景。
        store = project_org.load_store()
        store["projects"]["proj_tuihun"]["owner"] = lucky["user"]["id"]
        project_org._persist(store)
        allowed = accounts.create_invite(
            lucky_token, role="viewer", project_ids="proj_tuihun"
        )
        self.assertTrue(allowed["ok"], allowed)
        still_denied = accounts.create_invite(
            lucky_token, role="viewer", project_ids="proj_dongwu"
        )
        self.assertFalse(still_denied["ok"], still_denied)

    def test_project_invite_stores_project_ids(self) -> None:
        r = accounts.create_invite(OWNER_TOKEN, role="editor",
                                   project_ids=["proj_tuihun", "proj_dongwu"])
        self.assertTrue(r["ok"], r)
        store = accounts._load_store()
        invite = next(i for i in store["invites"] if i["code"] == r["invite"]["code"])
        self.assertEqual(invite["project_ids"], ["proj_tuihun", "proj_dongwu"])
        pub = accounts._public_invite(invite)
        self.assertTrue(pub["project_invite"])
        self.assertEqual(pub["project_ids"], ["proj_tuihun", "proj_dongwu"])

    def test_join_adds_member_to_projects(self) -> None:
        r = accounts.create_invite(OWNER_TOKEN, role="editor", project_ids=["proj_tuihun"])
        self.assertTrue(r["ok"], r)
        join = accounts.join_with_invite(
            r["invite"]["code"], "editor_a", "剪辑师A", "editor-pass-123", None
        )
        self.assertTrue(join["ok"], join)
        uid = join["user"]["id"]
        self.assertEqual(
            project_org.role_in_project(uid, "proj_tuihun", global_role=join["user"]["role"]),
            "editor",
        )
        # 另一部剧是 team 可见：全局 editor 天然可编辑（设计语义），
        # 但「被显式加进成员表」只发生在被邀请的那部剧——
        # 成员表才是"谁被点名拉进这部戏"的真相。
        dongwu_members = [
            m.get("user_id")
            for m in project_org.project_members("proj_dongwu")
        ]
        self.assertNotIn(uid, dongwu_members, "没被邀请却被写进了成员表")
        tuihun_members = [
            m.get("user_id")
            for m in project_org.project_members("proj_tuihun")
        ]
        self.assertIn(uid, tuihun_members)
        self.assertIn(
            "proj_tuihun",
            [item.get("project_id") for item in join["project_membership"]["added"]]
            if join["project_membership"]["added"]
            and isinstance(join["project_membership"]["added"][0], dict)
            else join["project_membership"]["added"],
        )

    def test_join_failure_does_not_block_login(self) -> None:
        r = accounts.create_invite(OWNER_TOKEN, role="viewer", project_ids=["proj_dongwu"])
        self.assertTrue(r["ok"], r)
        # 运行时成员关系以 project_org 为准（定稿裁决）：
        # projects.json 只是显示层。所以「删掉剧卡」不影响成员落地，
        # 真正能制造失败的是把权限记录里的项目记录删掉——
        # join 的兜底路径必须把失败记进 project_membership 而不是吞掉。
        saved_record = project_org.describe("proj_dongwu")
        # 这里要故意把权限记录从 2 条删到 1 条。项目记录塌方熔断（guard_shrink）
        # 会把 2->1 拦下来——这正是它的职责，所以这里显式开一次紧急放行，
        # 退出时还原，别让这个开关漏到其它用例。
        old_escape = os.environ.get("WORKFLOW_ALLOW_STORE_SHRINK")
        os.environ["WORKFLOW_ALLOW_STORE_SHRINK"] = "1"
        try:
            store = project_org.load_store()
            store["projects"].pop("proj_dongwu", None)
            project_org._persist(store)
            join = accounts.join_with_invite(
                r["invite"]["code"], "viewer_a", "审片员A", "viewer-pass-123", None
            )
            self.assertTrue(join["ok"], join)
            self.assertTrue(
                join["project_membership"]["failed"], "失败应被记录而不是吞掉"
            )
        finally:
            store = project_org.load_store()
            if "proj_dongwu" not in store["projects"]:
                store["projects"]["proj_dongwu"] = saved_record
                project_org._persist(store)
            if old_escape is None:
                os.environ.pop("WORKFLOW_ALLOW_STORE_SHRINK", None)
            else:
                os.environ["WORKFLOW_ALLOW_STORE_SHRINK"] = old_escape

    def test_workspace_invite_unchanged(self) -> None:
        r = accounts.create_invite(OWNER_TOKEN, role="editor")
        self.assertTrue(r["ok"], r)
        store = accounts._load_store()
        invite = next(i for i in store["invites"] if i["code"] == r["invite"]["code"])
        self.assertEqual(invite["project_ids"], [])
        join = accounts.join_with_invite(
            r["invite"]["code"], "editor_b", "剪辑师B", "editor-pass-456", None
        )
        self.assertTrue(join["ok"], join)
        self.assertEqual(join["project_membership"]["added"], [])
        self.assertEqual(join["user"]["role"], "editor")


if __name__ == "__main__":
    unittest.main(verbosity=2)
