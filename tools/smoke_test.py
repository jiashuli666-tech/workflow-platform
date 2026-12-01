#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""WorkFlow 工作台冒烟测试（只读，不改任何业务数据）。

用途：任何人改完代码、重启服务之后，跑一条命令确认「服务是活的、跑的是当前这份代码」。
多人同时改这个仓库时，这就是最基本的验收闸门。

两种模式：

    python tools/smoke_test.py
        匿名模式。不需要密码。验证：公开接口正常、受保护接口确实拒绝未登录访问。
        （防的是哪天有人为了图省事把鉴权关回去，或者改路由时漏掉校验）

    python tools/smoke_test.py -u owner -p 你的密码
        登录模式。验证：登录成功后各业务接口都能正常返回。

通用检查：
  · 首页 / app.js / style.css 取得到，且和磁盘源码逐字节一致
    （不一致 = 服务跑的是旧目录或旧副本里的代码，或者改了前端没重启）
  · /api/health 返回 ok
  · 报告鉴权姿态与局域网地址

全程只读，不写业务数据、不触发流水线。退出码：0 全过，1 有失败。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "workflow_console" / "web"

STATIC_FILES = ("index.html", "app.js", "style.css")
# 不需要登录就能访问的接口
PUBLIC_APIS = ("/api/health", "/api/meta", "/api/cloud/status")
# 必须登录才能访问的接口
PROTECTED_APIS = (
    "/api/status",
    "/api/config",
    "/api/capabilities",
    "/api/projects",
    "/api/workflows",
    "/api/pipeline/runs",
    "/api/account/me",
)
# 会真正动数据的写接口：未登录必须被拦下。
# 这几个一旦漏拦，局域网里任何人都能跑流水线、跑外部工具，后果比读到数据严重得多。
# 用明显无效的参数调用，即使真的漏拦了也只会报"流水线不存在"，不会启动任何任务。
PROTECTED_WRITE_APIS = (
    ("/api/pipeline/run", {"id": "__smoke_test_nonexistent__"}),
    ("/api/pipeline/manual", {"id": "__smoke_test_nonexistent__", "stage": "split"}),
    ("/api/pipeline/manual/executor", {"id": "__smoke_test_nonexistent__", "stage": "subtitle"}),
)


def enable_utf8_console() -> None:
    """Windows 终端默认 GBK，中文会乱码；能切就切到 UTF-8。"""
    try:
        if sys.platform == "win32":
            import ctypes

            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


class Result:
    def __init__(self) -> None:
        self.items: list[dict] = []

    def add(self, name: str, ok: bool, detail: str = "", kind: str = "check") -> None:
        self.items.append({"name": name, "ok": ok, "detail": detail, "kind": kind})
        mark = "·" if kind == "info" else ("OK  " if ok else "FAIL")
        line = f"  [{mark}] {name}"
        if detail:
            line += f" — {detail}"
        print(line)

    @property
    def failed(self) -> list[dict]:
        return [i for i in self.items if i["kind"] == "check" and not i["ok"]]


class Client:
    def __init__(self, base: str, timeout: float) -> None:
        self.base = base
        self.timeout = timeout
        self.jar = CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def call(self, method: str, path: str, payload: dict | None = None) -> tuple[int, bytes]:
        data = None
        headers = {"User-Agent": "workflow-smoke-test"}
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with self.opener.open(req, timeout=self.timeout) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()
        except Exception as exc:
            return 0, str(exc).encode("utf-8", "replace")

    def get(self, path: str) -> tuple[int, bytes]:
        return self.call("GET", path)

    def post(self, path: str, payload: dict | None = None) -> tuple[int, bytes]:
        return self.call("POST", path, payload if payload is not None else {})


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def as_json(body: bytes):
    try:
        return json.loads(body.decode("utf-8"))
    except Exception:
        return None


def snippet(body: bytes, n: int = 120) -> str:
    return body[:n].decode("utf-8", "replace").replace("\n", " ")


