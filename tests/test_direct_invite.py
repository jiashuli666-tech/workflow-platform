#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""点名邀请（点头像邀请）：账号存储 + 定向 SSE + 接受后写入项目权限。

为什么要有这个文件
------------------
老板要「点头像就能邀请，对方弹提醒」。它和「发邀请码」是两条路：
码是谁拿到谁能用；点名邀请是点名到人，**对方不在线也不能丢**，所以必须落盘
（`store.direct_invites`），登录/刷新时从 `/api/team/summary` 的
`pending_invites` 补弹。SSE 定向只负责「正好在线时更快」。

覆盖的断言（都会真的走一遍，不看字符串）：
1. 定向推送只到被邀请人的队列，别的订阅者收不到
2. 不带 target 的广播语义没被改坏（老调用方不受影响）
3. 对方不在线时邀请落盘，`pending_direct_invites` 能取回
4. 接受邀请后项目权限表真的多了一条，且角色正确
5. 拒绝后状态是 declined，权限表不写入
6. 权限边界：不是该剧创建者的全局 editor 不能点名邀请
7. 重复邀请不重复落盘（返回 duplicate）
8. 撤回后状态 cancelled，之后再接受被拒

沙盒
----
从 setUpModule 第一行起就把三个存储的**模块级变量**重定向到临时目录，
并当场断言路径都在临时目录下——单跑本文件也不会写到生产数据。
"""
from __future__ import annotations

import queue
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = REPO_ROOT / "workflow_console"

if str(CONSOLE) not in sys.path:
    sys.path.insert(0, str(CONSOLE))

import accounts  # noqa: E402
import direct_invites  # noqa: E402
import project_org  # noqa: E402
import projects as projects_module  # noqa: E402

_BASE: Path | None = None
_ORIG = None
OWNER_TOKEN = ""
LUCKY_TOKEN = ""


def setUpModule() -> None:
    global _BASE, _ORIG, OWNER_TOKEN, LUCKY_TOKEN
    _BASE = Path(tempfile.mkdtemp(prefix="wb_direct_invite_"))
    _ORIG = (
        accounts.ACCOUNTS_FILE,
        accounts.SESSIONS_FILE,
        projects_module.PROJECTS_FILE,
        project_org.PROJECT_MEMBERS_FILE,
    )
    accounts.ACCOUNTS_FILE = _BASE / "accounts.json"
    accounts.SESSIONS_FILE = _BASE / "sessions.json"
    projects_module.PROJECTS_FILE = _BASE / "projects.json"
    project_org.PROJECT_MEMBERS_FILE = _BASE / "project_members.json"
    for path in (
        accounts.ACCOUNTS_FILE,
        accounts.SESSIONS_FILE,
        projects_module.PROJECTS_FILE,
        project_org.PROJECT_MEMBERS_FILE,
    ):
        assert _BASE == path.parent, f"沙盒没生效，路径跑到生产了：{path}"
    _seed()


def tearDownModule() -> None:
    (
        accounts.ACCOUNTS_FILE,
        accounts.SESSIONS_FILE,
        projects_module.PROJECTS_FILE,
        project_org.PROJECT_MEMBERS_FILE,
    ) = _ORIG


def _seed() -> None:
    global OWNER_TOKEN, LUCKY_TOKEN
    salt = "cd" * 16
    accounts._save_store(
        {
            "version": 1,
            "owner_id": "u_boss",
            "users": [
                {
                    "id": "u_boss",
                    "username": "boss",
                    "display_name": "点点",
                    "executor_name": "点点",
                    "role": "owner",
                    "role_label": "所有者",
                    "team_name": "T",
                    "avatar_color": "#111111",
                    "password_hash": accounts._hash_password(
                        "boss-pass-123", salt, 1000
                    ),
                    "password_salt": salt,
                    "password_iterations": 1000,
                    "title": "",
                    "email": "",
                    "phone": "",
                    "created_at": "2026-01-01T00:00:00+08:00",
                },
                {
                    "id": "u_lucky",
                    "username": "lucky",
                    "display_name": "lucky",
                    "executor_name": "lucky",
                    "role": "editor",
                    "role_label": "编辑",
                    "team_name": "T",
                    "avatar_color": "#222222",
                    "password_hash": accounts._hash_password(
                        "{{SECRET_lucky_pass}}", salt, 1000
                    ),
                    "password_salt": salt,
                    "password_iterations": 1000,
                    "title": "",
                    "email": "",
                    "phone": "",
                    "created_at": "2026-01-01T00:00:00+08:00",
                },
                {
                    "id": "u_ding1",
                    "username": "ding1",
                    "display_name": "ding1",
                    "executor_name": "ding1",
                    "role": "editor",
                    "role_label": "编辑",
                    "team_name": "T",
                    "avatar_color": "#333333",
                    "password_hash": accounts._hash_password(
                        "{{SECRET_ding1_pass}}", salt, 1000
                    ),
                    "password_salt": salt,
                    "password_iterations": 1000,
                    "title": "",
                    "email": "",
                    "phone": "",
                    "created_at": "2026-01-01T00:00:00+08:00",
                },
            ],
            "invites": [],
        }
    )
    projects_module.save_projects(
        [
            {
                "id": "proj_a",
                "name": "剧A",
                "short": "剧A",
                "style": "3D风 9:16",
                "episodes": 10,
                "status": "进行中",
                "stage": "",
                "summary": "",
                "blockers": [],
                "paths": {},
                "owner_id": "u_boss",
                "visibility": "team",
            },
            {
                "id": "proj_b",
                "name": "剧B",
                "short": "剧B",
                "style": "3D风 9:16",
                "episodes": 10,
                "status": "进行中",
                "stage": "",
                "summary": "",
                "blockers": [],
                "paths": {},
                "owner_id": "u_lucky",
                "visibility": "team",
            },
        ]
    )
    project_org.sync_from_project("proj_a", owner_id="u_boss", visibility="team")
    project_org.sync_from_project("proj_b", owner_id="u_lucky", visibility="team")
    OWNER_TOKEN = accounts.login("boss", "boss-pass-123", None, "10.0.0.1")[
        "session"
    ]["token"]
    LUCKY_TOKEN = accounts.login("lucky", "{{SECRET_lucky_pass}}", None, "10.0.0.2")[
        "session"
    ]["token"]


def _drain(subscriber: queue.Queue) -> list[dict]:
    items: list[dict] = []
    while True:
        try:
            items.append(subscriber.get_nowait())
        except queue.Empty:
            break
    return items


def _explicit_member(project_id: str, user_id: str) -> bool:
    """只看权限表里的显式成员记录。

    不能用 role_in_project 判：团队成员对 visibility=team 的剧一律有隐式
    editor 权限，那不是「被拉进了成员名单」。这个区别正是今天几起误判的来源。
    """
    return any(
        str(m.get("user_id") or "") == user_id
        for m in project_org.project_members(project_id)
    )


class DirectInviteTest(unittest.TestCase):

    def setUp(self) -> None:
        # 每例清空邀请，避免互相污染
        store = accounts._load_store()
        store["direct_invites"] = []
        accounts._save_store(store)
        for pid in ("proj_a", "proj_b"):
            try:
                project_org.remove_member(
                    pid, "u_lucky", actor_id="u_boss", actor_role="owner"
                )
            except Exception:
                pass

    def test_targeted_publish_only_reaches_target(self) -> None:
        lucky_q = accounts.subscribe_events("u_lucky")
        boss_q = accounts.subscribe_events("u_boss")
        anon_q = accounts.subscribe_events()
        try:
            r = accounts.create_direct_invite(OWNER_TOKEN, "proj_a", "u_lucky", "viewer")
            self.assertTrue(r["ok"], r)
            lucky_events = _drain(lucky_q)
            self.assertTrue(
                any(e["type"] == "invite" for e in lucky_events),
                "被邀请人没收到定向邀请",
            )
            self.assertFalse(
                any(e["type"] == "invite" for e in _drain(boss_q)),
                "邀请不该推给邀请人自己",
            )
            self.assertFalse(
                any(e["type"] == "invite" for e in _drain(anon_q)),
                "定向事件不该广播给匿名订阅者",
            )
        finally:
            accounts.unsubscribe_events(lucky_q)
            accounts.unsubscribe_events(boss_q)
            accounts.unsubscribe_events(anon_q)

    def test_plain_broadcast_still_reaches_everyone(self) -> None:
        """不带 target 的老语义不能被改坏，否则 activity/presence 全哑。"""
        a = accounts.subscribe_events("u_lucky")
        b = accounts.subscribe_events()
        try:
            accounts._publish("ping_test", {"x": 1})
            self.assertTrue(any(e["type"] == "ping_test" for e in _drain(a)))
            self.assertTrue(any(e["type"] == "ping_test" for e in _drain(b)))
        finally:
            accounts.unsubscribe_events(a)
            accounts.unsubscribe_events(b)

    def test_offline_user_gets_pending_invite_later(self) -> None:
        r = accounts.create_direct_invite(OWNER_TOKEN, "proj_a", "u_lucky", "viewer")
        self.assertTrue(r["ok"], r)
        pending = accounts.pending_direct_invites("u_lucky")
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["project_title"], "剧A")
        self.assertEqual(pending[0]["from_name"], "点点")
        self.assertEqual(accounts.pending_direct_invites("u_boss"), [])

    def test_project_pending_query_for_avatar_wall(self) -> None:
        """头像墙要的「这部剧里等谁回复」，刷新后也不能丢。"""
        r = accounts.create_direct_invite(OWNER_TOKEN, "proj_a", "u_lucky", "viewer")
        self.assertTrue(r["ok"], r)
        rows = direct_invites.project_pending_invites("proj_a")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["user_id"], "u_lucky")
        self.assertEqual(rows[0]["invite_id"], r["invite"]["invite_id"])
        self.assertEqual(direct_invites.project_pending_invites("proj_b"), [])
        self.assertEqual(direct_invites.project_pending_invites(""), [])
        # 回复后不再出现在待回复列表里
        accounts.answer_direct_invite(LUCKY_TOKEN, r["invite"]["invite_id"], True)
        self.assertEqual(direct_invites.project_pending_invites("proj_a"), [])

    def test_accept_writes_membership(self) -> None:
        r = accounts.create_direct_invite(OWNER_TOKEN, "proj_a", "u_lucky", "viewer")
        invite_id = r["invite"]["invite_id"]
        answered = accounts.answer_direct_invite(LUCKY_TOKEN, invite_id, True)
        self.assertTrue(answered["ok"], answered)
        self.assertEqual(answered["invite"]["status"], "accepted")
        self.assertEqual(answered["added"], ["proj_a"])
        self.assertTrue(_explicit_member("proj_a", "u_lucky"))
        self.assertEqual(accounts.pending_direct_invites("u_lucky"), [])

    def test_decline_writes_nothing(self) -> None:
        r = accounts.create_direct_invite(OWNER_TOKEN, "proj_a", "u_lucky", "editor")
        answered = accounts.answer_direct_invite(
            LUCKY_TOKEN, r["invite"]["invite_id"], False
        )
        self.assertTrue(answered["ok"], answered)
        self.assertEqual(answered["invite"]["status"], "declined")
        self.assertFalse(_explicit_member("proj_a", "u_lucky"))

    def test_only_project_owner_can_invite(self) -> None:
        # lucky 是全局 editor，不是剧A 的创建者
        denied = accounts.create_direct_invite(LUCKY_TOKEN, "proj_a", "u_ding1", "viewer")
        self.assertFalse(denied["ok"], denied)
        self.assertEqual(denied["status"], 403)
        # 换到他自己的剧B 就可以（项目创建者只管自己那部剧）
        allowed = accounts.create_direct_invite(LUCKY_TOKEN, "proj_b", "u_ding1", "viewer")
        self.assertTrue(allowed["ok"], allowed)
        # 不能邀请自己
        itself = accounts.create_direct_invite(OWNER_TOKEN, "proj_a", "u_boss", "viewer")
        self.assertFalse(itself["ok"])
        self.assertEqual(itself["status"], 400)

    def test_duplicate_invite_does_not_duplicate_record(self) -> None:
        first = accounts.create_direct_invite(OWNER_TOKEN, "proj_a", "u_lucky", "viewer")
        second = accounts.create_direct_invite(OWNER_TOKEN, "proj_a", "u_lucky", "editor")
        self.assertTrue(second["ok"], second)
        self.assertTrue(second.get("duplicate"))
        self.assertEqual(first["invite"]["invite_id"], second["invite"]["invite_id"])
        self.assertEqual(len(accounts.pending_direct_invites("u_lucky")), 1)

    def test_cancel_blocks_later_accept(self) -> None:
        r = accounts.create_direct_invite(OWNER_TOKEN, "proj_a", "u_lucky", "viewer")
        invite_id = r["invite"]["invite_id"]
        cancelled = accounts.cancel_direct_invite(OWNER_TOKEN, invite_id)
        self.assertTrue(cancelled["ok"], cancelled)
        late = accounts.answer_direct_invite(LUCKY_TOKEN, invite_id, True)
        self.assertFalse(late["ok"])
        self.assertEqual(late["status"], 409)
        self.assertFalse(_explicit_member("proj_a", "u_lucky"))

    def test_invite_from_user_without_rights_is_rejected(self) -> None:
        """邀请人后来被删号/降权，接受时必须拒绝——不能拿创建时的角色快照当授权。"""
        import time as _time

        store = accounts._load_store()
        store["direct_invites"].append(
            {
                "invite_id": "dinv_ghost",
                "project_id": "proj_a",
                "project_title": "剧A",
                "target_user_id": "u_lucky",
                "target_name": "lucky",
                "role": "viewer",
                "status": "pending",
                "created_by": "u_ghost",
                "created_by_name": "已删号的人",
                "created_by_role": "owner",
                "created_at": "2026-01-01T00:00:00+08:00",
                "expires_at": "2027-01-01T00:00:00+08:00",
                "expires_ts": _time.time() + 3600,
            }
        )
        accounts._save_store(store)
        r = accounts.answer_direct_invite(LUCKY_TOKEN, "dinv_ghost", True)
        self.assertFalse(r["ok"], r)
        self.assertEqual(r["status"], 409)
        self.assertFalse(_explicit_member("proj_a", "u_lucky"))


if __name__ == "__main__":
    unittest.main()
