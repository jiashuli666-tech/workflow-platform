# -*- coding: utf-8 -*-
"""Small local agent: report this computer's installed software to the console."""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import sys
import time
import urllib.request

import device_scan


def report(server: str, token: str, on_log=None) -> bool:
    def log(message: str) -> None:
        if on_log:
            on_log(message)
        elif sys.stdout:
            print(message)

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