def check_static(client: Client, res: Result) -> None:
    print("\n[1] 前端静态资源与源码一致性")
    for name in STATIC_FILES:
        status, body = client.get("/" + name)
        if status != 200:
            res.add(f"取 {name}", False, f"HTTP {status} {snippet(body)}")
            continue
        local = WEB / name
        # index.html 由服务端按文件 mtime 现算 ?v=（见 server.index_html_bytes），
        # 下发的字节和磁盘本来就不一样。但「抹掉 ?v= 再比字节」等于放弃了这条检测：
        # 哪天注入失效、退回手写版本号，照样是绿的，而「改了前端浏览器还拿旧文件」
        # 正是这样发生的。所以这里改成校验「每个 ?v= 是否等于该文件的 mtime」。
        if name == "index.html" and local.exists():
            text = body.decode("utf-8", "replace")
            refs = re.findall(
                r'(?:src|href)="([^":]+?\.(?:js|css))\?v=([^"]+)"', text
            )
            if not refs:
                res.add(
                    f"{name} 版本号注入",
                    False,
                    "返回的 HTML 里没有可校验的本地 js/css 引用",
                )
                continue
            drift = []
            for rel, tag in refs:
                target = WEB / rel
                if not target.exists():
                    drift.append(f"{rel}（磁盘上不存在）")
                    continue
                expect = str(int(target.stat().st_mtime))
                if tag != expect:
                    drift.append(f"{rel} 服务端={tag} 文件mtime={expect}")
            if drift:
                res.add(
                    f"{name} 版本号注入",
                    False,
                    "版本号与文件 mtime 不一致：" + "；".join(drift),
                )
            else:
                res.add(
                    f"{name} 版本号注入",
                    True,
                    f"{len(refs)} 个引用全部等于文件 mtime",
                )
            continue
        if not local.exists():
            res.add(f"取 {name}", True, f"{len(body)} 字节（磁盘上无此文件，跳过比对）")
        elif sha256(body) == sha256(local.read_bytes()):
            res.add(f"取 {name}", True, f"{len(body)} 字节，与源码一致")
        else:
            res.add(
                f"{name} 与源码不一致",
                False,
                "服务返回的不是当前源码：可能从旧目录/旧副本启动，或改了前端没重启",
            )


def try_login(client: Client, args, res: Result) -> bool:
    """给了账号就登录；没给就保持匿名。返回是否已登录。"""
    if not args.username:
        status, body = client.post("/api/account/bootstrap", {})
        data = as_json(body) or {}
        if status == 200 and data.get("session"):
            res.add("本机自动登录", True, "已自动登录所有者的会话", kind="info")
            return True
        res.add("运行模式", True, "匿名（未提供账号，只验证鉴权拦截）", kind="info")
        return False

    print("\n[2] 登录")
    status, body = client.post(
        "/api/account/login", {"username": args.username, "password": args.password}
    )
    data = as_json(body) or {}
    got = status == 200 and bool((data.get("session") or {}).get("token"))
    res.add(f"账号登录 {args.username}", got, "" if got else f"HTTP {status} {snippet(body, 160)}")
    return got


def check_apis(client: Client, logged_in: bool, res: Result) -> dict:
    print("\n[3] 接口")
    payloads: dict[str, dict] = {}

    for path in PUBLIC_APIS:
        status, body = client.get(path)
        if status != 200:
            res.add(f"公开 {path}", False, f"HTTP {status}")
            continue
        data = as_json(body)
        if data is None:
            res.add(f"公开 {path}", False, "返回的不是合法 JSON")
            continue
        if isinstance(data, dict):
            payloads[path] = data
        res.add(f"公开 {path}", True, f"{len(body)} 字节")

    for path in PROTECTED_APIS:
        status, body = client.get(path)
        if not logged_in:
            res.add(
                f"未登录 GET {path}",
                status in (401, 403),
                f"HTTP {status}" if status in (401, 403) else f"HTTP {status} —— 未登录居然能读到数据",
            )
            continue
        if status != 200:
            res.add(f"GET {path}", False, f"HTTP {status}")
            continue
        data = as_json(body)
        if data is None:
            res.add(f"GET {path}", False, "返回的不是合法 JSON")
            continue
        if isinstance(data, dict):
            payloads[path] = data
        res.add(f"GET {path}", True, f"{len(body)} 字节")

    # 写接口：未登录必须被拦。这是最要紧的一条——读数据只是泄露，写接口是能真干活。
    if not logged_in:
        for path, payload in PROTECTED_WRITE_APIS:
            status, body = client.post(path, payload)
            res.add(
                f"未登录 POST {path}",
                status in (401, 403),
                f"HTTP {status}" if status in (401, 403) else f"HTTP {status} —— 未登录能触发写操作",
            )
    return payloads


def check_health(client: Client, res: Result) -> dict:
    print("\n[4] 健康检查")
    status, body = client.get("/api/health")
    data = as_json(body)
    if not isinstance(data, dict):
        res.add("/api/health", False, f"HTTP {status}，非 JSON")
        return {}
    res.add("/api/health 返回 ok", status == 200 and bool(data.get("ok")), str(data.get("now", "")))
    return data


def local_head() -> tuple[str, bool]:
    """本地仓库的当前提交号、工作区是否有未提交改动。读不到就返回空。"""
    try:
        import subprocess

        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0

        def git(*args: str) -> str:
            out = subprocess.run(
                ["git", *args], cwd=str(ROOT), capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=5, creationflags=flags,
            )
            return out.stdout.strip() if out.returncode == 0 else ""

        return git("rev-parse", "--short=8", "HEAD"), bool(git("status", "--porcelain", "--untracked-files=no"))
    except Exception:
        return "", False


