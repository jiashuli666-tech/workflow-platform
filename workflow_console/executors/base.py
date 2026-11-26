# -*- coding: utf-8 -*-
"""执行器的公共契约。

一个「执行器」= 把某个手点工序变成可一键运行的函数。

设计约束（多人并行开发时很重要）：
1. 执行器只读流水线状态、只写自己工序的产物目录，**不改 pipeline.py 的全局状态机**。
2. 所有外部工具调用都走 `run_tool()`，统一超时、统一编码、统一返回结构。
3. 失败必须给出人能看懂的中文原因，而不是抛 traceback。
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class RunContext:
    """执行器运行上下文。"""

    run_id: str
    state: dict
    options: dict = field(default_factory=dict)

    @property
    def drama(self) -> str:
        return str(self.state.get("drama") or "")

    @property
    def style_dir(self) -> str:
        return str(self.state.get("style_dir") or "")

    def path(self, key: str) -> Path | None:
        value = (self.state.get("paths") or {}).get(key)
        return Path(value) if value else None


def ok(**payload) -> dict:
    return {"ok": True, **payload}


def fail(error: str, **payload) -> dict:
    return {"ok": False, "error": error, **payload}


def write_file_safely(target: Path, data: bytes) -> Path | None:
    """原子写文件；目标已存在时先备份。

    为什么不直接 write_text：
    执行器的输出路径将来会由界面上传进来，一旦路径指错，普通写入会把
    原来的文件直接覆盖掉，没有任何退路。这里先写临时文件再 os.replace，
    保证要么完整写成、要么原文件不动；重复执行时也不会丢上一版。

    返回备份文件路径；目标原本不存在则返回 None。
    """
    target.parent.mkdir(parents=True, exist_ok=True)

    backup: Path | None = None
    if target.exists():
        stamp = time.strftime("%Y%m%d_%H%M%S")
        backup = target.with_name(f"{target.name}.{stamp}.bak")
        counter = 1
        while backup.exists():
            backup = target.with_name(f"{target.name}.{stamp}_{counter}.bak")
            counter += 1
        backup.write_bytes(target.read_bytes())

    descriptor, temp_name = tempfile.mkstemp(
        dir=str(target.parent), prefix=".executor_", suffix=".tmp"
    )
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, target)
    finally:
        if os.path.exists(temp_name):
            os.remove(temp_name)
    return backup


def run_tool(
    args: list[str],
    timeout: int = 900,
    cwd: Path | None = None,
) -> dict:
    """跑一个外部脚本，返回 {returncode, stdout, stderr}。

    编码固定 utf-8 + errors=replace：Windows 控制台默认 GBK，
    直接 decode 会把中文日志炸成乱码，排查问题时非常难读。
    """
    creationflags = 0
    if sys.platform == "win32":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    # 子进程强制 UTF-8：Windows 默认按 GBK 输出，
    # 不设的话中文日志到我们这边就是一堆 �，没法看。
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"

    try:
        proc = subprocess.run(
            args,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            timeout=timeout,
            creationflags=creationflags,
            env=env,
        )
    except FileNotFoundError:
        return {"returncode": -1, "stdout": "", "stderr": f"找不到可执行文件：{args[0]}"}
    except subprocess.TimeoutExpired:
        return {
            "returncode": -1,
            "stdout": "",
            "stderr": f"执行超时（>{timeout} 秒），已中止。",
        }
    return {
        "returncode": proc.returncode,
        "stdout": proc.stdout.decode("utf-8", "replace"),
        "stderr": proc.stderr.decode("utf-8", "replace"),
    }