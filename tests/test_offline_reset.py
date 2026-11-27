#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""离线重置所有者密码：忘记密码时的唯一出路，必须可靠。

背景
----
`login()` 需要密码，`change_password()` 需要登录态，`team_cli` 的每个命令
都先走 `login()`。所以密码一旦忘记，在加这个功能之前**没有任何可操作的
找回路径** —— 对开源出去的产品来说，用户会永久锁死。

`accounts.offline_reset_owner_password()` 不连 HTTP、不需要登录态，
直接读写 accounts.json；`team_cli.py reset-password` 是它的命令行入口。

这里锁死三件事，任何一条坏了都会让「救急」变成「添乱」：

1. 重置后旧密码必须失效、新密码必须能用
2. 该账号的旧会话必须失效（否则改了密码，已登录的窗口还在用）
3. 前置校验必须真的拦住：不确认、密码太短、两次不一致，都不能改盘
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = REPO_ROOT / "workflow_console"

if str(CONSOLE) not in sys.path:
    sys.path.insert(0, str(CONSOLE))

import accounts  # noqa: E402

NEW_PASSWORD = "brand-new-password-1"
OLD_PASSWORD = "old-password-1"


def _write_store(console: Path, with_password: bool = True) -> None:
    """把夹具写到 console/data/accounts.json。

    **必须直接写这个路径，不能调 accounts._save_store()。**
    那个函数写的是全局 ACCOUNTS_FILE，也就是生产路径。

    2026-11-27 上午真出过事故：ServiceRunningGuardTest / ResetCommandLineTest
    没有重定向 ACCOUNTS_FILE 就调了 _write_store，于是每跑一次测试就把老板的
    真实账号（3 个账号 + 2 个邀请码）覆盖成这个夹具。而且测试还是全绿——
    断言读的是 sandbox 里 copytree 复制来的副本，被改的是生产文件，看不出异常。
    """
    target = console / "data" / "accounts.json"
    if REPO_ROOT.resolve() in target.resolve().parents:
        raise RuntimeError(f"拒绝把测试夹具写进仓库目录：{target}")
    salt = "a" * 32
    pw_hash = (
        accounts._hash_password(OLD_PASSWORD, salt, 1000) if with_password else ""
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({
        "version": 1,
        "owner_id": "u_own",
        "users": [{
            "id": "u_own", "username": "boss", "display_name": "boss",
            "executor_name": "boss", "role": "owner", "role_label": "owner",
            "team_name": "T", "avatar_color": "#111",
            "password_hash": pw_hash,
            "password_salt": salt if with_password else "",
            "password_iterations": 1000,
            "title": "", "email": "", "phone": "",
            "created_at": "2026-01-01T00:00:00+08:00",
        }],
        "invites": [],
    }, ensure_ascii=False, indent=2), encoding="utf-8")


def _write_sessions(console: Path) -> None:
    import time
    now = time.time()
    (console / "data" / "sessions.json").write_text(json.dumps({
        "version": 1,
        "sessions": {
            "tok-owner-1": {"user_id": "u_own", "expires_ts": now + 86400},
            "tok-other": {"user_id": "u_other", "expires_ts": now + 86400},
        },
    }, ensure_ascii=False), encoding="utf-8")


class OfflineResetTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.console = Path(self._tmp.name) / "workflow_console"
        self.console.mkdir(parents=True)
        self._saved = (accounts.ACCOUNTS_FILE, accounts.SESSIONS_FILE)
        accounts.ACCOUNTS_FILE = self.console / "data" / "accounts.json"
        accounts.SESSIONS_FILE = self.console / "data" / "sessions.json"
        accounts._SESSIONS.clear()
        _write_store(self.console)
        _write_sessions(self.console)

    def tearDown(self) -> None:
        accounts.ACCOUNTS_FILE, accounts.SESSIONS_FILE = self._saved
        accounts._SESSIONS.clear()
        self._tmp.cleanup()

    def _hash(self) -> str:
        store = json.loads(accounts.ACCOUNTS_FILE.read_text(encoding="utf-8"))
        return store["users"][0]["password_hash"]

    def test_reset_changes_password(self) -> None:
        before = self._hash()
        result = accounts.offline_reset_owner_password(NEW_PASSWORD)
        self.assertTrue(result["ok"], result)
        self.assertNotEqual(self._hash(), before)

    def test_new_password_works_and_old_one_does_not(self) -> None:
        accounts.offline_reset_owner_password(NEW_PASSWORD)
        self.assertTrue(
            accounts.login("boss", NEW_PASSWORD, None, "10.0.0.5")["ok"]
        )
        self.assertFalse(
            accounts.login("boss", OLD_PASSWORD, None, "10.0.0.6")["ok"],
            "旧密码重置后仍然可用，等于没改",
        )

    def test_sessions_of_that_account_are_dropped(self) -> None:
        result = accounts.offline_reset_owner_password(NEW_PASSWORD)
        self.assertTrue(result["ok"], result)
        sessions = json.loads(
            accounts.SESSIONS_FILE.read_text(encoding="utf-8")
        )["sessions"]
        self.assertNotIn("tok-owner-1", sessions, "改密码后旧会话必须失效")
        self.assertIn("tok-other", sessions, "不该误删其他账号的会话")

    def test_short_password_rejected(self) -> None:
        before = self._hash()
        result = accounts.offline_reset_owner_password("1234567")
        self.assertFalse(result["ok"])
        self.assertEqual(self._hash(), before, "被拒时不能改动文件")

    def test_empty_password_rejected(self) -> None:
        before = self._hash()
        result = accounts.offline_reset_owner_password("")
        self.assertFalse(result["ok"])
        self.assertEqual(self._hash(), before)

    def test_reports_restart_required(self) -> None:
        """服务进程内存里可能还持有旧会话，必须提示重启。"""
        result = accounts.offline_reset_owner_password(NEW_PASSWORD)
        self.assertTrue(result.get("restart_required"))


class ResetCommandLineTest(unittest.TestCase):
    """真正跑一次 `team_cli.py reset-password`，验命令行入口没坏。"""

    @staticmethod
    def _free_port() -> int:
        import socket
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    def _run(self, root: Path, stdin_text: str) -> subprocess.CompletedProcess:
        """在「服务未运行」的前提下跑：指向一个刚释放的空闲端口。

        reset-password 会检测端口是否在监听，生产 8898 常年开着，
        不指定端口就会被正确地拒绝（那是新加的硬拒绝行为）。
        """
        import os
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["WORKFLOW_PORT"] = str(self._free_port())
        return subprocess.run(
            [sys.executable, "team_cli.py", "reset-password"],
            cwd=str(root / "workflow_console"), env=env,
            input=stdin_text, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=120,
        )

    def _sandbox(self) -> Path:
        import shutil
        tmp = Path(tempfile.mkdtemp(prefix="wb_cli_"))
        root = tmp / "repo"
        root.mkdir(parents=True)
        shutil.copytree(
            CONSOLE, root / "workflow_console",
            ignore=shutil.ignore_patterns("__pycache__", "*.zip", "*.exe"),
        )
        return root

    def test_declining_confirmation_changes_nothing(self) -> None:
        root = self._sandbox()
        console = root / "workflow_console"
        _write_store(console)
        before = (console / "data" / "accounts.json").read_text(encoding="utf-8")
        proc = self._run(root, "no\n")
        after = (console / "data" / "accounts.json").read_text(encoding="utf-8")
        self.assertEqual(before, after, "没输入 yes 却也改了文件")
        self.assertNotEqual(proc.returncode, 0)

    def test_mismatched_passwords_change_nothing(self) -> None:
        root = self._sandbox()
        console = root / "workflow_console"
        _write_store(console)
        before = (console / "data" / "accounts.json").read_text(encoding="utf-8")
        proc = self._run(root, "yes\nfirst-password\nsecond-password\n")
        after = (console / "data" / "accounts.json").read_text(encoding="utf-8")
        self.assertEqual(before, after)
        self.assertNotEqual(proc.returncode, 0)

    def test_successful_reset_via_command_line(self) -> None:
        root = self._sandbox()
        console = root / "workflow_console"
        _write_store(console)
        before = json.loads(
            (console / "data" / "accounts.json").read_text(encoding="utf-8")
        )["users"][0]["password_hash"]
        proc = self._run(root, f"yes\n{NEW_PASSWORD}\n{NEW_PASSWORD}\n")
        after = json.loads(
            (console / "data" / "accounts.json").read_text(encoding="utf-8")
        )["users"][0]["password_hash"]
        self.assertEqual(proc.returncode, 0, proc.stdout[-800:] + proc.stderr[-800:])
        self.assertNotEqual(before, after)


