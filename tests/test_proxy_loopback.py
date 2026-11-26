#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""回环自动登录不能被反向代理“继承”：来源判定 + 端到端护栏。

背景
----
`server.py` / `cloud_admin_server.py` 原来都用：

    is_local = str(self.client_address[0]) in {"127.0.0.1", "::1"}

只要前面挂了 nginx / frp / Tailscale funnel / cloudflared，**所有**外部请求
的来源都会变成 127.0.0.1，于是被当成“本机直连”：

1. `accounts.bootstrap(allow_auto_login=True)` —— 所有者尚未设置密码时，
   外网访问可以直接以所有者身份拿到会话，不需要密码。
2. `accounts.login(..., source="127.0.0.1")` —— 命中 `LOOPBACK_SOURCES` 豁免，
   登录失败既不计数也不锁定，局域网/公网可以无限猜密码。

改动
----
`accounts.resolve_client_source()` 统一解析来源：
两道判据：

1. 带 `X-Forwarded-For` / `X-Real-IP` / `Forwarded` 任一 → `proxy:<原始来源>`，不算回环。
2. 代理什么头都不转发时（frp 默认行为），回环来源还要看 `Host`：只有
   localhost / 127.0.0.1 / ::1 才算本机，其余域名一律按代理处理，Host 缺失从严。

另外 `WORKFLOW_TRUST_LOOPBACK=0` 可显式关掉本机自动登录。

运行：

    py -3.12 -m unittest tests.test_proxy_loopback -v
"""
from __future__ import annotations

import json
import os
import re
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


PROBE = r"""
import json, os, pathlib
import config, accounts

tmp = pathlib.Path(os.environ["WB_TEST_DATA_DIR"])
tmp.mkdir(parents=True, exist_ok=True)
accounts.ACCOUNTS_FILE = tmp / "accounts.json"
accounts.SESSIONS_FILE = tmp / "sessions.json"

scenario = os.environ["WB_SCENARIO"]
GOOD = "correct-horse-1"
SALT = "00"

def brief(result):
    return {
        "ok": result.get("ok"),
        "requires_login": result.get("requires_login"),
        "auto_login": result.get("auto_login"),
        "has_session": bool((result.get("session") or {}).get("token")),
        "locked": result.get("locked"),
        "retry_after": result.get("retry_after"),
        "error": result.get("error"),
    }

# 自动登录场景的前提是「所有者尚未设置密码」；
# 登录锁定场景的前提是「所有者已设置密码」，否则 login() 会先报未设密码。
AUTO_LOGIN_SCENARIOS = {
    "bootstrap_behind_proxy",
    "bootstrap_direct",
    "legacy_loopback_leak",
    "loopback_host_still_auto_logins",
    "tunnel_without_forward_headers",
}
has_password = scenario not in AUTO_LOGIN_SCENARIOS

store = {
    "version": 1,
    "owner_id": "u_own",
    "users": [
        {
            "id": "u_own", "username": "boss", "display_name": "boss",
            "executor_name": "boss", "role": "owner", "role_label": "owner",
            "team_name": "T", "avatar_color": "#111",
            "password_hash": accounts._hash_password(GOOD, SALT, 1) if has_password else "",
            "password_salt": SALT if has_password else "",
            "password_iterations": 1,
            "title": "", "email": "", "phone": "",
            "created_at": "2026-01-01T00:00:00+08:00",
        },
    ],
    "invites": [],
}
accounts._save_store(store)

if scenario == "bootstrap_behind_proxy":
    source = accounts.resolve_client_source("127.0.0.1", {"X-Forwarded-For": "203.0.113.7"})
    out = {
        "source": source,
        "is_loopback": accounts.is_loopback_source(source),
        "result": brief(accounts.bootstrap("", allow_auto_login=accounts.is_loopback_source(source))),
    }

elif scenario == "bootstrap_direct":
    # 真本机直连：浏览器一定会带 Host: 127.0.0.1:8898
    source = accounts.resolve_client_source(
        "127.0.0.1", {"Host": "127.0.0.1:8898"}
    )
    out = {
        "source": source,
        "is_loopback": accounts.is_loopback_source(source),
        "result": brief(accounts.bootstrap("", allow_auto_login=accounts.is_loopback_source(source))),
    }

elif scenario == "login_throttle_behind_proxy":
    source = accounts.resolve_client_source("127.0.0.1", {"X-Real-IP": "198.51.100.9"})
    results = []
    for _ in range(accounts.LOGIN_MAX_FAILURES + 1):
        results.append(brief(accounts.login("boss", "wrong", None, source)))
    out = {
        "source": source,
        "max": accounts.LOGIN_MAX_FAILURES,
        "last": results[-1],
        "first_locked_at": next(
            (i + 1 for i, item in enumerate(results) if item.get("locked")), None
        ),
    }

elif scenario == "login_throttle_direct_loopback":
    source = accounts.resolve_client_source(
        "127.0.0.1", {"Host": "127.0.0.1:8898"}
    )
    results = []
    for _ in range(accounts.LOGIN_MAX_FAILURES * 2):
        results.append(brief(accounts.login("boss", "wrong", None, source)))
    out = {
        "source": source,
        "any_locked": any(item.get("locked") for item in results),
    }

