#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""project_org 的跨进程写锁测试。

守住的语义（改任何一条都意味着权限数据可能被整份覆盖）：

1. 锁文件跟着 PROJECT_MEMBERS_FILE 走——测试重定向到临时目录后，锁也在临时目录，
   不会去碰生产 data/ 下的锁。
2. 另一进程正在写时，本进程必须**等**，不能直接改完覆盖掉它——这是今天三次
   「数据被覆盖」的共同形状（两个写入方各自 read-modify-write，后写的赢）。
3. filelock 缺失时降级为进程内串行，不抛异常（打包环境没有这个库也不能让权限模块崩）。

运行：py -3.12 -m unittest tests.test_project_org_lock -v
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = REPO_ROOT / "workflow_console"
if str(CONSOLE) not in sys.path:
    sys.path.insert(0, str(CONSOLE))

import project_org  # noqa: E402

OWNER = "usr_owner"
LATE = "usr_late"

CHILD_CODE = r"""
import json
import sys

sys.path.insert(0, sys.argv[1])

import project_org

project_org.PROJECT_MEMBERS_FILE = sys.argv[2]
result = project_org.add_member(
    project_id="proj_lock",
    user_id="usr_late",
    role="editor",
    actor_id="usr_owner",
    actor_role="owner",
)
print(json.dumps(result, ensure_ascii=False))
"""


class ProjectOrgLockTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = Path(tempfile.mkdtemp(prefix="wf_project_org_lock_"))
        self._old_path = project_org.PROJECT_MEMBERS_FILE
        project_org.PROJECT_MEMBERS_FILE = self._tmp / "data" / "project_members.json"
        project_org.sync_from_project("proj_lock", owner_id=OWNER, visibility="private")

    def tearDown(self) -> None:
        project_org.PROJECT_MEMBERS_FILE = self._old_path
        import shutil

        shutil.rmtree(self._tmp, ignore_errors=True)

    def test_lock_file_follows_redirect(self) -> None:
        lock = project_org._file_lock()
        self.assertIsNotNone(lock, "filelock 未安装，跨进程锁退化为空")
        lock_path = Path(str(lock.lock_file))
        self.assertEqual(lock_path.parent, Path(project_org.PROJECT_MEMBERS_FILE).parent)
        self.assertTrue(lock_path.name.endswith(".lock"))

    def test_other_process_must_wait(self) -> None:
        """本进程持锁期间，子进程的写入必须等，不能在锁没释放时改盘。"""
        lock = project_org._file_lock()
        self.assertIsNotNone(lock)
        lock.acquire()
        holder = threading.Timer(0.8, lock.release)
        holder.start()
        started = time.time()
        try:
            child = subprocess.run(
                [sys.executable, "-c", CHILD_CODE, str(CONSOLE), str(project_org.PROJECT_MEMBERS_FILE)],
                capture_output=True,
                text=True,
                timeout=30,
            )
        finally:
            holder.cancel()
            if lock.is_locked:
                lock.release()
        elapsed = time.time() - started
        self.assertEqual(child.returncode, 0, child.stderr)
        self.assertGreaterEqual(elapsed, 0.6, "子进程没等锁就写完了，跨进程锁没生效")
        record = project_org.describe("proj_lock")
        members = [m["user_id"] for m in record.get("members") or []]
        self.assertIn(LATE, members, "等锁之后写入的成员应落盘")

    def test_missing_filelock_degrades(self) -> None:
        """filelock 不可用时不得抛异常，写入仍可完成（进程内串行兜底）。"""
        original = project_org._file_lock
        project_org._file_lock = lambda: None
        try:
            project_org.add_member(
                "proj_lock", "usr_degraded", "viewer", actor_id=OWNER, actor_role="owner"
            )
        finally:
            project_org._file_lock = original
        self.assertIn(
            "usr_degraded",
            [m["user_id"] for m in project_org.describe("proj_lock").get("members") or []],
        )

    def test_json_snapshot_roundtrip(self) -> None:
        """锁不该改变落盘格式：写完仍能当标准 JSON 读回。"""
        project_org.add_member("proj_lock", "usr_x", "editor", actor_id=OWNER, actor_role="owner")
        payload = json.loads(Path(project_org.PROJECT_MEMBERS_FILE).read_text(encoding="utf-8"))
        self.assertEqual(payload.get("version"), project_org.VERSION)
        self.assertIn("proj_lock", payload.get("projects") or {})


if __name__ == "__main__":
    unittest.main()