def service_commits_since(commit: str) -> list[str]:
    """从服务所跑的那个提交到现在，有哪些提交动过服务代码。

    只改 tools/、文档、测试不算——那些不影响正在跑的进程，不该报「要重启」。
    """
    try:
        import subprocess

        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        out = subprocess.run(
            ["git", "log", "--oneline", f"{commit}..HEAD", "--",
             "workflow_console", "workbench_desktop", "device_client", "shared"],
            cwd=str(ROOT), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=5, creationflags=flags,
        )
        if out.returncode != 0:
            return []
        return [line for line in out.stdout.strip().splitlines() if line.strip()]
    except Exception:
        return []


def check_build(health: dict, res: Result) -> None:
    """服务跑的代码是不是当前这份。这是「改了没重启」「跑的是旧副本」的自动探测器。"""
    print("\n[5] 运行代码版本")
    build = health.get("build") or {}
    if not build:
        res.add("build 信息", True, "服务没报 build（旧版本代码），无法比对", kind="info")
        return
    commit = build.get("commit") or ""
    if not commit:
        res.add("build 信息", True, f"读不到 git 信息（{build.get('source')}），多半是打包后的 exe", kind="info")
        return
    res.add(
        "服务进程版本",
        True,
        f"{build.get('branch')}@{commit} 启动于 {build.get('started_at')}",
        kind="info",
    )
    head, dirty = local_head()
    if not head:
        return
    if commit == head:
        res.add("与本地 HEAD 一致", True, f"{head}")
        return
    if dirty:
        res.add(
            "服务版本落后于工作区",
            True,
            f"服务跑 {commit}，本地 HEAD {head}（工作区有未提交改动，属正常）",
            kind="info",
        )
        return
    # 落后，但要看落后的这些提交有没有动服务代码。只改 tools/文档不算。
    touched = service_commits_since(commit)
    if not touched:
        res.add(
            "服务版本落后但不影响运行",
            True,
            f"服务跑 {commit}，HEAD {head}，差的是工具/文档改动，不用重启",
            kind="info",
        )
        return
    res.add(
        "服务跑的代码不是最新提交",
        False,
        f"服务跑 {commit}，本地 HEAD {head}，有 {len(touched)} 个改动服务代码的提交没生效"
        f"（最新：{touched[0][:60]}）—— 重启服务",
    )


def check_auth_posture(payloads: dict, res: Result) -> None:
    print("\n[6] 鉴权姿态（仅供参考，不算失败）")
    cloud = payloads.get("/api/cloud/status") or {}
    require = cloud.get("require_auth")
    if require is None:
        res.add("require_auth", True, "接口未返回该字段", kind="info")
    else:
        res.add(
            "require_auth",
            True,
            f"{require}（{'已开启' if require else '未开启：局域网内任何人可操作'}）",
            kind="info",
        )
    lan = cloud.get("lan_url") or ""
    if lan:
        res.add("局域网地址", True, lan, kind="info")


def main() -> int:
    enable_utf8_console()
    ap = argparse.ArgumentParser(description="WorkFlow 工作台冒烟测试（只读）")
    ap.add_argument("--base", default="http://127.0.0.1:8898", help="服务地址")
    ap.add_argument("--timeout", type=float, default=30.0, help="单次请求超时秒数")
    ap.add_argument("-u", "--username", default="", help="账号（不填则走匿名模式）")
    ap.add_argument("-p", "--password", default="", help="密码")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()

    client = Client(args.base.rstrip("/"), args.timeout)
    if not args.json:
        print(f"冒烟测试 -> {client.base}")

    started = time.time()
    res = Result()
    check_static(client, res)
    logged_in = try_login(client, args, res)
    payloads = check_apis(client, logged_in, res)
    health = check_health(client, res)
    check_build(health, res)
    check_auth_posture(payloads, res)
    elapsed = time.time() - started

    failed = res.failed
    if args.json:
        print(
            json.dumps(
                {
                    "base": client.base,
                    "mode": "auth" if logged_in else "anon",
                    "ok": not failed,
                    "seconds": round(elapsed, 2),
                    "items": res.items,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        mode = "登录模式" if logged_in else "匿名模式"
        print()
        if failed:
            print(f"=== {mode}：{len(failed)} 项失败，耗时 {elapsed:.1f}s ===")
            for item in failed:
                print(f"  - {item['name']}：{item['detail']}")
        else:
            print(f"=== {mode}：全部通过，耗时 {elapsed:.1f}s ===")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())