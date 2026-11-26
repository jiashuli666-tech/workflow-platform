# -*- coding: utf-8 -*-
"""Small local agent: report this computer's installed software to the console."""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import sys
import time
import urllib.error
import urllib.request

import device_scan


def report(server: str, token: str, on_log=None) -> bool:
    def log(message: str) -> None:
        if on_log:
            on_log(message)
        elif sys.stdout:
            print(message)

    # 没填令牌就别发请求了 —— 服务端只会回一个 403，
    # 在界面上显示成「HTTP Error 403: Forbidden」，看不出该怎么修。
    if not str(token or "").strip():
        log("[提示] 还没有填设备令牌，注册一定失败。"
            "打开「设置」，把工作台里复制的设备令牌粘进去。")
        return False

    payload = device_scan.scan(force=True)
    device = payload.get("device") or {}
    identity = "|".join(
        [
            str(device.get("hostname") or ""),
            str(device.get("username") or ""),
            str(device.get("local_ip") or ""),
        ]
    )
    payload["device_id"] = hashlib.sha1(identity.encode("utf-8")).hexdigest()[:16]
    payload["agent_version"] = "1.0"
    payload["agent_platform"] = platform.platform()
    request = urllib.request.Request(
        server.rstrip("/") + "/api/device/register",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "X-Device-Token": token,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            result = json.loads(response.read().decode("utf-8"))
        log(
            f"[{time.strftime('%H:%M:%S')}] register ok="
            f"{result.get('ok')} device={device.get('hostname')}"
        )
        return bool(result.get("ok"))
    except urllib.error.HTTPError as exc:
        if exc.code == 403:
            log(
                f"[{time.strftime('%H:%M:%S')}] 注册被拒绝（403）：设备令牌不正确。"
                "到工作台「设备」页点「复制设备令牌」，粘贴到这里「设置 → 设备令牌」，保存后重试。"
            )
        elif exc.code == 401:
            log(
                f"[{time.strftime('%H:%M:%S')}] 注册被拒绝（401）：服务端当前要求登录。"
                "确认服务端已开启设备注册放行，或先用管理员账号登录一次。"
            )
        else:
            log(f"[{time.strftime('%H:%M:%S')}] register failed: {exc}")
        return False
    except Exception as exc:
        log(f"[{time.strftime('%H:%M:%S')}] register failed: {exc}")
        return False


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--server", required=True)
    parser.add_argument("--token", required=True)
    parser.add_argument("--interval", type=int, default=120)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    while True:
        report(args.server, args.token)
        if args.once:
            break
        time.sleep(max(20, args.interval))


if __name__ == "__main__":
    main()
