#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""WorkFlow 工作台发布工具。

三个子命令：

    python tools/release_check.py check     # 只体检，不改任何文件
    python tools/release_check.py sync      # 源码 -> 安装器 payload（清垃圾、补缺失）
    python tools/release_check.py build     # 打包 EXE + 安装器 + 刷新更新清单

背景：payload 里的 workflow_console 是手工拷贝的旧快照，
曾出现「缺 wechat_share.py / world_style.py 导致装完起不来」的事故。
以后一律用本脚本同步，不要再手工复制。
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import py_compile
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "workflow_console"
PAYLOAD = ROOT / "workbench_desktop" / "payload" / "workflow_console"
PAYLOAD_DIR = ROOT / "workbench_desktop" / "payload"
BUILD = ROOT / "workbench_desktop_build"

# 不进安装包的东西
JUNK_PATTERNS = ("_ui_backup_", "__pycache__")
JUNK_FILES = ("$null",)
JUNK_SUFFIXES = (".pyc", ".bak", ".tmp", ".log")
# 只保留在源码、不进安装包的大件
IGNORE_DIRS = {"__pycache__", "_ui_backup_20261121_161431"}
IGNORE_GLOBS = ("_*.png", "_*.jpg", "_probe_login.html")
# data/ 是运行期状态（账号、设备、任务），不能从开发机覆盖到安装目录
RUNTIME_DIR = "data"
RUNTIME_KEEP = {"models.json"}
# 这些文件在不同目标上本来就不一样，同步时保留目标版本
TARGET_SPECIFIC = {"config.json"}

LOCAL_MODULES_HINT = "顶层 import 里找不到对应 .py 文件"


def rel(p: Path) -> str:
    try:
        return str(p.relative_to(ROOT))
    except ValueError:
        # 仓库外的路径（比如测试用临时目录）直接给绝对路径，不要让体检本身崩掉
        return str(p)


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def ignored(name: str, is_dir: bool = False) -> bool:
    if is_dir and name in IGNORE_DIRS:
        return True
    if name in JUNK_FILES:
        return True
    if any(part in name for part in JUNK_PATTERNS):
        return True
    if ".bak" in name:
        return True
    if name.lower().endswith(JUNK_SUFFIXES):
        return True
    for g in IGNORE_GLOBS:
        if Path(name).match(g):
            return True
    return False


def skip_rel(r: Path) -> bool:
    """相对 workflow_console 的路径是否不参与同步。"""
    if any(part in IGNORE_DIRS for part in r.parts[:-1]):
        return True
    if ignored(r.name):
        return True
    if r.parts and r.parts[0] == RUNTIME_DIR and r.name not in RUNTIME_KEEP:
        return True
    return False


def local_module_problems(directory: Path) -> list[str]:
    """源码里 import 了自己人，但文件不存在 —— 安装后必崩的那类错误。"""
    problems = []
    py_files = [p for p in directory.glob("*.py")]
    have = {p.stem for p in py_files}
    # 目录形式的包（含 __init__.py）也算「自己人」，
    # 否则新加一个 executors/ 这样的包会被误报成「导入了不存在的模块」。
    have |= {p.name for p in directory.iterdir() if p.is_dir() and (p / "__init__.py").is_file()}
    for p in py_files:
        try:
            tree = ast.parse(p.read_text(encoding="utf-8"))
        except SyntaxError as exc:
            problems.append(f"{p.name}: 语法错误 第 {exc.lineno} 行 {exc.msg}")
            continue
        for node in tree.body:  # 只看顶层 import
            names = []
            if isinstance(node, ast.Import):
                names = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module.split(".")[0]]
            for name in names:
                if name in sys.stdlib_module_names or name in have:
                    continue
                if (directory / f"{name}.py").exists():
                    continue
                if name in THIRD_PARTY:
                    continue
                problems.append(f"{p.name}: 导入了不存在的模块 {name}")
    return problems


THIRD_PARTY = {"PIL", "numpy", "webview", "keyboard", "faster_whisper", "requests"}


def compile_all(directory: Path) -> list[str]:
    bad = []
    for p in directory.rglob("*.py"):
        if ignored(p.name) or "__pycache__" in p.parts:
            continue
        try:
            py_compile.compile(str(p), doraise=True)
        except py_compile.PyCompileError as exc:
            bad.append(f"{rel(p)}: {exc.msg.strip().splitlines()[-1]}")
    return bad