elif scenario == "tunnel_without_forward_headers":
    # frp 默认行为：请求从 127.0.0.1 递进来，一个转发头都不加，
    # 只有 Host 是公网域名。必须仍然判定为非回环。
    checks = []
    for host in ("abc123.ts.net:8898", "demo.trycloudflare.com",
                 "work.example.com", ""):
        headers = {"Host": host} if host else {}
        checks.append({
            "host": host,
            "is_loopback": accounts.is_loopback_source(
                accounts.resolve_client_source("127.0.0.1", headers)
            ),
        })
    out = {"checks": checks}

elif scenario == "loopback_host_still_auto_logins":
    checks = []
    for host in ("127.0.0.1:8898", "localhost:8898", "LOCALHOST"):
        source = accounts.resolve_client_source("127.0.0.1", {"Host": host})
        checks.append({
            "host": host,
            "is_loopback": accounts.is_loopback_source(source),
            "auto_login": brief(
                accounts.bootstrap(
                    "", allow_auto_login=accounts.is_loopback_source(source)
                )
            ).get("auto_login"),
        })
    out = {"checks": checks}

elif scenario == "legacy_loopback_leak":
    # 复刻旧代码：不看转发头，只看 client_address。
    # 反向代理下 client_address 永远是 127.0.0.1，于是外网请求被当成本机直连。
    legacy_is_local = "127.0.0.1" in {"127.0.0.1", "::1"}
    out = {
        "legacy_is_local": legacy_is_local,
        "result": brief(accounts.bootstrap("", allow_auto_login=legacy_is_local)),
    }

else:
    raise SystemExit("unknown scenario: " + scenario)

