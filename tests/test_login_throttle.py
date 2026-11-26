#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""登录防爆破测试：连续失败要挡住，正常登录不能误伤，本机不能锁死。

背景
----
`accounts.login()` 原本只有 PBKDF2 260k 迭代拖慢单次计算，没有任何
失败计数 / 退避 / 锁定。局域网里任何人都能持续猜密码，慢一点而已。

改动
----
1. 按「账号 + 来源 IP」记录失败次数，5 分钟内累计 10 次即锁定 5 分钟
2. 锁定期间直接拒绝，不再做密码哈希（顺带省掉被当 CPU 放大器的可能）
3. 本机回环（127.0.0.1 / ::1 / localhost）豁免，避免把老板自己锁死
4. 登录成功清空该来源的失败计数

每个场景用独立临时数据目录 + 独立子进程，互不影响。

运行：

    py -3.12 -m unittest tests.test_login_throttle -v
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = REPO_ROOT / "workflow_console"

PROBE = r"""
import json, os, pathlib, time
import config, accounts

tmp = pathlib.Path(os.environ["WB_TEST_DATA_DIR"])
tmp.mkdir(parents=True, exist_ok=True)
accounts.ACCOUNTS_FILE = tmp / "accounts.json"
accounts.SESSIONS_FILE = tmp / "sessions.json"
scenario = os.environ["WB_SCENARIO"]

SALT = "00"
GOOD = "correct-horse-1"

def user(uid, name, role="editor"):
    return {
        "id": uid, "username": name, "display_name": name,
        "executor_name": name, "role": role, "role_label": role,
        "team_name": "T", "avatar_color": "#111",
        "password_hash": accounts._hash_password(GOOD, SALT, 1),
        "password_salt": SALT, "password_iterations": 1,
        "title": "", "email": "", "phone": "",
        "created_at": "", "updated_at": "", "last_login_at": "",
    }

store = {
    "version": 1,
    "owner_id": "u_own",
    "users": [user("u_own", "boss", "owner"), user("u_ed", "alice"), user("u_other", "bob")],
    "invites": [],
}
accounts._save_store(store)

def brief(r):
    return {
        "ok": r.get("ok"),
        "locked": r.get("locked"),
        "retry_after": r.get("retry_after"),
        "error": r.get("error"),
    }

out = {}

if scenario == "lockout_blocks_valid_password":
    fails = [brief(accounts.login("alice", "wrong", None, "192.168.1.50"))
             for _ in range(accounts.LOGIN_MAX_FAILURES)]
    valid = brief(accounts.login("alice", GOOD, None, "192.168.1.50"))
    out = {"last_fail": fails[-1], "valid": valid, "max": accounts.LOGIN_MAX_FAILURES}

elif scenario == "success_after_few_failures":
    fails = [brief(accounts.login("alice", "wrong", None, "192.168.1.50"))
             for _ in range(3)]
    valid = brief(accounts.login("alice", GOOD, None, "192.168.1.50"))
    out = {"fails": fails, "valid": valid}

elif scenario == "loopback_is_exempt":
    fails = [brief(accounts.login("alice", "wrong", None, "127.0.0.1"))
             for _ in range(accounts.LOGIN_MAX_FAILURES * 2)]
    valid = brief(accounts.login("alice", GOOD, None, "127.0.0.1"))
    valid6 = brief(accounts.login("alice", GOOD, None, "::1"))
    out = {
        "last_fail": fails[-1],
        "valid": valid,
        "valid_ipv6": valid6,
        "bind_is_loopback": accounts.BIND_IS_LOOPBACK,
    }

elif scenario == "lock_is_per_account":
    for _ in range(accounts.LOGIN_MAX_FAILURES):
        accounts.login("alice", "wrong", None, "10.0.0.9")
    out = {
        "locked_alice": brief(accounts.login("alice", GOOD, None, "10.0.0.9")),
        "bob_same_ip": brief(accounts.login("bob", GOOD, None, "10.0.0.9")),
        "alice_other_ip": brief(accounts.login("alice", GOOD, None, "10.0.0.10")),
    }

elif scenario == "success_resets_counter":
    for _ in range(accounts.LOGIN_MAX_FAILURES - 1):
        accounts.login("alice", "wrong", None, "10.1.0.5")
    ok_mid = brief(accounts.login("alice", GOOD, None, "10.1.0.5"))
    for _ in range(accounts.LOGIN_MAX_FAILURES - 1):
        accounts.login("alice", "wrong", None, "10.1.0.5")
    after_reset_fails = brief(accounts.login("alice", GOOD, None, "10.1.0.5"))
    out = {"mid": ok_mid, "after_reset_fails": after_reset_fails,
           "max": accounts.LOGIN_MAX_FAILURES}

elif scenario == "expired_lock_releases":
    for _ in range(accounts.LOGIN_MAX_FAILURES):
        accounts.login("alice", "wrong", None, "10.2.0.7")
    locked = brief(accounts.login("alice", GOOD, None, "10.2.0.7"))
    # 把锁定时间推到过去，模拟 5 分钟已过
    for item in accounts._LOGIN_FAILURES.values():
        item["locked_until"] = time.time() - 1
    released = brief(accounts.login("alice", GOOD, None, "10.2.0.7"))
    out = {"locked": locked, "released": released}

elif scenario == "unknown_user_failures_count":
    # 不存在的用户名不暴露是否存在，也要计数、也要锁
    for _ in range(accounts.LOGIN_MAX_FAILURES):
        brief(accounts.login("nobody", "wrong", None, "10.3.0.8"))
    out = {
        "after": brief(accounts.login("nobody", "wrong", None, "10.3.0.8")),
        "valid_real": brief(accounts.login("nobody", "whatever", None, "10.3.0.8")),
    }

elif scenario == "reset_password_unlocks":
    # 管理员重置密码后，这个账号应立刻能登录，不用把锁等满
    owner_token = accounts._new_session(
        next(u for u in store["users"] if u["id"] == "u_own"), store, None
    )["token"]
    for _ in range(accounts.LOGIN_MAX_FAILURES):
        accounts.login("alice", "wrong", None, "10.4.0.11")
    locked = brief(accounts.login("alice", GOOD, None, "10.4.0.11"))
    reset = accounts.reset_member_password(owner_token, "u_ed", "brand-new-pass-2")
    after = brief(accounts.login("alice", "brand-new-pass-2", None, "10.4.0.11"))
    out = {"locked": locked, "reset": {"ok": reset.get("ok"),
                                       "error": reset.get("error")},
           "after": after}

else:
    raise SystemExit("unknown scenario: " + scenario)

print("RESULT " + json.dumps(out, ensure_ascii=False))
"""