def cmd_check() -> int:
    print(f"源码目录 {rel(SRC)}")
    print(f"安装包目录 {rel(PAYLOAD)}\n")

    fail = 0
    print("[1] 语法检查")
    bad = compile_all(SRC)
    print("    OK" if not bad else "\n".join("    " + b for b in bad))
    fail += len(bad)

    print("\n[2] 缺失模块检查（源码）")
    probs = local_module_problems(SRC)
    print("    OK" if not probs else "\n".join("    " + b for b in probs))
    fail += len(probs)

    print("\n[3] 缺失模块检查（安装包 payload）")
    if not PAYLOAD.is_dir():
        print("    payload 不存在")
        fail += 1
    else:
        probs = local_module_problems(PAYLOAD)
        print("    OK" if not probs else "\n".join("    " + b for b in probs))
        fail += len(probs)

    print("\n[4] 源码 / payload 漂移")
    if PAYLOAD.is_dir():
        drift = []
        for p in SRC.rglob("*"):
            if p.is_dir() or "__pycache__" in p.parts:
                continue
            r = p.relative_to(SRC)
            if skip_rel(r):
                continue
            q = PAYLOAD / r
            if r.name in TARGET_SPECIFIC:
                continue
            if not q.exists():
                drift.append(f"payload 缺文件: {r}")
            elif sha(p) != sha(q):
                drift.append(f"内容不一致: {r}")
        print("    OK" if not drift else "\n".join("    " + d for d in drift[:40]))
        if len(drift) > 40:
            print(f"    ... 还有 {len(drift) - 40} 条")
        fail += len(drift)

    print("\n[5] payload 垃圾文件")
    junk = []
    junk_bytes = 0
    if PAYLOAD.is_dir():
        for p in PAYLOAD.rglob("*"):
            if p.is_file() and ignored(p.name):
                junk.append(f"{p.relative_to(PAYLOAD)} ({p.stat().st_size // 1024} KB)")
                junk_bytes += p.stat().st_size
    print("    OK" if not junk else "\n".join("    " + j for j in junk))
    if junk:
        print(f"    合计 {len(junk)} 个，占 {junk_bytes / 1024 / 1024:.1f} MB")

    print("\n[6] 依赖声明")
    req = ROOT / "requirements.txt"
    print("    OK" if req.exists() else "    缺 requirements.txt（第三方依赖：PIL numpy webview keyboard faster_whisper）")

    print("\n[7] 版本管理")
    print("    OK" if (ROOT / ".git").exists() else "    不是 git 仓库，改动无法回滚")

    print(f"\n=== 共 {fail} 个阻塞项 ===")
    return 1 if fail else 0


def cmd_sync() -> int:
    if not SRC.is_dir():
        print("找不到源码目录")
        return 1
    PAYLOAD.mkdir(parents=True, exist_ok=True)

    added = updated = removed = 0
    for p in SRC.rglob("*"):
        if p.is_dir() or "__pycache__" in p.parts:
            continue
        r = p.relative_to(SRC)
        if skip_rel(r) or r.name in TARGET_SPECIFIC:
            continue
        q = PAYLOAD / r
        q.parent.mkdir(parents=True, exist_ok=True)
        if not q.exists():
            shutil.copy2(p, q)
            added += 1
        elif sha(p) != sha(q):
            shutil.copy2(p, q)
            updated += 1

    for p in list(PAYLOAD.rglob("*")):
        if p.is_file() and ignored(p.name):
            p.unlink()
            removed += 1

    print(f"同步完成：新增 {added}，更新 {updated}，清理垃圾 {removed}")
    probs = local_module_problems(PAYLOAD)
    if probs:
        print("同步后仍有问题：")
        for b in probs:
            print("  " + b)
        return 1
    print("payload 自检通过，可以打包")
    return 0


def cmd_build() -> int:
    py = sys.executable
    icon = ROOT / "workbench_desktop" / "icon.ico"
    steps = [
        (
            "桌面壳 EXE",
            ROOT / "workbench_desktop",
            [
                py, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--windowed",
                "--name", "WorkFlowWorkbench", "--icon", str(icon),
                "--distpath", str(BUILD), "--workpath", str(BUILD / "build"),
                "--specpath", str(BUILD),
                "--collect-all", "webview", "--collect-all", "keyboard",
                "desktop_shell.py",
            ],
        ),
        (
            "安装器 EXE",
            ROOT / "workbench_desktop",
            [
                py, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--windowed",
                "--name", "WorkFlowWorkbenchSetup", "--icon", str(icon),
                "--distpath", str(BUILD), "--workpath", str(BUILD / "build"),
                "--specpath", str(BUILD),
                "--add-data", f"{PAYLOAD_DIR};payload",
                "--add-data", f"{BUILD / 'WorkFlowWorkbench.exe'};.",
                "setup_dialog.py",
            ],
        ),
    ]
    # 先把新 EXE 放进 payload，安装器里带的那份才不是旧的
    shell = BUILD / "WorkFlowWorkbench.exe"
    for title, cwd, argv in steps:
        print(f"\n>>> {title}")
        rc = subprocess.call(argv, cwd=str(cwd))
        if rc != 0:
            print(f"{title} 打包失败，退出码 {rc}")
            return rc
        if title == "桌面壳 EXE":
            shutil.copy2(shell, PAYLOAD_DIR / "WorkFlowWorkbench.exe")
            print("    已同步到 payload")

    manifest = BUILD / "workbench_manifest.json"
    data = {}
    if manifest.exists():
        data = json.loads(manifest.read_text(encoding="utf-8"))
    setup = BUILD / "WorkFlowWorkbenchSetup.exe"
    data.update(
        {
            "ok": True,
            "released_at": time.strftime("%Y-%m-%d"),
            "shell_sha256": sha(shell),
            "shell_size": shell.stat().st_size,
            "setup_sha256": sha(setup),
            "setup_size": setup.stat().st_size,
            "shell_url": "/api/device/workbench_shell",
            "setup_url": "/api/device/workbench_setup",
        }
    )
    manifest.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n更新清单已刷新，版本 {data.get('latest_version')} 发布时间 {data['released_at']}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="WorkFlow 发布工具")
    ap.add_argument("cmd", choices=["check", "sync", "build"])
    args = ap.parse_args()
    return {"check": cmd_check, "sync": cmd_sync, "build": cmd_build}[args.cmd]()


if __name__ == "__main__":
    raise SystemExit(main())
