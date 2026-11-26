#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Idempotent detached launcher for the local workflow console."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path


BASE = Path(__file__).resolve().parent
SERVER_CONFIG = json.loads((BASE / "config.json").read_text(encoding="utf-8"))["server"]
HOST = os.environ.get("WORKFLOW_HOST", SERVER_CONFIG["host"])
PORT = int(os.environ.get("WORKFLOW_PORT", SERVER_CONFIG["port"]))
HEALTH_HOST = "127.0.0.1" if HOST in {"0.0.0.0", "::"} else HOST
HEALTH = f"http://{HEALTH_HOST}:{PORT}/api/health"


def healthy() -> bool:
    try:
        with urllib.request.urlopen(HEALTH, timeout=0.8) as response:
            return response.status == 200
    except Exception:
        return False


def main() -> int:
    if healthy():
        return 0

    executable = Path(sys.executable)
    pythonw = executable.with_name("pythonw.exe")
    if pythonw.exists():
        executable = pythonw

    flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(
        [
            str(executable),
            str(BASE / "server.py"),
            "--no-browser",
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
            return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
