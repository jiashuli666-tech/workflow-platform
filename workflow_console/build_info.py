#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""构建信息：这个服务进程跑的到底是哪一份代码。

起因：这份工作台曾经同时存在 6 份副本（源码 / payload / 两个 Install_Clean / 两个绿色包），
谁的 exe 装的是哪天的代码，靠文件时间戳猜，出过「装完起不来」和「改了没生效」的事故。
所以让 /api/health 直接报出来：git 提交号、提交时间、分支、启动时工作区是否干净、进程启动时刻。

只在模块导入时读一次 git（约几十毫秒），之后都是内存里的字典，不给每个请求加负担。
读不到 git（比如打包成 exe 装在别人机器上）就退化成一个标记，不影响服务启动。
"""
from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
# 服务可能从打包目录、payload 目录启动，所以往上找 .git，而不是假设固定层级
_REPO_HINTS = (BASE, BASE.parent, BASE.parent.parent)


def _run_git(args: list[str], cwd: Path) -> str:
    """跑一条 git 命令，失败返回空字符串。不弹黑框、不阻塞太久。"""
    flags = 0
    if sys.platform == "win32":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        out = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            creationflags=flags,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if out.returncode != 0:
        return ""
    return out.stdout.strip()


def _find_repo() -> Path | None:
    for candidate in _REPO_HINTS:
        if (candidate / ".git").exists():
            return candidate
    return None


def _read_build_info() -> dict:
    info: dict = {
        "commit": "",
        "commit_time": "",
        "branch": "",
        "subject": "",
        "dirty": None,
        "repo": "",
        "source": "unknown",
    }
    repo = _find_repo()
    if repo is None:
        info["source"] = "no-git"
        return info
    info["repo"] = str(repo)
    info["source"] = "git"
    commit = _run_git(["rev-parse", "--short=8", "HEAD"], repo)
    if not commit:
        info["source"] = "no-git"
        return info
    info["commit"] = commit
    info["commit_time"] = _run_git(["log", "-1", "--format=%cI"], repo)
    info["branch"] = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], repo)
    info["subject"] = _run_git(["log", "-1", "--format=%s"], repo)
    status = _run_git(["status", "--porcelain", "--untracked-files=no"], repo)
    info["dirty"] = bool(status)
    return info


_STARTED_AT = datetime.now().astimezone().isoformat(timespec="seconds")
BUILD_INFO = _read_build_info()


def summary() -> dict:
    """给 /api/health 用的那一小段。"""
    data = dict(BUILD_INFO)
    data["started_at"] = _STARTED_AT
    data["pid"] = os.getpid()
    data["python"] = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    data["executable"] = sys.executable
    return data


def one_line() -> str:
    """写日志用的一行摘要。"""
    if not BUILD_INFO.get("commit"):
        return f"源码版本未知（{BUILD_INFO.get('source')}），启动于 {_STARTED_AT}"
    dirty = "，工作区有未提交改动" if BUILD_INFO.get("dirty") else ""
    return (
        f"{BUILD_INFO['branch']}@{BUILD_INFO['commit']} {BUILD_INFO.get('subject', '')}"
        f"{dirty}，启动于 {_STARTED_AT}"
    )


if __name__ == "__main__":
    import json

    print(json.dumps(summary(), ensure_ascii=False, indent=2))
