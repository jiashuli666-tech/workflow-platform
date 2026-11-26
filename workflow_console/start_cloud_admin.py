#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Idempotent detached launcher for the cloud collaboration console."""

from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path


BASE = Path(__file__).resolve().parent
PORT = int(os.environ.get("CLOUD_ADMIN_PORT", "8897"))
HOST = os.environ.get("CLOUD_ADMIN_HOST", "0.0.0.0")
HEALTH = f"http://127.0.0.1:{PORT}/api/cloud/status"


def healthy() -> bool:
    try:
        with urllib.request.urlopen(HEALTH, timeout=0.8) as response:
            return response.status == 200
    except Exception:
        return False


def main() -> int:
    if healthy():
        print(f"云端协同控制台已运行：http://127.0.0.1:{PORT}/")
        return 0

    executable = Path(sys.executable)
    pythonw = executable.with_name("pythonw.exe")
    if pythonw.exists():
        executable = pythonw

    flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(
        [
            str(executable),
            str(BASE / "cloud_admin_server.py"),
            "--host",
            HOST,
            "--port",
            str(PORT),
        ],
        cwd=str(BASE),
        creationflags=flags,
        close_fds=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    for _ in range(40):
        time.sleep(0.25)
        if healthy():
            print(f"云端协同控制台已启动：http://127.0.0.1:{PORT}/")
            return 0
    print("云端协同控制台启动失败")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