class ServiceRunningGuardTest(unittest.TestCase):
    """服务在监听时必须直接拒绝，且不能改任何文件。

    背景：运行中的服务把会话缓存内存里。重置时我们删掉盘上的会话，
    但服务下一次保存会把它们写回磁盘 —— 旧登录态复活，重启也救不回来。
    实测复现过，所以「先做再提醒重启」是错的，必须前置拒绝。
    """

    @staticmethod
    def _free_port() -> int:
        import socket
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    def _run_with_port_busy(self, root: Path, stdin_text: str):
        """占住端口，模拟服务正在运行。"""
        import os
        import socket
        sock = socket.socket()
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", 0))
            sock.listen(1)
            port = sock.getsockname()[1]
            env = dict(os.environ)
            env["PYTHONIOENCODING"] = "utf-8"
            env["WORKFLOW_PORT"] = str(port)
            return subprocess.run(
                [sys.executable, "team_cli.py", "reset-password"],
                cwd=str(root / "workflow_console"), env=env,
                input=stdin_text, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=120,
            )
        finally:
            sock.close()

    def _sandbox(self) -> Path:
        import shutil
        tmp = Path(tempfile.mkdtemp(prefix="wb_guard_"))
        root = tmp / "repo"
        root.mkdir(parents=True)
        shutil.copytree(
            CONSOLE, root / "workflow_console",
            ignore=shutil.ignore_patterns("__pycache__", "*.zip", "*.exe"),
        )
        return root

    def test_refuses_when_port_busy(self) -> None:
        root = self._sandbox()
        console = root / "workflow_console"
        _write_store(console)
        proc = self._run_with_port_busy(root, f"yes\n{NEW_PASSWORD}\n{NEW_PASSWORD}\n")
        self.assertNotEqual(
            proc.returncode, 0,
            "服务在跑时命令居然成功了，旧会话会被写回磁盘",
        )
        combined = proc.stdout + proc.stderr
        self.assertIn("服务正在运行", combined, "没有给出拒绝原因")

    def test_file_untouched_when_port_busy(self) -> None:
        """关键：拒绝必须发生在改动之前，不能改了再退出。"""
        root = self._sandbox()
        console = root / "workflow_console"
        _write_store(console)
        before = (console / "data" / "accounts.json").read_bytes()
        self._run_with_port_busy(root, f"yes\n{NEW_PASSWORD}\n{NEW_PASSWORD}\n")
        after = (console / "data" / "accounts.json").read_bytes()
        self.assertEqual(before, after, "被拒绝时仍改动了 accounts.json")

    def test_succeeds_when_port_free(self) -> None:
        root = self._sandbox()
        console = root / "workflow_console"
        _write_store(console)
        import os
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        # 指向一个几乎不可能被占用的端口
        env["WORKFLOW_PORT"] = str(self._free_port())
        proc = subprocess.run(
            [sys.executable, "team_cli.py", "reset-password"],
            cwd=str(console), env=env,
            input=f"yes\n{NEW_PASSWORD}\n{NEW_PASSWORD}\n",
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=120,
        )
        self.assertEqual(
            proc.returncode, 0,
            proc.stdout[-600:] + proc.stderr[-600:],
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