print("RESULT " + json.dumps(out, ensure_ascii=False))
"""


def run_scenario(name: str, extra_env: dict | None = None) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ)
        env["WB_TEST_DATA_DIR"] = tmp
        env["WB_SCENARIO"] = name
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONPATH"] = str(CONSOLE)
        env.pop("WORKFLOW_TRUST_LOOPBACK", None)
        if extra_env:
            env.update(extra_env)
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


class ProxySourceTest(unittest.TestCase):
    """来源解析：带转发头就永远不算回环。"""

    def test_direct_loopback_is_trusted(self) -> None:
        source = accounts.resolve_client_source(
            "127.0.0.1", {"Host": "127.0.0.1:8898"}
        )
        self.assertEqual(source, "127.0.0.1")
        self.assertTrue(accounts.is_loopback_source(source))

    def test_forwarded_headers_never_count_as_loopback(self) -> None:
        headers = [
            {"X-Forwarded-For": "203.0.113.7"},
            {"X-Real-IP": "203.0.113.8"},
            {"Forwarded": "for=203.0.113.9;proto=https"},
        ]
        for header in headers:
            source = accounts.resolve_client_source("127.0.0.1", header)
            self.assertTrue(source.startswith("proxy:"), header)
            self.assertFalse(
                accounts.is_loopback_source(source),
                "带 %r 的请求被当成了本机回环" % header,
            )

    def test_forwarded_chain_takes_first_hop(self) -> None:
        source = accounts.resolve_client_source(
            "127.0.0.1", {"X-Forwarded-For": " 203.0.113.10 , 10.0.0.2 , 10.0.0.3"}
        )
        self.assertEqual(source, "proxy:203.0.113.10")

    def test_forwarded_header_with_empty_value_is_ignored(self) -> None:
        # 转发头是空值不算「走过代理」，仍按本机处理（Host 也是本机）
        source = accounts.resolve_client_source(
            "127.0.0.1",
            {"X-Forwarded-For": "   ", "X-Real-IP": "", "Host": "127.0.0.1:8898"},
        )
        self.assertEqual(source, "127.0.0.1")

    def test_lan_address_is_not_loopback(self) -> None:
        source = accounts.resolve_client_source("192.168.11.20", {})
        self.assertFalse(accounts.is_loopback_source(source))

    def test_trust_loopback_switch_off_downgrades_loopback(self) -> None:
        original = accounts.TRUST_LOOPBACK
        accounts.TRUST_LOOPBACK = False
        try:
            source = accounts.resolve_client_source(
                "127.0.0.1", {"Host": "127.0.0.1:8898"}
            )
            self.assertFalse(
                accounts.is_loopback_source(source),
                "WORKFLOW_TRUST_LOOPBACK 关掉后，回环仍然被当成本机",
            )
        finally:
            accounts.TRUST_LOOPBACK = original

    def test_headers_none_fails_closed(self) -> None:
        """拿不到任何头时必须从严：宁可要求登录，也不能默认放行。"""
        source = accounts.resolve_client_source("127.0.0.1", None)
        self.assertFalse(accounts.is_loopback_source(source))


class BootstrapBehindProxyTest(unittest.TestCase):
    """端到端：所有者没设密码时，代理后面不能自动登录成所有者。"""

    def test_direct_loopback_still_auto_logins(self) -> None:
        item = run_scenario("bootstrap_direct")
        self.assertTrue(item["is_loopback"])
        self.assertTrue(item["result"]["auto_login"], item)
        self.assertTrue(item["result"]["has_session"], item)

    def test_proxy_cannot_auto_login(self) -> None:
        item = run_scenario("bootstrap_behind_proxy")
        self.assertFalse(item["is_loopback"], item)
        self.assertTrue(item["result"]["requires_login"], item)
        self.assertFalse(item["result"]["has_session"], "代理后面居然拿到了会话")

    def test_legacy_judgement_really_leaks(self) -> None:
        """固化事实：旧代码只看 client_address，代理后面直接拿到所有者会话。

        这条不是为了测新代码，而是防止以后有人以「原来这样也没事」为由
        把判断改回去——改回去后这条会红。
        """
        item = run_scenario("legacy_loopback_leak")
        self.assertTrue(item["legacy_is_local"])
        self.assertTrue(
            item["result"]["auto_login"],
            "旧判断居然没有自动登录，说明测试前提已失效，需要重新核对",
        )
        self.assertTrue(item["result"]["has_session"])

    def test_multiple_forwarded_headers_cannot_auto_login(self) -> None:
        source = accounts.resolve_client_source(
            "127.0.0.1",
            {
                "X-Forwarded-For": "203.0.113.11",
                "X-Real-IP": "203.0.113.11",
                "Forwarded": "for=203.0.113.11",
            },
        )
        self.assertFalse(accounts.is_loopback_source(source))


class TunnelWithoutForwardHeadersTest(unittest.TestCase):
    """frp / cloudflared 默认不转发任何头时，只能靠 Host 认出外网。"""

    def test_public_host_is_not_loopback(self) -> None:
        for host in (
            "abc123.ts.net:8898",
            "demo.trycloudflare.com",
            "work.example.com",
            "192.168.11.19:8898",
        ):
            source = accounts.resolve_client_source("127.0.0.1", {"Host": host})
            self.assertFalse(
                accounts.is_loopback_source(source),
                "Host=%r 从隧道进来却被当成本机" % host,
            )

    def test_missing_host_fails_closed(self) -> None:
        source = accounts.resolve_client_source("127.0.0.1", {})
        self.assertFalse(
            accounts.is_loopback_source(source),
            "没有 Host 头时应当从严，不能默认放行",
        )

    def test_loopback_hosts_still_trusted(self) -> None:
        for host in ("127.0.0.1:8898", "localhost:8898", "LOCALHOST", "[::1]:8898"):
            source = accounts.resolve_client_source("127.0.0.1", {"Host": host})
            self.assertTrue(
                accounts.is_loopback_source(source),
                "Host=%r 是本机地址，不应被拦" % host,
            )

    def test_host_of_strips_port_and_case(self) -> None:
        self.assertEqual(accounts.host_of({"Host": "Example.COM:8898"}), "example.com")
        self.assertEqual(accounts.host_of({"Host": "[::1]:8898"}), "[::1]")
        self.assertEqual(accounts.host_of({}), "")

    def test_end_to_end_tunnel_no_headers(self) -> None:
        item = run_scenario("tunnel_without_forward_headers")
        for check in item["checks"]:
            self.assertFalse(check["is_loopback"], check)

    def test_end_to_end_loopback_host_auto_logins(self) -> None:
        item = run_scenario("loopback_host_still_auto_logins")
        for check in item["checks"]:
            self.assertTrue(check["is_loopback"], check)
            self.assertTrue(check["auto_login"], check)


class LoginThrottleBehindProxyTest(unittest.TestCase):
    """端到端：代理后面不再享受「本机回环豁免」。"""

    def test_proxy_source_gets_locked_out(self) -> None:
        item = run_scenario("login_throttle_behind_proxy")
        self.assertEqual(item["first_locked_at"], item["max"], item)
        self.assertTrue(item["last"]["locked"], item)

    def test_direct_loopback_stays_exempt(self) -> None:
        item = run_scenario("login_throttle_direct_loopback")
        self.assertFalse(item["any_locked"], item)


class ServerWiringGuardTest(unittest.TestCase):
    """护栏：两个服务端都不许再直接用 client_address 判断回环。"""

    BAD_PATTERN = re.compile(
        r"is_local\s*=\s*str\(self\.client_address\[0\]\)\s*in\s*\{"
    )

    def _check(self, relative: str) -> None:
        path = CONSOLE / relative
        text = path.read_text(encoding="utf-8")
        self.assertIsNone(
            self.BAD_PATTERN.search(text),
            "%s 仍在用 client_address 直接判断回环，反向代理下会放行外网" % relative,
        )
        self.assertIn(
            "accounts.resolve_client_source(",
            text,
            "%s 没有接上统一的来源解析" % relative,
        )

    def test_server_py(self) -> None:
        self._check("server.py")

    def test_cloud_admin_server_py(self) -> None:
        self._check("cloud_admin_server.py")


if __name__ == "__main__":
    unittest.main(verbosity=2)