def run_scenario(name: str) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ)
        env["WB_TEST_DATA_DIR"] = tmp
        env["WB_SCENARIO"] = name
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONPATH"] = str(CONSOLE)
        proc = subprocess.run(
            [sys.executable, "-c", PROBE],
            cwd=str(CONSOLE),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=180,
        )
    lines = [l for l in proc.stdout.splitlines() if l.startswith("RESULT ")]
    if not lines:
        raise AssertionError(
            "场景 %s 没有拿到输出\nSTDOUT:\n%s\nSTDERR:\n%s"
            % (name, proc.stdout[-3000:], proc.stderr[-3000:])
        )
    return json.loads(lines[-1][len("RESULT "):])


class LoginThrottleTest(unittest.TestCase):
    """连续失败要挡住，正常登录不能误伤，本机不能锁死。"""

    def test_lockout_blocks_valid_password(self) -> None:
        """达到阈值后，即使密码正确也要拒绝——否则锁定毫无意义。"""
        item = run_scenario("lockout_blocks_valid_password")
        self.assertTrue(
            item["last_fail"]["locked"],
            "第 %d 次失败没有触发锁定：%r" % (item["max"], item["last_fail"]),
        )
        self.assertFalse(item["valid"]["ok"], "锁定期间正确密码居然登录成功")
        self.assertTrue(item["valid"]["locked"])
        self.assertGreater(
            int(item["valid"]["retry_after"] or 0), 0, "锁定响应没给 retry_after"
        )

    def test_success_after_few_failures(self) -> None:
        """阈值以内的失败不能误伤正常登录。"""
        item = run_scenario("success_after_few_failures")
        self.assertTrue(item["valid"]["ok"], "错 3 次就把正确密码挡住了")
        for f in item["fails"]:
            self.assertFalse(f["ok"])
            self.assertFalse(f["locked"], "3 次失败就提前锁了")

    def test_loopback_is_exempt(self) -> None:
        """本机回环是否豁免，取决于服务绑的地址。

        绑回环地址（127.0.0.1）：这台机器只有自己能用，连错 20 次也不锁。
        绑对外地址（0.0.0.0）  ：必须照常限流。因为 nginx 默认把 Host 改写成
                                 127.0.0.1，若此时仍豁免，外网猜密码就是不计数、
                                 不锁定的，等于限流形同虚设。
        """
        item = run_scenario("loopback_is_exempt")
        if item["bind_is_loopback"]:
            self.assertTrue(item["valid"]["ok"], "本机 127.0.0.1 被锁死了")
            self.assertTrue(item["valid_ipv6"]["ok"], "本机 ::1 被锁死了")
        else:
            self.assertFalse(
                item["valid"]["ok"],
                "绑对外地址时本机也必须限流，否则经代理的外网请求可无限猜密码",
            )

    def test_lock_is_per_account(self) -> None:
        """锁的是「账号 + 来源」，不能连坐其他账号或其他来源。"""
        item = run_scenario("lock_is_per_account")
        self.assertTrue(item["locked_alice"]["locked"], "alice 没被锁")
        self.assertTrue(
            item["bob_same_ip"]["ok"], "同一 IP 换个账号也被连坐了"
        )
        self.assertTrue(
            item["alice_other_ip"]["ok"], "换个来源 IP 也被连坐了"
        )

    def test_success_resets_counter(self) -> None:
        """成功登录要清零计数，不能攒着失败次数等下次触发。"""
        item = run_scenario("success_resets_counter")
        self.assertTrue(item["mid"]["ok"])
        self.assertTrue(
            item["after_reset_fails"]["ok"],
            "成功登录后计数没清零，又被累计的失败次数锁了",
        )

    def test_expired_lock_releases(self) -> None:
        """锁定到期后要能正常登录。"""
        item = run_scenario("expired_lock_releases")
        self.assertTrue(item["locked"]["locked"], "锁定没生效")
        self.assertTrue(item["released"]["ok"], "锁定到期后仍然登不进去")

    def test_unknown_user_failures_count(self) -> None:
        """不存在的用户名也要计数并锁定，避免用来探测账号是否存在。"""
        item = run_scenario("unknown_user_failures_count")
        self.assertTrue(item["after"]["locked"], "不存在用户名被暴力猜时没有锁定")
        self.assertTrue(
            item["valid_real"]["locked"],
            "锁定开始后，不存在的用户名还能继续尝试，等于没锁",
        )

    def test_reset_password_unlocks_immediately(self) -> None:
        """管理员重置密码后应该立刻能登录，不能让人干等 5 分钟。"""
        item = run_scenario("reset_password_unlocks")
        self.assertTrue(item["locked"]["locked"], "前置条件没成立：账号没被锁")
        self.assertTrue(
            item["reset"]["ok"], "所有者重置成员密码失败：%r" % (item["reset"],)
        )
        self.assertTrue(
            item["after"]["ok"],
            "密码已重置，账号却还被登录锁挡着：%r" % (item["after"],),
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
