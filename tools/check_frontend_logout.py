"""会话在运行中失效后，前端是否停止后台心跳（真浏览器 + 隔离服务）。

为什么需要这个检查
------------------
未登录的客户端曾每 20 秒发一次 presence 心跳、每次 401 都把自己弹成登录框，
也就是「弹窗一直影响工作」。修复在 `web/app.js`：
`apiJson` 见到 401 + requires_login 就清 token、停所有后台定时器、只弹一次。

静态检查证明不了定时器真的停了，所以这里用真 Edge（CDP）+ 隔离服务副本：
自动登录 → 调 logout 让服务端会话失效 → 触发一次心跳 → 观察 25 秒。

用法
----
    py -3.12 tools/check_frontend_logout.py            # 正常路径：最多 1 次 401
    py -3.12 tools/check_frontend_logout.py --mutate   # 变异验证：必须 ≥2 次（证明检查会红）

全程只读写临时副本，不碰生产数据。
"""

from __future__ import annotations

import asyncio
import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

import websockets

REPO = Path(__file__).resolve().parent.parent
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def prepare_copy(patch_app_js: bool) -> tuple[Path, Path, int]:
    root = Path(tempfile.mkdtemp(prefix="wf-expiry-"))
    console = root / "workflow_console"
    shutil.copytree(REPO / "workflow_console", console)
    data = console / "data"
    (data / "sessions.json").write_text(
        json.dumps({"version": 1, "sessions": {}}), encoding="utf-8"
    )
    accounts = json.loads((data / "accounts.json").read_text(encoding="utf-8"))
    for user in accounts.get("users", []):
        if user.get("role") == "owner":
            user["password_hash"] = ""
            user["password_salt"] = ""
    (data / "accounts.json").write_text(
        json.dumps(accounts, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if patch_app_js:
        app = console / "web" / "app.js"
        text = app.read_text(encoding="utf-8")
        needle = "if (response.status === 401 && data?.requires_login) {"
        assert needle in text, "变异点没找到"
        app.write_text(text.replace(needle, "if (false) {"), encoding="utf-8")
    return root, console, free_port()


async def probe(console: Path, port: int) -> dict:
    log_path = console.parent / "server.log"
    env = {
        **{k: v for k, v in os.environ.items() if k != "PYTHONPATH"},
        "WORKFLOW_PORT": str(port),
        "WORKFLOW_HOST": "127.0.0.1",
        "WORKFLOW_REQUIRE_AUTH": "1",
        "WORKFLOW_LOG_FILE": str(log_path),
        "WORKFLOW_SANDBOX": "1",
        "PYTHONIOENCODING": "utf-8",
    }
    proc = subprocess.Popen(
        [sys.executable, "server.py"],
        cwd=str(console),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    edge = None
    try:
        for _ in range(160):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
                break
            except OSError:
                if proc.poll() is not None:
                    raise RuntimeError("隔离服务没起来")
                time.sleep(0.2)

        profile = Path(tempfile.mkdtemp(prefix="wf-expiry-profile-"))
        debug_port = free_port()
        edge = subprocess.Popen(
            [
                EDGE,
                "--headless=new",
                f"--remote-debugging-port={debug_port}",
                f"--user-data-dir={profile}",
                "--no-first-run",
                "--no-default-browser-check",
                "about:blank",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        base = f"http://127.0.0.1:{port}/"
        for _ in range(60):
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{debug_port}/json/version", timeout=2
                ):
                    break
            except Exception:
                time.sleep(0.2)
        req = urllib.request.Request(
            f"http://127.0.0.1:{debug_port}/json/new?{urllib.parse.quote(base)}",
            method="PUT",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            page = json.loads(resp.read().decode("utf-8"))

        requests_seen: list[tuple[str, int]] = []
        async with websockets.connect(
            page["webSocketDebuggerUrl"], max_size=64 << 20
        ) as ws:
            msg_id = 0
            status_by_url: dict[str, int] = {}

            async def call(method: str, **params):
                nonlocal msg_id
                msg_id += 1
                mine = msg_id
                await ws.send(
                    json.dumps({"id": mine, "method": method, "params": params})
                )
                while True:
                    data = json.loads(await ws.recv())
                    if data.get("method") == "Network.requestWillBeSent":
                        requests_seen.append(
                            (data["params"]["request"]["url"], 0)
                        )
                    elif data.get("method") == "Network.responseReceived":
                        status_by_url[data["params"]["response"]["url"]] = data[
                            "params"
                        ]["response"]["status"]
                    elif data.get("id") == mine:
                        return data

            await call("Page.enable")
            await call("Runtime.enable")
            await call("Network.enable")
            await asyncio.sleep(6.0)
            state = await call(
                "Runtime.evaluate",
                expression=(
                    "JSON.stringify({account:!!state.account,"
                    "token:localStorage.getItem('workbench-account-token')})"
                ),
                returnByValue=True,
            )
            logged_in = json.loads(state["result"]["result"]["value"])
            if not logged_in["account"]:
                raise RuntimeError(f"自动登录没成功：{logged_in}")

            await call(
                "Runtime.evaluate",
                expression=(
                    "fetch('/api/account/logout',{method:'POST',"
                    "headers:{'Content-Type':'application/json',"
                    "'X-Session-Token':localStorage.getItem('workbench-account-token')},"
                    "body:JSON.stringify({token:localStorage.getItem('workbench-account-token')})}).then(r=>r.text())"
                ),
                awaitPromise=True,
            )
            await asyncio.sleep(1.0)
            requests_seen.clear()
            status_by_url.clear()
            # 主动触发一次 presence（模拟切回标签页），之后观察 25 秒。
            await call(
                "Runtime.evaluate",
                expression="document.dispatchEvent(new Event('visibilitychange'))",
            )
            await asyncio.sleep(25.0)
            after = await call(
                "Runtime.evaluate",
                expression=(
                    "JSON.stringify({account:!!state.account,"
                    "token:localStorage.getItem('workbench-account-token'),"
                    "login:!document.getElementById('login-modal').classList.contains('hidden')})"
                ),
                returnByValue=True,
            )
        presence = [
            u
            for u, _ in requests_seen
            if "/api/team/presence" in u
        ]
        return {
            "presence": len(presence),
            "presence_status": [status_by_url.get(u) for u in presence],
            "all_api": [u for u, _ in requests_seen if "/api/" in u],
            "after": json.loads(after["result"]["result"]["value"]),
        }
    finally:
        if edge:
            edge.terminate()
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--mutate",
        action="store_true",
        help="把 401 处理改成 if(false)，期望检查失败（验证检查本身有效）",
    )
    args = parser.parse_args()
    name = "mutated" if args.mutate else "fixed"
    root, console, port = prepare_copy(args.mutate)
    try:
        result = await probe(console, port)
    finally:
        shutil.rmtree(root, ignore_errors=True)
    print(f"[{name}] {json.dumps(result, ensure_ascii=False)}")
    if args.mutate:
        ok = result["presence"] >= 2 and not result["after"]["login"]
        print("变异判定（期望 FAIL 即「检查有效」）：", "PASS" if ok else "FAIL")
    else:
        ok = (
            result["presence"] <= 1
            and result["after"]["token"] is None
            and result["after"]["login"]
        )
        print("判定：", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
